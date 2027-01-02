"""Running a step of a README, and running it again from the command that
failed once unrot has taken away what stopped it: an earlier server on the same
port, a question that Enter answers, or a tool the README takes for granted
(docs/design.md, sections 3.3 and 4)."""

from __future__ import annotations

import re
import sys
import time
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from urllib.parse import urlsplit

from unrot import processor, report
from unrot.check import compare, fails_as_shown, is_installer, package_name
from unrot.evidence import (bad_line, missing_extras, names_folder, pipx_extras, program, repo_of_link,
                            unknown_option, wants_login)
from unrot.installs import installs_into_active, own_programs
from unrot.needs import (PROMPT, command_from, commands_in, enter_is_no, gets_input, missing_need,
                         needs_first_shell, only_reads, other_error, prepares, starts, went_wrong)
from unrot.node import Repairs
from unrot.planner import Step
from unrot.published import Published
from unrot.release import OwnProgram
from unrot.refused import TIMEOUT as REFUSED_TIMEOUT, shorthand
from unrot.rules import Simple, commands_by_line
from unrot.runner import (BLOCK_DIR, BlockResult, ShellSession, after_and, ends_itself, questions,
                          took_no, unhandled)
from unrot.script import split_lines, statements
from unrot.supply import install_command
from unrot.verdict import command_at, installs, missing_tool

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
    new_terminal: tuple[str, str, int] | None = None
    """A tool that was only there as in a new terminal, the startup file that has it, and the README line."""
    without_it: BlockResult | None = None
    """How the step failed before that, or outside of a virtual environment."""
    in_venv: tuple[str, int] | None = None
    """What only worked in a virtual environment that no step activates: a program or module that uv put
    into the project's, or `uv pip install`, which needs one; and the README line."""


def run_step(shell: ShellSession, step: Step, steps: list[Step], budget: Budget, markdown: str,
             own: Collection[str], ours: Published | None = None, node: Repairs | None = None,
             program: OwnProgram | None = None) -> Ran:
    shell.begin_step()
    result = _run(shell, step, step.script or "", budget)
    lacked: list[BlockResult] = []
    as_root: list[tuple[int, int]] = []  # the script lines, from 0, and where the command ends
    tried: set[str] = set()
    since, way = 0, 0
    twice = False  # whether a script that fell silent at its question ran again from its start
    behind: tuple[int, int | None] | None = None  # the server that the rest runs next to, and its line
    rest: tuple[str, int] | None = None
    earlier = "\n".join(s.script or "" for s in steps if s.block.index < step.block.index)
    asked: tuple[BlockResult, int, int] | None = None  # as it was when the script itself asked
    new_terminal: tuple[str, str, int] | None = None
    without_it: BlockResult | None = None
    in_venv: tuple[str, int] | None = None
    for _ in range(_MAX_TRIES):
        # First of all: what the README shows needs no mending.
        result, since = _past_shown(shell, step, result, since, budget, markdown)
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
            if (answered := _answered(shell, step, result, result.failed_line, budget)) is None:
                break
            result = answered
            continue
        elif in_venv is None and (found := _enters_venv(shell, step, steps, result, markdown, own, budget)):
            # Whoever uses uv often has one active, and `uv run` or the activation is easily left out.
            rest, what = found[0], found[1]
            without_it, in_venv = without_it or result, (what, step.readme_line(rest[1] + 1))
            print(f"unrot: {report.clean(what)} needs a virtual environment; again, in one ...",
                  file=sys.stderr)
        elif node is not None and (
                mended := node.mend(shell, step, steps, result, budget, from_failure, _again)) is not None:
            result, since = mended
            continue
        elif _VENV_IS_THERE.search(result.output) and (rest := _keeps_venv(step, result)) is not None:
            print("unrot: that virtual environment is there already; again, with it ...", file=sys.stderr)
        elif new_terminal is None and (lack := _lacks(step, steps, result, markdown, own, True)) and (
                rest := from_failure(step, replace(result, failed_line=lack[1]), lack[0])) and (
                file := shell.open_terminal_for(lack[0])) is not None:
            without_it = result
            new_terminal = lack[0], file, step.readme_line(lack[1] or rest[1] + 1)
            print(f"unrot: {report.clean(lack[0])} needs a new terminal; again, as in one ...",
                  file=sys.stderr)
        elif (lack := _lacks(step, steps, result, markdown, own)) and lack[0] not in tried and (
                rest := from_failure(step, replace(result, failed_line=lack[1]), lack[0])):
            if install_command(lack[0]) is None:
                if _BUILDS.search(f"{earlier}\n{step.script}"):
                    if not shell.reach(lack[0]):
                        break
                    print(f"unrot: {report.clean(lack[0])} was built, but not on the PATH; again, with it "
                          "...", file=sys.stderr)
                else:
                    with budget.paused():  # not the README's time
                        if program is None or step.server_line is not None or not program.get(
                                shell, lack[0], steps, step.readme_line(lack[1] or rest[1] + 1)):
                            break
                tried.add(lack[0])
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
        elif (step.server_line is None and result.failed_line is not None and result.exit_code == 1
                and not went_wrong(report.screen_lines(result.output))
                and (asked_of := questions(source := shell.script_of(step.script or "", result.failed_line)))
                and not ends_itself(source, result.output)):
            # Not if it says why it failed: a second run may hide that. Nor is the question surely
            # the reason, so if Enter doesn't help, nothing is said of it.
            if (answered := _answered(shell, step, result, result.failed_line, budget, asked_of)) is None:
                break
            result, twice = answered, True
            continue
        else:
            break
        if rest is None:
            break
        result = _again(shell, step, rest, budget, result)
        since = step.readme_line(rest[1] + 1)
    if step.server_detached and result.server_error is not None and report.port_taken(result.output):
        # By no server that unrot knows of: a service, or another way to start this one, like
        # `pm2 start`. The README goes on at once, and something answers. As for any server, no log.
        result = replace(result, exit_code=0, server_error=None,
                         output=result.output.partition("--- server log (")[0])
    if asked is not None and not result.timed_out and not result.shell_exited:
        if result.ok:
            result = replace(result, answered=True)
        else:  # it may need an answer that isn't empty
            result, count, since = asked
            del lacked[count:]
    if behind is not None and not result.kept_terminal and not result.shell_exited and not result.timed_out:
        result = replace(result, kept_terminal=True, port=behind[0], at_line=behind[1])
    result = replace(result, said_no=twice or _said_no(shell, step, result))
    if (not result.ok and not result.timed_out and not result.shell_exited
            and ((url := wants_login(result.output, step.script or "")) or repo_of_link(result.output))):
        with budget.paused():
            result = replace(result, asks_login=shell.hides(url) if url else not shell.shows(
                repo_of_link(result.output) or ""))
    if not result.ok and not result.timed_out and not result.shell_exited:
        with budget.paused():
            result = _asked_why(shell, result, step.script or "", earlier)
    if result.ok:
        with budget.paused():
            line = _without_extra(shell, report.screen_lines(result.output),
                                  unhandled(step.script or "")[0], own, _elsewhere(step, ours))
        result = replace(result, lacks_extra=line is not None, extra_line=line)
    if not result.ok and not result.shell_exited and not result.timed_out and (
            result.exit_code == 127 or unknown_option(report.screen_lines(result.output))):
        with budget.paused():
            result = replace(result, own_commands=shell.commands_of(own))
            if result.exit_code != 127 and ours is not None:
                also = own_programs(f"{earlier}\n{step.script or ''}", ours)
                result = replace(result, own_commands=(*result.own_commands, *sorted(also)))
            if result.exit_code == 127:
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
    shell.leave_venv()
    if node is not None:
        result = node.marked(step, result)
    if program is not None:
        result = program.marked(step, result)
    return Ran(result, lacked, worked, since, new_terminal, without_it, in_venv)


UV_PIP = "`uv pip`"
_NO_VENV = re.compile(r"^error: No virtual environment found\b(?! for)", re.MULTILINE)
_UV_PIP = re.compile(r"(?<![\w./-])uv pip (?:install|sync)\b")
_PYTHON = re.compile(r"python[\d.]*")


def _enters_venv(shell: ShellSession, step: Step, steps: list[Step], result: BlockResult, markdown: str,
                 own: Collection[str], budget: Budget) -> tuple[tuple[str, int], str] | None:
    """If the step failed only for want of an active virtual environment, and one is active now: what is
    left to run of it (from_failure), and what needed that."""
    if step.server_line is None and result.failed_line is not None:
        command = command_at((step.script or "").split("\n"), result.failed_line)[1]
        output = "\n".join(report.screen_lines(result.output))
        if _NO_VENV.search(output) and _UV_PIP.search(command):
            with budget.paused():
                rest = from_failure(step, result, "uv pip") if shell.make_venv() else None
            return (rest, UV_PIP) if rest else None
        # What the `.venv` has is nothing to a program from elsewhere, which has its own Python.
        python = next((c.name for c in commands_in(command) if _PYTHON.fullmatch(c.name)), None)
        if python and (modules := _NO_MODULE.findall(output)):
            name = modules[-1].split(".")[0]
            rest = from_failure(step, result, python)
            return (rest, name) if rest and name not in sys.stdlib_module_names and (
                shell.enter_venv_with(module=name)) else None
    lack = _lacks(step, steps, result, markdown, own, True)
    if lack is None or (rest := from_failure(step, replace(result, failed_line=lack[1]), lack[0])) is None:
        return None
    if package_name(lack[0]) in {*map(package_name, own)} and shell.packages_of(own):
        return None  # it is installed outside of that, too, and has no such program: the README's mistake
    return (rest, lack[0]) if shell.enter_venv_with(lack[0]) else None


_VENV_IS_THERE = re.compile(r"^[ \t]*(?:cause|Caused by): A virtual environment already exists at",
                            re.MULTILINE)
_UV_VENV = re.compile(r"(?<![\w./-])uv venv(?=[\s;&|)]|$)")
_ASKS_PYTHON = re.compile(r"\s(?:-p|--python)\b")


def _keeps_venv(step: Step, result: BlockResult) -> tuple[str, int] | None:
    """The rest of a step from its `uv venv` on, if an earlier one has made that environment, with another
    tool say: a reader takes one of the two ways. At a terminal uv asks, and Enter replaces it. Here it
    stays as it is, as a later step may need what is in there, unless this one asks for another Python."""
    if (rest := from_failure(step, result, "uv venv")) is None:
        return None
    lines, at = rest[0].split("\n"), rest[1]
    command = command_at(lines, at + 1)[1]
    # With the same Python, `--allow-existing` keeps what is in there.
    instead = "uv venv --allow-existing" if _ASKS_PYTHON.search(command) else ": uv venv"
    again, found = _UV_VENV.subn(instead, "\n".join(lines[at:]), count=1)
    return ("\n".join([*lines[:at], again]), at) if found else None


# How an install or a build fails depends on the machine, and hides in a long log.
_BUILDS_IT = re.compile(r"\b(?:g?make|cmake|ninja|meson|mvnw?|gradlew?|bazel|build|install|compile)\b")
# `echo $?` or `echo "exit code: $?"  # 1`, which may say in its comment what it prints.
_ECHOES = r"(?:echo|printf) [^;&|#\n]*\$\?[^;&|#\n]*(?:#\D*(?P<said>\d+)\D*)?"
_ECHOES_CODE = re.compile(r"\s*" + _ECHOES)
_THEN_ECHOES = re.compile(rf"[^#\n]*?;\s*(?P<echo>{_ECHOES})")
# "1 if there are problems": that is what the code means, not what this one prints.
_ONLY_IF = re.compile(r"\b(?:if|when|unless|on|for|means?|otherwise|or)\b|\d ?=", re.IGNORECASE)
# It didn't get to do what the README has it fail at.
_DIDNT_RUN = re.compile(
    r"^Traceback |^\s*usage:|\bno such (?:file|option|command)\b|\bnot found\b|\bcannot find\b|\bcan't open\b"
    r"|\bdoes(?:n't| not) exist\b|^\s+at .+:\d+:\d+\)?$|^Node\.js v\d|^panic: |^thread '.*' panicked at "
    r"|\bNo module named\b|\b(?:unknown|unrecognized|invalid) (?:sub)?(?:command|option|argument|flag)",
    re.IGNORECASE)


# What nobody shows for its own sake, but a README that a tool filled in may have by mistake: what it runs
# isn't there. Unless its text speaks of an error.
_ISNT_THERE = re.compile(r"No module named |cannot import name |python[\d.]*: can't open file "
                         r"|^npm (?:ERR!|error) Missing script: "
                         r"|(?i:\b(?:unrecogni[sz]ed arguments?|no such (?:option|command)|invalid choice"
                         r"|unknown (?:option|command|flag|argument)|unexpected argument)\b)", re.MULTILINE)
_SPEAKS_OF_IT = re.compile(r"\b(?:\w*errors?|\w*exceptions?|fail\w*|traceback|troubleshoot\w*|faq|problems?"
                           r"|if you (?:see|get)|without|missing|not (?:found|installed)"
                           r"|typos?|mistype\w*|misspel\w*|wrong|invalid|unknown|suggests|suggestions?|reject\w*|refuse\w*)\b",
                           re.IGNORECASE)


def _past_shown(shell: ShellSession, step: Step, result: BlockResult, since: int, budget: Budget,
                markdown: str) -> tuple[BlockResult, int]:
    """The step's result, and the README line where its output starts, after the commands that fail just
    as the README shows: a reader sees what it says, and types the next one."""
    said, start, code, helped = "", since, None, False
    while budget.left() > 0:
        so_far = replace(result, output=said + result.output)
        if (rest := _as_shown(step, so_far, start, markdown)) is None:
            if (rest := _past_help(step, result)) is None:
                break
            helped = True
        said, code = so_far.output, result.exit_code
        if not commands_in(rest[0]):
            return replace(so_far, exit_code=0, failed_line=None, shown_exit=code, only_helped=helped), start
        result = _again(shell, step, rest, budget, result)
        since = step.readme_line(rest[1] + 1)
    if code is None or not result.ok:
        return result, since
    output = result.output if result.truncated else said + result.output
    return replace(result, output=output, shown_exit=code, only_helped=helped), start


_USAGE = re.compile(r"^\W*usage\b", re.IGNORECASE)
# Above the list of a program's commands, and how argparse has them in its usage.
_ITS_COMMANDS = re.compile(r"^\W*(?:(?:available|core|main|common|basic) )*(?:sub-?)?commands\W*$",
                           re.IGNORECASE)
_ONE_OF_THEM = re.compile(r"\{[\w-]+(?:,[\w-]+)+\}")
# In usage, the values that an option takes: "[--color {auto,never}]".
_OF_AN_OPTION = re.compile(r"-[\w-]+[ =]\{[^}]*\}")
# What it says of its command, where a program has its name and version.
_SAYS_MORE = re.compile(r"\b(?:unknown|missing|invalid|required|unrecogni[sz]ed|unexpected|not an?)\b",
                        re.IGNORECASE)
_SAYS_ERROR = re.compile(r"^\W*(?:[\w./-]+: )?(?:error|fatal)\b", re.IGNORECASE)


def _past_help(step: Step, result: BlockResult) -> tuple[str, int] | None:
    """What is left to run of a step, as from_failure has it, if the command that failed only printed its own
    help: a program that has commands, called without one (`demo`). Whether that exits
    with 0, 1 or 2 depends on the library and its version (click since 8.2), and a reader sees the same."""
    if (result.exit_code not in (1, 2) or result.timed_out or result.shell_exited
            or result.failed_line is None or result.earlier_error is not None or result.kept_terminal
            or step.server_line is not None):
        return None
    script = step.script or ""
    lines = [line for line in report.screen_lines(result.output) if line.strip()]
    found = next(((a, b) for a, b in statements(script) if a < result.failed_line <= b), None)
    if found is None or not only_its_help("\n".join(script.split("\n")[slice(*found)]), lines):
        return None
    return _from_line(script, found[1]), found[1]


def only_its_help(command: str, lines: list[str]) -> bool:
    """Whether this command gave its program nothing to do, and all that came of it (as screen lines
    that aren't empty) is the program's help, with its commands."""
    at = next((n for n in reversed(range(len(lines))) if _USAGE.match(lines[n])), None)
    *before, last = [*commands_in(command)] or [Simple()]
    if at is None or not last.words or last.writes or last.piped or not all(map(prepares, before)):
        return False
    name, args = program(last)
    if name in ("npx", "uvx", "bunx"):
        args = args[next((n for n, a in enumerate(args) if not a.startswith("-")), len(args)) + 1:]
    lines = [line[:500] for line in lines]
    usage, rest = " ".join(lines[at:at + 2]), lines[at + 1:]
    return (not args  # of `demo mcp` the README may say that it starts a server
            and (any(map(_ITS_COMMANDS.match, rest)) or _ONE_OF_THEM.search(
                _OF_AN_OPTION.sub("", usage)) is not None)
            and not any(map(_SAYS_ERROR.match, rest)) and not went_wrong(lines[:at]) and not any(
                map(_SAYS_MORE.search, lines[:at]))
            and not lines[-1][0].isalnum())  # an entry of a list, or the line around it


def _as_shown(step: Step, result: BlockResult, since: int, markdown: str) -> tuple[str, int] | None:
    """If the README shows that the command that failed does so, by its output or its exit code: what
    is left to run of the step, as from_failure has it. Else None."""
    code, script = result.exit_code, step.script or ""
    if (result.ok or not code or code in (126, 127) or 128 < code <= 192  # no program, or a signal
            or result.timed_out or result.shell_exited or result.out_of_memory or result.truncated
            or result.answered or result.kept_terminal or result.earlier_error is not None
            or step.server_line is not None or f"{BLOCK_DIR}/" in result.output):  # an error of bash's own
        return None
    lines, spans, line = script.split("\n"), statements(script), result.failed_line
    n = next((n for n, (a, b) in enumerate(spans) if a < line <= b), None) if line else len(spans) - 1
    if n is None or n < 0:
        return None
    first, at = spans[n]
    if any(is_installer(ln) or _BUILDS_IT.search(ln) for ln in lines[first:at]):
        return None
    above_line = step.readme_line(at)
    if echo := _THEN_ECHOES.fullmatch("\n".join(lines[first:at])):
        at, lines[first] = first, echo["echo"]
    elif n + 1 < len(spans) and (echo := _ECHOES_CODE.fullmatch("\n".join(lines[slice(*spans[n + 1])]))):
        n += 1
    if echo:  # by then the shell has another one
        lines[spans[n][0]] = lines[spans[n][0]].replace("$?", str(code))
    until = step.readme_line(spans[n + 1][0] + 1) if n + 1 < len(spans) else step.stop_line
    since, until = report.place_in(step, since), until and report.place_in(step, until)
    expected = [x for x in step.expected if x[0] >= since and (until is None or x[0] < until)]
    above = [x for x in expected if x[0] < above_line]
    shown = expected[len(above):]
    told = False
    if echo and (echo["said"] or shown):
        said = echo["said"]
        if said and _ONLY_IF.search(echo[0].rpartition("#")[2]):
            # Then only the output tells, with nothing but the number.
            said = shown.pop()[1] if shown and shown[-1][1].strip() == str(code) else ""
        elif not said:
            said = shown.pop()[1]
        told = re.search(rf"(?<!\d){code}(?!\d)", said) is not None
        if not told:
            return None
    if shown and shown[0][0] > step.block.end_line and not all(
            map(prepares, commands_in("\n".join(lines[:first])))):
        return None  # one fence for all of them: it may show what another one prints
    if shown and not told and _ISNT_THERE.search(result.output):
        block, after = step.block, shown[-1][0]
        around = split_lines(markdown)[block.end_line:max(shown[0][0] - 1, block.end_line)]
        around += split_lines(markdown)[after:after + 4]
        if not _SPEAKS_OF_IT.search("\n".join([*block.headings[-1:], block.prose_before or "", *around])):
            return None
    if shown:
        fails = fails_as_shown(shown, above, result.output, told)
    else:
        output = report.screen_lines(result.output)
        fails = (told and compare(above, result.output) is None and missing_need(output) is None
                 and not any(map(_DIDNT_RUN.search, output)))
    return (_from_line("\n".join(lines), at), at) if fails else None


def _answered(shell: ShellSession, step: Step, result: BlockResult, line: int,
              budget: Budget, asked: Collection[str] = ()) -> BlockResult | None:
    """The step from this script line on, with Enter for each of its questions; None if that didn't help."""
    print("unrot: it asks something; again, with Enter for the defaults ...", file=sys.stderr)
    answered = shell.answer(_enters_pipenv(step.script or ""), line, budget.step()[0], asked)
    return None if answered is None or answered.failed_line == result.failed_line else answered


# `./install.sh -y`: what it would ask has its yes. Only from where a command starts: from each letter of it
# takes minutes on a line with a file in base64.
_SAYS_YES = re.compile(
    r"(?:(?<![^;&|\n])[^;&|\n]*\s|\n)(?:-y|--(?:yes|assume-yes|no-input|non-interactive|unattended))"
    r"(?=[\s;&|)]|$)[^;&|\n]*")


def _said_no(shell: ShellSession, step: Step, result: BlockResult) -> bool:
    """Whether a question of this step may have got a no (BlockResult.said_no)."""
    script = step.script or ""
    if result.answered:
        return enter_is_no("\n".join([*questions(script), *report.screen_lines(result.output)]))
    if not result.ok:
        if result.shell_exited or result.failed_line is None:
            return False
        script = "\n".join(script.split("\n")[:result.failed_line - 1])  # what ran before it
    script = _SAYS_YES.sub(":", script)
    return not gets_input(script) and took_no(shell.script_of(script, None), result.output)


# At the end of an install of its own (`pip install .`), too, whose output pip indents.
_PIP_FINDS_NONE = re.compile(r"^[ \t]*ERROR: No matching distribution found for (\S.*?)\s*$", re.MULTILINE)
# Another index would have to be asked in its own way, and test.pypi.org is one. In the other case
# PyPI did answer: it has the package, for another Python.
_NOT_FROM_PYPI = re.compile(r"^[ \t]*Looking in indexes: (?!.*//pypi\.org/)|^[ \t]*ERROR: Ignored the "
                            r"following versions that require a different python version: ", re.MULTILINE)
# `--no-index`, `--only-binary :all:`: pip may well find nothing of what PyPI has.
_LOOKS_FOR_LESS = re.compile(r"\s--(?:no-index|only-binary|no-binary|platform|python-version|abi)\b")
_APT_FINDS_NONE = re.compile(
    r"^E: (?:Unable to locate package |Package '[^'\n]+' has no installation candidate)", re.MULTILINE)
_INSTALLER = re.compile(r"\b(?:pip[\d.]*|apt(?:-get)?) ")


def _failed_later(output: str, script: str, failed_line: int | None) -> bool:
    """Whether the block got past what pip, apt or bash said, and something else failed."""
    ends = [m.end() for says in (_PIP_FINDS_NONE, _APT_FINDS_NONE) for m in says.finditer(output)]
    if not ends or other_error(output[max(ends):].split("\n")):
        return bool(ends)
    lines = script.split("\n")
    first, command = command_at(lines, failed_line)
    # `pip install x || true`, `apt install x | tee log`: the block goes on if it fails.
    let_pass = sum(_INSTALLER.search(part) is not None
                   for line in lines[:first] for part in line.split("|")[:-1])
    return failed_line is not None and _INSTALLER.search(command) is None and 0 < len(ends) <= let_pass


def _asked_why(shell: ShellSession, result: BlockResult, script: str, earlier: str = "") -> BlockResult:
    """The failure, with what the errors of pip, apt and bash don't say: whether the package
    is missing or its server, and whether there is only one for another machine. `earlier`: the
    commands of the steps before."""
    output = "\n".join(report.screen_lines(result.output))
    if _failed_later(output, script, result.failed_line):
        return result
    if ((missing := _PIP_FINDS_NONE.findall(output)) and "(from versions: none)" in output
            and not _NOT_FROM_PYPI.search(output)
            and not _LOOKS_FOR_LESS.search(command_at(script.split("\n"), result.failed_line)[1])):
        says = shell.on_pypi(missing[-1])
        name = re.split(r"[^\w.-]", missing[-1], maxsplit=1)[0]
        return replace(result, index_down=says == ("down",), on_index=says == ("here",),
                       no_build=f"{name} on {' '.join(says[1:])}" if says[:1] == ("elsewhere",) else "")
    if _APT_FINDS_NONE.search(output):
        return replace(result, index_down=shell.apt_is_down())
    if short := shorthand(command_at(script.split("\n"), result.failed_line)[1], output, 0):
        refused = [x.call for x in shell.refusals(short, REFUSED_TIMEOUT)]
        return replace(result, shorthand=refused == short[-1:])
    for address in _looked_up(script, result.failed_line, earlier) if processor.not_there(output) else ():
        if (full := shell.expanded(address)) and shell.turns_away(full):
            return replace(result, turned_away=urlsplit(full).hostname or "a server")
    no_build, of = _for_others(shell, output, script, result.failed_line, earlier)
    return replace(result, no_build=no_build, no_build_of=of)


# `v=$(curl -s https://api.github.com/repos/me/demo/releases/latest | grep tag_name)`
_SETS = re.compile(r"(?:^|[;&|({\s])(\w+)=(?=([^\n]{0,1000}))")
# No more of a variable than its name: `${x:=1}` would set it.
_LOOKS_UP = re.compile(r"(?:\$\(|`)[^\n)`]{0,200}?\b(?:curl|wget)\b[^\n)`]{0,300}?"
                       r"(https?://(?:[^\s\"'`\\()|;&<>${}]|\$\w+|\$\{\w+\})+)")
_MOST_LOOKED_UP = 3


def _looked_up(script: str, failed_line: int | None, earlier: str) -> list[str]:
    """The addresses that a command asks, itself or by the variables in it, before it can tell what to
    download: `curl -LO https://x.dev/demo-$v.tgz`, after a `v=$(curl ...)`."""
    first, command = command_at(script.split("\n"), failed_line)
    before = "\n".join([earlier, *script.split("\n")[:first]]).replace("\\\n", " ")
    command = command.replace("\\\n", " ")
    values = {m[1]: m[2] for m in _SETS.finditer(before)}  # the last one counts
    asks, seen, todo = list[str](), set[str](), [command]
    while todo:
        text = todo.pop()
        asks += (m[1] for m in _LOOKS_UP.finditer(text))
        names = set(re.findall(r"\$\{?(\w+)", text)) & values.keys() - seen
        seen |= names
        todo += (values[n] for n in sorted(names))
    return list(dict.fromkeys(asks))[:_MOST_LOOKED_UP]


def _for_others(shell: ShellSession, output: str, script: str, failed_line: int | None,
                earlier: str) -> tuple[str, str]:
    """What the command that failed got for another kind of processor than this machine's, if so: in words,
    and its name."""
    if found := processor.clue(output):
        if other_error(output[found.end:].split("\n")):
            return "", ""
        ours = shell.processor_of()
        made_for = found.made_for or shell.processor_of(found.what)
        if processor.is_other(made_for, ours):
            return processor.in_words(found.what, made_for, ours), found.what
        return "", ""
    first, command = command_at(script.split("\n"), failed_line)
    before = "\n".join([earlier, *script.split("\n")[:first]])
    asked = processor.asked_address("\n".join(output.split("\n")[-_LAST_LINES:]), command, before)
    if asked and shell.processor_of() == "arm64" and (address := shell.expanded(asked)) and any(
            map(shell.is_there, processor.for_x86_64(address, asked))):
        return processor.in_words(address, "x86_64", "arm64").replace(
            " is for ", " is only there for "), address
    return "", ""


_LAST_LINES = 15


_MOST_EXTRAS = 5  # to look up, for one step


def _elsewhere(step: Step, ours: Published | None) -> Callable[[str], bool]:
    """Whether the README may mean another folder than unrot is in, for a step that asks for this
    extra of the project's own copy: one of its other projects has it, or the text above names one."""
    if ours is None:
        return lambda extra: False
    has = {package_name(extra) for extras in ours.python.values() for extra in extras}
    lines = (step.script or "").split("\n")

    def elsewhere(extra: str) -> bool:
        before = next(("\n".join([*lines[:n], line.partition("[")[0]]) for n, line in enumerate(lines)
                       if "[" in line and extra in line), "")
        heading = "".join(step.block.headings[-1:])
        return package_name(extra) in has or names_folder(step.block.prose_before or "", heading, before,
                                                          ours.python)
    return elsewhere


def _without_extra(shell: ShellSession, output: list[str], script: str, own: Collection[str],
                   elsewhere: Callable[[str], bool]) -> str | None:
    """The line that says that a package doesn't have an extra that the
    script asks for, if that is so for every reader: its newest release on
    PyPI doesn't either, or it is the project's own copy, and not one from `elsewhere`."""
    def copy_lacks(package: str, extra: str) -> bool:
        found = None if elsewhere(extra) else shell.extras_of(package)
        return (found is not None and found.placed and (found.in_repo or package_name(package) in own)
                and found.lacks(extra))

    said = {lack: line for line, lack in missing_extras(output, script)}
    for lack, line in list(said.items())[:_MOST_EXTRAS]:
        if (shell.lacks_extra(lack.package, lack.version, lack.extra) if lack.by_name
                else copy_lacks(lack.package, lack.extra)):
            return line
    for name, extra in pipx_extras(script)[:_MOST_EXTRAS]:
        for package in [name] if name else sorted(own):
            found = shell.extras_of(package)
            if found is not None and found.lacks(extra) and (
                    not found.placed and shell.lacks_extra(package, found.version, extra) if name
                    else copy_lacks(package, extra)):
                return f"{package} {found.version} does not provide the extra '{extra}' (pipx doesn't say so)"
    return None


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
    if before.port is not None and not before.kept_terminal:
        # Its server is up, though the command had an error: a second one beside it may not start.
        shell.stop_server_on(f"port {before.port}")
    again = _run(shell, step, rest[0], budget)
    return replace(again, duration=before.duration + again.duration)


# What leaves a program in the folder, where a shell doesn't look for it.
_BUILDS = re.compile(r"^[ \t]*(?:(?:go|cargo) build|make)(?=\s|$)", re.MULTILINE)


# `pipenv shell` opens a shell of its own, which ends at once where nobody types, and what comes
# next would run outside the environment. So the one shell there is takes over what that one would
# have: the environment, which `pipenv run` makes if need be, and the settings of a `.env`.
_PIPENV_SHELL = re.compile(r"(?<![\w./-])((?:python[\d.]* -m )?pipenv) shell(?=\s*(?:$|[;#&]))")
_ENTERS_PIPENV = (
    r"""{ __unrot_env=$(\1 run bash -c 'v=$VIRTUAL_ENV; unset VIRTUAL_ENV PATH PWD OLDPWD SHLVL; """
    r"""export -p; printf "source %q\\n" "$v/bin/activate"'); eval "${__unrot_env:-(exit $?)}"; }""")


def _enters_pipenv(script: str) -> str:
    lines = script.split("\n")
    for n, commands in commands_by_line(lines):
        if any([w.text for w in c.words[-2:]] == ["pipenv", "shell"] and not c.subshell for c in commands):
            lines[n] = _PIPENV_SHELL.sub(_ENTERS_PIPENV, lines[n])
    return "\n".join(lines)


def _run(shell: ShellSession, step: Step, script: str, budget: Budget) -> BlockResult:
    script = _enters_pipenv(script)
    if installs_into_active(script):
        with budget.paused():
            shell.enter_environment()
    timeout, install_timeout = budget.step()
    if step.server_line is None:
        return shell.run(script, timeout=timeout, install_timeout=install_timeout)
    return shell.run_server(script, step.server_line, timeout=timeout, guessed=step.server_guessed,
                            install_timeout=install_timeout, detached=step.server_detached,
                            may_end=step.server_may_end)


def _lacks(step: Step, steps: list[Step], result: BlockResult, markdown: str,
           own: Collection[str], installed: bool = False) -> tuple[str, int | None] | None:
    """The tool a block failed without and the script line that needs it, if
    none of the README's commands installs it, or also if one did (`installed`). One that did,
    and still left the tool missing, may be the README's mistake."""
    if result.ok or result.shell_exited or result.timed_out:
        return None
    b = report.lacking_report(step, steps, result, markdown, own)
    if b.missing_tool is None:
        return None
    if not installed and b.reason != "assumes a tool" and installs(
            b.missing_tool, "\n".join(s.script or "" for s in steps)):
        return None
    earlier = result.earlier_error
    again = bool(earlier) and b.line != step.readme_line(earlier)
    if not earlier or again and missing_tool("\n".join(report.screen_lines(result.output)), earlier,
                                             None) != b.missing_tool:
        return b.missing_tool, result.failed_line
    # bash went on after `uv venv && ...`. What it ran since would run twice.
    ran = [a for a, end in statements(step.script or "") if a >= earlier and end < (result.failed_line or 0)
           and _runs(step, a, end)]
    lines = (step.script or "").split("\n")
    first, last = (next(("\n".join(lines[a:end]) for a, end in statements(step.script or "")
                         if a < n <= end), "") for n in (earlier, result.failed_line or 0))
    # `uv venv && ...; mkdir x`, `mkdir x && uv sync`: a part of it ran, too.
    if again and (re.search(r"[;\n]", first) or not last.lstrip().startswith(b.missing_tool)):
        ran = [earlier]
    if ran:  # but the last command, which lacked it too, may do
        return (b.missing_tool, result.failed_line) if again else None
    return b.missing_tool, earlier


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
