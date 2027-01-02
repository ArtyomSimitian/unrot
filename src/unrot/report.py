"""What a run found, and its two renderings: the terminal table and JSON.

The CLI builds one RunReport from the steps and the runner's results; the
table and `--json` both render from it, so they can't disagree. New facts
(an output-check diff, a background server's port, ...) go in as new
fields here, and JSON consumers that ignore unknown keys keep working.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from itertools import groupby, islice, takewhile
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePath
from typing import Any, NamedTuple

from unrot.annotate import shorten
from unrot.check import Mismatch, is_installer, no_manual, normalize, package_name, says_wrong
from unrot.checkout import COPY, NEW_CLONE, Copy, blames_copy, clone_folder, github_slug, wants_branch
from unrot.commands import KNOWN
from unrot.evidence import (AT_IMPORT, BUILD, CLEAR, COMMAND, CONFLICT, CRASH, CUT, EXTRA, FLAG,
                            GO_LACKS, GO_RENAMED, GO_REPLACES,
                            IMPORT, INSTALLED_CLASH, INSTALLED_IMPORT, LINK, MISSPELT, NEEDS_ARGUMENT,
                            NEEDS_OPTION, NEVER_STARTS, NOT_ACTIVATED, NOT_IN_PACKAGE, NOT_ON_PYPI,
                            NO_COMMAND, NO_FOLDER, NO_OPTION, NO_REPO, NO_TARGET, OLD_PYTHON, PACKAGE,
                            SCRIPT, TOOL, UNCLEAR, WRONG_FOLDER, WRONG_PYTHON, Kind, MissingExtra, Place,
                            after_cd, asks_extra, bad_line, beside_extras, clear_error, comes_otherwise,
                            expects_no_extra, gets_program, given_readers_package,
                            has_it_anyway, is_apart, may_lack_extra,
                            in_other_folder, installs_build, last_cd, last_error, left_to_reader,
                            may_be_elsewhere, may_come_from, misnames, missing_extras, misspells,
                            names_program, needs_python, no_such_extra, not_activated, not_pythons,
                            only_apts_python_has, only_tells, pip_does_it_too, pip_installs, pip_works,
                            raised_in, runs_only, told_to_have, unknown_option,
                            wants_login, wants_other_python,
                            NO_ROUTE, PACKAGE_OF, is_in_named_folder, repo_of_link)
from unrot.installs import (block_for_contributors, commands as install_commands, gets_only_others,
                            leaves_its_work, parse_install, puts_beside)
from unrot.needs import (DISPLAY, GIT_REPO, NETWORK, NO_BUILD, NODE_VERSION, ONLY_THE_READER, PRODUCT, PROMPT,
                         PYTHON_VERSION, RATE_LIMIT, ROOT, STAYS, SYSTEMD, YOUR_ENV, YOUR_PROJECT,
                         absent_server, assumed_product, by_hand, chooses_python,
                         commands_in, doesnt_answer, ended_as_asked, error_lines, file_not_found, for_windows,
                         gets_input, host_not_found, in_new_folder, lacks_config, lacks_mail_server,
                         lacks_program, lacks_same_file, last_to_print, made_above, makes_environment,
                         may_have_made, missing_need, named_setting, needs_first_shell, no_answer_yet,
                         not_set_up, only_given, only_reads, open_question, own_file_missing,
                         own_output, readers_file, refuses_key, runs_server, shows_files, stand_in,
                         starts_own_project, stays, unset_setting, waits_for, went_wrong,
                         without_test_files)
from unrot.runner import BLOCK_DIR, BlockResult, after_and, unhandled
from unrot.planner import (BACKGROUND, BY_HAND, IN_PROSE, OTHER_WAY, RUN, SKIP, UNKNOWN_COMMENT, USAGE, Step,
                           in_a_row, notes, opens, outside_the_clone)
from unrot.parser import Block
from unrot.refused import Call, Refusal, calls, may_bring_more
from unrot.rules import (DOCKER, GPU, OTHER_OS, OTHER_SHELL, PLACEHOLDER, SECRET, YOUR_FILE,
                         brings_function, commands_by_line, is_tool)
from unrot.script import language, prompt, split_lines, statements
from unrot.second_look import (MODEL, MODEL_NAME, NOT_ASKED, NO_ANSWER, NO_OUTPUT, OUTPUT, PROBLEM, README,
                               Look)
from unrot.shown import ShownFile
from unrot.supply import install_command
from unrot.usage import (Import, Start, does_something, installs as installs_something, only_installs,
                         picks_version, what_it_needs, why_not)
from unrot.verdict import (ASSUMES_TOOL, COMMON_TOOLS, COULDNT_VERIFY, DOWNLOAD, MAY_DEPEND, NEEDS_VENV,
                           NEW_TERMINAL, PORT_TAKEN, PRINTED_ERROR, SHOWN_FIRST, SSH_KEY, UNCLEAR_ERROR,
                           WORKS_SO_FAR, before_tool, command_at, downloads, installs, installs_repo,
                           missing_tool, readme_verdict, sets_up_repo, ssh_key_missing, uses_repo)

SCHEMA = 1  # bump only for a change that breaks existing JSON consumers
TAIL_LINES = 20  # failure tail in the table
JSON_TAIL_LINES = 50  # output tail per block in --json
JSON_TAIL_CHARS = 8000
MEMORY = "out of memory"  # the container's limit, not the README's fault
# A server the plan didn't see coming, with more of its block to run or only a port to tell by.
STILL_SERVING = "still serving"
OUT_OF_TIME = "README timeout"  # its own limit, not that of a step
TOTAL_LIMIT, BLOCK_LIMIT = "--total-timeout", "--block-timeout"
REFUSED = "no such option or command"  # in a line that wasn't run, says the program's own parser
CANT_START = "can't start"  # a step that wasn't run, of a program that can't be loaded
# Of a command that didn't run to its end (registry.py).
NO_PACKAGE, NEVER_WORKS = "no such package", "never works"
PARTIAL = "checkout without branches"  # git's error comes from how CI checked the repo out
YOUR_COPY = "your copy"  # git's error comes from what the user's folder has, and a new clone hasn't


@dataclass(frozen=True)
class BlockReport:
    index: int
    start_line: int
    """README line of the block's first content line."""
    end_line: int
    lang: str
    """The info string's language word, "" for an untagged block."""
    info: str
    headings: tuple[str, ...]
    """The headings the block sits under, outermost first."""
    in_prose: bool
    """Not a code block, but an install command found in prose."""
    status: str
    """pass, fail, couldn't-verify, skipped or not reached."""
    detail: str
    """The table's DETAIL column, which has plainer words for some reasons
    (in_words): the reason, or the duration on a pass."""
    skip_reason: str | None = None
    line: int | None = None
    """README line a failure points at, if any."""
    exit_code: int | None = None
    timed_out: bool = False
    shell_exited: bool = False
    duration: float | None = None
    output: str | None = None
    """The block's output, as the runner kept it (None if it didn't run)."""
    port: int | None = None
    """For a dev server: the port it listens on."""
    answered: bool = False
    """A command of the block asked something, and passed once unrot pressed
    Enter for the defaults."""
    diff: tuple[str, ...] | None = None
    """For `output differs`: the shown line that wasn't found and the real
    lines near where it was expected (check.Mismatch.diff)."""
    reason: str | None = None
    """Why the block failed or couldn't be verified, as one of a fixed set of
    words (docs/design.md, 3.5), so nobody has to parse `detail`: `exit code`,
    `timed out`, `shell exited`, `output differs`, `server error`,
    `README timeout`, `still serving`, `runs until stopped`, `assumes a tool`, `SSH key`, what the
    error says is missing (needs.py), `may depend on an earlier step`, or the planner's
    reason (Step.unverified). None otherwise."""
    missing_tool: str | None = None
    """For `assumes a tool`: the command that wasn't found."""
    server_error: str | None = None
    """For a dev server that didn't come up: what happened to it."""
    left_out: tuple[tuple[int, str], ...] = ()
    """Commands of the block that weren't meant to run, as (README line, why):
    Step.left_out."""
    files: tuple[tuple[str, int], ...] = ()
    """Files that the README shows and unrot wrote for the block, as (name,
    README line of the code): Step.files."""
    evidence: str | None = None
    """For a failure: `clear` if the error itself shows that the step can't
    work for a new user, else `unclear` (evidence.py)."""
    evidence_reason: str | None = None
    """For `clear`: what the error shows, e.g. `package not found`."""
    sure: bool = False
    """For `clear`: whether an error like it is nearly always the README's
    mistake (evidence.Kind)."""
    command: str | None = None
    """The command that failed, also if nobody knows through whose fault."""
    bad_line: str | None = None
    """For `printed an error`: the line that shows that a command failed,
    though the block exits 0 (evidence.bad_line)."""
    raised_in: Place | None = None
    """For an error that doesn't show whose mistake it is: where in the project's own code a
    Python traceback comes from (evidence.raised_in)."""
    supplied: BlockReport | None = None
    """For a block that lacked a tool, which unrot then installed: how the
    block did from there on. The block's own status is what it is without."""
    also_supplied: tuple[str, ...] = ()
    """The other tools that unrot installed for it, besides `missing_tool`."""
    for_contributors: bool = False
    """Whether the block is for people who work on the project."""
    runs_own: bool = False
    """Whether it runs the project's own command."""
    only_sets: bool = False
    """Whether all that it lacks is a value of the reader's own to set, such as
    `export API_KEY=your-key`."""
    unnamed_key: bool = False
    """It stopped for want of a key that the README doesn't mention."""
    waits_for: int | None = None
    """README line of the step that has to work first: the one that this step `may depend` on, or
    that needs the same as this one."""
    opens: int = 0
    """README line where the block starts, with its fence."""
    beside: str = ""
    """What a comment above the block needs in front to stay in the same list or quote: spaces, `>`."""
    limit: str | None = None
    """The option whose time ran out while the block was still busy."""
    does_something: bool = True
    """Whether it installs or uses anything, not only `git clone` and `cd`."""
    partly: bool = False
    """It stopped at a command that needs what only the reader has, and one above
    that installs or uses something worked."""
    from_source: bool = False
    """It builds the project from source, and the published package that the
    README has for its readers was installed without trouble."""


class Terminal(NamedTuple):
    """How a block failed that then worked as in a new terminal, or in a virtual environment."""
    tool: str
    line: int
    """README line that calls the tool."""
    result: BlockResult
    needs: str = NEW_TERMINAL


@dataclass(frozen=True)
class Target:
    kind: str
    """"github" or "local"."""
    slug: str | None
    path: str | None
    """The local folder; None for a GitHub target (its clone is temporary)."""
    ref: str | None
    sha: str | None
    within: str = ""
    """Where the folder is in the repo that `slug` and `sha` are of: "packages/app". "" is its top."""


@dataclass
class RunReport:
    readme: str
    """The markdown file, relative to the repo root."""
    blocks: list[BlockReport]
    target: Target | None = None
    duration: float | None = None
    notes: list[str] = field(default_factory=list)
    only_installs: bool = False
    """It passed, but nothing it ran uses what it installed (usage.py)."""
    imported: Import | None = None
    """What importing the installed package came to, if that was tried."""
    not_on_path: str | None = None
    """What the README has its reader build and then call by its name, though it
    never says how to put it on the PATH."""
    broken_ways: list[tuple[int, str]] = field(default_factory=list)
    """Of the other ways to install that unrot left out, those that can't work, as (README line, why)."""
    wont_start: Start | None = None
    """A program of the project that the README names and no step ran, if its start fails."""
    ai: Look | None = None
    """What Claude found, if it was asked. It never changes the verdict."""

    @property
    def failed(self) -> bool:
        return any(b.status == "fail" for b in self.blocks)

    @property
    def verdict(self) -> str:
        """That of the steps, but no README passes with something in it that
        is broken for those who go another way than unrot did."""
        broken = self.steps_work and (self.broken_ways or self.wont_start)
        return COULDNT_VERIFY if broken else self._of_steps

    @property
    def steps_work(self) -> bool:
        """Whether all that ran works, as far as unrot can check."""
        return self._of_steps in ("pass", WORKS_SO_FAR)

    @property
    def _of_steps(self) -> str:
        """fail, else couldn't-verify, else pass (design doc, section 4);
        none if no block ran. Between the last two: works-so-far."""
        statuses = [b.status for b in self.blocks]
        if not any(s in ("pass", "fail", COULDNT_VERIFY) for s in statuses):
            return "none"
        aside = {b.index for b in self.set_aside}
        verdict = readme_verdict(b.status for b in self.blocks if b.index not in aside)
        return WORKS_SO_FAR if verdict == COULDNT_VERIFY and self.not_checked else verdict

    @property
    def sure(self) -> bool:
        """For `fail`: whether a step failed in a way that is nearly always
        the README's mistake. If not, it could well be unrot's own."""
        return any(b.status == "fail" and b.sure for b in self.blocks)

    @property
    def not_checked(self) -> list[BlockReport]:
        """The steps that nobody but the reader can check, if every other
        step of theirs works: an account, a key, a file of their own."""
        aside = {b.index for b in self.set_aside}
        left = [b for b in self.blocks if b.status == COULDNT_VERIFY and b.index not in aside]
        # A file that the README shows, and unrot wrote, may be what is wrong.
        known = all(b.from_source or b.reason in ONLY_THE_READER | {SSH_KEY} and not b.unnamed_key
                    and not (b.reason == YOUR_FILE and b.files and b.exit_code) for b in left)
        return left if self._works and known else []

    @property
    def _works(self) -> bool:
        """Whether every step for users was tried, and one that installs or
        uses something worked."""
        users = [b for b in self.blocks if not b.for_contributors]
        return (any((b.status == "pass" or b.only_sets) and b.does_something or b.partly for b in users)
                and all(b.status != "not reached" for b in users))

    @property
    def set_aside(self) -> list[BlockReport]:
        """Steps that couldn't be verified and don't keep a README from
        passing whose other steps work: those for people who work on the
        project, and those that only set a key of the reader's. What needs the
        key is a step of its own, and says so itself."""
        # `demo run` under "Running tests" may be what the project is for, unless one for users ran `demo`.
        seen = any(b.status == "pass" and b.runs_own and not b.for_contributors for b in self.blocks)
        ours = [b for b in self.blocks if b.status == COULDNT_VERIFY
                and (b.only_sets or b.for_contributors and (seen or not b.runs_own))]
        return ours if self._works else []

    @property
    def exit_code(self) -> int:
        return 1 if self.failed else 0


def block_report(step: Step, result: BlockResult | None, out_of_time: bool = False,
                 total_timeout: float = 0, mismatch: Mismatch | None = None,
                 before: str = "", stopped: str | None = None,
                 shown_first: Collection[str] = (), serving: int | None = None,
                 own: Collection[str] = (), commands: str = "", readme: str = "") -> BlockReport:
    """One block's row. `before` is the README text before it, to tell
    whether a missing tool was ever installed (only a failed block needs
    it); `stopped` is the status of the block the run stopped at, if it
    stopped before this one; `shown_first` is from own_installed_later, and
    `serving` the README line of the last server that is still running, `own`
    the names of the repo's package, `commands` all that the README shows, and `readme` its text."""
    r = _block_report(step, result, out_of_time, total_timeout, mismatch, stopped, own)
    if result is None or r.status != "fail" or r.diff is not None:
        return r
    if result.out_of_memory:
        return replace(r, status=COULDNT_VERIFY, detail=f"{MEMORY} ({r.detail})", reason=MEMORY)
    if result.timed_out and no_answer_yet(screen_lines(result.output)):
        return replace(r, status=COULDNT_VERIFY, detail=f"{NETWORK} ({r.detail})", reason=NETWORK)
    if result.timed_out or result.shell_exited:
        return r
    lines = (step.script or "").split("\n")
    # As a terminal shows it: an error may follow a progress bar's "\r".
    output = "\n".join(screen_lines(result.output))
    if result.no_build and result.earlier_error is None:
        # Before what `sh` says of a program that it can't read: "1: ELF...: not found".
        return _no_build(r, result)
    if serving is not None and port_taken(output) and missing_tool(output, result.failed_line,
                                                                    result.exit_code) is None:
        # A reader stops the first one, or starts only one of the two.
        return replace(r, status=COULDNT_VERIFY, reason=PORT_TAKEN,
                       detail=f"{PORT_TAKEN} by line {serving}'s server ({r.detail})")
    if result.server_error is not None:
        # A server's own exit code: 127 if bash didn't find its command.
        server = (step.server_line or 0) + 1
        tool = missing_tool(output, server, result.exit_code)
        if tool is not None and not _installed(tool, "\n".join([before, *lines[:server - 1]]), own):
            return _assumes_tool(r, tool, before, shown_first)
        return (_not_there(r, tool, output, step.script or "") if tool is not None
                else _unless_needs(r, result, before, lines, commands, readme, own))
    earlier = result.earlier_error
    if earlier is None and ssh_key_missing(command_at(lines, result.failed_line)[1], output):
        return replace(r, status=COULDNT_VERIFY, detail=f"{SSH_KEY} ({r.detail})", reason=SSH_KEY)
    tool = missing_tool(output, result.failed_line, result.exit_code)
    if tool is not None and _assumed(tool, lines, result.failed_line, before, own):
        return _assumes_tool(r, tool, before, shown_first)
    if earlier is not None:
        # Whatever the last error asks for, this line went wrong before it.
        at = step.readme_line(earlier)
        r = replace(r, line=at, detail=f"exit {result.exit_code} at line {at}")
        tool = missing_tool(output, earlier, None)
        if tool is not None and _assumed(tool, lines, earlier, before, own):
            return _assumes_tool(r, tool, before, shown_first)
        return _not_there(r, tool, output, step.script or "") if tool is not None else r
    return (_not_there(r, tool, output, step.script or "") if tool is not None
            else _unless_needs(r, result, before, lines, commands, readme, own))


# "It is gone, so you get a 404:", `curl localhost:8000/users/1  # not found`
_SAYS_404 = re.compile(r"(?<![\w.:/-])404(?![\w/-]|:\d)|\bnot found\b", re.IGNORECASE)


def _shown_near(step: Step, steps: list[Step], markdown: str, line: str) -> bool:
    """Whether the README has this line of output between the commands before and after the step."""
    others = [s.block for s in steps if s.script is not None and s is not step]
    first = max((b.end_line for b in others if b.end_line < step.block.start_line), default=0)
    end = min((b.start_line for b in others if b.start_line > step.block.end_line), default=None)
    near = "\n".join(re.split(r"\r\n?|\n", markdown)[first:end])
    return " ".join(line.split()) in " ".join(near.split())


def _why_no_server(step: Step, output: list[str]) -> str | None:
    """What an `npm start` that ended with 0 said last, if it may be a server that couldn't start."""
    said = next((line.strip() for line in reversed(output) if line.strip()), "")
    return said if step.server_may_end and says_wrong(said) else None


def _unless_unanswered(b: BlockReport, step: Step, result: BlockResult, steps: list[Step],
                       markdown: str, yours: set[str]) -> BlockReport:
    """The pass, or couldn't-verify if the last command only exits 0: its output ends with a
    question that nobody answered, or with an error that the README doesn't show. `yours`: the
    reader's files that steps have asked for."""
    script = step.script or ""
    output = screen_lines(result.output)
    first = last_to_print(script)
    at = step.readme_line(first + 1)
    command = command_at(script.split("\n"), first + 1)[1]
    if not result.answered and not gets_input(command) and open_question(
            output, result.output.endswith("\n")):
        return replace(b, status=COULDNT_VERIFY, reason=PROMPT, line=at,
                       detail=f"{PROMPT} (line {at} ends with a question)")
    expected, whole = unhandled(script)
    if not whole or step.expected or bad_line(output, expected, whole) is not None or (
            shows_files(command) or (said := last_error(without_test_files(command, output)) or (
                _why_no_server(step, output))) is None
            or _shown_near(step, steps, markdown, said)):
        return b
    path = readers_file(command, [said]) or file_not_found(command, said)
    need = PROMPT if result.answered else missing_need([said]) or (
        PRODUCT if lacks_mail_server(said, markdown) else None)
    if need is None and path and not _misspelt(path, step) and (path in yours or not made_above(
            path, _scripts_before(step, replace(b, line=at), steps), text_before(step, steps, markdown))):
        yours.add(path)
        need = YOUR_FILE
    need = need or PRINTED_ERROR
    return replace(b, status=COULDNT_VERIFY, reason=need, line=at, bad_line=said,
                   detail=f"{need}: {shorten(said, 200)}")


# "Could not find conda environment: myenv"
_YOURS = re.compile(
    r"^(?:Environment\w{1,40}NotFound|critical libmamba)[^\n]*[ /](?i:my|your|existing)[\w-]*'?\s*$",
    re.MULTILINE)
# Python's and most others', Node's, and what start scripts say.
_PORT_TAKEN = re.compile(
    r"\b(?:address (?:is )?already|connection) in use\b|\bEADDRINUSE\b"
    r"|\bport is already (?:in use|taken|occupied)\b"  # "that port ...", says Django
    r"|\bport:? \d{2,5} (?:is |already )*(?:in use|taken|occupied)\b|\balready responding on \S*:\d{2,5}\b",
    re.IGNORECASE)


# A program that goes on with another port: whatever it ended with is something else.
_OTHER_PORT = re.compile(r"\b(?:trying|using|instead|another one|continuing)\b", re.IGNORECASE)


def port_taken(output: str) -> bool:
    """Whether a command says that something else has its port."""
    return any(_PORT_TAKEN.search(ln) and not _OTHER_PORT.search(ln) for ln in output.split("\n"))


def _installed(tool: str, text: str, own: Collection[str]) -> bool:
    return installs(tool, text) or package_name(tool) in own and installs_repo(text)


def _assumed(tool: str, lines: list[str], line: int | None, before: str, own: Collection[str]) -> bool:
    """Whether nothing before the tool on this script line installs it."""
    first, command = command_at(lines, line)
    return not _installed(tool, "\n".join([before, *lines[:first], before_tool(command, tool)]), own)


def _not_there(r: BlockReport, tool: str, output: str, script: str) -> BlockReport:
    """The failure for a tool that the README does install, unless its download got no network."""
    if missing_need(output.split("\n"), script) == NETWORK:
        return replace(r, status=COULDNT_VERIFY, detail=f"{NETWORK} ({r.detail})", reason=NETWORK)
    return replace(r, missing_tool=tool)


def _assumes_tool(r: BlockReport, tool: str, before: str, shown_first: Collection[str]) -> BlockReport:
    reason = (DOWNLOAD if downloads(tool, before) else SHOWN_FIRST if package_name(tool) in shown_first
              else assumed_product(tool))
    if reason is not None:
        return replace(r, status=COULDNT_VERIFY, detail=f"{reason}: {tool} ({r.detail})", reason=reason,
                       missing_tool=tool)
    return replace(r, detail=f"{ASSUMES_TOOL}: {tool} ({r.detail})", reason="assumes a tool",
                   missing_tool=tool)


def _no_build(r: BlockReport, result: BlockResult) -> BlockReport:
    return replace(r, status=COULDNT_VERIFY, reason=NO_BUILD,
                   detail=f"{NO_BUILD}: {result.no_build} ({r.detail})")


def _unless_needs(r: BlockReport, result: BlockResult, before: str, lines: list[str],
                  commands: str, readme: str, own: Collection[str]) -> BlockReport:
    """The failure, or couldn't-verify if its error asks for something only
    this machine lacks."""
    first, command = command_at(lines, result.failed_line)
    output = own_output(screen_lines(result.output), command, "\n".join(lines[:first]))
    need = missing_need(output, "\n".join(lines))
    if need is None and result.index_down:
        need = NETWORK
    if need is None and result.turned_away:
        return replace(r, status=COULDNT_VERIFY, reason=NETWORK, detail=(
            f"{NETWORK}: {result.turned_away} turned unrot away, and the address depends on its answer "
            f"({r.detail})"))
    if need is None and result.no_build:
        return _no_build(r, result)
    if need is None and result.exit_code == 1 and (
            only_reads(command) or output and re.search(r"\w\? ?\Z", result.output) and not went_wrong(output)
            and not re.search(r"(?i)\bdid you mean\b", output[-1])):
        need = PROMPT  # "What is your name?", without a line end
    if need is None and refuses_key(output, command, "\n".join([before, *lines])):
        need = SECRET
    if need is None and (stand_in(command, output) or given_readers_package(
            command, output, "\n".join([before, *lines[:first]]), own)):
        need = PLACEHOLDER
    if need is None:
        return r
    if need == YOUR_PROJECT and gets_program(command, readme):
        return r
    if need in (GIT_REPO, YOUR_PROJECT) and in_new_folder("\n".join([before, *lines])):
        return r
    if need == YOUR_ENV and makes_environment("\n".join([before, *lines, commands])) and not (
            _YOURS.search(result.output)):
        return r
    return replace(r, status=COULDNT_VERIFY, detail=f"{need} ({r.detail})", reason=need)


def _block_report(step: Step, result: BlockResult | None, out_of_time: bool, total_timeout: float,
                  mismatch: Mismatch | None, stopped: str | None, own: Collection[str]) -> BlockReport:
    b = step.block
    lang = language(b.info) if b.info else ""
    base: dict[str, Any] = dict(index=b.index, start_line=b.start_line, end_line=b.end_line,
                                lang=lang, info=b.info, headings=b.headings, in_prose=step.in_prose,
                                for_contributors=block_for_contributors(b, own),
                                left_out=step.left_out, files=tuple((f.name, f.line) for f in step.files))
    unverified: dict[str, Any] = dict(status=COULDNT_VERIFY, line=step.stop_line, reason=step.unverified,
                                      detail=step.reason)
    if step.script is None and step.unverified is not None:
        if stopped is None:
            return BlockReport(**base, **unverified)
    elif step.script is None:
        return BlockReport(**base, status="skipped", detail=step.skip_reason or "",
                           skip_reason=step.skip_reason or "")
    if out_of_time and result is None:
        # Running out of the README's total time is a failure, not a pass.
        # Not `timed_out`: that says a block ran and hung, and this one never
        # started.
        detail = f"README timeout: --total-timeout {total_timeout:g}s used up before this block"
        return BlockReport(**base, status="fail", detail=detail, reason=OUT_OF_TIME, limit=TOTAL_LIMIT)
    if result is None:
        return BlockReport(**base, status="not reached",
                           detail="an earlier block couldn't be verified" if stopped == COULDNT_VERIFY
                           else "an earlier block failed")
    ran: dict[str, Any] = dict(exit_code=result.exit_code, timed_out=result.timed_out,
                               shell_exited=result.shell_exited, duration=result.duration,
                               output=result.output, answered=result.answered)
    still = step.readme_line(result.at_line) if result.at_line is not None else None
    if result.server_error is not None:
        at = step.readme_line((step.server_line or 0) + 1)
        # A guessed one that never listened may be no server at all.
        no_server = (step.server_guessed or step.server_may_end) and (
            result.server_error.endswith("before listening"))
        return BlockReport(**base, **ran, status="fail", line=at, reason="server error",
                           server_error=result.server_error,
                           detail=f"exit {result.exit_code} at line {at}" if no_server
                           else f"server {result.server_error} (line {at})")
    if result.ok and mismatch is not None:
        # Exit 0 but not the output the README shows (design doc 3.4).
        return BlockReport(**base, **ran, status="fail", line=mismatch.readme_line,
                           detail=f"output differs at line {mismatch.readme_line}",
                           diff=tuple(mismatch.diff()), reason="output differs")
    if result.ok and step.unverified is not None:
        # The commands before the one that can't run here passed.
        return BlockReport(**base, **ran, **unverified)
    if result.kept_terminal and result.lines_left:
        return BlockReport(**base, **ran, status=COULDNT_VERIFY, reason=STILL_SERVING, port=result.port,
                           line=still,
                           detail=f"{STILL_SERVING} on port {result.port}, so what comes after it didn't run")
    if result.ok:
        if result.port is not None:
            return BlockReport(**base, **ran, status="pass", port=result.port,
                               detail=f"server listening on port {result.port} ({result.duration:.1f}s)")
        if result.shown_exit is not None:
            return BlockReport(**base, **{**ran, "exit_code": result.shown_exit}, status="pass",
                               detail=f"exit {result.shown_exit}, " + (
                                   "but it only printed its help, as it got no command"
                                   if result.only_helped else "as the README shows"))
        answered = ", after Enter at each question" if result.answered else ""
        return BlockReport(**base, **ran, status="pass", detail=f"{result.duration:.1f}s{answered}")
    where = f" at line {still}" if still is not None else ""
    if result.timed_out and result.port is not None:
        # It may have done what it should, but unrot can't tell.
        return BlockReport(**base, **ran, status=COULDNT_VERIFY, reason=STILL_SERVING, port=result.port,
                           detail=f"{STILL_SERVING} on port {result.port} after {result.duration:.0f}s")
    if result.timed_out and result.no_screen:
        return BlockReport(**base, **ran, status=COULDNT_VERIFY, reason=DISPLAY, line=still,
                           detail=f"{DISPLAY} ({f'line {still}, ' if still is not None else ''}"
                                  f"stopped after {result.duration:.0f}s)")
    if result.timed_out and result.asks_again:
        return BlockReport(**base, **ran, status=COULDNT_VERIFY, reason=PROMPT, line=still,
                           detail=f"{PROMPT} ({f'line {still} ' if still is not None else ''}asks the same "
                                  f"over and over, stopped after {result.duration:.0f}s)")
    if result.timed_out:
        listens = "" if step.server_line is None or result.at_line != step.server_line + 1 else (
            ", without opening a port")
        # A program that took over the screen was stopped before its time was up.
        return BlockReport(**base, **ran, status="fail", reason="timed out", line=still,
                           limit=None if result.full_screen else BLOCK_LIMIT,
                           detail=f"timed out after {result.duration:.0f}s{where}{listens}")
    if result.shell_exited:
        line = step.readme_line(result.failed_line) if result.failed_line is not None else None
        where = f" at line {line}" if line is not None else ""
        return BlockReport(**base, **ran, status="fail", line=line, reason="shell exited",
                           detail=f"shell exited with {result.exit_code}{where}")
    if result.failed_line is None:
        # Non-zero exit without a failing command bash could point at,
        # e.g. a last line `a && b` where `a` failed: the block's last
        # command (in a console block, not the output shown after it).
        last = step.line_map[-1] if step.line_map else b.end_line
        return BlockReport(**base, **ran, status="fail", line=last, reason="exit code",
                           detail=f"exit {result.exit_code} at the end of the block (line {last})")
    line = step.readme_line(result.failed_line)
    return BlockReport(**base, **ran, status="fail", line=line, reason="exit code",
                       detail=f"exit {result.exit_code} at line {line}")


def lacking_report(step: Step, steps: list[Step], result: BlockResult, markdown: str,
                   own: Collection[str]) -> BlockReport:
    """A failed block's row, as far as a missing tool goes."""
    return block_report(step, result, before=text_before(step, steps, markdown),
                        shown_first=own_installed_later(step, markdown, own), own=own)


def build(readme: Path | str, steps: list[Step], results: dict[int, BlockResult],
          out_of_time: int | None = None, total_timeout: float = 0,
          mismatches: dict[int, Mismatch] | None = None, markdown: str = "",
          own: Collection[str] = (), python: int | None = None, strict: bool = False,
          copy: Copy = NEW_CLONE, lacking: Mapping[int, list[BlockResult]] | None = None,
          programs: Collection[str] = (), lacks_python: int | None = None,
          publishes: bool = True, builds: Callable[[str, int], bool] | None = None,
          folders: Mapping[str, Collection[str]] | None = None,
          terminals: Mapping[int, Terminal] | None = None, late: Collection[int] = (),
          got: Collection[str] = ()) -> RunReport:
    """`markdown` is the README itself: a failed block's reason depends on
    all the text before it, not only on the blocks and what is right above
    them. Without it, that is all there is to go on. `own` is what the
    repo's package is called (package_name), `python` the machine's Python 3
    minor version, if known. A failure whose error doesn't show whose mistake
    it is counts only if `strict`; otherwise it couldn't be verified.
    `copy`: how the repo's copy differs from a reader's clone, which the README isn't to blame for.
    `lacking`: how blocks failed for want of a tool, by index; `results` has
    how they did once unrot had installed it, and later blocks go by that.
    If the README does tell its reader about the tool, so does the block's
    own status. `programs`: the commands that the repo's own files name.
    `lacks_python`: the Python 3 minor version that the README asks for, if
    unrot couldn't install it: what may come from that isn't blamed.
    `publishes`: whether the repo has a package that others install. `builds`: whether a
    command seems to be one of the repo's own, which a step at this README line may install; None while
    the run goes on, as these words are only for people and nothing should go by them. `folders`: the
    repo's projects, and the scripts and extras of each (Published.has). `terminals`: the blocks, by index,
    that only worked as in a new terminal, if that is to count as a failure. `late`: the blocks, by index,
    that ran again after the last step, as the README installs what they use only further down. If they
    fail, that may come from the steps in between, or from the folder, so it isn't blamed.

    The run goes on after a block that couldn't be verified, but what fails
    after it isn't blamed on the README if the step that didn't happen could
    be the cause: unless the error is one that nothing left out there explains
    (evidence.py), it `may depend` on it, and the run goes on again."""
    mismatches = mismatches or {}
    programs = {*map(package_name, programs)}
    blocks: list[BlockReport] = []
    partly_there: list[str] = []  # installs that lack one of the extras that they ask for
    stopped: str | None = None
    unverified_line: int | None = None  # of the last block that couldn't be verified
    cause: int | None = None  # the same, but of one that may leave something for later ones
    shown_line: int | None = None  # of a command shown before its install
    undone: list[tuple[str, bool, str]] = []  # what couldn't be verified, and the `cd` before it
    itself: set[int] = set()  # which of those failed for a reason of their own
    theirs: list[tuple[str, str, int]] = []  # of that, what only the reader can do, why, and its line
    serving: int | None = None
    serves_on: tuple[int, int] | None = None  # that line, and its port
    old_shell: str | None = None  # what ran in one that a block never left: its variables are gone
    left: tuple[str, int] | None = None  # what ran in a terminal that a server has now, and its line
    only_keys = True  # all that couldn't be verified is setting keys
    yours: set[str] = set()  # files of the reader's own that a step asked for
    unnamed: dict[str, list[str]] = {}  # tools that the README should name, though it isn't to blame
    lacking = lacking or {}
    readme_lines = re.split(r"\r\n?|\n", markdown)
    ran: list[str] = []  # the commands that worked
    folder = ""  # the last `cd` that worked
    commands = "\n".join(s.block.text for s in steps)
    worked: list[str] = []  # the commands that worked, and those above one that didn't
    env: list[ShownFile] = []  # what unrot put in a `.env`, which later steps read too
    no_builds: dict[str, int] = {}  # programs that are for another machine, and the first line with each
    left_with_more = _left_with_more(steps)
    left_plugins: list[tuple[int, tuple[str, ...], str]] = []  # those above, and the `cd` before each
    # `docker run -p 80:80 demo`, left out for a `pip install demo`, which starts no server
    left_servers = [(at, " ".join(words)) for s in steps for at, words in _left_for_another_way(s)
                    if words[0] == "docker"]
    pinned: dict[str, int] = {}  # packages of which a step put another version there, and its line
    for s in steps:
        without: BlockReport | None = None
        lacked = [lacking_report(s, steps, r, markdown, own) for r in lacking.get(s.block.index, ())]
        for first in lacking.get(s.block.index, ()):
            without = lacking_report(s, steps, first, markdown, own)
            kind = _clear_kind(s, without, first, markdown, own, folders)
            if unverified_line is not None and kind is not None and may_come_from(
                    kind, [u for u, dev, *_ in undone if not dev or without.for_contributors]):
                kind = None  # an earlier step that didn't happen may bring the tool
            without = replace(without, evidence=UNCLEAR if kind is None else CLEAR,
                              evidence_reason=None if kind is None else kind.what,
                              sure=kind is not None and kind.sure)
            if kind is not None:
                break  # one that the README should have told about
            if strict and not left_to_reader(without.missing_tool or "", markdown):
                break  # with --strict, a tool that it says nothing about counts, too
        result = results.get(s.block.index)
        failed = result is not None and not result.ok
        before = text_before(s, steps, markdown) if failed else ""
        b = block_report(s, result, s.block.index == out_of_time, total_timeout,
                         mismatches.get(s.block.index), before, stopped,
                         own_installed_later(s, markdown, own) if failed else (), serving, own, commands,
                         markdown)
        if failed and result is not None and serves_on is not None and serving == serves_on[0] and (
                asked := _wrong_port(_failed_command(s, b), result)) and asked != str(serves_on[1]):
            b = replace(b, detail=f"{b.detail}: nothing is on port {asked}, and line {serving}'s server "
                                  f"is on port {serves_on[1]}")
        if b.reason == PRODUCT and b.missing_tool and package_name(b.missing_tool) in programs:
            b = replace(b, status="fail", reason="assumes a tool",
                        detail=b.detail.replace(PRODUCT, ASSUMES_TOOL, 1))
        kind = None
        doubt = False  # whether something else could be behind an error of a kind that is sure
        took_shell = result is not None and result.went_on  # whatever it was, it left that behind
        if (b.reason == "timed out" and not strict and result is not None and result.went_on
                and result.failed_line is None
                and stays(s.script or "", result.at_line, screen_lines(result.output), result.full_screen)):
            where = f" at line {b.line}" if b.line is not None else ""
            b = replace(b, status=COULDNT_VERIFY, reason=STAYS,
                        detail=f"{STAYS}{where} (unrot stopped it after {result.duration:.0f}s)")
        if b.reason == "exit code" and result is not None and result.exit_code == 124 and (
                ended_as_asked(s.script or "", result.failed_line, screen_lines(result.output))):
            b = replace(b, status=COULDNT_VERIFY, reason=STAYS,
                        detail=f"{STAYS}: the README's own `timeout` ended it at line {b.line}")
        if b.reason == "timed out" and s.block.index == out_of_time and result is not None:
            # By the README's limit, not its own: what the step needs may be a second or an hour. With
            # --strict it still fails, like a step that never started: the rest wasn't checked.
            where = f" at line {b.line}" if b.line is not None else ""
            b = replace(b, status="fail" if strict else COULDNT_VERIFY, reason=OUT_OF_TIME, limit=TOTAL_LIMIT,
                        detail=f"cut off after {result.duration:.0f}s{where}: {TOTAL_LIMIT} "
                               f"{total_timeout:g}s was used up")
        if b.status == "fail" and result is not None:
            kind = _clear_kind(s, b, result, markdown, own, folders, ran="\n".join(ran))
            if kind is NO_COMMAND:
                but = f", but {', '.join(result.own_commands[:5])}" if result.own_commands else ""
                b = replace(b, reason="exit code", detail=f"the package has no command {b.missing_tool}{but} "
                                                          f"(exit {result.exit_code} at line {b.line})")
            if kind is COMMAND or kind is MISSPELT:
                has = ", ".join(result.own_commands[:5])
                b = replace(b, reason="exit code", detail=f"the package has no command {b.missing_tool}, but "
                                                          f"{has} (exit {result.exit_code} at line {b.line})")
            if kind in (IMPORT, INSTALLED_IMPORT, AT_IMPORT, NEVER_STARTS) and (
                    result.other_python or _in_empty_project(_failed_command(s, b), steps)):
                kind = None
            if for_windows(screen_lines(result.output), markdown):
                b = replace(b, status=COULDNT_VERIFY, reason=OTHER_OS, detail=f"{OTHER_OS} ({b.detail})")
            if b.status == "fail" and result.python is None and (module := only_apts_python_has(
                    screen_lines(result.output), f"{_scripts_before(s, b, steps)}\n{_failed_command(s, b)}",
                    "\n".join(r.output for i, r in results.items() if i <= s.block.index))):
                kind = None
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: apt installed {module} for Ubuntu's own Python, "
                                   f"which isn't the one that runs here ({b.detail})")
            here = python if result.python is None else result.python
            if result.python is not None and _other_python(kind, result) and chooses_python(
                    f"{_scripts_before(s, b, steps)}\n{_failed_command(s, b)}", result.python):
                kind = WRONG_PYTHON if kind is OLD_PYTHON else kind
            elif (here is not None and _other_python(kind, result) and wants_other_python(markdown, here)
                  or kind is OLD_PYTHON and _BY_PIPX.match(_failed_command(s, b))
                  and wants_other_python(markdown, _UBUNTUS_PYTHON)):
                b = replace(b, status=COULDNT_VERIFY, reason=PYTHON_VERSION,
                            detail=f"{PYTHON_VERSION} ({b.detail})")
            if lacks_python is not None and b.status == "fail" and _may_need_python(kind, b, result):
                b = replace(b, status=COULDNT_VERIFY, reason=PYTHON_VERSION,
                            detail=f"{PYTHON_VERSION}: 3.{lacks_python} couldn't be installed ({b.detail})")
            if (kind is IMPORT and "No module named" in "\n".join(screen_lines(result.output)[-TAIL_LINES:])
                    and not _installs(s, b) and _repo_installed_later(b, markdown, own)):
                b = replace(b, status=COULDNT_VERIFY, reason=SHOWN_FIRST,
                            detail=f"{SHOWN_FIRST} ({b.detail})")
            if b.status == "fail" and kind is None and not _cut_below(s, b) and (
                    path := readers_file(_failed_command(s, b), screen_lines(result.output),
                                         uses_repo(markdown), before)) and (
                    path in yours or not made_above(path, so_far := _scripts_before(s, b, steps), before)
                    and not _misspelt(path, s) and not (
                        path.startswith("~/") and may_have_made(path, _failed_command(s, b), so_far))):
                yours.add(path)
                b = replace(b, status=COULDNT_VERIFY, reason=YOUR_FILE,
                            detail=f"{YOUR_FILE}: {path} ({b.detail})")
            if b.status == "fail" and kind is None and (path := by_hand(
                    _failed_command(s, b), screen_lines(result.output), "\n".join([
                        *b.headings[-1:], s.block.prose_before or "", *_COMMENT.findall(s.script or "")]),
                    so_far := _scripts_before(s, b, steps))) and path not in so_far:
                yours.add(path)
                b = replace(b, status=COULDNT_VERIFY, reason=YOUR_FILE,
                            detail=f"{YOUR_FILE}: {path} ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is None and not _cut_below(s, b) and (
                    path := only_given(_failed_command(s, b), screen_lines(result.output), markdown)
                    ) and not _misspelt(path, s) and not (
                    may_have_made(path, _failed_command(s, b), _scripts_before(s, b, steps))):
                yours.add(path)
                b = replace(b, status=COULDNT_VERIFY, reason=YOUR_FILE,
                            detail=f"{YOUR_FILE}: {path} ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is None and (
                    path := lacks_config(_failed_command(s, b), screen_lines(result.output), before,
                                         _scripts_before(s, b, steps))):
                b = replace(b, status=COULDNT_VERIFY, reason=YOUR_FILE,
                            detail=f"{YOUR_FILE}: {path} ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is None and starts_own_project(
                    _failed_command(s, b), screen_lines(result.output), _scripts_before(s, b, steps)):
                b = replace(b, status=COULDNT_VERIFY, reason=YOUR_PROJECT,
                            detail=f"{YOUR_PROJECT}: unrot ran it in this one ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is None and (
                    program := lacks_program(screen_lines(result.output))) and (
                    not any(f"{package_name(program)}-".startswith(f"{o}-") for o in {*own, *programs})) and (
                    names_program(program, markdown)) and (
                    program.lower() not in COMMON_TOOLS or left_to_reader(program.lower(), markdown)):
                need = assumed_product(program.lower()) or PRODUCT
                b = replace(b, status=COULDNT_VERIFY, reason=need, detail=f"{need}: {program} ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is None and (
                    program := doesnt_answer(screen_lines(result.output))) and (
                    not any(f"{package_name(program)}-".startswith(f"{o}-") for o in {*own, *programs})) and (
                    told_to_have(program, markdown)) and not runs_server(commands_in(commands)):
                b = replace(b, status=COULDNT_VERIFY, reason=PRODUCT,
                            detail=f"{PRODUCT}: {program} ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is None and (
                    name := named_setting(screen_lines(result.output), markdown, "\n".join([
                        *ran, _script_before(s, b, result), _failed_command(s, b)]))):
                b = replace(b, status=COULDNT_VERIFY, reason=PLACEHOLDER,
                            detail=f"{PLACEHOLDER}: {name}, which the README names ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is None and (
                    name := absent_server(_failed_command(s, b), screen_lines(result.output), commands)) and (
                    names_program(name, markdown)):
                b = replace(b, status=COULDNT_VERIFY, reason=PRODUCT,
                            detail=f"{PRODUCT}: {name} ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is None and (left_at := next((
                    at for at, run in left_servers if at < s.block.start_line and not runs_server(
                        commands_in("\n".join(t.script or "" for t in steps[:len(blocks)]))) and waits_for(
                        run, _failed_command(s, b), screen_lines(result.output), serving is not None)),
                    None)):
                b = replace(b, status=COULDNT_VERIFY, reason=DOCKER, waits_for=left_at,
                            detail=f"{DOCKER}, as line {left_at} does ({b.detail})")
            if b.status == "fail" and kind is None and b.missing_tool is not None and (
                    not _may_be_own(b.missing_tool, {*own, *result.own_commands})) and (
                    not any(f"{package_name(b.missing_tool)}-".startswith(f"{p}-") for p in programs)) and (
                    told_to_have(b.missing_tool, markdown) or b.missing_tool == "module" and (
                        _LOADS_MODULES.search(_failed_command(s, b)))) and (
                    not installs(b.missing_tool, markdown)):
                b = replace(b, status=COULDNT_VERIFY, reason=PRODUCT,
                            detail=b.detail.replace(ASSUMES_TOOL, PRODUCT, 1))
            if b.status == "fail" and b.missing_tool is not None and (from_fish := next(
                    (t.block.start_line for t in steps if t.block.index < s.block.index
                     and t.skip_reason == OTHER_SHELL and brings_function(t.block.text, b.missing_tool)),
                    None)) is not None:
                b = replace(b, status=COULDNT_VERIFY, reason=MAY_DEPEND, waits_for=from_fish,
                            detail=f"may depend on line {from_fish} (exit 127 at line {b.line})")
            files = (*env, *s.files)
            if b.status == "fail" and any(not f.certain for f in files) and (
                    not _not_from_files(replace(s, files=files), b, kind, result)):
                wrote = ", ".join(f"{f.name} from line {f.line}" for f in files if not f.certain)
                b = replace(b, status=COULDNT_VERIFY, reason=YOUR_FILE,
                            files=tuple((f.name, f.line) for f in files),
                            detail=f"may come from what unrot wrote: {wrote} ({b.detail})")
            elif kind is INSTALLED_IMPORT:
                doubt = any(not f.certain for f in files) or may_lack_extra(
                    screen_lines(result.output), "\n".join([*ran, s.script or ""]), markdown, own)
            if b.status == "fail" and in_readers_folder(s, b, kind, result, markdown):
                assert s.readers_folder is not None
                # Not PLACEHOLDER: it was tried, and may as well fail in the reader's folder.
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: may come from the new folder that unrot made for "
                                   f"{s.readers_folder[1]} ({b.detail})")
            blank = next((t for t in steps if t.blank_clone and t.block.index <= s.block.index), None)
            if b.status == "fail" and blank is not None and blank.blank_clone is not None and (
                    kind in (None, WRONG_FOLDER) and _lacks_project_file(blank, result.output)):
                # unrot's copy may have less in it than the repo that the reader is to name.
                line, name = blank.blank_clone
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: may be there in the repo that `{name}` in line {line} "
                                   f"stands for ({b.detail})")
            if b.status == "fail" and not (strict or unverified_line) and not _runs_own(s, b, own) and (
                    who := _only_for(s.block.prose_before or "", result.output)):
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: only for a reader who {who} ({b.detail})")
            if kind is NO_REPO and copy.origin and github_slug(
                    wants_login(result.output, s.script or "") or "") == copy.origin:
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: {copy.origin} isn't on GitHub yet, or isn't public "
                                   f"({b.detail})")
            if copy.origin and kind in (GO_LACKS, GO_RENAMED, GO_REPLACES) and (
                    f"/{copy.origin}" in (got_by := _failed_command(s, b)).lower()
                    or "github.com/" not in got_by):
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: {kind.what}, or not yet the one of this folder "
                                   f"({b.detail})")
            if kind is LINK and copy.origin and github_slug(repo_of_link(result.output) or "") == copy.origin:
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: the file isn't in {copy.origin} on GitHub, or not yet "
                                   f"({b.detail})")
            if copy.partial and wants_branch(_failed_command(s, b), result.output):
                b = replace(b, status=COULDNT_VERIFY, reason=PARTIAL, detail=f"{PARTIAL} ({b.detail})")
            elif stopped_by := blames_copy(
                    _failed_command(s, b), "\n".join(screen_lines(result.output)), copy):
                b = replace(b, status=COULDNT_VERIFY, reason=YOUR_COPY,
                            detail=f"{YOUR_COPY}: {stopped_by} ({b.detail})")
            if b.status == "fail" and result.older_node is not None:
                b = replace(b, status=COULDNT_VERIFY, reason=NODE_VERSION,
                            detail=f"{NODE_VERSION}: may come from Node.js {result.older_node}, with which "
                                   f"unrot went on ({b.detail})")
            if b.status == "fail" and result.own_release and not (
                    kind is not None and _only_gets(_failed_command(s, b), got)):
                # The README may be ahead of it, or mean one that was built in another way.
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: may come from the project's own program, as unrot "
                                   f"took {result.own_release} ({b.detail})")
        if b.reason == NO_BUILD and result is not None and result.no_build and result.no_build_of:
            here = b.line or b.start_line
            if (since := no_builds.setdefault(result.no_build_of, here)) != here:
                b = replace(b, waits_for=since, detail=b.detail.replace(
                    result.no_build, f"{result.no_build}, as in line {since}", 1))
        if b.status == "pass" and b.port is None and result is not None:
            b = _unless_unanswered(b, s, result, steps, markdown, yours)
        if b.status in ("fail", COULDNT_VERIFY) and b.line is not None and b.line in s.line_map and (
                _under_dev_comment("\n".join((s.script or "").split("\n")[:s.line_map.index(b.line)]))) and (
                not _more_commands(s, s.line_map.index(b.line))):
            b = replace(b, for_contributors=True)
        above = (s.script or "").split("\n")[:s.line_map.index(b.line)] if b.line in s.line_map else []
        went = last_cd("\n".join(above)) or folder
        if unverified_line is not None and _may_want_a_key(s, b, result):
            only_keys = False
        if result is not None and result.said_no:  # so the rest of this block depends on it too
            unverified_line = cause = b.start_line
            only_keys = False
            undone.append((_undone(s, replace(b, line=None, diff=None)), b.for_contributors, went))
        until_here = unverified_line, cause, only_keys, len(undone)
        if b.status == COULDNT_VERIFY and b.reason != PRINTED_ERROR:  # its commands did run
            if b.reason != SHOWN_FIRST or not did_nothing(s, b):
                unverified_line = b.line or b.start_line
                undone.append((_undone(s, b), b.for_contributors, went))
                only_keys = only_keys and b.reason == SECRET and not took_shell and _only_sets(undone[-1][0])
                cause = cause if only_tells(undone[-1][0]) and not took_shell else unverified_line
                if b.reason in ONLY_THE_READER:
                    theirs.append((_undone(s, b), b.reason or "", unverified_line))
            else:
                shown_line = b.line
        elif b.status == "fail":
            for plugin in [*left_plugins]:
                left_at, words, cd = plugin
                if result is not None and _may_lack(
                        words, _failed_command(s, b), screen_lines(result.output), own):
                    left_plugins.remove(plugin)
                    undone.append((" ".join(words), False, cd))
                    only_keys = False
                    unverified_line, cause = unverified_line or left_at, cause or left_at
            # An install doesn't need what the command would have made; `cd demo` may.
            if (cause is None and shown_line is not None and result is not None and not _installs(s, b)
                    and _NOT_THERE.search("\n".join(screen_lines(result.output)[-TAIL_LINES:]))):
                unverified_line = cause = shown_line
            near = [after_cd(kind, cd, u) for u, _, cd in undone]
            # The new shell has the old one's exports. What the stuck block still had to do is in `undone`,
            # but no kind says that a wrong folder comes from there.
            lost = old_shell is not None and kind not in (NOT_IN_PACKAGE, NO_FOLDER) and (
                kind in (WRONG_FOLDER, NO_TARGET) or needs_first_shell(s.script or "", old_shell)
                or may_be_elsewhere(kind, old_shell, own))
            if result is not None and result.kept_terminal and result.at_line and (
                    place_in(s, b.line or 0) > place_in(s, beside := s.readme_line(result.at_line))):
                # It failed next to a command that still runs, which may be no server.
                near.append(command_at((s.script or "").split("\n"), result.at_line)[1])
                unverified_line, cause = unverified_line or beside, cause or beside
            elif left is not None and (needs_first_shell(s.script or "", left[0])
                                       or may_be_elsewhere(kind, left[0], own)):
                lost, unverified_line, cause = True, unverified_line or left[1], cause or left[1]
            shown = kind
            if kind is None and result is not None and (
                    _clear_kind(s, b, result, markdown, own, folders, for_users=False) is SCRIPT):
                shown = SCRIPT  # package.json tells, whoever the step is for
            blamed = kind
            if strict and b.reason == "assumes a tool" and b.missing_tool in COMMON_TOOLS:
                blamed = TOOL
            ours = {*own, *(result.own_commands if result is not None else ())}
            so_far_ran = "\n".join([*worked, _script_before(s, b, result)])
            for_team = [n for n, (_, team, _) in zip(near, undone, strict=False) if team]
            by_pin = next(((line, name) for name, line in pinned.items() if result is not None
                           and _is_from(name, _failed_command(s, b), screen_lines(result.output))), None)
            doubt = doubt or by_pin is not None or blamed is not None and may_come_from(
                blamed, near, _failed_command(s, b), ours, so_far_ran, for_team)
            # A line that ran further up, too, and failed there doesn't wait for itself.
            again = blamed is None and not lost and (cause or unverified_line) == (b.line or b.start_line)
            if unverified_line is not None and not again and (
                    lost or blamed is None and cause is not None and not (
                        only_keys and shown_line is None and result is not None and _nothing_to_run(result))
                    or doubt and blamed is not None and may_come_from(
                        blamed, near, _failed_command(s, b), ours, so_far_ran, for_team, programs)):
                why = host = lost_file = None
                if result is not None and result.exit_code is not None and blamed is None:
                    command, output = _failed_command(s, b), screen_lines(result.output)
                    serves = serving is not None or runs_server(commands_in("\n".join(above)))
                    set_by = "\n".join([*ran, _script_before(s, b, result), command,
                                        *(f.text for f in (*env, *s.files))])
                    did = "\n".join([*ran, _script_before(s, b, result)])
                    why = next(((reason, line) for script, reason, line in reversed(theirs)
                                if waits_for(script, command, output, serves)
                                or b.missing_tool is None and reason in (YOUR_FILE, PLACEHOLDER) and (
                                    lacks_same_file(script, command, output, reason == PLACEHOLDER))
                                and not (reason == YOUR_FILE and may_have_made("", command, did))
                                or unset_setting(script, output, set_by)
                                # Only if nothing else went undone, which may be why.
                                or len(theirs) == len(undone) and not_set_up(script, command, output)), None)
                    if why is None and b.missing_tool is None:
                        left_undone = "\n".join(u for n, (u, *_) in enumerate(undone) if n not in itself)
                        host = host_not_found(command, output, left_undone)
                        lost_file = own_file_missing(command, shown_output(result.output), left_undone)
                if why is not None:
                    theirs.append((_undone(s, b), *why))
                    b = replace(b, status=COULDNT_VERIFY, reason=why[0], waits_for=why[1],
                                detail=f"{why[0]}, as line {why[1]} does ({b.detail})")
                elif host is not None:
                    b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                                detail=f"{UNCLEAR_ERROR}: {host} can't be resolved ({b.detail})")
                else:
                    root = cause or unverified_line
                    may = f"may depend on line {root}"
                    b = replace(b, status=COULDNT_VERIFY, reason=MAY_DEPEND, waits_for=root,
                                detail=f"{may} ({b.detail})"
                                if lost_file is None else f"{short(lost_file, 120)} ({b.detail}), {may}")
                if host is not None or lost_file is not None:
                    itself.add(len(undone))
                # What comes next points at that line too, where the trouble began.
                undone.append((_undone(s, b), b.for_contributors, went))
                only_keys = False
                if not only_tells(undone[-1][0]):
                    cause = cause or b.line or b.start_line
            elif by_pin is not None and not strict:
                # Of `pip install x` and `pip install x==1.2` a reader takes one, and it may be the first.
                b = replace(b, status=COULDNT_VERIFY, reason=MAY_DEPEND, waits_for=by_pin[0],
                            detail=f"may depend on line {by_pin[0]}, which installed another version of "
                                   f"{by_pin[1]} ({b.detail})")
                unverified_line = cause = by_pin[0]
                undone.append((_undone(s, b), b.for_contributors, went))
                only_keys = False
            elif kind is None and not strict:
                # What happened is clear for these, if not whose mistake it is.
                says = b.reason in ("assumes a tool", "timed out", OUT_OF_TIME) or shown is not None
                b = replace(b, status=COULDNT_VERIFY,
                            reason=UNCLEAR_ERROR if shown is None and b.reason != OUT_OF_TIME else b.reason,
                            evidence=UNCLEAR if shown is None else CLEAR,
                            evidence_reason=None if shown is None else shown.what,
                            detail=b.detail if says else f"{UNCLEAR_ERROR} ({b.detail})")
                if b.missing_tool in _WITH_AN_ACCOUNT or (
                        b.missing_tool in _BRINGS_ITS_OWN and left_to_reader(b.missing_tool, markdown)):
                    b = replace(b, reason=PRODUCT, detail=b.detail.replace(ASSUMES_TOOL, PRODUCT, 1))
                unverified_line = b.line or b.start_line
                undone.append((_undone(s, b), b.for_contributors, went))
                only_keys = False
                cause = cause if only_tells(undone[-1][0]) and not took_shell else unverified_line
            elif s.block.index in late:
                b = replace(b, status=COULDNT_VERIFY, reason=UNCLEAR_ERROR, evidence=UNCLEAR,
                            detail=f"{UNCLEAR_ERROR}: ran again once the README had installed what it needs "
                                   f"({b.detail})")
            else:
                b = replace(b, evidence=UNCLEAR if shown is None else CLEAR,
                            evidence_reason=None if shown is None else shown.what,
                            sure=kind is not None and kind.sure and not doubt)
                stopped = b.status
        if s.block.index in late and b.status == COULDNT_VERIFY and b.reason not in ONLY_THE_READER:
            # The steps below had run by then: for them it is still the command that wasn't there.
            unverified_line, cause, only_keys, many = until_here
            del undone[many:]
            itself.discard(many)
            shown_line = b.line
        if not b.for_contributors:  # `pipx inject x y`, where unrot installed x with pip: nothing later has y
            left_plugins += [(at, words, went) for at, words in left_with_more.get(s.block.index, ())]
        if took_shell:
            old_shell = "\n".join(t.script or "" for t in steps if t.block.index <= s.block.index)
        if s.readers_folder is not None and b.status in ("pass", "fail"):
            # What an empty folder has may not be all that a later step needs.
            to = s.readers_folder[0]
            undone.append((_undone(s, replace(b, line=to)), b.for_contributors, went))
            only_keys = False
            unverified_line, cause = unverified_line or to, cause or to
        if s.block.index == out_of_time or result is not None and (
                result.shell_exited or result.timed_out and not result.went_on):
            stopped = b.status  # out of memory, say: no shell, or no time, for what comes next
        if result is not None and result.kept_terminal:
            serving = held = s.readme_line(result.at_line or statements(s.script or "")[-1][0] + 1)
            left = "\n".join([*(t.script or "" for t in steps if t.block.index < s.block.index),
                              *(s.script or "").split("\n")[:result.at_line]]), held
        elif b.status == "pass" and b.port is not None:
            serving = s.readme_line((s.server_line or 0) + 1)
        elif b.status == "pass" and _STOPS_ONE.search(s.script or ""):
            serving = None  # `pkill uvicorn`
        if serving is not None and result is not None and result.port is not None:
            serves_on = serving, result.port
        if b.status == "pass" and result is not None and (
                bad := result.extra_line or bad_line(
                    _not_as_shown(s, result), *unhandled(s.script or ""))) is not None and (
                not (NO_ROUTE.match(bad) and (_shown_near(s, steps, markdown, bad) or _SAYS_404.search(
                    f"{s.block.prose_before or ''}\n{s.script}")))):
            # Last: its commands did run, so it excuses nothing that fails later.
            passed = b
            b = replace(b, status=COULDNT_VERIFY, reason=PRINTED_ERROR, bad_line=bad,
                        detail="unrot's container has no manual pages to show" if no_manual(bad)
                        else f"{PRINTED_ERROR}: {shorten(bad, 200)}")
            if result.lacks_extra and (lacks := missing_extras([bad], s.script or "")) and (
                    at := _asks_in_vain(s, b, lacks[0][1], [
                        u for u, *_ in undone if not _goes_to_own(u, own)], strict, markdown)):
                script = s.script or ""
                rest = [line for line in _not_as_shown(s, result) if not missing_extras([line], script)]
                told = screen_lines(result.output)
                some = "" if strict else beside_extras(told, script, bad) or has_it_anyway(told, script, bad)
                if some and bad_line(rest, *unhandled(script)) is None:
                    partly_there.append(f"line {at}: {some}")
                    b = passed
                else:
                    b = replace(b, status="fail", evidence=CLEAR, evidence_reason=EXTRA.what, line=at)
        if b.status == COULDNT_VERIFY and b.reason in (SECRET, PLACEHOLDER, YOUR_FILE) and (
                not b.for_contributors and (at := _broken_off(s)) is not None):
            # Whatever the reader fills in, their shell runs the next line on its own.
            b = replace(b, status="fail", reason="exit code", line=at, evidence=CLEAR,
                        evidence_reason=CUT.what, detail=f"{CUT.what}: the backslash in line {at} isn't "
                                                         "the last character of its line")
        if without is not None and (extra := _no_extra(s, steps, results, lacking)):
            without = _for_want_of(extra, without)
        elif b.missing_tool and (extra := _no_extra(s, steps, results, lacking)):
            b = _for_want_of(extra, b)
        others = [x for x in lacked if without is not None and x.missing_tool != without.missing_tool]
        if without is not None and (without.evidence == CLEAR or strict and not left_to_reader(
                without.missing_tool or "", markdown)):
            if others:
                more = ", ".join(f"{x.missing_tool} (line {x.line})" for x in others)
                without = replace(without, detail=f"{without.detail}, also without {more}")
            b = replace(without, supplied=b, sure=without.sure or b.status == "fail" and b.sure,
                        also_supplied=tuple(x.missing_tool or "" for x in others))
        elif without is not None:
            # The README tells the reader about the tool, or the step is for
            # contributors: nothing to blame, so what the step came to counts.
            tools = " and ".join(str(x.missing_tool) for x in [*others, without])
            built = next((x for x in lacked if install_command(x.missing_tool or "") is None
                          and x.missing_tool not in got), None)
            if built is not None and b.status != "fail":
                # It was built, but a reader's shell doesn't find it. Only later steps go by the rest.
                b = replace(built, status=COULDNT_VERIFY, evidence=UNCLEAR, supplied=b, also_supplied=tuple(
                    x.missing_tool or "" for x in lacked if x is not built), detail=built.detail.replace(
                    f"{ASSUMES_TOOL}: {built.missing_tool}", f"{built.missing_tool} isn't on the PATH", 1))
            else:
                by = "installed" if built is None else "put on the PATH"
                b = replace(b, missing_tool=b.missing_tool or without.missing_tool,
                            detail=f"{b.detail} (with {tools} {by} by unrot)")
        if terminals and s.block.index in terminals:
            b = _without_new_terminal(b, terminals[s.block.index])
        if (b.evidence == UNCLEAR or b.reason == MAY_DEPEND) and result is not None and (
                other := _other_error_shown(s, b, result)):
            b = replace(b, detail=f"{b.detail}, and the README shows another error in line {other}")
        for lack in [*others, b if without is None else without]:
            if b.status != "fail" and _is_unnamed(s, lack, markdown):
                tool = {"uvx": "uv", "bunx": "bun"}.get(lack.missing_tool or "", lack.missing_tool or "")
                unnamed.setdefault(tool, []).append(str(lack.line or b.start_line))
        sets = (b.status == COULDNT_VERIFY and b.reason in (SECRET, PLACEHOLDER)
                and (result is None or result.ok) and _only_sets(_undone(s, b))
                and (result is None
                     or bad_line(screen_lines(result.output), *unhandled(s.script or "")) is None))
        did = _script_before(s, b, result)
        expected, whole = unhandled(s.script or "")
        partly = (b.status == COULDNT_VERIFY and b.reason in ONLY_THE_READER | {SSH_KEY}
                  and does_something(did) and result is not None
                  # The traceback at the end is of the command that failed.
                  and bad_line(screen_lines(result.output), expected, whole and result.ok) is None)
        if b.reason == SECRET and result is not None and not result.ok:
            if key := _unnamed_key(screen_lines(result.output)[-TAIL_LINES:], markdown, own):
                b = replace(b, unnamed_key=True, detail=b.detail.replace(
                    SECRET, f"{SECRET}: {key}, which the README doesn't mention", 1))
        if result is not None:
            env += [f for f in s.files if f.is_env]
        blocks.append(replace(b, runs_own=_runs_own(s, b, own),
                              only_sets=sets, command=_command_shown(s, b),
                              opens=opens(s.block, readme_lines), beside=_beside(s, readme_lines),
                              does_something=does_something(s.script or ""), partly=partly))
        if result is not None and result.ok:
            for name in map(package_name, _REPLACED.findall(result.output)):
                pinned.pop(name, None)
                lines = split_lines(s.script or "")
                at = next((n for n, line in enumerate(lines)
                           if pip_installs(name, line) and picks_version(name, line)), None)
                if at is not None and any(pip_installs(name, line) and not picks_version(name, line)
                                          for line in [*split_lines("\n".join(ran)), *lines[:at]]):
                    pinned[name] = s.readme_line(at + 1)
        worked.append(did)
        folder = last_cd(did) or folder
        ran.append((s.script or "") if b.status == "pass" or sets
                   # It started, and is the block's last command.
                   else s.script or "" if b.reason == STAYS and b.timed_out
                   else did if partly and not b.for_contributors else "")
    if builds is not None:
        blocks = [_with_its_install(i, blocks, steps, markdown, own, builds) for i in range(len(blocks))]
    blocks = [_with_later_install(b, steps) for b in blocks]
    # Last: the steps after it had the project, so it excuses nothing.
    blocks = [replace(b, status=COULDNT_VERIFY, reason=PLACEHOLDER, line=s.blank_clone[0], partly=True,
                      detail=f"{PLACEHOLDER} at line {s.blank_clone[0]}, the rest ran with unrot's copy")
              if s.blank_clone and b.status == "pass" else b for s, b in zip(steps, blocks, strict=True)]
    blocks = [replace(b, for_contributors=True) if b.status == COULDNT_VERIFY and not b.for_contributors
              and (b.exit_code is not None or b.timed_out) and b.line in s.line_map
              and leaves_its_work(s.block, _undone(s, b), {*own, *programs}) else b
              for s, b in zip(steps, blocks, strict=True)]
    if any(b.status == "pass" and _installs_published(s, own) for s, b in zip(steps, blocks, strict=True)):
        blocks = [replace(b, from_source=True) if b.status == COULDNT_VERIFY and not b.runs_own
                  and _is_from_source(s, own) else b for s, b in zip(steps, blocks, strict=True)]
    if not publishes and not any(
            _STARTS.search(s.block.text) and not block_for_contributors(s.block) for s in steps):
        # Who uses this app starts it as its developers do, so that isn't only their step.
        blocks = [replace(b, for_contributors=False) if b.status == COULDNT_VERIFY
                  and b.evidence_reason == SCRIPT.what and _STARTS_APP.search(_failed_command(s, b))
                  else b for s, b in zip(steps, blocks, strict=True)]
    r = RunReport(readme=str(readme), blocks=blocks, notes=[*notes(steps), *partly_there])
    if stuck := [b for b in blocks if b.reason == YOUR_COPY]:
        r.notes.append(f"git stopped at {_lines(stuck)}, which may come from your copy: somebody who has "
                       "just cloned the project doesn't have your changes, commits and branches. To check "
                       "that step, too, run unrot on a new clone")
    r.only_installs = r.steps_work and only_installs(ran)
    r.broken_ways = _broken_ways(steps, blocks, results)
    if not _TELLS_THE_PATH.search(markdown):
        r.not_on_path = next((b.missing_tool for b in blocks if b.status == COULDNT_VERIFY and b.missing_tool
                              and b.supplied is not None and not b.for_contributors
                              and install_command(b.missing_tool) is None), None)
    r.notes += [f"the README doesn't say how to get {tool}, which line{'s' * (len(lines) > 1)} "
                f"{', '.join(lines)} need{'s' * (len(lines) == 1)}" for tool, lines in unnamed.items()]
    return r


_LOADS_MODULES = re.compile(r"(?<![\w-])module (?:load|add|use|avail|purge|list)\b")  # a cluster has it
_BY_PIPENV = re.compile(r"\bpipenv install (?:-\S+ )*[\"']?\.(?![\w/])")


def _without_new_terminal(b: BlockReport, t: Terminal) -> BlockReport:
    """The row of a block whose tool is only there in a new terminal, for one who stays in the old one."""
    if b.status == "fail" and b.supplied is not None:
        return replace(b, detail=f"{b.detail}, and {t.tool} (line {t.line}) {t.needs}")
    code = t.result.exit_code
    return replace(b, status="fail", reason=t.needs, line=t.line,
                   missing_tool=t.tool if code == 127 else None,
                   detail=f"{t.tool} {t.needs}, which the README doesn't mention "
                          f"(exit {code} at line {t.line})",
                   exit_code=code, output=t.result.output, evidence=UNCLEAR,
                   evidence_reason=None, diff=None, sure=False, supplied=b, also_supplied=())


def _left_for_another_way(step: Step) -> Iterator[tuple[int, tuple[str, ...]]]:
    """The commands of a step that unrot left out for another way to install the same: README line, words."""
    whole = (step.skip_reason or "").startswith(OTHER_WAY)
    part = {at for at, why in step.left_out if why.startswith(OTHER_WAY)}
    for at, _, words in commands_of(step.block) if whole or part else ():
        if whole or at in part:
            yield at, words


def _left_with_more(steps: list[Step]) -> dict[int, list[tuple[int, tuple[str, ...]]]]:
    """By block, the commands that unrot left out for another way to install the same, though they also
    bring a plugin or the like that no step installs, with their README lines."""
    out: dict[int, list[tuple[int, tuple[str, ...]]]] = {}
    left = [(s, at, words) for s in steps for at, words in _left_for_another_way(s)]
    if not left:
        return out
    got = {p.split("[", 1)[0] for s in steps for c in commands_in(s.script or "") if c.words
           and (found := parse_install((c.name, *c.args()))) for p in found.packages}
    for s, at, words in left:
        if not puts_beside(words)[1] <= got:
            out.setdefault(s.block.index, []).append((at, words))
    return out


def _may_lack(words: tuple[str, ...], command: str, output: list[str], own: Collection[str]) -> bool:
    """Whether a command may have failed as this `pipx inject x y` didn't run: it runs x, or its error
    names y. A module that isn't there is y, not one that x itself should have brought."""
    program, added = puts_beside(words)
    text = "\n".join(error_lines(output))
    if modules := re.findall(r"No module named ['\"]?(\w+)", text):
        names = {package_name(name) for m in modules for name in (m, PACKAGE_OF.get(m, m))}
        return any(name in y or y in name for name in names for y in added)
    return runs_only(command, own if program in own else {program}) or any(
        re.search(rf"(?<![\w-]){re.escape(y)}(?![\w-])", text.replace("_", "-").lower()) for y in added)


@lru_cache(maxsize=1024)  # asked for each block, in each row
def _may_install(tool: str, script: str) -> bool:
    return (installs(tool, script) or installs_repo(script) or installs_build(script, tool)
            or _BY_PIPENV.search(script) is not None)


def _with_its_install(i: int, blocks: list[BlockReport], steps: list[Step], markdown: str,
                      own: Collection[str], builds: Callable[[str, int], bool]) -> BlockReport:
    """The row of a command of the project's own that isn't there, with the step that was to install it, if
    that one couldn't be verified. Only the words change, never the status: a file of that name in the
    repo is no proof."""
    b, tool = blocks[i], blocks[i].missing_tool or ""
    if not tool or b.status not in (COULDNT_VERIFY, "fail") or b.supplied is not None or not (
            b.reason in (SHOWN_FIRST, MAY_DEPEND) or b.detail.startswith(f"{ASSUMES_TOOL}: {tool} (")
            and tool not in COMMON_TOOLS and install_command(tool) is None
            and not told_to_have(tool, markdown)):
        return b

    def brings(n: int, script: str) -> bool:
        if package_name(tool) in own and any(installs(name, script) for name in own):
            return True
        return _may_install(tool, script) and (
            package_name(tool) in own or builds(tool, steps[n].block.start_line))

    if b.reason == MAY_DEPEND:
        assumed = re.search(rf"\({re.escape(ASSUMES_TOOL)}: {re.escape(tool)} (\(.*\))\)$", b.detail)
        if assumed is None or not any(brings(n, steps[n].block.text) for n in range(i)):
            return b
        return replace(b, detail=b.detail[:assumed.start()] + assumed[1])  # it does install it
    lines, at_line = _lines_at(steps[i], b.line or b.start_line)
    if any(brings(n, steps[n].block.text) for n in range(i)) or brings(i, "\n".join(lines[:at_line])):
        return b  # it was to be there already
    install = [n for n in range(i + 1, len(steps)) if brings(n, steps[n].block.text)
               and steps[n].skip_reason != OTHER_OS]
    if not install:
        return b
    first = next((n for n in install if blocks[n].status == COULDNT_VERIFY
                  and brings(n, _undone(steps[n], blocks[n]))), None)
    if b.status == "fail" or first is None or blocks[first].waits_for == (b.line or b.start_line) or (
            any(blocks[n].status == "pass" for n in install)):
        block = steps[install[0]].block
        below = (k for k, text in enumerate(split_lines(block.text)) if brings(install[0], text))
        return _installed_below(b, block.start_line + next(below, 0))
    at = blocks[first]
    failed = line = at.line or at.start_line
    why = _IN_WORDS.get(at.reason or "", "")
    left = _undone(steps[first], at).split("\n")
    its_own = next((k for k, text in enumerate(left) if brings(first, text)), None)
    if its_own is not None:  # `make deps` failed, and `make install` is two lines below it
        above_it = len(split_lines(steps[first].block.text)) - len(left)
        line = max(steps[first].block.start_line + above_it + its_own, failed)
    if at.waits_for is None and line != failed:
        why = f"needs line {failed} to work first"
    elif at.waits_for is not None and at.reason != NO_BUILD:
        why = (f"may depend on line {at.waits_for}" if at.reason == MAY_DEPEND
               else f"needs line {at.waits_for} to work first")
    elif not why.startswith(("needs ", "has ", "failed", "asks ", "hit ")):
        why = "couldn't be checked"
    said = SHOWN_FIRST if b.reason == SHOWN_FIRST else ASSUMES_TOOL
    return replace(b, reason=SHOWN_FIRST, evidence=None, evidence_reason=None,
                   waits_for=at.waits_for or failed,
                   detail=b.detail.replace(f"{said}: {tool}",
                                           f"{SHOWN_FIRST}: {tool}, by line {line}, which {why}", 1))


def _installed_below(b: BlockReport, line: int) -> BlockReport:
    return replace(b, detail=b.detail.replace(
        f"{ASSUMES_TOOL}: {b.missing_tool}",
        f"uses a tool that the README installs only further down: {b.missing_tool}, at line {line}", 1))


def _with_later_install(b: BlockReport, steps: list[Step]) -> BlockReport:
    """The row of a tool that isn't there, with the line of the README that installs it, if that is below."""
    if b.missing_tool is None or f"{ASSUMES_TOOL}: {b.missing_tool}" not in b.detail:
        return b
    for s in steps:
        lines = (s.script or "").split("\n")
        for first, end in statements(s.script or ""):
            at = s.readme_line(first + 1)
            if at > (b.line or b.start_line) and installs(b.missing_tool, "\n".join(lines[first:end])):
                return _installed_below(b, at)
    return b


def commands_of(block: Block) -> Iterator[tuple[int, str, tuple[str, ...]]]:
    """The commands of a block, run or not: README line, last `cd` above it, and words, without what
    makes no other command of it. Below a prompt, the lines without one are output."""
    lines, typed = [""], True
    for text in split_lines(block.text):
        if m := prompt(text):
            text = m["cmd"] or ""
            typed = "<<" in text  # up to the next prompt
        elif not (typed or lines[-1].endswith("\\")):
            text = ""
        lines.append(text)
    del lines[0]
    folder = ""
    for first, commands in commands_by_line(lines):
        for c in commands:
            words = [w for w in (c.name, *c.args()) if w not in ("-e", "--editable")] if c.words else []
            if not words:
                continue
            if words[0] in ("python", "python3") and words[1:3] == ["-m", "pip"]:
                words = words[2:]
            if words[0] == "pip3":
                words[0] = "pip"
            if words[0] in ("cd", "pushd"):
                folder = " ".join(words[1:]).rstrip("/")
            else:
                yield block.start_line + first, folder, tuple(words)


# GitHub closed it in 2022: https://github.blog/2021-09-01-improving-git-protocol-security-github/
CLOSED = re.compile(r"(?:git\+)?git://github\.com/")


_NOT_ANYWHERE = re.compile(
    r"^ERROR: No matching distribution found for |\b(?:was|were) not found in the package registry\b",
    re.MULTILINE)
_FOR_OTHER_PYTHON = "Ignored the following versions that require a different python version"
_OTHER_BRANCH = re.compile(
    r"\bgit (?:checkout|switch)\b|^(?>[^\n]*?\bgit clone\b)[^\n]*\s(?:-b|--branch)\b", re.MULTILINE)


def _broken_ways(steps: list[Step], blocks: list[BlockReport],
                 results: Mapping[int, BlockResult]) -> list[tuple[int, str]]:
    """The other ways to install that unrot left out, and that can't work for anyone: by their own
    text, or as the same command asked for a package that isn't there in another step, for
    contributors say. Any other error may be for what that step lacked, or for its branch."""
    failed: dict[tuple[str, tuple[str, ...]], int] = {}
    before = ""
    for s, b in zip(steps, blocks, strict=True):
        ran = results.get(b.index)
        before += f"{s.script or ''}\n"
        if ran is None or not ran.exit_code or ran.timed_out or ran.on_index or ran.index_down:
            continue
        said = "\n".join(screen_lines(ran.output))
        if (_installs(s, b) and not _OTHER_BRANCH.search(before) and _NOT_ANYWHERE.search(said)
                and _FOR_OTHER_PYTHON not in said and (b.reason == UNCLEAR_ERROR or b.evidence == CLEAR)):
            failed |= {(folder, words): at for at, folder, words in commands_of(s.block) if at == b.line}
    found: dict[int, str] = {}
    for s, b in zip(steps, blocks, strict=True):
        whole = (s.skip_reason or "").startswith(OTHER_WAY)
        part = {at for at, why in s.left_out if why.startswith(OTHER_WAY)}
        if b.for_contributors or not (whole or part):
            continue
        for at, folder, words in commands_of(s.block):
            if not whole and at not in part:
                continue
            if words[0] in ("git", "pip", "uv") and any(map(CLOSED.match, words)):
                found.setdefault(at, "GitHub no longer answers `git://` addresses")
            elif same := failed.get((folder, words)):
                found.setdefault(at, f"the same command fails at line {same}")
        if whole and (line := outside_the_clone(s)) is not None:
            found.setdefault(line, "")  # planner.notes says why
    return sorted(found.items())


# What a README has to say about it: a variable, or a folder that is on it.
_TELLS_THE_PATH = re.compile(
    r"\bPATH\b|/bin\b|\b(?:go|cargo|make) install\b|\byour (?:shell |system )?path\b")


_STARTS_APP = re.compile(r"\b(?:npm|yarn|pnpm|bun)\s+(?:run\s+)?(?:start|dev|serve)\b")
# Any other way to start one. Not `npm run preview`, a look at what was built.
_STARTS = re.compile(_STARTS_APP.pattern + r"|\b(?:node|npx|deno|python3?|docker|docker-compose|podman)\s+\S")


def _goes_to_own(script: str, own: Collection[str]) -> bool:
    """Whether commands only lead to the project itself: `git clone <your fork>`, `cd demo`."""
    to = [args[0] for c in commands_in(script) if c.name in ("cd", "pushd") and (args := c.args())]
    return bool(to) and all(package_name(folder.rstrip("/").rpartition("/")[2]) in own for folder in to)


_HEADING = re.compile(r"^#{1,6}\s", re.MULTILINE)


def _asks_in_vain(step: Step, b: BlockReport, lack: MissingExtra, undone: list[str],
                  strict: bool, markdown: str) -> int | None:
    """The README line that asks for an extra that isn't there, if that is
    the README's mistake: for contributors only if `strict`, as with any
    other failure, for `.[gui]` only if unrot stands in the right folder,
    and not if the README says itself that it isn't there."""
    lines = (step.script or "").split("\n")
    at = next((n for n, text in enumerate(lines) if asks_extra(text, lack)), None)
    if at is None or not strict and (b.for_contributors or _under_dev_comment("\n".join(lines[:at]))):
        return None
    lead_in = "\n".join([*b.headings[-1:], step.block.prose_before or ""])
    if not lack.by_name and (in_other_folder(lead_in, "\n".join(lines[:at])) or may_come_from(EXTRA, undone)):
        return None
    line, readme = step.readme_line(at + 1), split_lines(markdown)
    noted = next(n for n in range(at, -1, -1) if n == 0 or not lines[n - 1].lstrip().startswith("#"))
    if expects_no_extra(lack.extra, "\n".join([lead_in, *lines[noted:at + 1]]),
                        "\n".join(readme[line:]), _HEADING.split("\n".join(readme[step.block.end_line:]))[0]):
        return None
    return line


def _may_be_own(tool: str, own: Collection[str]) -> bool:
    """Whether the README's own package may be what brings a command: `demo` or
    `demo-serve`, if it is called `demo-cli`."""
    name = package_name(tool)
    return any(f"{o}-".startswith(name) or f"{name}-".startswith(o) for o in map(package_name, own) if o)


def _no_extra(step: Step, steps: list[Step], results: dict[int, BlockResult],
              lacking: Mapping[int, list[BlockResult]]) -> str | None:
    """The extra that the README asks for and an install up to this step said
    isn't there: `pip install -e ".[dev]"`, before a `pytest` that it was to bring."""
    for s in steps:
        if s.block.index > step.block.index:
            break
        last = results.get(s.block.index)
        for r in [*lacking.get(s.block.index, ()), *([last] if last is not None else [])]:
            if extra := no_such_extra(screen_lines(r.output), s.script or ""):
                return extra
    return None


# What a package's own `dev`, `test`, `lint` or `docs` often brings.
_FROM_EXTRAS = {"black", "coverage", "flake8", "isort", "mkdocs", "mypy", "nox", "pre-commit", "py.test",
                "pylint", "pyright", "pytest", "ruff", "sphinx-build", "tox", "twine"}


def _for_want_of(extra: str, b: BlockReport) -> BlockReport:
    """The README does have an install that may be meant to bring the tool."""
    if b.missing_tool not in _FROM_EXTRAS:
        return b
    why = f"{b.missing_tool} is missing, and the package has no extra '{extra}'"
    return replace(b, detail=b.detail.replace(f"{ASSUMES_TOOL}: {b.missing_tool}", why),
                   evidence_reason=EXTRA.what if b.evidence == CLEAR else b.evidence_reason)


# curl's, Python's, Node's.
_NOTHING_THERE = re.compile(
    r"\b(?:Failed to connect to (?:localhost|127\.0\.0\.1) port |ECONNREFUSED (?:127\.0\.0\.1|::1):"
    r"|\(?host='(?:localhost|127\.0\.0\.1)', port=)(\d{2,5})\b")
_LOCAL_PORT = re.compile(r"\b(?:localhost|127\.0\.0\.1):(\d{2,5})\b")


def _wrong_port(command: str, result: BlockResult) -> str | None:
    """The port of this machine on which a failed command found nothing."""
    said = _NOTHING_THERE.findall("\n".join(screen_lines(result.output)[-TAIL_LINES:]))
    if not said and result.exit_code == 7 and command.lstrip().startswith("curl "):  # `curl -s` doesn't say
        said = _LOCAL_PORT.findall(command)
    return said[-1] if said else None


def tools_for_your_files(steps: list[Step], markdown: str) -> dict[int, str]:
    """The commands that weren't run for want of a file of the reader's, by block
    index, if the README never says how to get them. Whether they are there is for the shell to say."""
    if installs_repo(markdown) or any(s.skip_reason == OTHER_OS for s in steps):
        return {}
    found: dict[int, str] = {}
    for s in steps:
        if s.unverified != YOUR_FILE or s.stop_line is None:
            continue
        line = _readme_line(s, s.stop_line)
        shown = prompt(line)
        for _, commands in commands_by_line([line if shown is None else shown.group("cmd") or ""]):
            tool = next((c.name for c in commands if is_tool(c)), None)
            if tool is not None and not installs(tool, markdown):
                found.setdefault(s.block.index, tool)
    return found


def without_tools(report: RunReport, tools: Mapping[int, str], absent: Collection[str]) -> None:
    """Say so where a step needs a file of the reader's, and a tool that is
    `absent`, too: the file alone wouldn't do."""
    for i, b in enumerate(report.blocks):
        if b.reason == YOUR_FILE and tools.get(b.index) in absent:
            tool = tools[b.index]
            why = f"{ASSUMES_TOOL}: {tool} (line {b.line}, which {YOUR_FILE}, too)"
            report.blocks[i] = replace(b, reason="assumes a tool", detail=why, missing_tool=tool,
                                       evidence=UNCLEAR)
        elif b.status not in ("pass", "skipped"):
            break  # it could have come from there
    report.only_installs = report.only_installs and report.steps_work


def name_own_code(report: RunReport, in_repo: Callable[[str], str | None], own: Collection[str]) -> None:
    """Say where an error that shows nobody's mistake was raised, if that is in the project's code."""
    for i, b in enumerate(report.blocks):
        if b in _unclear(report) and b.exit_code and b.output is not None:
            report.blocks[i] = replace(b, raised_in=raised_in(screen_lines(b.output), in_repo, own))


def whose_error(report: RunReport) -> str:
    """What to make of the error shown, if it doesn't say whose mistake it is (unsure_error)."""
    b = to_show(report)
    return (place(report, b) if b else None) or about(
        report.readme, "An error like this can be the README's mistake or unrot's: read the output to tell.")


def place(report: RunReport, b: BlockReport) -> str | None:
    """Where in the project's own code the block's error comes from, if that is known."""
    if b.raised_in is None:
        return None
    whose = "installed package" if b.raised_in.installed else "project's own code"
    at = f"at {short(b.raised_in.file, 200)} line {b.raised_in.line}"
    return f"This error comes out of the {whose}, {at}. " + about(
        report.readme, "It can be a bug there, something that the README leaves out or gets wrong, or "
                       "unrot's container: that has no screen or GPU, and runs the steps without a pause.")


def may_have_changed(package: str, steps: list[Step], blocks: list[BlockReport]) -> bool:
    """Whether a step for contributors may have put another version of this package there."""
    name = "[-_.]+".join(map(re.escape, package_name(package).split("-")))
    # "Successfully installed demo-1.0", uv's " + demo==1.0"
    done = re.compile(rf"(?<![\w.-]){name}(?:-\d|==\d)", re.IGNORECASE)
    for s, b in zip(steps, blocks, strict=True):
        if not b.for_contributors or b.output is None:
            continue
        lines = [" ".join([c.name, *c.args()]) for c in commands_in(s.script or "") if c.words]
        lines = [line for line in lines if installs_something(line)]
        if lines and done.search(b.output) or any(
                re.search(rf"(?<![\w.-]){name}(?![\w-])|\s(?:-q+|--quiet)\b", line, re.IGNORECASE)
                or not re.match(r"(?:python\S* -m )?pip3? |uv ", line) for line in lines):
            return True
    return False


def _not_done(report: RunReport, steps: list[Step]) -> list[tuple[int, Step, BlockReport]]:
    return [(i, s, b) for i, (s, b) in enumerate(zip(steps, report.blocks, strict=True))
            if b.status != "pass" and not b.for_contributors]


def _left_to_install(users: list[tuple[int, Step, BlockReport]], but: Collection[str] = ()) -> bool:
    """Whether these steps were to install something, other than the project itself by one of the names in
    `but`."""
    return any((may_bring_more(line, but) if but else installs_something(line))
               for _, s, b in users if not (b.skip_reason or "").startswith((OTHER_WAY, OTHER_OS))
               and not (but and language(s.block.info) in ("yaml", "yml"))  # its own CI
               for lines, at in [_lines_at(s, b.line or b.start_line)]
               for line in (text.strip().lstrip("#!% ") for text in lines[at:]))


def left_to_install(report: RunReport, steps: list[Step], own: Collection[str]) -> bool:
    """Whether what couldn't be installed may bring more commands to the project's programs, a plugin say: the
    project itself is there, or it had no programs."""
    return _left_to_install(_not_done(report, steps), own)


def lines_not_tried(report: RunReport, steps: list[Step], programs: Collection[str],
                    own: Collection[str]) -> list[Call]:
    """The lines that start one of the project's programs and didn't get to do so, or did and went wrong for
    what may be another reason."""
    return [] if left_to_install(report, steps, own) else [
        c for _, s, b in _not_done(report, steps) if b.status == COULDNT_VERIFY and b.reason != OTHER_OS
        for c in calls(s.block, programs, place_in(s, b.line or b.start_line), own)
        if c.line not in dict(s.left_out) and not (b.port and b.line in (None, c.line))  # it runs
        and not unknown_option(shown_below(s, c.line))]  # the README shows that it is refused


def programs_to_find(report: RunReport, steps: list[Step], readme: str,
                     own: Collection[str]) -> dict[str, int]:
    """The programs that start a line which wasn't run for its blanks (`demo-build --input YOUR_FILE`), and
    that the README doesn't say anything about, with the first line of each. Whoever fills the blanks in
    needs them, too. None if an install wasn't run, which may be what brings them."""
    found: dict[str, int] = {}
    for _, s, b in [] if left_to_install(report, steps, own) else _not_done(report, steps):
        if b.status != COULDNT_VERIFY or b.reason != PLACEHOLDER or b.line is None:
            continue
        lines, at = _lines_at(s, b.line)
        typed = any(map(prompt, lines))
        lines = [(m["cmd"] or "" if (m := prompt(text)) else "") if typed else text for text in lines]
        for first, commands in commands_by_line(lines):
            for c in commands[:1] if first == at else ():
                if _PLAIN_NAME.fullmatch(c.name) and not c.assigns:
                    found.setdefault(c.name, b.line)
    return {name: line for name, line in found.items() if name not in KNOWN and name not in COMMON_TOOLS
            and not installs(name, readme) and not told_to_have(name, readme)
            and not is_apart(name, readme, "", own) and not comes_otherwise(name, readme)
            and not re.search(rf"^[ \t]*[\"']?{re.escape(name)}[\"']?\s*[=:]", readme, re.MULTILINE)}


# Not "my-agent" or "yourapp", which the reader has, nor the AI apps that so many READMEs are for.
_PLAIN_NAME = re.compile(r"(?!(?:my|your|some|example)[-_a-z]|(?:claude|codex|cursor|gemini|opencode|lsof)$)"
                         r"[a-z][a-z0-9]{2,}(?:[-_][a-z0-9]+)*")


@lru_cache(maxsize=4)  # asked for each command of a block
def _as_typed(text: str) -> tuple[list[str], bool]:
    """The lines of a block, and whether it shows a prompt."""
    lines = split_lines(text)
    return lines, any(map(prompt, lines))


def shown_below(step: Step, line: int) -> list[str]:
    """The output that the README shows for the command on that line, run or not."""
    until = min((n for n in step.line_map if n > line), default=None)
    lines, typed = _as_typed(step.block.text)
    below = takewhile(lambda text: not prompt(text) if typed else text.lstrip().startswith("#"),
                      islice(lines, line - step.block.start_line + 1, None))
    return [*below, *(text for n, text in step.expected if n > line and (until is None or n < until))]


def refuses(report: RunReport, refusal: Refusal, steps: list[Step]) -> None:
    """Take in that a program doesn't know what a line has it do: that can't work for anyone."""
    at, program = refusal.call.line, refusal.call.program
    for i, s, b in _not_done(report, steps):
        if b.status == COULDNT_VERIFY and s.block.start_line <= at <= s.block.end_line:
            has = f", only {refusal.has}" if refusal.has else ""
            report.blocks[i] = replace(
                b, status="fail", line=at, reason=REFUSED, evidence=CLEAR, evidence_reason=REFUSED,
                detail=f"line {at} can't work: {refusal.says()}{has}",
                command=_shown_at(s, at), skip_reason=None,
                output=f"(unrot didn't run this line, it only asked the parser of the installed {program})")
            report.only_installs = False


NO_FILE = "the project has no such file"


def repos_cloned(script: str) -> list[str]:
    """The names of the repositories that a script clones."""
    return _GIT_CLONE.findall(script)


def lacks_file(report: RunReport, steps: list[Step], lacks: Callable[[str, list[str]], str | None]) -> None:
    """Take in that a step is to run a file of the project which isn't in a new clone of it. Only where no
    earlier step may have had to make it."""
    for i, s, b in _not_done(report, steps):
        if (b.status == COULDNT_VERIFY and b.reason == UNCLEAR_ERROR and b.evidence == UNCLEAR and b.command
                and not s.files and (path := lacks(b.command, screen_lines(b.output or "")[-TAIL_LINES:]))):
            report.blocks[i] = replace(
                b, status="fail", reason="exit code", evidence=CLEAR, evidence_reason=NO_FILE,
                detail=f"exit {b.exit_code} at line {b.line}: the project has no `{path}`")
            report.only_installs = False


def wont_start(report: RunReport, start: Start, steps: list[Step], line: int | None,
               alone: bool = False, started: bool = False) -> None:
    """Take in that a program or a module of the project can't be loaded. It is a failure of the README
    `line` that has its reader run or import it, as that can't work for anyone. But a step that didn't
    work may have been to install what is missing, if this wasn't tried `alone`. `started`: as an app does it,
    and not only loaded."""
    users = _not_done(report, steps)
    sure = alone or not _left_to_install(users)
    for i, s, b in users if sure and line else []:
        if not s.block.start_line <= (line or 0) <= s.block.end_line:
            continue
        report.blocks[i] = replace(
            b, status="fail", line=line, reason=CANT_START, evidence=CLEAR,
            evidence_reason=REFUSED if start.refused else IMPORT.what,
            detail=f"line {line} can't work: {why_not(start)} "
                   f"({'unrot started it as the app would' if started else 'only the import was tried'})",
            command=_shown_at(s, line or 0),
            output=f"{b.output or ''}{start.error}\n", skip_reason=None)
        report.only_installs, report.wont_start = False, None
        return
    if start.program:
        report.wont_start = start


# "Building from source", "Source checkout" as a heading or a line above the block.
_FROM_SOURCE = re.compile(
    r"\bfrom (?:the )?(?:local )?source(?: code)?\b(?! (?:of|to|files?|dir\w*|repo\w*)\b)"
    r"|\bfrom an? (?:local |git |source )?(?:checkout|clone)\b"
    r"|\bsource (?:install(?:ation)?|checkout)\b|^\W*source build\b|源码(?:安装|构建)|从源码", re.IGNORECASE)
_GIT_CLONE = re.compile(
    r"\bgit clone\b(?:(?!\bgit clone\b)[^\n;&|])*?[/:]([\w.-]+?)(?:\.git)?/?(?=[\s;&|\"']|$)")


def _installs_published(step: Step, own: Collection[str]) -> bool:
    script = "\n".join(ln for ln in (step.script or "").split("\n") if "git+" not in ln)
    heads = " ".join(step.block.headings[1:])
    return not _FROM_SOURCE.search(heads) and any(installs(n, script) for n in own)


def _is_from_source(step: Step, own: Collection[str]) -> bool:
    """Whether the heading or the line above says that a block is for those
    who build the project themselves, and it doesn't get another project."""
    last = re.split(r"[.!?]\s+", (step.block.prose_before or "").strip())[-1]
    said = _FROM_SOURCE.search(last)
    says = said and "`" not in last[said.end():] or any(map(_FROM_SOURCE.search, step.block.headings[1:]))
    cloned = {package_name(name) for name in _GIT_CLONE.findall(step.block.text)}
    names = {package_name(n) for n in own}
    return bool(says) and not cloned - names and (
        bool(cloned) or not gets_only_others(step.block.text, names))


_KEY_NAME = re.compile(
    r"\b[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)*_(?:key|token|secret|credentials?|password)\b", re.IGNORECASE)


# What a README says of a key without its name. An address of its own repo speaks of no GitHub token.
_SPEAKS_OF_KEYS = re.compile(
    r"(?<![^\W_])(?:(?:api|access|secret|auth)[ _-]?(?:keys?|tokens?)|tokens?|credentials?|secrets?)\b"
    r"|\bpasswords?\b|\.env\b|\benvironment variables?\b|\benv vars?\b|\blog[ -]?in\b|\bsign[ -]?(?:in|up)\b"
    r"|\baccounts?\b|\bauthenticat\w+|\bkeys\b|密钥|令牌|环境变量|キー|トークン|키"
    # "Get a free key at ...", but not "a key feature" or "a key-value store".
    r"|\b(?:your|an?|the|this|free|own|personal) key\b(?!-| (?:features?|points?|parts?|ideas?|concepts?"
    r"|components?|differences?|benefits?|values?|pairs?|bindings?)\b)", re.IGNORECASE)
_REPO_ADDRESS = re.compile(r"(?:https?://|git@)(?:[\w-]+\.)*github(?:usercontent)?\.com[:/](?!settings)[^\s)\"'<>]*"
                           r"|https?://img\.shields\.io/[^\s)\"'<>]*", re.IGNORECASE)


def _unnamed_key(output: list[str], markdown: str, own: Collection[str] = ()) -> str | None:
    """The key that the error names ("DEMO_API_KEY"), if the README never speaks
    of its service, by the key's first word: then it leaves out a step. Every
    README has the project's own name (`own`), so that alone says nothing."""
    names = [name for line in output for name in _KEY_NAME.findall(line[:1000])]
    text = _REPO_ADDRESS.sub("", markdown).lower()

    def is_own(name: str) -> bool:
        return any(package_name(name).startswith(f"{package_name(o)}-") for o in own if o)

    def said(name: str) -> bool:
        if is_own(name):
            sets = filter(_KEY_NAME.fullmatch, re.findall(r"^[^\w\n]*(?:export )?(\w+)=", text, re.MULTILINE))
            # "Your token" may be this one, but not if the README calls it DEMO_TOKEN.
            return name.lower() in text or (
                _SPEAKS_OF_KEYS.search(text) is not None and not any(map(is_own, sets)))
        return name.split("_")[0].lower() in text

    return names[0] if names and not any(map(said, names)) else None


def _only_gets(command: str, tools: Collection[str]) -> bool:
    """Whether a command installs or downloads something, and has nothing to do with these programs."""
    parts = [words for c in install_commands(command) for words in c.parts]
    return bool(parts) and all(words[0] in ("cd", "mkdir", "git", "curl", "wget") or parse_install(words)
                               for words in parts) and not any(
        re.search(rf"(?<![\w.-]){re.escape(tool)}(?![\w-])", command) for tool in tools)


def _is_unnamed(step: Step, b: BlockReport, markdown: str) -> bool:
    """Whether a step for users needs a tool that the README says nothing
    about, though it isn't to blame for that, as they can do without."""
    tool = b.missing_tool or ""
    if (tool not in COMMON_TOOLS or b.for_contributors or left_to_reader(tool, markdown)
            or installs(tool, markdown)):
        return False
    line = _readme_line(step, b.line or b.start_line)
    return not pip_does_it_too(line, step.block.prose_before or "")


def _tools(step: Step) -> Iterator[tuple[str, int]]:
    """The programs a block runs, with their 1-based script lines."""
    for at, line in commands_by_line(split_lines(step.script or "")):
        for c in line:
            if c.words:
                yield c.name.rsplit("/", 1)[-1], at + 1


_MODULE = re.compile(r"(?:^|\s)-m ([A-Za-z]\w*)")


# "If you get an error that says x.h is missing, try:", right above a block
_FOR_AN_ERROR = re.compile(
    r"(?i)(?:^|\W)(?:if|when|in case) you (?:\w+ )?"
    r"(?:encounter|get|getting|see|run into|have|face|experience)\b(?! (?:no|fixed|solved)\b)"
    r"(?:[^.!?]|[.!?](?!\s)){0,80}\b(?:errors?|issues?|problems?|trouble)\b(?:[^.!?]|[.!?](?!\s)){0,200}\Z")


# "The SDK is proprietary, not on public PyPI: get it from its vendor"
_SOLD = re.compile(r"\bnot (?:available )?on (?:the )?public PyPI\b", re.IGNORECASE)


def _only_for(prose: str, output: str) -> str:
    """Which readers a step is for, by the text right above it, if not for all."""
    if _FOR_AN_ERROR.search(prose):
        return "got an error before"
    return "gets it elsewhere" if _SOLD.search(prose) and "No matching distribution found" in output else ""


def _runs_own(step: Step, b: BlockReport, own: Collection[str]) -> bool:
    """Whether a block runs a program of the project (`demo`), or stopped at one of its modules
    (`python -m demo.server`)."""
    stopped = _MODULE.findall(_failed_command(step, b)) if b.status in ("fail", COULDNT_VERIFY) else []
    return any(package_name(name) in own for name in (*(name for name, _ in _tools(step)), *stopped))


def _other_error_shown(step: Step, b: BlockReport, result: BlockResult) -> int | None:
    """The README line with the error that is shown below the command that failed, if the
    command printed another one."""
    if not result.exit_code or b.missing_tool is not None or b.line not in step.line_map:
        return None
    output, at_line = screen_lines(result.output), step.line_map.index(b.line)
    # An unclosed one ends below the script's last line.
    end = min(next((z for a, z in statements(step.script or "") if a <= at_line < z), at_line + 1),
              len(step.line_map))
    after = place_in(step, step.line_map[end]) if end < len(step.line_map) else step.block.end_line + 1
    shown = next(((at, text) for at, text in step.expected
                  if step.line_map[end - 1] < at < after and _AN_ERROR.search(text[:1000])), None)
    said = {" ".join(line.split()) for line in output}
    if shown is None or " ".join(shown[1].split()) in said or not any(
            _AN_ERROR.search(line[:1000]) for line in output[-TAIL_LINES:]):
        return None
    return shown[0]


def _not_as_shown(step: Step, result: BlockResult) -> list[str]:
    """The lines of output that may tell of an error, without those of a command that is to fail."""
    lines = screen_lines(result.output)
    if result.shown_exit is None:
        return lines
    shown = {normalize(text) for _, text in step.expected}
    return [line for line in lines if normalize(line) not in shown]


def _script_before(step: Step, b: BlockReport, result: BlockResult | None) -> str:
    """The commands of a block that worked before the one that didn't, or
    that unrot didn't run: none if an earlier line went wrong, too."""
    if result is None or result.earlier_error is not None or result.shell_exited:
        return ""
    if result.timed_out:  # a program that started and stays, after an install say: bash got that far
        before = command_at((step.script or "").split("\n"), result.at_line)[0] if (
            b.reason == STAYS and result.at_line) else 0
        return "\n".join((step.script or "").split("\n")[:before])
    if result.ok:
        return step.script or ""
    lines = (step.script or "").split("\n")
    failed = result.failed_line if result.server_error is None else (step.server_line or 0) + 1
    return "\n".join(lines[:command_at(lines, failed)[0]]) if failed else ""


def usage_note(report: RunReport) -> str | None:
    """What a `pass` leaves open when the README only installs things."""
    if not report.only_installs:
        return None
    which = "command that unrot could check" if any(
        b.status == COULDNT_VERIFY and not b.only_sets for b in report.blocks) else "command here"
    note = f"only the install was tested: no {which} does more with it than `--version` or `--help`"
    if (tried := report.imported) is None:
        return note
    if tried.error is None:
        return f"{note} (`import {tried.module}` works)"
    return f"{note}, and `import {tried.module}` fails: {tried.error}"


def _failed_command(step: Step, b: BlockReport) -> str:
    lines = (step.script or "").split("\n")
    at = step.line_map.index(b.line) + 1 if b.line in step.line_map else None
    return command_at(lines, at)[1]


_ASKED = re.compile(r"(?:unrecognized arguments:|[Nn]o such option:?|unknown option|unexpected argument)"
                    r" ['\"]?(--?[A-Za-z][\w-]*)")


# `pip install -r requirements.txt`, and then a program that is to come from there: more may belong in it.
_BRINGS_PROGRAMS = re.compile(r"(?:.*/)?(?:requirements[\w.-]*\.txt|environment[\w.-]*\.ya?ml)")
# What pip says of a package if it takes another version of it away.
_REPLACED = re.compile(r"^ +Found existing installation: ([\w.-]+) ", re.MULTILINE)


def _is_from(package: str, command: str, output: list[str]) -> bool:
    """Whether an error is of this package's program or module, by its name. `package`: as package_name()
    has it."""
    for c in commands_in(command):
        ran = c.args()[1:2] if c.name.startswith("python") and c.args()[:1] == ["-m"] else [c.name]
        if any(f"{package_name(name.partition('.')[0])}-".startswith(f"{package.removesuffix('-cli')}-")
               for name in ran):
            return True
    module = re.escape(package).replace(r"\-", "[-_.]")
    return re.search(rf"(?i)(?:\bfrom|\bmodule(?: named)?) '{module}['.]|/site-packages/{module}/",
                     "\n".join(output[-TAIL_LINES:])) is not None


def _not_from_files(step: Step, b: BlockReport, kind: Kind | None, result: BlockResult) -> bool:
    """Whether the error is a clear one about the README's own command, which no file that unrot
    wrote can cause: a package, an address, a program or an option that isn't there, or one it lacks."""
    command = _failed_command(step, b)
    text = "\n".join(screen_lines(result.output)[-TAIL_LINES:])
    code = any(f.name.endswith((".py", ".js", ".mjs", ".ts", ".rb")) for f in step.files)
    if kind is INSTALLED_IMPORT and not code and "import_module" not in text and (
            m := re.search(r"^ImportError: cannot import name '\w+' from '(\w+)", text, re.MULTILINE)):
        # Two packages that don't fit together: no settings change that, but they may name the one.
        return not any(re.search(rf"(?<![\w-]){m[1]}(?![\w-])", f.text) for f in step.files)
    if result.exit_code == 127 and b.missing_tool and any(
            c.name == b.missing_tool for c in commands_in(command)) and not any(
            b.missing_tool in f.text or f.name not in command and _BRINGS_PROGRAMS.fullmatch(f.name)
            for f in step.files):
        return True  # `demo db.json`: the shell has no `demo`, whatever is in the file
    if kind is INSTALLED_CLASH and (m := _NO_KEYWORD.search(text)) and not any(
            m[1] in f.text for f in step.files):
        return True  # its installed code calls another package's so
    if any(f.name in command for f in step.files):
        return False
    if kind is NOT_ON_PYPI:
        missing = re.findall(r"No matching distribution found for ([\w.-]+)", text)
        return any(name in command for name in missing)
    if kind in (LINK, NO_REPO):
        return re.search(r"\b(?:curl|wget|git clone|pip3? install)\s[^\n]*://"  # not the reader's own server
                         r"(?!localhost\b|127\.|0\.0\.0\.0)", command) is not None
    if kind in (TOOL, COMMAND, NO_COMMAND):
        return re.search(rf"(?<![\w./-]){re.escape(b.missing_tool or '')}(?![\w-])", command) is not None
    # A program among them may add options of its own (conftest.py).
    if code:
        return False
    if kind == NEEDS_OPTION:  # not one that a file sets, or defines for a task
        needed = {w.replace("-", "_") for line in re.findall(r"(?:are required:|Missing option)(.*)", text)
                  for w in re.findall(r"(?<![\w-])--?([A-Za-z][\w-]+)", line)}
        shown = "\n".join(f.text for f in step.files).replace("-", "_")
        return bool(needed) and not any(re.search(rf"(?i)(?<![^\W_]){w}(?![^\W_])", shown) for w in needed)
    return kind is NO_OPTION and any(
        option in command.replace("=", " ").split() for option in _ASKED.findall(text))


_NO_KEYWORD = re.compile(r"^TypeError: [\w.<>]+\(\) got an unexpected keyword argument '(\w+)'", re.MULTILINE)
# The last line that a command prints, if a file or folder that it was given isn't there. Not a program
# that it calls, a header or a library: "FileNotFoundError: ... 'sox'", "libGL.so.1: cannot open ...".
_NO_SUCH_FILE = re.compile(
    r"\S*python[\d.]*: can't open file '(?P<script>[^']+)': \[Errno 2\] No such file or directory"
    r"|ERROR: Could not open requirements file: \[Errno 2\] No such file or directory: '(?P<list>[^']+)'"
    r"|ERROR: file or directory not found: (?P<test>\S+)"
    r"|(?:\S+: line \d+|bash): (?:cd: )?(?P<bash>[\w.-]*/?[^\s:]+): No such file or directory"
    r"|(?:cat|cp|mv|ls|chmod|head|tail|source): (?:cannot \w+ )?['\u2018]?(?P<tool>[^\s:'\u2019]+)['\u2019]?"
    r": No such file or directory")


def _lacks_project_file(clone: Step, output: str) -> bool:
    """Whether a command ends with the error that a file of the project isn't there, after `clone`
    got unrot's copy of it: a path below the shell's folder, or in that copy."""
    lines = [line.strip() for line in screen_lines(output) if line.strip()
             and not line.startswith(("[notice]", "HINT: "))]
    if not lines or (m := _NO_SUCH_FILE.fullmatch(lines[-1])) is None:
        return False
    path = next(p for p in m.groups() if p is not None)
    if path.startswith("/"):
        folder = clone_folder(clone.script or "", f"{COPY}/x")
        return folder is not None and f"/{folder.rstrip('/').rpartition('/')[2]}/" in path
    return not path.startswith(("~", ".."))


def in_readers_folder(step: Step, b: BlockReport, kind: Kind | None, result: BlockResult,
                      markdown: str = "") -> bool:
    """Whether a command failed after `cd your-project`, which went to an empty folder, in a
    way that the reader's own code could make a difference to."""
    if step.readers_folder is None or (
            b.line is not None and place_in(step, b.line) < place_in(step, step.readers_folder[0])):
        return False
    if kind is CRASH and not re.search(r"^NameError: ", result.output, re.MULTILINE):
        return True  # a loop over no files, or settings that aren't there
    if kind in (INSTALLED_IMPORT, INSTALLED_CLASH, CRASH) and "import_module" not in result.output:
        lacks = re.search(r"^ModuleNotFoundError: No module named '(\w+)", result.output, re.MULTILINE)
        # The installed program's own, wherever it runs, but not "Checks your Django project".
        return lacks is not None and re.search(rf"\b{lacks[1]}\b", markdown, re.IGNORECASE) is not None
    return kind == NEEDS_OPTION or not _not_from_files(step, b, kind, result)


def _command_shown(step: Step, b: BlockReport) -> str | None:
    """The command that failed, on one line. bash can name any line of one
    that has several: of a JSON text in quotes, say, or of a loop."""
    if b.status != "fail" and b.reason not in (UNCLEAR_ERROR, "exit code") or b.line not in step.line_map:
        return None
    script, at = step.script or "", step.line_map.index(b.line)
    start, end = next(((a, z) for a, z in statements(script) if a <= at < z), (at, at + 1))
    lines = re.sub(r"\\\n", " ", "\n".join(script.split("\n")[start:end])).strip().split("\n")
    return " ".join([*lines[0].split(), *(["..."] if len(lines) > 1 else [])]) or None


def _beside(step: Step, readme: list[str]) -> str:
    """Without this in front, a comment above the block ends the list or the quote that the block is in, and
    Markdown then reads the block, and maybe the next ones, as something else."""
    at = opens(step.block, readme)
    m = re.match(r"[ \t>]*", readme[at - 1]) if 0 < at <= len(readme) else None
    if m is None or not step.block.indented or ">" in m[0]:
        return m[0] if m else ""
    # What makes it code is 4 more spaces, and the rest is its own.
    own = len(step.block.text) - len(step.block.text.lstrip(" "))
    return m[0][:max(0, len(m[0]) - own - 4)] if "\t" not in m[0] else ""


def _installs(step: Step, b: BlockReport) -> bool:
    return is_installer(_failed_command(step, b))


# "# For contributors", "# or, from a development checkout": a label inside a block.
_COMMENT = re.compile(r"(?<!\S)#.*")
_DEV_COMMENT = re.compile(
    r"\s*#+\s*(?:or,? )?(?:for |(?:from|in) an? )?(?:dev(?:elopment|elopers?)?|contribut\w+)\b"
    r"(?! (?:versions?|servers?|mode|builds?|on|previews?)\b)(?![^\n]*\brequired\b)", re.IGNORECASE)


# `-e "demo/[dev]"`, `./demo`: their checkout.
_A_FOLDER = re.compile(r"(?<!\S)(?:(?:-e|--editable)[ =]+|[\"']?\.{1,2}/)\S+")


def _more_commands(step: Step, at: int) -> bool:
    """Whether a block goes on after the paragraph that this script line is
    in: with something for users, for all we know."""
    rest = (step.script or "").split("\n")[at:]
    end = next((i for i, line in enumerate(rest) if not line.strip()), len(rest))
    return any(line.strip() and not line.lstrip().startswith("#") for line in rest[end:])


def _under_dev_comment(above: str) -> bool:
    """Whether the commands right above, up to an empty line, start with a
    comment that says they are for people who work on the project."""
    for line in reversed(above.split("\n")):
        if not line.strip():
            return False
        if line.lstrip().startswith("#"):
            return _DEV_COMMENT.match(line) is not None
    return False


def _clear_kind(step: Step, b: BlockReport, result: BlockResult, markdown: str,
                own: Collection[str], folders: Mapping[str, Collection[str]] | None = None,
                for_users: bool = True, ran: str = "") -> Kind | None:
    """What the error of a failed block shows is wrong with the README, if
    it does. An earlier line that went wrong, a time limit, or (if `for_users`)
    a section for contributors leaves it open."""
    command = _failed_command(step, b)
    if result.timed_out and not _never_got_going(screen_lines(result.output)):
        return None
    if result.shell_exited or b.diff is not None:
        return None
    at = step.line_map.index(b.line) if b.line in step.line_map else None
    above = "\n".join((step.script or "").split("\n")[:at])
    if (for_users and (b.for_contributors or _under_dev_comment(above))
            and not any(installs(name, _A_FOLDER.sub("", command)) for name in own)):
        return None  # the published package is for users, wherever the README puts it
    if b.missing_tool is not None and not is_apart(
            b.missing_tool, markdown, f"{ran}\n{above}", {*own, *result.own_packages, *result.own_commands}):
        if misnames(b.missing_tool, result.own_commands):
            return COMMAND
        if misspells(b.missing_tool, result.own_commands) and not told_to_have(b.missing_tool, markdown):
            return MISSPELT
    if (b.missing_tool is not None and b.missing_tool not in result.own_commands
            and package_name(b.missing_tool) in map(package_name, result.own_packages)
            and not left_to_reader(b.missing_tool, markdown)
            and not comes_otherwise(
                b.missing_tool, above if pip_installs(b.missing_tool, above) else markdown, ran)):
        return NO_COMMAND
    if (b.missing_tool is not None and not result.own_commands and package_name(b.missing_tool) in own
            and not_activated(b.missing_tool, markdown, f"{ran}\n{above}")):
        return NOT_ACTIVATED
    if b.missing_tool is not None:
        return None  # one that the README doesn't say how to get: a note is enough
    lead_in = "\n".join([*b.headings[-1:], step.block.prose_before or ""])
    kind = clear_error(screen_lines(result.output), command, above, markdown, own, lead_in, ran,
                       step.block.start_line)
    if kind in (SCRIPT, EXTRA) and is_in_named_folder(
            screen_lines(result.output), step.block.prose_before or "", "".join(b.headings[-1:]), above,
            folders or {}):
        return None  # "In `web`:"
    if result.shorthand:
        return None  # `demo start/stop`: the reader takes one of the two
    if result.on_index and kind in (NOT_ON_PYPI, PACKAGE, BUILD):
        return None  # PyPI was down for a moment, or the command looks somewhere else
    if kind is BUILD and _BUILD_NEEDS.search("\n".join(split_lines(markdown)[step.block.end_line:])):
        return None  # said too late, but said
    if kind is NO_REPO and not result.asks_login:
        return None  # only seen once
    if kind is LINK and result.asks_login:
        return None  # a file of a private repository, or of one that isn't public yet
    if kind in (NEEDS_OPTION, NEEDS_ARGUMENT) and _USAGE_OPTION.search(
            _readme_line(step, b.line or b.start_line)):
        return None  # `demo tidy [--all]` only says what there is, not all that it needs
    if kind is FLAG and not runs_only(command, {*own, *result.own_commands}):
        return None  # of a program whose version is the reader's, or the machine's
    if kind is CUT and not _starts_with_option(step, b):
        return None
    if kind is IMPORT and (m := _TOOL_AS_MODULE.search(result.output)) and m[1] in COMMON_TOOLS and (
            pip_works(markdown, own)):
        return None  # `python -m pipx install x`: as for `pipx` itself
    if result.timed_out and kind not in (INSTALLED_IMPORT, INSTALLED_CLASH, AT_IMPORT, NEVER_STARTS):
        return None
    return kind if result.earlier_error is None or kind is WRONG_FOLDER else None


def _ends_in_crash(lines: list[str]) -> bool:
    """Whether the last thing in the output is Python's traceback."""
    lines = [line for line in lines if line.strip()]
    at = next((n for n in reversed(range(len(lines))) if lines[n].startswith("Traceback (most recent")), None)
    # Below it the frames are indented; the exception is not.
    return at is not None and sum(bool(line[:1].strip()) for line in lines[at + 1:]) == 1 and (
        bool(lines[-1][:1].strip()))


def _never_got_going(lines: list[str]) -> bool:
    """Whether a program that didn't end has done nothing but crash: a server that waits for its code to
    change, say. Not one that says what it does, and then logs what a part of it lacks."""
    lines = [line for line in lines if line.strip()]
    at = next((n for n, line in enumerate(lines) if line.startswith("Traceback (most recent")), 0)
    return _ends_in_crash(lines) and (
        at > 0 and re.match(r"Process SpawnProcess-\d+:$", lines[at - 1]) is not None  # a reloader's
        or at > 0 and all((said := line.partition(": ")[2]) and said in lines[-1] for line in lines[:at]))


# `sudo apt install cmake libdemo-dev`
_BUILD_NEEDS = re.compile(
    r"^[ \t$>]*(?:(?:sudo )?apt(?:-get)?(?: -\S+)* update *(?:&&|;) *)?"
    r"(?:sudo )?apt(?:-get)?(?: -\S+)* install\b"
    r"[^\n#]{0,500}[ \t](?:build-essential|cmake|pkg-config|lib[\w.+-]*-dev)(?=\s|$)",
    re.MULTILINE)


def place_in(step: Step, line: int) -> int:
    """The line of the step's own block for a README line that ran in it: of a later block's
    (Step.brought), that of the command it stood in for. To tell what is above and below it."""
    return next((here for here, number, _ in step.brought if number == line), line)


def _lines_at(step: Step, line: int) -> tuple[list[str], int]:
    """The lines of the step's block, and which of them (from 0) is this README line. One of a
    later block's that ran here is put in place of the command it stood in for."""
    lines, start = split_lines(step.block.text), step.block.start_line
    if (here := place_in(step, line)) == line:
        return lines, max(line - start, 0)
    ran = [(number, text) for at, number, text in step.brought if at == here]
    lines[here - start:here - start + 1] = [text for _, text in ran]
    return lines, here - start + [number for number, _ in ran].index(line)


def _readme_line(step: Step, line: int) -> str:
    """The text of a README line that a step ran, or was to run."""
    lines, at = _lines_at(step, line)
    return lines[at] if at < len(lines) else ""


def _shown_at(step: Step, line: int) -> str:
    """The command on that README line."""
    text = _readme_line(step, line)
    shown = prompt(text)
    return " ".join((text if shown is None else shown["cmd"]).split())


def _starts_with_option(step: Step, b: BlockReport) -> bool:
    """Whether the README line that failed is the rest of the one above,
    where a backslash is missing, and not another shell's way to go on."""
    lines = split_lines(step.block.text)
    at = (b.line or b.start_line) - step.block.start_line
    return 0 < at < len(lines) and re.match(r"\s*--?[A-Za-z]", lines[at]) is not None and not (
        lines[at - 1].rstrip().endswith(("`", "^")))


def _cut_below(step: Step, b: BlockReport) -> bool:
    """Whether the README line right after the command that failed starts with
    an option, so that a backslash is missing: what it lacks isn't all that
    is wrong."""
    lines = split_lines(step.block.text)
    at = (b.line or b.start_line) - step.block.start_line
    if not 0 <= at < len(lines):
        return False
    after = next((i for i in range(at, len(lines)) if not lines[i].rstrip().endswith("\\")), len(lines)) + 1
    return after < len(lines) and re.match(r"\s*--?[A-Za-z]", lines[after]) is not None and not (
        lines[after - 1].rstrip().endswith(("`", "^")))


_BROKEN_OFF = re.compile(r"[^#\n]*[^\s#\\]\s+\\[ \t]+(?:#.*)?$")


def _broken_off(step: Step) -> int | None:
    """The README line of a command that is meant to go on with an option in
    the next one, but whose backslash has a space or a comment after it."""
    text, prose = step.block.text, step.block.prose_before or ""
    if "<<" in text or _USAGE_OPTION.search(text) or _SHOWS_MISTAKE.search(prose):
        return None
    lines = split_lines(text)
    quote = ""  # that is open, over lines
    for i, (line, after) in enumerate(zip(lines, lines[1:], strict=False)):
        number = step.block.start_line + i
        for c in line if quote else line.split(" #", 1)[0]:
            if c in ("'", '"') and quote in ("", c):
                quote = "" if quote else c
        if (not quote and (number in step.line_map or not step.line_map) and _BROKEN_OFF.match(line[:1000])
                and re.match(r"\s*--?[A-Za-z]", after)):
            return None if _under_dev_comment("\n".join(lines[:i])) else number
    return None


_USAGE_OPTION = re.compile(r"\s\[-")
_SHOWS_MISTAKE = re.compile(r"\b(?:wrong|incorrect|mistake|don't|do not|avoid|won't)\b", re.IGNORECASE)


_TOOL_AS_MODULE = re.compile(r"^(?:\S*/)?python[\d.]*: No module named ([\w-]+)\r*$", re.MULTILINE)


# Whole systems for Python versions and packages, which the reader has or not.
_BRINGS_ITS_OWN = {"conda", "mamba", "micromamba", "nix", "nix-shell", "pyenv", "brew"}
# What does nothing without an account of the reader's, so they have it, or know where to get it.
_WITH_AN_ACCOUNT = {"aws", "az", "gcloud", "gh"}


# pipx from apt has Ubuntu's own Python, whichever one the README's other steps run with.
_BY_PIPX = re.compile(r"\s*(?:sudo )?pipx install (?!.*--python\b)")
_UBUNTUS_PYTHON = 12


def _other_python(kind: Kind | None, result: BlockResult) -> bool:
    """Whether another Python version could be all that a failure needs."""
    if kind is OLD_PYTHON:
        return True
    if kind in (PACKAGE, NOT_ON_PYPI, BUILD, CONFLICT):
        return not not_pythons(screen_lines(result.output))
    return needs_python(screen_lines(result.output))


def _may_need_python(kind: Kind | None, b: BlockReport, result: BlockResult) -> bool:
    """Whether a failure could come from running with another Python than the README's: not
    a dead link, a missing tool or what never ended."""
    if kind in (PACKAGE, NOT_ON_PYPI, BUILD, CONFLICT):
        return _other_python(kind, result)
    if kind is None:
        return b.missing_tool is None and b.reason != "timed out"
    return kind.causes >= OLD_PYTHON.causes


def _undone(step: Step, b: BlockReport) -> str:
    """The commands of a block from the one that couldn't be verified on: none
    if they all ran, and only printed something else. In `a && \\` over
    several lines bash names the last one, whichever part failed."""
    if b.diff is not None:
        return ""
    lines, at = _lines_at(step, b.line or b.start_line)
    lines = [_PROMPT.sub(r"\1", line) for line in lines]
    first, command = command_at(lines, at + 1)
    if b.missing_tool and b.exit_code == 127 and command == lines[first]:
        # `demo make x.html && open x.html`: that file is there.
        return "\n".join([after_and(command, b.missing_tool), *lines[first + 1:]])
    return "\n".join(lines[first:])


# The shell's, Python's, Node's and make's words for a script, a folder to enter or a target.
# What gets a folder or a setting ready, or shows a text, and runs nothing of the project.
_PREPARES = frozenset({"cd", "pushd", "popd", "pwd", "ls", "mkdir", "touch", "echo", "cat", "export",
                       "git clone", "git checkout", "git submodule"})


def only_prepared(r: RunReport, steps: list[Step]) -> list[str]:
    """A note if a README "passes" though no step tried the project: all that ran is `git clone`, say."""
    worked = {b.index for b in r.blocks if b.status == "pass"}
    ran = [f"git {c.args()[0]}" if c.name == "git" and c.args() else c.name for s in steps
           if s.block.index in worked for c in commands_in(s.script or "") if c.words]
    if r.verdict not in ("pass", WORKS_SO_FAR) or not ran or not _PREPARES.issuperset(ran):
        return []
    names = [f"`{name}`" for name in dict.fromkeys(ran)]
    return [f"all that ran is {' and '.join([', '.join(names[:-1])] * (len(names) > 1) + names[-1:])}: "
            "whether the project itself works wasn't tried"]


_NOTHING_TO_RUN = re.compile(
    r"^(?:\S*(?:bash|\.sh): (?:line \d+: )?(?:cd: )?[^\s:]+: No such file or directory"
    r"|(?:\S*/)?python[\d.]*: can't open file '.*|Error: Cannot find module '/.*"
    # Not "..., needed by 'run'": that is a file, like the `.env` that the key goes into.
    r"|make: \*\*\* No rule to make target [^,\n]*)$", re.MULTILINE)


def _nothing_to_run(result: BlockResult) -> bool:
    """Whether what a command should run or enter isn't there: no key that
    the reader was to set brings that."""
    return _NOTHING_TO_RUN.search("\n".join(screen_lines(result.output)[-TAIL_LINES:])) is not None


def _may_want_a_key(step: Step, b: BlockReport, result: BlockResult | None) -> bool:
    """Whether a command that worked may only have warned that it has no key, and
    made nothing: `demo new app`, then `cd app`, in one line too. An install needs none."""
    failed = [c for _, line in commands_by_line(split_lines(_failed_command(step, b))) for c in line]
    before = "\n".join(" ".join([c.name, *c.args()]) for c in failed[:-1]) if b.status == "fail" else ""
    return any(does_something(script) and not only_installs([script])
               for script in (_script_before(step, b, result), before))


def _only_sets(script: str) -> bool:
    """Whether these commands only set variables, for this shell or, with
    `echo ... >> ~/.bashrc`, for the next ones."""
    commands = [c for _, line in commands_by_line(split_lines(_PROMPT.sub(r"\1", script))) for c in line]
    return bool(commands) and all(
        not c.words or c.name == "export"
        or c.name in ("source", ".") and len(c.words) == 2 and _STARTUP.search(c.words[1].text)
        or c.name == "echo" and c.writes and all(map(_STARTUP.search, c.writes))
        for c in commands)


_PROMPT = re.compile(r"^(?:\s*[$%>] |(\s*))", re.MULTILINE)  # \1 is what stays: not from each blank line on
_STARTUP = re.compile(r"/\.(?:(?:bash|zsh)rc|zshenv|(?:bash_|z)?profile)$")


def did_nothing(step: Step, b: BlockReport) -> bool:
    """Whether a block failed at its very first command, which isn't there."""
    lines = (step.script or "").split("\n")
    first = next((i for i, ln in enumerate(lines) if ln.strip() and not ln.lstrip().startswith("#")), 0)
    return b.line is not None and place_in(step, b.line) <= place_in(step, step.readme_line(first + 1))


def _misspelt(path: str, step: Step) -> bool:
    """Whether the repo has a file whose name is one typo away from this one."""
    return path.rpartition("/")[2] in step.misspelt


def _scripts_before(step: Step, b: BlockReport, steps: list[Step]) -> str:
    """The README's commands above the one that failed."""
    lines, at = _lines_at(step, b.line or b.start_line)
    at = command_at(lines, at + 1)[0]
    earlier = [s.script or "" for s in steps if s.block.start_line < step.block.start_line]
    return "\n".join([*earlier, *lines[:at]])


def text_before(step: Step, steps: list[Step], markdown: str) -> str:
    """The README above a block's first content line."""
    if markdown:
        return "\n".join(re.split(r"\r\n?|\n", markdown)[:step.block.start_line - 1])
    earlier = [s.block for s in steps if s.block.start_line < step.block.start_line]
    return "\n".join([*(f"{b.prose_before or ''}\n{b.text}" for b in earlier), step.block.prose_before or ""])


def own_installed_later(step: Step, markdown: str, own: Collection[str]) -> Collection[str]:
    """`own`, the names of the repo's package, if the README installs one of
    them below this block: many start by showing what the tool does. Only
    for the README's own tool: another one that is installed too late is a
    step in the wrong place."""
    after = "\n".join(re.split(r"\r\n?|\n", markdown)[step.block.end_line:])
    return own if any(installs(name, after) for name in own) or installs_repo(after) else ()


_INSTALLS_PACKAGES = re.compile(r"\b(?:pip3?|pipx|uv(?: tool)?|conda|poetry|pdm) (?:install|add)\b")


_RUNS_IN = re.compile(r"\s*(?:\w+=\S+ )*(poetry|pdm|pipenv|uv) run\b")


def _in_empty_project(command: str, steps: list[Step]) -> bool:
    """`poetry run demo`, where unrot left out the `poetry add demo` that
    fills its environment, because the README has another way, too."""
    if not (m := _RUNS_IN.match(command)) or " --with" in command:
        return False
    fills = re.compile(rf"\b{m[1]} (?:add|install|sync)\b")
    if any(fills.search(s.script or "") for s in steps):
        return False
    return any((s.skip_reason or "").startswith(OTHER_WAY) and fills.search(s.block.text)
               or s.left_out and fills.search(s.block.text) for s in steps)


def _repo_installed_later(b: BlockReport, markdown: str, own: Collection[str]) -> bool:
    """Whether the README sets up the repo or its package only below the line
    that failed: `python main.py` under "Usage", then `uv sync`."""
    lines = re.split(r"\r\n?|\n", markdown)
    above, below = ("\n".join(part) for part in (lines[:b.line or b.start_line], lines[b.end_line:]))
    sets_up = sets_up_repo(below) or any(installs(name, below) for name in own)
    return sets_up and not (sets_up_repo(above) or _INSTALLS_PACKAGES.search(above))


# What a command that ran too early would have made isn't there.
_NOT_THERE = re.compile(
    r"no such file|not found|cannot find|can(?:'|no)t open|does(?:n't| not) exist|\bENOENT\b", re.IGNORECASE)
_STOPS_ONE = re.compile(r"(?:^[^\S\n]*|(?:[;&|]|\bsudo )\s*)(?:pkill|killall|kill|fuser -k)\s", re.MULTILINE)


# -- the terminal tables ------------------------------------------------------


# For people, what `reason` calls by one of its fixed words (docs/design.md, 3.5).
_IN_WORDS = {
    PLACEHOLDER: "has a blank for the reader to fill in",
    SECRET: "needs an API key or password",
    GPU: "needs a GPU",
    DOCKER: "needs Docker, which unrot's container doesn't have",
    YOUR_FILE: "needs a file of the reader's own",
    OTHER_OS: "for another system",
    OTHER_SHELL: "for another shell than bash",
    SSH_KEY: "needs an SSH key",
    DISPLAY: "needs a screen",
    PROMPT: "asks a question or needs a terminal",
    RATE_LIMIT: "hit a download limit",
    ROOT: "needs to run as root",
    SYSTEMD: "needs systemd",
    PRODUCT: "needs another program",
    YOUR_COPY: "may come from your copy",
    PYTHON_VERSION: "needs another Python version",
    NODE_VERSION: "may need a newer Node.js",
    NETWORK: "no network, or the server is down",
    NO_BUILD: "has no build for this machine",
    UNCLEAR_ERROR: "failed, but the cause isn't clear",
    f"directive: skip ({BY_HAND})": "left out by --skip-line or --stop-line",
    "directive: skip": "skipped by an unrot comment",
    "directive: run": "run by an unrot comment",
    "directive: background": "server, by an unrot comment",
    UNKNOWN_COMMENT: "unknown unrot comment",
    USAGE: "shows how to call a command, not one to type",
    "no language tag, not commands": "has no language label and doesn't look like commands",
    "no prompts, not commands": "has no $ prompts and doesn't look like commands",
    "indented block, not commands": "indented text that doesn't look like commands",
}


_SHELL_ONLY = "unrot runs shell commands: a code block marked sh, bash or console, or not marked at all."
_LINUX_ONLY = "unrot runs commands on Linux, and took this README's to be for another system."


def is_readme(file: Path | str) -> bool:
    return PurePath(file).name.lower() in ("readme.md", "readme.markdown")


_THE_README = re.compile(r"\b([Tt]he|this) README\b(?!\.\w)")


def about(file: Path | str, text: str) -> str:
    """unrot's own words about the README, for the file that was run: with its
    name, if that is another one."""
    if is_readme(file):
        return text
    name = short(PurePath(file).name, 80)
    return _THE_README.sub(lambda m: name, text)


_IN_A_ROW = re.compile(r"\bthe README(?= doesn't (?:install|mention|say)\b|'s own (?:environment\b|`timeout`)"
                       r"| shows another error in line \d| installs only further down: | names \()"
                       r"|(?<=, as )the README(?= shows\b)")


def about_row(file: Path | str, text: str) -> str:
    """The same for a block's row, which can quote a program or the README: only unrot's own phrases."""
    return _IN_A_ROW.sub(lambda m: about(file, m[0]), text)


def nothing_checked(report: RunReport) -> str:
    """For a README of which no block ran: why, if it's one thing."""
    return "Nothing was checked: no block could be run." + about(report.readme, _only_other_languages(
        b.skip_reason for b in report.blocks))


def _only_other_languages(skipped: Iterable[str | None]) -> str:
    reasons = [r or "" for r in skipped]
    other_os = [r for r in reasons if r.partition(" (")[0] == OTHER_OS]
    if not all(r.startswith("not shell") or r.endswith("not commands") for r in reasons if r not in other_os):
        return ""
    return f" {_LINUX_ONLY if other_os else _SHELL_ONLY}"


_FOR_ANOTHER = re.compile(r"[^:()]* is (?:only there )?for (?:another kind of processor|macOS|Windows)\b")


def in_words(reason: str) -> str:
    """`secret (exit 1 at line 9)` as `needs an API key or password (exit 1 at line 9)`."""
    if (said := reason.removeprefix(f"{NO_BUILD}: ")) != reason and _FOR_ANOTHER.match(said):
        return said  # there may well be one for this machine
    for word, meaning in _IN_WORDS.items():
        if m := re.match(rf"{re.escape(word)}, as (line \d+) does", reason):
            return f"needs {m[1]} to work first, which {meaning}{reason[m.end():]}"
        if reason == word or reason.startswith((f"{word} (", f"{word}: ", f"{word}, ")):
            return meaning + reason.removeprefix(word)
        if reason.startswith(f"{word} at line "):
            return f"{meaning} ({reason.removeprefix(f'{word} at ')})"
    return reason.replace(f"left out ({OTHER_OS})", f"left out ({_IN_WORDS[OTHER_OS]})")


# bash names the file that unrot put the block in, and the line in that file.
_BLOCK_FILE = re.compile(rf"^{re.escape(BLOCK_DIR)}/block_\w+\.sh: (?:line \d+: )?")


def shown_output(output: str) -> list[str]:
    """What the commands printed, as a reader's own terminal would show it."""
    return [_BLOCK_FILE.sub("bash: ", line) for line in screen_lines(output)]


_ONLY_BLOCKS = "unrot doesn't run commands that are inside a sentence."
MANY = 5  # rows that say the same


def _grouped(rows: list[tuple[str, str, str, str]]) -> list[tuple[str, str, str, str]]:
    """One row for many blocks in a row that don't run for the same reason: a
    README about another language can have hundreds."""
    grouped = []
    for (_, status, _), same in groupby(rows, key=lambda row: row[1:]):
        alike = list(same)
        if status in (SKIP, "skipped", "not reached") and len(alike) >= MANY:
            block, lang, status, detail = alike[0]
            alike = [(block, lang, status, f"{detail}; the same for the next {len(alike) - 1} blocks")]
        grouped += alike
    return grouped


_ONLY_WHERE = re.compile(r" \(exit \d+ at line \d+\)(\)?)$")
FEW = 3  # rows that wait for the same step
MOST_LINES = 30


def same_for(report: RunReport) -> dict[int, str]:
    """What to add to the row of the first of many blocks that wait for the same step, by index, and ""
    for the others, which need no row then: nobody can do anything about them before that step works."""
    waiting: dict[str, list[BlockReport]] = {}
    for b in report.blocks:
        if b.status == COULDNT_VERIFY and b.waits_for is not None and _ONLY_WHERE.search(
                detail := table_detail(b)):
            waiting.setdefault(_ONLY_WHERE.sub(r"\1", detail), []).append(b)
    found: dict[int, str] = {}
    for first, *others in waiting.values():
        if len(others) + 1 >= FEW:
            more = f" and {len(others) - MOST_LINES} more" if len(others) > MOST_LINES else ""
            found |= dict.fromkeys((b.index for b in others), "")
            found[first.index] = (f"; the same for {len(others)} more blocks, at "
                                  f"{_lines(others[:MOST_LINES])}{more}")
    return found


def _print_rows(header: tuple[str, str, str, str], rows: list[tuple[str, str, str, str]]) -> None:
    rows = [r for r in _grouped(rows) if r[2]]
    # One endless language name would pad every row of the table.
    rows = [(r[0], r[1] if len(r[1]) <= 40 else r[1][:37] + "...", r[2], r[3]) for r in rows]
    widths = [max(len(r[i]) for r in [header, *rows]) for i in range(3)]
    for row in [header, *rows]:
        print(f"{row[0]:<{widths[0]}}  {row[1]:<{widths[1]}}  {row[2]:<{widths[2]}}  {row[3]}")


def print_plan(readme: Path | str, steps: list[Step], start_in_repo: bool, more: Iterable[str] = ()) -> None:
    """`unrot plan`: every block, what would happen to it, and why. `more`: notes to add."""
    rel = clean(str(readme))
    if not steps:
        print(_quote(f"{rel} has no code blocks, so there is nothing to check. {_ONLY_BLOCKS}"))
        for note in more:
            print(f"Note: {clean(note)}")
        return
    _print_rows(("BLOCK", "LANG", "ACTION", "REASON"), [
        (_quote(f"{rel}:{s.block.start_line}"), clean(language(s.block.info) or "-"), s.action,
         about_row(rel, clean(in_words(s.reason)))
         + (", runs up to there" if s.unverified and s.script else ""))
        for s in steps])
    counts = {a: sum(s.action == a for s in steps) for a in (RUN, BACKGROUND, COULDNT_VERIFY, SKIP)}
    print()
    print(", ".join(f"{n} {a}" for a, n in counts.items() if n))
    if any(s.script is not None for s in steps):
        print("The commands start in the project's folder." if start_in_repo
              else about(rel, "The commands start in the home folder, because the README clones the project "
                              "itself."))
    else:
        print("No block would run." + about(rel, _only_other_languages(s.skip_reason for s in steps)))
    for note in [*notes(steps), *more]:
        print(f"Note: {clean(about(rel, note))}")


def all_notes(report: RunReport) -> list[str]:
    note = usage_note(report)
    aside = report.set_aside if report.steps_work else []
    left = report.not_checked if report.steps_work else []
    keys = [b for b in aside if b.only_sets]
    ours = [b for b in aside if not b.only_sets]
    return [about(report.readme, text) for text in (
        *_broken_notes(report), *_blank_notes(report), *report.notes,
        *([f"left for the reader to check: {_with_reasons(left)}"] if left else []),
        *([f"not verified, but only for contributors: {_lines(ours)}"] if ours else []),
        *([f"not verified, but only sets a value of the reader's own: {_lines(keys)}"] if keys else []),
        *([note] if note else []))]


_NO_FILE = re.compile(r"No such file or directory|\b(?:file|directory) ?not ?found|\bENOENT\b"
                      r"|\bdoes(?: not|n't) exist|Cannot find module '\.", re.IGNORECASE)
# A tool or a library, not what an earlier step makes.
_NO_TOOL = re.compile(r"\bfatal error: |\blinker\b|^(?:/usr/bin/)?env: |^g?make(?:\[\d+\])?: ")


def _blank_notes(report: RunReport) -> list[str]:
    """Which steps may have failed only for a blank: for the README's owner, who can fill it in. Not
    those that just come after it: what a step can't find is a file, or the error speaks of the blank."""
    if report.target is not None and report.target.kind != "local":
        return []
    notes = []
    for b in report.blocks:
        waiting = [w for w in report.blocks if b.reason == PLACEHOLDER and not b.exit_code
                   and w.index > b.index and w.status == COULDNT_VERIFY and not w.for_contributors
                   and w.waits_for in (b.line, b.start_line) and (
                       w.reason == PLACEHOLDER or w.missing_tool is None
                       and _NO_FILE.search(says := says_most(w)) and not _NO_TOOL.search(says))]
        if waiting:
            notes.append(f"{_lines(waiting)} may have failed only because line {b.line} has a blank. If "
                         "an example that works for everyone fits there (never a key or a password), unrot "
                         "can tell")
    return notes


def _broken_notes(report: RunReport) -> list[str]:
    notes = [f"line {line} shows another install command, which didn't run and can't work: {why}"
             for line, why in report.broken_ways if why]
    if it := report.wont_start:
        says = why_not(it) if it.refused else f"it needs {what_it_needs(it)}"
        notes.append(f"the README names the program `{it.program}`, which no step ran, and it can't start: "
                     f"{says}")
    return notes


BROKEN_BESIDE = "What ran here works, but something else that the README shows can't"


def _lines(blocks: list[BlockReport]) -> str:
    return f"line{'s' * (len(blocks) > 1)} {', '.join(str(b.line or b.start_line) for b in blocks)}"


def _with_reasons(blocks: list[BlockReport]) -> str:
    """What wasn't checked: the rest of the block, too, as the shell stopped there."""
    lines: dict[str, list[str]] = {}
    for b in blocks:
        at = b.line or b.start_line
        lines.setdefault(in_words(b.reason or ""), []).append(
            f"{at}-{b.end_line}" if b.end_line > at else f"{at}")
    return ", ".join(f"line{'s' * (len(at) > 1 or '-' in at[0])} {', '.join(at)} ({why})"
                     for why, at in lines.items())


def why(b: BlockReport) -> str:
    """What went wrong in a block, in words."""
    # For these, the detail says it already.
    said = b.reason in ("assumes a tool", CANT_START, REFUSED, NO_PACKAGE, NEVER_WORKS) or (
        b.evidence_reason in (COMMAND.what, CUT.what))
    return in_words(b.detail) + (f": {b.evidence_reason}" if b.evidence == CLEAR and not said else "")


def table_detail(b: BlockReport) -> str:
    left_out = "".join(f", {lines} left out ({in_words(why)})" for lines, why in in_a_row(b.left_out))
    rest = b.supplied
    did = "" if rest is None else ("the rest of the block passes" if rest.status == "pass"
                                   else f"{rest.status}: {in_words(rest.detail)}")
    *first, last = [str(b.missing_tool), *b.also_supplied]
    tools = f"{', '.join(first)} and {last}" if first else last
    by = "installed" if install_command(first[0] if first else last) else "put on the PATH"
    with_it = {NEW_TERMINAL: "in a new terminal", NEEDS_VENV: "in one"}.get(
        b.reason or "", f"with {tools} {by} by unrot")
    then = f"; {with_it}, {did}" if did else ""
    # It ends where the plan said so, and got there.
    if b.status == COULDNT_VERIFY and b.exit_code == 0 and b.detail == f"{b.reason} at line {b.line}":
        then = f", the lines above it pass{then}"
    return f"{why(b)}{f' ({IN_PROSE})' if b.in_prose else ''}{then}{left_out}"


def _unclear(report: RunReport) -> list[BlockReport]:
    """The steps that went wrong, and nobody knows through whose fault."""
    return [b for b in report.blocks if b.evidence == UNCLEAR and (
        b.status == "fail" or b.status == COULDNT_VERIFY and b.reason == UNCLEAR_ERROR)]


def unsure_error(report: RunReport) -> bool:
    """Whether the error shown may as well be unrot's own mistake, and matters."""
    b = to_show(report)
    return b is not None and b.limit != TOTAL_LIMIT and report.verdict in ("fail", COULDNT_VERIFY) and (
        b.status == "fail" and not b.sure or b in _unclear(report))


def _went_wrong(report: RunReport) -> list[BlockReport]:
    """The blocks whose output says something, in order. One whose commands
    passed up to a placeholder has nothing to show."""
    return [b for b in report.blocks if b.status in ("fail", COULDNT_VERIFY) and b.output is not None
            and (b.exit_code != 0 or b.server_error is not None or b.diff is not None or b.shell_exited
                 or b.status == "fail")]


def also_wrong(report: RunReport) -> list[str]:
    """The line that says most about each other block that went wrong, once for all that say the same."""
    shown = to_show(report)
    others = [b for b in _went_wrong(report) if b is not shown]
    says: dict[str, list[BlockReport]] = {}
    for b in others:
        says.setdefault(short(says_most(b), 150), []).append(b)
    lines = [f"{_lines(alike)}: {said}" for said, alike in says.items()]
    more = sum(map(len, [*says.values()][MOST_OTHERS:]))
    return [*lines[:MOST_OTHERS], *([f"and {more} more"] if more else [])]


MOST_OTHERS = 10
ALSO_WRONG = "Also went wrong, with one line of the output (`unrot run --json` has more):"
# "Error: x", "demo: error: x", "[ERROR] x", "ValueError: x", "error[E01]: x", "cat: x: No such file or ..."
_AN_ERROR = re.compile(
    r"^\W*+(?:[\w./@-]++: ?){0,3}\W*+(?:(?i:error|fatal|panic)\b(?:\[\w+\])?(?: \w+)?\W?:|ERROR\b|npm ERR!)"
    r"|^\W*+(?:[\w.]*\w)?(?:Error|Exception)(?:: |$)|^E: |^curl: \(\d+\)"
    r"|^[\w./-]+: \S.*: (?:command not found|No such file or directory|Permission denied|cannot open"
    r"|Is a directory)\W*$")
_SAYS_ERROR = re.compile(
    r"Error\b|Exception\b|\b(?i:errors?|fail(?:s|ed|ures?|ing)?|fatal|not found|no such|cannot|can't"
    r"|could not|couldn't|denied|invalid|unknown|unable|missing|refused)\b(?!-)")
_NO_ERROR = re.compile(  # but how to report one, or what is being built
    r"\breport\b.*\bhttps?://|^\s*(?:Compiling|Checking|Download(?:ing|ed)|Installing|Collecting|Unpacking) ",
    re.IGNORECASE)


def _error_line(lines: list[str]) -> str | None:
    """The last line that is an error, or else that speaks of one: near the end, if there is one."""
    lines = [line for line in lines if not _NO_ERROR.search(line[:1000])]
    return next((line.strip() for some in (lines[-TAIL_LINES:], lines) for says in (_AN_ERROR, _SAYS_ERROR)
                 for line in reversed(some) if says.search(line[:1000])), None)


def error_above(b: BlockReport) -> str | None:
    """What to add below the end of the output of a command that failed, if that has no error."""
    lines = shown_output(b.output or "")
    if not b.exit_code or b.diff is not None or len(lines) <= TAIL_LINES or any(
            _AN_ERROR.search(line[:1000]) for line in lines[-TAIL_LINES:]):
        return None
    if said := next((line for line in reversed(lines) if _AN_ERROR.search(line[:1000])), None):
        return f"Its last error is further up: {short(said, 300)}"
    return None if _error_line(lines[-TAIL_LINES:]) else "unrot sees no error message in these lines."


def has_error(b: BlockReport) -> bool:
    """Whether its output has a line that looks like one."""
    return b.diff is not None or any(_AN_ERROR.search(line[:1000]) for line in shown_output(b.output or ""))


def says_most(b: BlockReport) -> str:
    if b.diff:
        return f"output differs: {b.diff[0].strip()}"
    lines = [line.strip() for line in shown_output(b.output or "") if line.strip()]
    return _error_line(lines) or (lines[-1] if lines else "(no output)")


def to_show(report: RunReport) -> BlockReport | None:
    """The block whose output explains the result: the one the run stopped
    at, or else the first with an error nobody could judge, as what went
    wrong later may come from it."""
    shown = _went_wrong(report)
    failed = [b for b in shown if b.status == "fail"]
    unclear = [b for b in shown if b in _unclear(report)]
    own = [b for b in shown if b.reason != MAY_DEPEND]
    return failed[-1] if failed else next(iter(unclear or own or shown), None)


SKIP_COMMENT = '<!-- unrot: skip "why" -->'


def can_skip(report: RunReport, b: BlockReport) -> bool:
    """Whether to tell the user how to leave a block out that unrot may be wrong about."""
    theirs = report.target is None or report.target.kind == "local"
    return theirs and b in _unclear(report) and not b.in_prose and b.limit != TOTAL_LIMIT


def in_front(b: BlockReport) -> str:
    """How to put a comment above a block that is in a list or a quote."""
    if ">" in b.beside:
        return " Start that line as the block's own lines start, with the `>`."
    far = "as far as the block" if "\t" in b.beside else (
        f"by {len(b.beside)} space{'s' * (len(b.beside) > 1)}")
    return f" Indent it {far}, or it ends a list that the block is in." if b.beside else ""


def what_stopped(b: BlockReport) -> str | None:
    """What to add for a block that ended because its time was up, or its shell closed: the output
    doesn't say so."""
    if b.limit == TOTAL_LIMIT:
        return (f"That says nothing about the step itself. {TOTAL_LIMIT} gives all steps together more time "
                "(`total-timeout` in the GitHub Action).")
    if b.evidence != UNCLEAR:
        return None  # what is said of it is something else
    if b.limit:
        return (f"If it only needs longer, {b.limit} gives each step more time (`block-timeout` in the "
                "GitHub Action).")
    if b.shell_exited:
        return ("The block's shell ended there, as `exit` or a signal makes it do, so nothing after that "
                "could run.")
    return None


def path_missing(report: RunReport) -> str:
    return (about(report.readme, "the README builds")
            + f" {report.not_on_path} and never says how to put it on the PATH")


SHOW_OUTPUT = "--show-output"
PRINTED = "What the passing steps printed last"
MOST_PRINTED = 10
# What pip and npm say about themselves below what they did, a request of unrot's own to a server, and
# a frame.
_ABOUT_ITSELF = re.compile(r'\[notice\] |npm (?:notice|warn)\b|.*"GET / HTTP/1\.0"'
                           r"|[\s\u2500-\u259f|+=*_{}()\[\]`~#.,:;-]*$")
_NPM_RUNS = re.compile(r"> \S+@\S* [\w:.-]+$")  # and below it "> tsc -b", the command
# What says no more than that something was installed or downloaded, as the pass does.
_INSTALLED = re.compile(
    r"Successfully (?:un)?installed |Requirement already satisfied: |[+~-] [\w.-]+==\S+(?: \(.*\))?$"
    r"|go: downloading "
    r"|(?:Installed|Checked|Audited|Resolved|Prepared|Uninstalled) \d+ packages? in |Cloning into '"
    r"|Already up to date\.|Processing triggers for |found 0 vulnerabilities|[Rr]un `npm (?:fund|audit)"
    r"|(?:added|removed|changed) \d+ packages?\b|up to date, audited ")


def last_printed(report: RunReport) -> list[str]:
    """The last line of what each block that passed printed, but for an installer's: a pass says that
    the commands ended well, not that they did what the reader wants. Only when
    nothing went wrong, as the report is about that otherwise."""
    if to_show(report) is not None:
        return []
    lines = []
    for b in report.blocks:
        said = [line.strip() for line in shown_output(b.output or "")] if b.status == "pass" else []
        said = [line for n, line in enumerate(said) if not (_NPM_RUNS.match(line) or line.startswith("> ")
                                                            and n and _NPM_RUNS.match(said[n - 1]))]
        if last := next((line for line in reversed(said) if not _ABOUT_ITSELF.match(line)), None):
            if _INSTALLED.match(last):
                continue
            lines.append(f"line {b.start_line}: {short(last, 150)}")
    return lines if len(lines) <= MOST_PRINTED else [
        *lines[:MOST_PRINTED], f"and {len(lines) - MOST_PRINTED} more"]


MAX_LINE = 500  # characters of a line that is shown: minified code can fill hundreds of rows


def last_lines(b: BlockReport, count: int) -> list[str]:
    return [short(line, MAX_LINE) for line in shown_output(b.output or "")[-count:]]


def _print_output(rel: str, b: BlockReport) -> None:
    print(f"\nOutput from {rel}:{b.start_line} (last {TAIL_LINES} lines):")
    for line in last_lines(b, TAIL_LINES) or ["(no output)"]:
        print(f"  | {line}")


def print_table(report: RunReport, show_output: bool = False) -> None:
    """`show_output`: also what the blocks that passed printed."""
    rel = clean(report.readme)
    if not report.blocks:
        print(_quote(f"{rel} has no code blocks, so there is nothing to check. {_ONLY_BLOCKS}"))
        for note in all_notes(report):
            print(f"Note: {clean(note)}")
        return
    more = same_for(report)
    # The one line here that starts with repo-controlled text (a file may be
    # named "::error::x.md"); every other one starts with unrot's own.
    # A block without a status isn't shown, but still stands between two that are skipped.
    rows = [(_quote(clean(f"{rel}:{b.start_line}")), clean(b.lang or "-"),
             "" if more.get(b.index) == "" else b.status,
             clean(about_row(rel, table_detail(b))) + more.get(b.index, "")) for b in report.blocks]
    counts: dict[str, int] = {}
    for b in report.blocks:
        counts[b.status] = counts.get(b.status, 0) + 1

    _print_rows(("BLOCK", "LANG", "STATUS", "DETAIL"), rows)
    print()
    order = ["pass", "fail", COULDNT_VERIFY, "skipped", "not reached"]
    print(", ".join(f"{counts[k]} {k}" for k in order if k in counts))
    if not any(k in counts for k in ("pass", "fail", COULDNT_VERIFY)):
        print(nothing_checked(report))
    else:
        unsure = report.failed and not report.sure
        said = {"fail": "probably broken, please check" if unsure else "broken",
                WORKS_SO_FAR: "works as far as unrot can check"}
        # Alone on its line, a file named "::error::x.md" would be a command to GitHub.
        what = "README" if is_readme(rel) and "/" not in rel else rel
        print(_quote(f"{what}: {said.get(report.verdict, report.verdict)}"))
        if unsure_error(report):
            print(whose_error(report))
        elif report.verdict == COULDNT_VERIFY and report.steps_work:
            print(f"{about(rel, BROKEN_BESIDE)}: see the notes.")
        elif report.verdict == COULDNT_VERIFY:
            print("Nothing failed for certain, but "
                  + (f"{clean(path_missing(report))}, and " if report.not_on_path else "")
                  + "not every step could be checked.")
    for note in all_notes(report):
        print(f"Note: {clean(note)}")

    if show_output:
        for b in report.blocks:
            if b.status == "pass" and b.output is not None:
                _print_output(rel, b)
    elif printed := last_printed(report):
        print(f"\n{PRINTED} ({SHOW_OUTPUT} prints more):")
        for line in printed:
            print(f"  {line}")
    failure = to_show(report)
    if failure is not None:
        _print_output(rel, failure)
        if above := error_above(failure):
            print(above)
        if failure.diff is not None:
            print(f"\nShown output not found in the real output (from {rel}:{failure.line}):")
            for line in failure.diff:
                print(f"  {short(line, MAX_LINE)}")
        if stopped := what_stopped(failure):
            print(f"\n{stopped}")
        if can_skip(report, failure):
            print(f"\n{about(rel, 'If the README is right')}, put {SKIP_COMMENT} on a line of its own "
                  f"above line {failure.opens}, where the code block starts. The steps after it then run "
                  f"without it.{in_front(failure)}")
        if others := also_wrong(report):
            print(f"\n{ALSO_WRONG}")
            for line in others:
                print(f"  {line}")
    if report.ai is not None:
        print()
        for line in ai_lines(report.ai, rel):
            print(line)


def ai_lines(ai: Look, rel: str) -> list[str]:
    """What the AI check adds. `rel` is the README, cleaned."""
    if ai.status == NOT_ASKED:
        return [f"AI check: not needed, {ai.note}. Nothing was sent, and it cost nothing."]
    cost = "under $0.01" if 0 < ai.cost < 0.01 else f"${ai.cost:.2f}"
    if ai.lost >= 0.005:
        cost += f", and up to ${ai.lost:.2f} more for replies that got lost"
    by = f"AI check ({MODEL_NAME}, {cost}): "
    if ai.status == NO_ANSWER:
        return [f"{by}no answer: {short(ai.note, 500)}"]
    unseen = [] if ai.saw_files else [
        f"{about(rel, 'Claude saw only the README')}{' and the output' * ai.saw_output}, not your files: "
        + ("git names none here that it may open." if ai.in_git else "this folder isn't a git repository.")]
    if not ai.saw_output:
        unseen.append(f"{NO_OUTPUT}.")
    if ai.status != PROBLEM:
        return [f"{by}found no command that fails. That doesn't prove they all work, so "
                f"{about(rel, 'the README')} stays {COULDNT_VERIFY}.", *unseen]
    where = {README: about(rel, "the README"), OUTPUT: "the output"}.get(ai.source, clean(ai.source))
    return [f"{by}line {ai.line} is probably broken, please check",
            f"  Why: {short(ai.reason, 1000)}",
            f"  Proof, from {where}: {short(ai.quote, 300)}",
            f"Found by AI in {rel}, not by unrot's rules, whose answer stays as it is above.", *unseen]


# -- JSON ----------------------------------------------------------------------


def unrot_version() -> str:
    try:
        return version("unrot")
    except PackageNotFoundError:
        return "unknown"


def _tail(output: str | None) -> str | None:
    if output is None:
        return None
    text = "\n".join(screen_lines(output, _plain)[-JSON_TAIL_LINES:])
    return text[-JSON_TAIL_CHARS:]


def _target_json(t: Target | None) -> dict[str, Any] | None:
    if t is None:
        return None
    return {"kind": t.kind, "slug": t.slug, "path": None if t.path is None else _plain(t.path),
            "ref": None if t.ref is None else _plain(t.ref), "sha": t.sha}


def _left_out_json(left_out: tuple[tuple[int, str], ...]) -> list[dict[str, Any]]:
    return [{"line": line, "reason": _plain(why)} for line, why in left_out]


def _files_json(files: Iterable[tuple[str, int]]) -> list[dict[str, Any]]:
    return [{"name": _plain(name), "line": line} for name, line in files]


def to_json(report: RunReport) -> dict[str, Any]:
    """The --json object (docs/design.md, section 3.5). README, repo and
    container text is cleaned of control characters, as in the table."""
    def text(value: str | None) -> str | None:
        return None if value is None else _plain(value)

    return {
        "schema": SCHEMA,
        "unrot": unrot_version(),
        "target": _target_json(report.target),
        "readme": _plain(report.readme),
        "verdict": report.verdict,
        "sure": report.sure,
        "exit_code": report.exit_code,
        "duration": None if report.duration is None else round(report.duration, 3),
        "notes": [_plain(n) for n in all_notes(report)],
        "broken_ways": [{"line": line, "why": _plain(why)} for line, why in report.broken_ways],
        "wont_start": None if (it := report.wont_start) is None else {
            "program": _plain(it.program), "module": _plain(it.module), "error": _plain(it.error)},
        "only_installs": report.only_installs,
        "import": None if report.imported is None else {
            "module": _plain(report.imported.module), "error": text(report.imported.error)},
        "ai": None if report.ai is None else {
            "model": MODEL, "status": report.ai.status, "line": report.ai.line,
            "reason": _plain(report.ai.reason), "source": _plain(report.ai.source),
            "quote": _plain(report.ai.quote), "note": _plain(report.ai.note),
            "cost_usd": round(report.ai.cost, 4)},
        "blocks": [{
            "index": b.index,
            "start_line": b.start_line,
            "end_line": b.end_line,
            "lang": _plain(b.lang),
            "info": _plain(b.info),
            "headings": [_plain(h) for h in b.headings],
            "in_prose": b.in_prose,
            "left_out": _left_out_json(b.left_out),
            "files": _files_json(b.files),
            "status": b.status,
            "detail": _plain(b.detail),
            "skip_reason": text(b.skip_reason),
            "reason": b.reason,
            "missing_tool": text(b.missing_tool),
            "server_error": text(b.server_error),
            "line": b.line,
            "exit_code": b.exit_code,
            "timed_out": b.timed_out,
            "shell_exited": b.shell_exited,
            "duration": None if b.duration is None else round(b.duration, 3),
            "port": b.port,
            "answered": b.answered,
            "for_contributors": b.for_contributors,
            "evidence": b.evidence,
            "evidence_reason": b.evidence_reason,
            "sure": b.sure,
            "command": text(b.command),
            "bad_line": text(b.bad_line),
            "raised_in": None if b.raised_in is None else {
                "file": _plain(b.raised_in.file), "line": b.raised_in.line,
                "installed": b.raised_in.installed},
            "supplied": None if b.supplied is None else {
                "status": b.supplied.status, "detail": _plain(b.supplied.detail),
                "reason": b.supplied.reason, "line": b.supplied.line,
                "output_tail": _tail(b.supplied.output)},
            "output_diff": None if b.diff is None else [_plain(d) for d in b.diff],
            "output_tail": _tail(b.output),
        } for b in report.blocks],
    }


def plan_json(readme: Path | str, steps: list[Step], target: Target, start_in_repo: bool,
              more: Iterable[str] = ()) -> dict[str, Any]:
    """The `unrot plan --json` object (docs/design.md, section 3.5)."""
    return {
        "schema": SCHEMA,
        "unrot": unrot_version(),
        "target": _target_json(target),
        "readme": _plain(str(readme)),
        "start_in_repo": start_in_repo,
        "notes": [_plain(n) for n in [*notes(steps), *more]],
        "blocks": [{
            "index": s.block.index,
            "start_line": s.block.start_line,
            "end_line": s.block.end_line,
            "lang": _plain(language(s.block.info)),
            "info": _plain(s.block.info),
            "headings": [_plain(h) for h in s.block.headings],
            "in_prose": s.in_prose,
            "action": s.action,
            "reason": _plain(s.reason),
            "left_out": _left_out_json(s.left_out),
            "files": _files_json((f.name, f.line) for f in s.files),
            "script": None if s.script is None else _plain_lines(s.script),
        } for s in steps],
    }


def error_json(message: str, exit_code: int = 2) -> dict[str, Any]:
    return {"schema": SCHEMA, "unrot": unrot_version(), "error": _plain_lines(message),
            "exit_code": exit_code}


def print_json(obj: dict[str, Any]) -> None:
    # ensure_ascii: the bytes on stdout are plain ASCII whatever the README held.
    # allow_nan=False: NaN isn't JSON; better a crash here than in every reader.
    # "##[" only occurs inside a string, where \u005b is the same character:
    # GitHub would run "##[command]" anywhere in a line (see clean).
    print(json.dumps(obj, indent=2, allow_nan=False).replace("##[", r"##\u005b"))


# -- making text safe to print -----------------------------------------------------


def screen_lines(output: str, cleaned: Callable[[str], str] | None = None) -> list[str]:
    """Lines as a terminal would show them: a progress bar that redraws
    itself with \r leaves only its last state, so it can't push the real
    error out of the tail. Escape sequences and other control characters
    are dropped: they could recolor or rewrite the user's terminal."""
    # Escapes go first and trailing \r next: neither erases the line, so what
    # is left before a \r at the end is still on the screen.
    return [*_on_screen(output, cleaned or clean)]


@lru_cache(maxsize=64)  # the rules ask for it over and over, and for all steps again after each
def _on_screen(output: str, cleaned: Callable[[str], str]) -> tuple[str, ...]:
    lines = [cleaned(_ESCAPES.sub("", line).rstrip("\r").rsplit("\r", 1)[-1])
             for line in output.split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    return tuple(lines)


# ESC [ ... final (CSI), ESC ] ... BEL or ESC \ (OSC: titles, hyperlinks,
# clipboard), their one-byte C1 forms, ESC ( B and the like (charsets), any
# other ESC x; then every C0/C1 control character but tab, and the characters
# that reorder the text around them (not the marks right-to-left text needs).
_ESCAPES = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]|(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)?"
    r"|\x1b[ -/]+[0-~]|\x1b.?"
)
_CONTROLS = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
# Half of a surrogate pair: how Python holds a byte of a file name that isn't
# UTF-8. stdout can't encode it, and JSON readers may reject it.
_SURROGATES = re.compile("[\ud800-\udfff]")


def clean(text: str, one_line: bool = True) -> str:
    """Text from the README, the repo or the container, safe to print: on
    one line, or keeping its line breaks. GitHub's runner still takes the
    older "##[command]" form, and that anywhere in a line (TryParse in its
    ActionCommand.cs)."""
    if one_line:
        plain = _plain(text)
    else:
        plain = "\n".join(map(_quote, _plain_lines(text).split("\n")))
    return _OLD_COMMAND.sub(r"#\1#\2 [", plain)


def short(text: str, limit: int) -> str:
    """clean(), and still on one line if it has to be cut."""
    return shorten(clean(text), limit).replace("\n", " ")


def _plain(text: str) -> str:
    """The same for a JSON value, where print_json takes care of "##[" and no
    line starts with the text."""
    text = _SURROGATES.sub("\ufffd", text.replace("\r\n", "\n"))
    return _CONTROLS.sub("", _ESCAPES.sub("", text.replace("\n", " ")))


def _plain_lines(text: str) -> str:
    """_plain(), but it keeps the line breaks."""
    return "\n".join(map(_plain, text.replace("\r\n", "\n").split("\n")))


# What .NET's string search skips or trims: spaces, and characters with no
# width. Broader here, as a line quoted for nothing does no harm.
_COMMAND = re.compile(r"[^!-~]*:[^ -~]*:")
_OLD_COMMAND = re.compile(r"#([^ -~]*)#([^ -~]*)\[")


def quoted(line: str) -> str:
    """Safe to print on a line of its own."""
    return _quote(line)


def _quote(line: str) -> str:
    """A line that starts with "::" (leading spaces aside), say from git's
    stderr, would run as a GitHub Actions workflow command."""
    return f"> {line}" if _COMMAND.match(line) else line
