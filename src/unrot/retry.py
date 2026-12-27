"""Running a step of a README, and running it again from the command that
failed once unrot has taken away what stopped it: an earlier server on the same
port, a question that Enter answers, or a tool the README takes for granted
(docs/design.md, sections 3.3 and 4)."""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import takewhile

from unrot import report
from unrot.evidence import bad_line, missing_extra, unknown_option, wants_login
from unrot.needs import PROMPT, missing_need
from unrot.planner import Step
from unrot.rules import Simple, commands_by_line
from unrot.runner import BlockResult, ShellSession, after_and, unhandled
from unrot.script import split_lines, statements
from unrot.supply import install_command
from unrot.verdict import installs

BLOCK_TIMEOUT = 600  # seconds
_MAX_TRIES = 10  # of one step
MAX_PAUSED = 600  # seconds in all that don't count: the README can make unrot's own commands slow too


class Budget:
    """The time that a README has, and each of its steps."""

    def __init__(self, total: float, block: float | None) -> None:
        self._deadline = time.monotonic() + total
        self._block = block
        self._may_pause: float = MAX_PAUSED

    def left(self) -> float:
        return self._deadline - time.monotonic()

    def step(self) -> tuple[float, float | None]:
        """What a step has now, and what it has while it still installs
        something. Big installs take longer, but whoever sets a limit means it."""
        left = max(1.0, self.left())
        return min(self._block or BLOCK_TIMEOUT, left), left if self._block is None else None

    @contextmanager
    def paused(self) -> Iterator[None]:
        since = time.monotonic()
        yield
        took = min(time.monotonic() - since, self._may_pause)
        self._may_pause -= took
        self._deadline += took


@dataclass(frozen=True)
class Ran:
    result: BlockResult
    lacked: list[BlockResult]
    """How the step failed before unrot installed a tool, for each of them."""
    since: int = 0
    """The README line where it was run again last: the result only has the
    output from there on."""


def run_step(shell: ShellSession, step: Step, steps: list[Step], budget: Budget, markdown: str,
             own: Collection[str]) -> Ran:
    result = _run(shell, step, step.script or "", budget)
    lacked: list[BlockResult] = []
    tried: set[str] = set()
    since, way = 0, 0
    rest: tuple[str, int] | None = None
    for _ in range(_MAX_TRIES):
        if result.ok or result.shell_exited or result.timed_out or budget.left() <= 0:
            break
        lack = None
        if result.lines_left:
            rest = _next_way(step, way)
            if (rest is None or _asked_later(step, steps, result.port)
                    # The report only has the output of the last way.
                    or bad_line(report.screen_lines(result.output), *unhandled(step.script or "")) is not None
                    or not shell.stop_server_on(f"port {result.port}")):
                break
            way = rest[1]
            print("unrot: a server answers; now the next way to start it ...", file=sys.stderr)
        elif report.port_taken(result.output) and (rest := _from_failure(step, result)) and (
                shell.stop_server_on(result.output)):
            print("unrot: an earlier server has its port; again, without it ...", file=sys.stderr)
        elif step.server_line is None and result.failed_line is not None and (
                missing_need(report.screen_lines(result.output)) == PROMPT):
            print("unrot: it asks something; again, with Enter for the defaults ...", file=sys.stderr)
            answered = shell.answer(step.script or "", result.failed_line, budget.step()[0])
            if answered is None or answered.failed_line == result.failed_line:
                break
            result = answered
            continue
        elif (lack := _lacks(step, steps, result, markdown, own)) and lack[0] not in tried and (
                rest := _from_failure(step, replace(result, failed_line=lack[1]), lack[0])):
            # The README fails for this, but the rest of it may work.
            tried.add(lack[0])
            print(f"unrot: {report.clean(lack[0])} is missing; again, with it installed ...", file=sys.stderr)
            with budget.paused():  # not the README's time
                supplied = shell.supply(lack[0])
            if not supplied:
                break
            lacked.append(result)
        else:
            break
        assert rest is not None
        script, at = rest
        again = _run(shell, step, script, budget)
        since = step.readme_line(at + 1)
        result = replace(again, duration=result.duration + again.duration)
    if (not result.ok and not result.timed_out and not result.shell_exited
            and (url := wants_login(result.output, step.script or ""))):
        with budget.paused():
            result = replace(result, asks_login=shell.hides(url))
    if result.ok and (bad := bad_line(report.screen_lines(result.output),
                                      *unhandled(step.script or ""))) and (lacks := missing_extra(
                bad, step.script or "")):
        with budget.paused():
            result = replace(result, lacks_extra=shell.lacks_extra(*lacks))
    if not result.ok and not result.shell_exited and not result.timed_out and (
            result.exit_code == 127 or unknown_option(report.screen_lines(result.output))):
        with budget.paused():
            result = replace(result, own_commands=shell.commands_of(own))
    return Ran(result, lacked, since)


def _next_way(step: Step, after: int) -> tuple[str, int] | None:
    """The rest of a script that shows several ways to start one server
    (`demo serve`, `demo serve --port 9000`), from the way that comes after
    the one at script line `after` or below it; None if it does anything
    else, such as asking the server something, or if a new shell wouldn't be
    the same: it doesn't have what isn't exported, and does have what was
    only set for the server."""
    script = step.script or ""
    commands = {line: found for line, found in commands_by_line(split_lines(script)) if found}
    ways: list[tuple[int, Simple]] = []
    for first, _ in statements(script):
        found = commands.get(first, [])
        if not ways and found and all(_prepares(c) for c in found):
            continue
        if len(found) != 1:
            return None
        ways.append((first, found[0]))
    if not ways or any(c.assigns for _, c in ways[:-1]):
        return None
    starts = {_starts(c) for _, c in ways if "--help" not in c.args()}
    programs = {_starts(c)[:1] for _, c in ways}
    later = [first for first, _ in ways[1:] if first > after]
    if not later or len(starts) != 1 or len(programs) != 1 or () in programs:
        return None
    return _from_line(script, later[0]), later[0]


def _prepares(c: Simple) -> bool:
    return bool(c.words) and (c.name in ("cd", "export") or "install" in c.args()[:3]
                              or c.name in ("source", ".") and "activate" in "".join(c.args()[:1]))


_RUNS_ANOTHER = re.compile(r"python[\d.]*|uvx?|pipx|npx|run|node|bash|sh|poetry|pdm|hatch")


def _starts(c: Simple) -> tuple[str, ...]:
    """The program and its subcommand: `demo` and `serve` for `demo serve
    --port 9000`, and with `uvx`, `uv run` or `python -m` before them."""
    words = [w.text for w in c.words]
    while words and (words[0].startswith("-") or _RUNS_ANOTHER.fullmatch(words[0])):
        words = words[1:]
    if not words:
        return ()
    return words[0].replace("_", "-"), *takewhile(lambda w: not w.startswith("-"), words[1:])


def _asked_later(step: Step, steps: list[Step], port: int | None) -> bool:
    """Whether a later step needs the server that is running now."""
    asks = re.compile(rf"localhost|127\.0\.0\.1|(?<!\d){port}(?!\d)")
    return any(asks.search(s.script or "") for s in steps if s.block.index > step.block.index)


def _from_line(script: str, at: int) -> str:
    lines = script.split("\n")
    return "\n".join([*(line if _SETS_OPTION.match(line) else "" for line in lines[:at]), *lines[at:]])


def _run(shell: ShellSession, step: Step, script: str, budget: Budget) -> BlockResult:
    timeout, install_timeout = budget.step()
    if step.server_line is None:
        return shell.run(script, timeout=timeout, install_timeout=install_timeout)
    return shell.run_server(script, step.server_line, timeout=timeout, guessed=step.server_guessed,
                            install_timeout=install_timeout)


def _lacks(step: Step, steps: list[Step], result: BlockResult, markdown: str,
           own: Collection[str]) -> tuple[str, int | None] | None:
    """The tool a block failed without and the script line that needs it, if
    unrot can install it and none of the README's commands does. One that did,
    and still left the tool missing, may be the README's mistake."""
    if result.ok or result.shell_exited or result.timed_out:
        return None
    b = report.lacking_report(step, steps, result, markdown, own)
    if b.missing_tool is None or install_command(b.missing_tool) is None:
        return None
    if b.reason != "assumes a tool" and installs(b.missing_tool, "\n".join(s.script or "" for s in steps)):
        return None
    earlier = result.earlier_error
    if not earlier or b.line != step.readme_line(earlier):
        return b.missing_tool, result.failed_line
    # bash went on after `uv venv && ...`. What it ran since would run twice.
    ran = [a for a, end in statements(step.script or "") if a >= earlier and end < (result.failed_line or 0)
           and _runs(step, a, end)]
    return None if ran else (b.missing_tool, earlier)


def _runs(step: Step, first: int, end: int) -> bool:
    return any(line.strip() and not line.lstrip().startswith("#")
               for line in (step.script or "").split("\n")[first:end])


_SETS_OPTION = re.compile(r"\s*set [-+]\w")


def _from_failure(step: Step, result: BlockResult, tool: str | None = None) -> tuple[str, int] | None:
    """The step's script with empty lines in place of the commands that ran
    before the one that failed (for want of `tool`); None if it isn't known
    which one did. `cd app &&` in front of it ran too: the shell is there.
    And its first script line, from 0."""
    lines = (step.script or "").split("\n")
    if result.server_error is not None:  # it ran in the background, with a `cd` of its own
        at = end = step.server_line or 0
        command: list[str] = []
    elif result.failed_line is not None:
        found = next(((a, b) for a, b in statements(step.script or "") if a < result.failed_line <= b), None)
        if found is None:
            return None
        at, end = found
        command = [after_and("\n".join(lines[at:end]), tool)]
    else:
        return None
    # Options end with a block, so they are set again.
    before = [line if _SETS_OPTION.match(line) else "" for line in lines[:at]]
    return "\n".join([*before, *command, *lines[end:]]), at
