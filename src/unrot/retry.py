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

from unrot import report
from unrot.check import is_installer
from unrot.evidence import bad_line, missing_extra, unknown_option, wants_login
from unrot.installs import installs_into_active, own_programs
from unrot.needs import (PROMPT, command_from, commands_in, gets_input, last_to_print, left_a_menu,
                         missing_need, needs_first_shell, only_reads, prepares, starts)
from unrot.planner import Step
from unrot.published import Published
from unrot.rules import Simple, commands_by_line
from unrot.runner import BlockResult, ShellSession, after_and, unhandled
from unrot.script import split_lines, statements
from unrot.supply import install_command
from unrot.verdict import command_at, installs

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
    as_root: tuple[int, ...] = ()
    """README lines whose apt or dpkg needs root, and worked with sudo."""
    since: int = 0
    """The README line where it was run again last: the result only has the
    output from there on."""


def run_step(shell: ShellSession, step: Step, steps: list[Step], budget: Budget, markdown: str,
             own: Collection[str], ours: Published | None = None) -> Ran:
    result = _run(shell, step, step.script or "", budget)
    lacked: list[BlockResult] = []
    as_root: list[tuple[int, int]] = []  # the script lines, from 0, and where the command ends
    tried: set[str] = set()
    since, way = 0, 0
    behind: tuple[int, int | None] | None = None  # the server that the rest runs next to, and its line
    rest: tuple[str, int] | None = None
    earlier = "\n".join(s.script or "" for s in steps if s.block.index < step.block.index)
    asked: tuple[BlockResult, int, int] | None = None  # as it was when the script itself asked
    for _ in range(_MAX_TRIES):
        if result.ok or result.shell_exited or result.timed_out or budget.left() <= 0:
            break
        lack = None
        if result.lines_left:
            # The report only has the output of the last way.
            if bad_line(report.screen_lines(result.output), *unhandled(step.script or "")) is not None:
                break
            rest = None if behind or _asked_later(step, steps, result.port) else _next_way(step, way)
            if rest is not None and not needs_first_shell(rest[0], earlier):
                if not shell.stop_server_on(f"port {result.port}"):
                    break
                way = rest[1]
                print("unrot: a server answers; now the next way to start it ...", file=sys.stderr)
            elif result.port is not None and (
                    rest := _after_server(step.script or "", result.at_line, earlier)):
                behind = result.port, result.at_line
                print("unrot: a server answers; now what comes after it, in a second terminal ...",
                      file=sys.stderr)
            else:
                break
        elif report.port_taken(result.output) and (rest := from_failure(step, result)) and (
                shell.stop_server_on(result.output)):
            print("unrot: an earlier server has its port; again, without it ...", file=sys.stderr)
        elif step.server_line is None and (sudo := _with_sudo(step, result)) is not None:
            # The reader is root, or has sudo and knows it.
            step, rest = sudo
            as_root.append(next((a, b) for a, b in statements(step.script or "") if a == rest[1]))
            print("unrot: apt needs root; again, with sudo ...", file=sys.stderr)
        elif result.exit_code == 1 and result.failed_line is not None and only_reads(
                command_at((step.script or "").split("\n"), result.failed_line)[1]):
            asked = asked or (result, len(lacked), since)
            print("unrot: it asks something; again, with Enter ...", file=sys.stderr)
            rest = from_failure(step, result)
            if rest is not None:  # in this shell, as it sets a variable
                lines = rest[0].split("\n")
                lines[rest[1]] = f'<<< "" {lines[rest[1]]}'
                rest = "\n".join(lines), rest[1]
        elif step.server_line is None and result.failed_line is not None and (
                missing_need(report.screen_lines(result.output)) == PROMPT):
            print("unrot: it asks something; again, with Enter for the defaults ...", file=sys.stderr)
            answered = shell.answer(step.script or "", result.failed_line, budget.step()[0])
            if answered is None or answered.failed_line == result.failed_line:
                break
            result = answered
            continue
        elif (lack := _lacks(step, steps, result, markdown, own)) and lack[0] not in tried and (
                rest := from_failure(step, replace(result, failed_line=lack[1]), lack[0])):
            if install_command(lack[0]) is None:
                if not _BUILDS.search(f"{earlier}\n{step.script}") or not shell.reach(lack[0]):
                    break
                tried.add(lack[0])
                print(f"unrot: {report.clean(lack[0])} was built, but not on the PATH; again, with it ...",
                      file=sys.stderr)
                lacked.append(result)
                result = _again(shell, step, rest, budget, result)
                since = step.readme_line(rest[1] + 1)
                continue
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
        if rest is None:
            break
        result = _again(shell, step, rest, budget, result)
        since = step.readme_line(rest[1] + 1)
    if asked is not None and not result.timed_out and not result.shell_exited:
        if result.ok:
            result = replace(result, answered=True)
        else:  # it may need an answer that isn't empty
            result, count, since = asked
            del lacked[count:]
    if (result.ok and not result.answered and step.server_line is None and result.port is None
            and budget.left() > 0 and (line := _left_at_menu(step, result)) is not None):
        print("unrot: it left at its menu; again, with Enter for the defaults ...", file=sys.stderr)
        answered = shell.answer(step.script or "", line, budget.step()[0])
        if answered is not None and answered.ok:
            result = replace(answered, duration=result.duration + answered.duration)
    if behind is not None and not result.kept_terminal and not result.shell_exited and not result.timed_out:
        result = replace(result, kept_terminal=True, port=behind[0], at_line=behind[1])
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
            if result.exit_code != 127 and ours is not None:
                also = own_programs(f"{earlier}\n{step.script or ''}", ours)
                result = replace(result, own_commands=(*result.own_commands, *sorted(also)))
            if result.exit_code == 127 and not result.own_commands:
                result = replace(result, own_packages=shell.packages_of(own))
    if not result.ok and not result.shell_exited and not result.timed_out:
        with budget.paused():
            result = replace(result, python=shell.conda_python())
            if result.python is not None and (modules := [
                    name for name in _NO_MODULE.findall(result.output)
                    if name.split(".")[0] not in sys.stdlib_module_names]):
                result = replace(result, other_python=shell.machine_imports(modules[-1])
                                 or shell.conda_imports(modules[-1]))
    # Not one that failed all the same: apt has no such package, say.
    got_to = result.failed_line or result.at_line or 0
    if as_root and not got_to and result.exit_code is not None and not result.shell_exited:
        got_to = statements(step.script or "")[-1][0] + 1  # bash names no line for its last command
    worked = tuple(step.readme_line(at + 1) for at, end in as_root if result.ok or got_to > end)
    return Ran(result, lacked, worked, since)


# The last one counts, and not Python's own modules: after `import tomllib` fails, many try `tomli`.
_NO_MODULE = re.compile(r"\bNo module named ['\"]?([A-Za-z_]\w*(?:\.\w+)*)")
_NEEDS_ROOT = re.compile(
    r"^E: [^\n]*\bare you root\?$|^E: [^\n]*\(13: Permission denied\)$"
    r"|^dpkg: error: requested operation requires superuser privilege$", re.MULTILINE)
_APT = re.compile(r"((?:^|&&|\|\||[;(])\s*(?:(?:then|do|if|!) )?)((?:\w+=\S* +)*(?:apt|apt-get|dpkg)\s)",
                  re.MULTILINE)


def _with_sudo(step: Step, result: BlockResult) -> tuple[Step, tuple[str, int]] | None:
    """The step with `sudo` in front of the apt or dpkg that failed for want
    of it, as they say themselves, and its rest from there on (from_failure);
    None if that isn't why."""
    if not _NEEDS_ROOT.search("\n".join(report.screen_lines(result.output)[-5:])):
        return None
    script = step.script or ""
    lines, spans, line = script.split("\n"), statements(script), result.failed_line
    found = next(((a, b) for a, b in spans if a < line <= b), None) if line else spans[-1] if spans else None
    if found is None:
        return None
    at, end = found
    command = "\n".join(lines[at:end])
    again = _APT.sub(r"\1sudo \2", command)
    # Without a line it is `apt update && apt install x`, whose first part failed.
    if again == command or not line and not _APT.match(command):
        return None
    step = replace(step, script="\n".join([*lines[:at], again, *lines[end:]]))
    if line:
        rest = from_failure(step, result)
        return (step, rest) if rest else None
    return step, ("\n".join([*[""] * at, again, *lines[end:]]), at)


def _left_at_menu(step: Step, result: BlockResult) -> int | None:
    """The 1-based script line of the block's last command, if that exits 0 at a menu that
    nobody could use. Nothing comes after it that would run twice."""
    script = step.script or ""
    lines = script.split("\n")
    spans = [a for a, b in statements(script) if commands_in("\n".join(lines[a:b]))]
    if (not spans or last_to_print(script) != spans[-1]
            or gets_input(command_at(lines, spans[-1] + 1)[1])
            or not left_a_menu(report.screen_lines(result.output))):
        return None
    return spans[-1] + 1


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
        if not ways and found and all(prepares(c) for c in found):
            continue
        if len(found) != 1:
            return None
        ways.append((first, found[0]))
    if not ways or any(c.assigns for _, c in ways[:-1]):
        return None
    starts_with = {starts(c) for _, c in ways if "--help" not in c.args()}
    programs = {starts(c)[:1] for _, c in ways}
    later = [first for first, _ in ways[1:] if first > after]
    if not later or len(starts_with) != 1 or len(programs) != 1 or () in programs:
        return None
    return _from_line(script, later[0]), later[0]


# What may have a port of its own, and be no server: what comes next waits for its end.
_NO_SERVER = re.compile(r"(?<![a-z])(?:(?:py|vi|je)?tests?|tox|nox|build|train|login|auth)(?![a-z])")


def _after_server(script: str, at: int | None, earlier: str) -> tuple[str, int] | None:
    """The rest of a script after the server that starts on its 1-based line
    `at`, for a second terminal, where a reader would type it; None if that
    may be no server, or if the rest may need what only the first terminal has,
    from this script or from `earlier` ones."""
    found = command_from(script, at)
    if found is None:
        return None
    first, end = found
    lines = script.split("\n")
    before, rest = "\n".join([earlier, *lines[:end]]), "\n".join(lines[end:])
    server = "\n".join(lines[first:end])
    *ready, last = commands_in(server)
    if (not rest.strip() or is_installer(" ".join(w.text for w in last.words)) or _NO_SERVER.search(server)
            or not all(map(prepares, ready)) or _moves(server)  # it isn't known how far that came
            or last.assigns  # `PORT=1 demo`: the new shell would have it too
            or needs_first_shell(rest, before)
            # `cd web` is right in a new terminal in the project, and may be wrong in the server's folder.
            or _moves(rest) and _moves(before) > ("git clone" in before)):
        return None
    return _from_line(script, end), end


def _moves(script: str) -> int:
    return sum(c.name in ("cd", "pushd") for c in commands_in(script))


def _asked_later(step: Step, steps: list[Step], port: int | None) -> bool:
    """Whether a later step needs the server that is running now."""
    asks = re.compile(rf"localhost|127\.0\.0\.1|(?<!\d){port}(?!\d)")
    return any(asks.search(s.script or "") for s in steps if s.block.index > step.block.index)


def _from_line(script: str, at: int) -> str:
    lines = script.split("\n")
    return "\n".join([*(line if _SETS_OPTION.match(line) else "" for line in lines[:at]), *lines[at:]])


def _again(shell: ShellSession, step: Step, rest: tuple[str, int], budget: Budget,
           before: BlockResult) -> BlockResult:
    again = _run(shell, step, rest[0], budget)
    return replace(again, duration=before.duration + again.duration)


# What leaves a program in the folder, where a shell doesn't look for it.
_BUILDS = re.compile(r"^[ \t]*(?:(?:go|cargo) build|make)(?=\s|$)", re.MULTILINE)


def _run(shell: ShellSession, step: Step, script: str, budget: Budget) -> BlockResult:
    if installs_into_active(script):
        with budget.paused():
            shell.enter_environment()
    timeout, install_timeout = budget.step()
    if step.server_line is None:
        return shell.run(script, timeout=timeout, install_timeout=install_timeout)
    return shell.run_server(script, step.server_line, timeout=timeout, guessed=step.server_guessed,
                            install_timeout=install_timeout)


def _lacks(step: Step, steps: list[Step], result: BlockResult, markdown: str,
           own: Collection[str]) -> tuple[str, int | None] | None:
    """The tool a block failed without and the script line that needs it, if
    none of the README's commands installs it. One that did,
    and still left the tool missing, may be the README's mistake."""
    if result.ok or result.shell_exited or result.timed_out:
        return None
    b = report.lacking_report(step, steps, result, markdown, own)
    if b.missing_tool is None:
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


def from_failure(step: Step, result: BlockResult, tool: str | None = None) -> tuple[str, int] | None:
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
