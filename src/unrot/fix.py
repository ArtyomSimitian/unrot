"""Lines that may repair a step that fails, for `unrot fix` (docs/design.md, section 3.7).

Fixed rules read the error, ask the container that the step failed in, and propose a corrected line. Nothing
here knows whether a proposal is right: the command runs a copy of the README with it, from the start and in
a new container, and `outcome` says what became of the step. What the README means, only its author knows."""

from __future__ import annotations

import contextlib
import difflib
import posixpath
import re
import shlex
from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import NamedTuple, Protocol

from unrot.check import is_installer, package_name
from unrot.needs import NETWORK, ONLY_THE_READER, commands_in
from unrot.planner import COULDNT_VERIFY, Step
from unrot.rules import YOUR_FILE
from unrot.report import TOTAL_LIMIT, BlockReport, RunReport, says_most, screen_lines
from unrot.runner import SessionError
from unrot.script import statements
from unrot.usage import Extras
from unrot.verdict import PRINTED_ERROR, UNCLEAR_ERROR

MOST_TRIES = 5
EXTRA_TIME = 1800  # seconds for all tries together
_MOST_OUTPUT = 9000  # characters of the error that the rules read, from its end
_MOST_NEAR = 3  # guesses from one list of names


class Probe(Protocol):
    """What the rules ask of the container that the step failed in: a ShellSession."""

    def look(self, command: str, timeout: float = 30) -> str: ...
    def commands_of(self, names: Collection[str]) -> tuple[str, ...]: ...
    def extras_of(self, name: str) -> Extras | None: ...
    def on_pypi(self, requirement: str) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class Failure:
    """The step to repair, and the command of it that failed."""
    block: BlockReport
    line: int
    """README line that the command starts on."""
    end: int
    """The last README line of it."""
    command: str
    """The command, on one line."""
    first: str
    """Its first line, as the script has it."""
    output: str
    """The end of what the step printed, as a terminal shows it."""
    before: str
    """All that ran before it."""
    own: Collection[str]
    """What the project's package may be called."""
    slug: str | None
    """The project's owner/repo on GitHub."""
    ran: bool = True
    """Whether the command ran. Else `output` is what unrot says of it."""


@dataclass(frozen=True)
class Proposal:
    """One correction: lines to put above the command, and what to change in it."""
    why: str
    above: tuple[str, ...] = ()
    swaps: tuple[tuple[str, str], ...] = ()
    more: str = ""
    """What to add at the command's end."""
    guess: bool = False
    """It comes from a similar name, or from one of several places: "did you mean"."""
    by_ai: bool = False


class Corrected(NamedTuple):
    markdown: str
    line: int
    """Where the corrected command starts now."""
    end: int
    removed: tuple[str, ...]
    added: tuple[str, ...]
    start: int
    """The first README line that isn't the same."""
    was: int
    """How many lines make place there."""
    now: int
    """How many there are instead."""

    def before(self, line: int) -> int:
        """The README's number for a line of the copy."""
        return line - self.now + self.was if line >= self.start + self.now else (
            min(line, self.start + max(self.was, 1) - 1))

    def after(self, line: int) -> int:
        """The copy's number for a line of the README that is still there."""
        return line + self.now - self.was if line >= self.start + self.was else line


# -- which step, and how a proposal changes the README ---------------------------------------------


def other_error(a: Failure, b: Failure) -> bool:
    """Whether they are two, but for an address, a time or a folder in what they say."""
    def kind(f: Failure) -> str:
        return re.sub(r"0x[0-9a-f]+|/\S+|\d+", "", what_it_says(f))

    return kind(a) != kind(b)


def what_it_says(failed: Failure) -> str:
    """The line of its output that says best what went wrong."""
    if not failed.ran:
        return failed.output
    b = failed.block
    if (warned := _lacks_extra(failed.output)) and failed.line != b.line or warned and not _LACKS_IT.search(
            failed.output) and is_installer(failed.command):
        return warned[0]
    lines = [line for line in failed.output.split("\n") if not _NOISE.search(line)]
    says = [_NO_OPTION, _NO_COMMAND, _NO_FOLDER, *_NO_FILE, _NO_MODULE, *(p for p, _ in _LACKS)]
    text = next((line.strip() for line in reversed(lines) if any(p.search(line) for p in says)), "")
    if not text and not b.diff:
        text = b.bad_line or says_most(replace(b, output="\n".join(lines)))
        if b.timed_out or not any(line.strip() for line in lines):
            text = b.detail
    # bash names the script that unrot made of the step.
    return _SCRIPT.sub("bash: ", text or says_most(b))


_SCRIPT = re.compile(r"^/tmp/unrot/\S+: line \d+: ", re.MULTILINE)


def _lacks_extra(output: str) -> re.Match[str] | None:
    return next((m for line in output.split("\n") if "does not provide the extra" in line
                 and (m := _NO_EXTRA.search(line))), None)


# npm's and pip's last lines, whatever went wrong.
_NOISE = re.compile(r"^npm (?:error|ERR!) (?:A complete log|[Tt]o see a list|\s+npm |code |$)|^\s*\[notice\]"
                    r"|^\s*(?:error: subprocess-exited-with-error|note: This (?:error|is))")


def failure(report: RunReport, steps: Sequence[Step], own: Collection[str],
            slug: str | None) -> Failure | None:
    """The first step that failed, else the first whose error doesn't show whose mistake it is: a line
    that repairs it shows that. None if no command can be blamed for it."""
    blocks = report.blocks
    wrong = [b for b in blocks if b.status == "fail"] or [
        b for b in blocks if b.reason == UNCLEAR_ERROR and b.exit_code]
    b = wrong[0] if wrong else None
    step = next((s for s in steps if b and s.block.index == b.index), None)
    if b is None or step is None or not step.script or b.line not in step.line_map or b.diff is not None:
        return None
    lines, at = step.script.split("\n"), step.line_map.index(b.line)
    commands = statements(step.script)
    # pip only warns, and what the extra has is then missing further down.
    if (extra := _lacks_extra(b.output or "")) and _LACKS_IT.search(b.output or ""):
        at = next((a for a, z in commands if a < at and re.search(
            rf"install .*\[[^\]\n]*(?<![\w-]){re.escape(extra[2])}(?![\w-])", "\n".join(lines[a:z]))), at)
    start, end = next(((a, z) for a, z in commands if a <= at < z), (at, at + 1))
    readme_lines = step.line_map[start:end] or (b.line,)
    before = [s.script or "" for s in steps if s.block.index < b.index] + ["\n".join(lines[:start])]
    return Failure(b, min(readme_lines), max(readme_lines),
                   _one_line("\n".join(lines[start:end])), lines[start].strip(" \t"),
                   _LONG_WORD.sub(r"\1...", "\n".join(screen_lines(b.output or ""))[-_MOST_OUTPUT:]),
                   "\n".join(before), own, slug)


_LONG_WORD = re.compile(r"(\S{500})\S+")  # data, and slow to search


def _one_line(command: str) -> str:
    return re.sub(r"[ \t\n]+", " ", re.sub(r"\\\n", " ", command)).strip(" ")


_PROMPT = re.compile(r"[ \t>]*(?:(?:\([\w.-]+\) ?)?(?:[\w.-]+@[\w.-]+[:~\w/.-]*)?[$%#\u276f] )?")
# What a line does before the command that needs something: `cd demo && pip install .`
_FIRST = re.compile(r"((?:cd|pushd|mkdir|source|\.|export|git clone)\s[^;&|\n]*?)[ \t]*(?:&&|;)[ \t]*")


def _begins(line: str, failed: Failure) -> int:
    """Where the command begins in its README line."""
    first = re.escape(failed.first)
    code = failed.block.in_prose and (re.search(f"`{first}`", line) or re.search(rf"`{first}(?![\w-])", line))
    at = code.start() + 1 if code else line.find(failed.first)
    return at if at >= 0 else len((_PROMPT.match(line) or [""])[0])


def correct(markdown: str, failed: Failure, proposal: Proposal) -> Corrected | None:
    """The README with that proposal in it. None if its text isn't where the command should be."""
    lines = markdown.split("\n")
    old = lines[failed.line - 1:failed.end]
    if not old or failed.block.in_prose and failed.first not in old[0]:
        return None
    at = _begins(old[0], failed)
    head, new, mine = old[0][:at], [old[0][at:], *old[1:]], 1
    for before, after in proposal.swaps:
        word = re.compile((r"(?<![\w-])" if re.match(r"[\w-]", before) else "") + re.escape(before)
                          + (r"(?![\w-])" if before[-1:].isalnum() else ""))
        n = next((i for i, line in enumerate(new) if word.search(line)), None)
        if n is None:
            return None
        new[n] = word.sub(after.replace("\\", r"\\"), new[n], count=1)
    if proposal.more:
        # At the end of `a | b` or `a && b` it may be an option of the other one.
        if re.search(r"[|&;<>]", failed.command):
            return None
        new[-1] = _added(new[-1], proposal.more, failed)
    if proposal.above and failed.block.in_prose:
        new[0] = f"{' && '.join(proposal.above)} && {new[0]}"
    elif proposal.above:
        # Each on a line of its own: bash goes on after an `a && b && c` whose `b` fails.
        first = []
        while (m := _FIRST.match(new[0])) and m[1].count('"') % 2 == m[1].count("'") % 2 == 0:
            first.append(m[1])
            new[0] = new[0][m.end():]
            if new[0].strip() == "\\" and len(new) > 1:  # `cd x && \`: it goes on in the next line
                new[:2] = [new[1].lstrip(" \t>")]
        new[:1] = [*first, *proposal.above, new[0]]
        mine = len(first) + len(proposal.above) + 1
    # Only the first line is on that of a list's "1." or an HTML tag. The next ones are below it.
    around, prompt = head, ""
    if m := re.search(r"[$%#\u276f] $", head):
        around, prompt = head[:m.start()], m[0]
    if _PROMPT.fullmatch(head) is None:
        around = "" if "<" in head else re.sub(r"[^\s>]", " ", around)
    count = len(new) - len(old)
    new = [head + new[0], *(around + prompt + line for line in new[1:mine]), *new[mine:]]
    if new == old:
        return None
    lines[failed.line - 1:failed.end] = new
    same = [a == b for a, b in zip(old, new[count:], strict=True)]
    return Corrected("\n".join(lines), failed.line + count, failed.end + count,
                     tuple(a for a, keep in zip(old, same, strict=True) if not keep),
                     (*new[:count], *(b for b, keep in zip(new[count:], same, strict=True) if not keep)),
                     failed.line, 0, count)


def _added(line: str, more: str, failed: Failure) -> str:
    """The line with that at the end of its command: before a comment, or the text around `code`."""
    if failed.block.in_prose and "`" in line:
        return line.replace("`", f" {more}`", 1)
    at = len(line)
    for m in QUOTED.finditer(line):
        if m[1] is not None:  # a comment, or the end of <code>
            at = m.start()
            break
    return f"{line[:at].rstrip()} {more}{line[len(line[:at].rstrip()):]}"


# What is in quotes, or what comes after a command in its line.
QUOTED = re.compile(r"""\\.|"(?:[^"\\]|\\.)*"|'[^']*'|((?<=\s)#|</(?:code|pre)\b)""")


def same_script(a: str, b: str) -> bool:
    """Whether two scripts do the same: only comments differ."""
    return re.sub(r"(?m)(?:^|\s)#.*$", "", a).split() == re.sub(r"(?m)(?:^|\s)#.*$", "", b).split()


# -- what became of it -----------------------------------------------------------------------------


class Outcome(NamedTuple):
    works: bool
    """Whether the command works now. Else it only gets past the error, to something that nobody
    but the reader has, or until its time is up."""
    then: BlockReport | None
    """What goes wrong further down now, or, if it doesn't work yet, the step itself."""


def _wrong(b: BlockReport) -> bool:
    return b.status == "fail" or b.status == COULDNT_VERIFY and (
        b.reason == UNCLEAR_ERROR and bool(b.exit_code) or b.timed_out and b.reason == "timed out")


def asks(b: BlockReport) -> bool:
    """Whether it ended because nobody answered its question, whatever it made of that."""
    return b.exit_code != 0 and re.search(r"\bEOF when reading a line\b", b.output or "") is not None


def still_says(failed: Failure, here: BlockReport) -> bool:
    """Whether its output still has the error. That one may be cut, or have another name for the script."""
    said, now = what_it_says(failed).strip(), "\n".join(screen_lines(here.output or ""))
    return len(said) > 7 and said in _SCRIPT.sub("bash: ", now)


def outcome(before: RunReport, after: RunReport, failed: Failure, corrected: Corrected) -> Outcome | None:
    """How the step did with the correction in it, None if that didn't help. Something above it that went
    well before and doesn't now is no help either."""
    was = {b.start_line: b for b in before.blocks}
    # In the order in which they ran: a command in a sentence has the highest index.
    at, here = next(((i, b) for i, b in enumerate(after.blocks) if b.index == failed.block.index), (0, None))
    if here is None or corrected.before(here.start_line) not in was:
        return None
    if any(_wrong(b) and not _wrong(was.get(corrected.before(b.start_line), b))
           for b in after.blocks[:at]):
        return None
    later = next((b for b in after.blocks[at + 1:] if _wrong(b)), None)
    if later is not None and later.limit != TOTAL_LIMIT and (
            old := was.get(corrected.before(later.start_line))) and old.status == "pass":
        return None  # it only works because of the mistake, or the correction is one
    if here.status == "pass":
        return Outcome(True, later)
    if here.status not in ("fail", COULDNT_VERIFY):
        return None
    gone = not still_says(failed, here)
    if gone and here.exit_code == 0 and (
            here.shell_exited or here.reason == PRINTED_ERROR and (here.line or 0) < corrected.line):
        return Outcome(True, later)  # an `exit` at its end, or an error that a command above it printed
    if here.line is None:
        return None
    # It got to a later command of the step, or printed something else.
    if here.line > corrected.end and (gone or failed.line == failed.block.line):
        return Outcome(True, here if _wrong(here) or here.diff is not None else later)
    if gone and here.line >= corrected.line and (here.timed_out or asks(here)):
        return Outcome(False, here)
    if corrected.line <= here.line and here.reason != failed.block.reason and (
            here.reason in ONLY_THE_READER or here.reason == NETWORK and not is_installer(failed.command)):
        return Outcome(False, here)
    return None


# -- a file that is somewhere else -----------------------------------------------------------------

_TESTS = re.compile(r"(?:^|/)(?:tests?|testdata|fixtures|__tests__)/")  # nothing for a reader
_A_FILE = re.compile(r"(?:[\w.-]+/)*[\w-][\w.-]*\.[A-Za-z]\w{0,7}")


def misplaced(report: RunReport, steps: Sequence[Step], markdown: str, files: Collection[str],
              own: Collection[str], slug: str | None) -> Iterator[tuple[Failure, list[Proposal]]]:
    """Commands that unrot didn't run to their end, as they name a file that isn't there. It may be the
    reader's own, or the project's, which has one of that name in another folder, or a similar one beside it.
    `files`: all that the project has, from its top folder. A guess each time."""
    lines = markdown.split("\n")
    for b, step in zip(report.blocks, steps, strict=False):
        if b.reason != YOUR_FILE or b.line is None or not 0 < b.line <= len(lines) or step.in_prose:
            continue
        end = b.line
        while end < b.end_line and lines[end - 1].endswith("\\"):
            end += 1
        first = lines[b.line - 1][len((_PROMPT.match(lines[b.line - 1]) or [""])[0]):]
        command = _one_line("\n".join([first, *lines[b.line:end]]))
        found: list[Proposal] = []
        for path in dict.fromkeys(w.removeprefix("./") for c in commands_in(command) for w in c.args()):
            if not _A_FILE.fullmatch(path) or path in files:
                continue
            folder, name = posixpath.split(path)
            places = sorted((f for f in files
                             if (f.endswith("/" + name) or f == name) and (
                                 name.startswith("test_") or not _TESTS.search(f))),
                            key=lambda f: (f.count("/"), f))
            alike = [f for f in files if posixpath.dirname(f) == folder
                     and posixpath.splitext(f)[1] == posixpath.splitext(path)[1]]
            for other in places[:_MOST_NEAR] or near(path, alike, 0.7):
                why = "where the project has that file" if places else "a file with a similar name"
                found.append(Proposal(why, swaps=((path, other),), guess=True))
        if found:
            said = f"the project has no {found[0].swaps[0][0]} there"
            failed = Failure(b, b.line, end, command, first.strip(), said, "", own, slug, ran=False)
            if found := [p for p in found if _harmless(p, failed)]:
                yield failed, found


# -- the rules -------------------------------------------------------------------------------------


def proposals(failed: Failure, probe: Probe) -> list[Proposal]:
    """What may repair it, the likeliest first, and guesses after all that the error or the project says."""
    found: list[Proposal] = []
    for rule in _RULES:
        with contextlib.suppress(SessionError):
            found += [p for p in rule(failed, probe) if _harmless(p, failed)]
    return sorted(dict.fromkeys(found), key=lambda p: p.guess)


_INSTALLER = re.compile(r"((?:uv |poetry run )?pip install|sudo apt-get install -y) (?!-)(.+)")


_UV_TOOL = re.compile(r"uv tool install ((?:--with \S+ )+)(.+)")


def both(first: Proposal, then: Proposal) -> Proposal | None:
    """One that lacked something else, too. None if the second says nothing new."""
    above = list(first.above)
    for line in then.above:
        # uv would forget the first one.
        if above and (a := _UV_TOOL.fullmatch(above[-1])) and (b := _UV_TOOL.fullmatch(line)):
            above[-1] = f"uv tool install {a[1]}{b[1] if b[1] not in a[1] else ''}{a[2]}"
            continue
        last, new = _INSTALLER.fullmatch(above[-1]) if above else None, _INSTALLER.fullmatch(line)
        if last and new and last[1] == new[1]:
            above[-1] = " ".join(dict.fromkeys(f"{above[-1]} {new[2]}".split(" ")))
        elif line not in above:
            above.append(line)
    if tuple(above) == first.above and not then.swaps and not then.more:
        return None
    return Proposal(first.why if first.why == then.why else f"{first.why}, and {then.why}", tuple(above),
                    (*first.swaps, *then.swaps), " ".join(filter(None, (first.more, then.more))),
                    first.guess or then.guess)


# What makes an install or a download less safe, or hides an error, is nothing to put into a README.
_NOT_THESE = re.compile(
    r"--(?:help|version|verbose|debug|dry-run|list|quiet|force|insecure|trusted-host|no-(?:check|verify|strict)\S*"
    r"|break-system-packages|(?:dangerously|allow|disable|skip|ignore|accept)-\S+|yes)\b"
    r"|\bnpm (?:fund|audit|help|doctor|publish)\b"
    r"|strict-ssl|sslverify|\bgit (?:reset|clean|push|config)\b|\bconfig set\b", re.IGNORECASE)
_UNSAFE_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|SSL|TLS|VERIFY|INSECURE|UNSAFE|TRUST|BREAK"
                          r"|ALLOW|DISABLE|SKIP|IGNORE|UNAUTHORIZED|FORCE|WARN")
# A word that takes something away or goes public isn't what a README meant with another one.
_GRAVE = frozenset("reset delete del remove rm drop destroy purge wipe uninstall clean prune kill erase "
                   "revoke logout prod production deploy publish release push clear overwrite discard "
                   "truncate recreate replace fresh reinit reinitialize".split())
# An error may name such an option, too. It turns something off, or what fails into what passes.
_HIDES = frozenset("no not without skip ignore unsafe insecure force allow disable exit zero continue empty "
                   "error errors pass silent quiet suppress".split())
_OPPOSITE = re.compile(r"^(-*)(?:no-?|un|in|dis|de)(?=\w)", re.IGNORECASE)
_OPPOSITES = frozenset(frozenset(pair.split("/")) for pair in (
    "with/without encrypt/decrypt enable/disable start/stop up/down on/off add/remove open/close "
    "import/export include/exclude encode/decode attach/detach allow/deny grant/revoke "
    "compress/decompress min/max "
    "pack/unpack mount/umount connect/disconnect activate/deactivate increase/decrease").split())


def _words_of(text: str) -> set[str]:
    return set(re.split(r"[^a-z]+", re.sub(r"([a-z])([A-Z])", r"\1 \2", text).lower())) - {""}


def grave(text: str) -> bool:
    return not _GRAVE.isdisjoint(_words_of(text))


def _against(old: str, new: str) -> bool:
    """Whether one takes something away, or means the opposite of the other."""
    a, b = _words_of(old), _words_of(new)
    if posixpath.basename(old) == posixpath.basename(new):  # `clean_data.py` in another folder
        return False
    return not _GRAVE.isdisjoint(a | b) or _OPPOSITE.sub(r"\1", new) == old or (
        _OPPOSITE.sub(r"\1", old) == new) or any(
            frozenset((x, y)) in _OPPOSITES for x in a - b for y in b - a)


def _harmless(p: Proposal, failed: Failure) -> bool:
    swapped = [new.replace(old, "") for old, new in p.swaps if _plain(old) != _plain(new)]
    if _NOT_THESE.search("\n".join([*p.above, p.more, *swapped])):
        return False
    if p.more and not (_GRAVE | _HIDES).isdisjoint(_words_of(p.more)):
        return False
    return not p.guess or not any(_against(old, new) for old, new in p.swaps)


def _plain(name: str) -> str:
    return re.sub(r"[-_. ]+", "", name)


def _same(name: str) -> str:
    return _plain(name).lower()


def near(name: str, names: Iterable[str], least: float = 0.6) -> list[str]:
    """The names like this one, the most similar first. Not those that are much less so than the best."""
    def like(other: str) -> float:
        return difflib.SequenceMatcher(None, name.lower().strip("-"), other.lower().strip("-")).ratio()
    found = {n: like(n) for n in names if n != name}
    least = max([least, *(ratio - 0.2 for ratio in found.values())])
    return sorted((n for n in found if found[n] >= least), key=lambda n: (-found[n], n))[:_MOST_NEAR]


def _instead(failed: Failure, name: str, names: Iterable[str], why: str,
             least: float = 0.6) -> list[Proposal]:
    """Similar names in place of this one. The same but for its dashes is no guess."""
    if not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", failed.command):
        return []
    like = near(name, names, least)
    return [Proposal(why, swaps=((name, n),), guess=_plain(n) != _plain(name)) for n in like]


_TOOL = re.compile(r"/uv/tools/([\w.-]+)/|/pipx/venvs/([\w.-]+)/")


def _install(failed: Failure, why: str, *packages: str) -> Iterator[Proposal]:
    """These packages for the program that failed, in the environment that it runs in."""
    quoted = _quoted([*packages])
    with_them = f"--with {quoted.replace(' ', ' --with ')}"
    calls = re.findall(r"(?<![\w-])(?:uvx|uv tool run|uv run)(?= )", failed.command)
    places = _INSTALLED.findall(failed.output)
    if calls:
        if len(calls) == 1:  # else it's unknown which one failed
            yield Proposal(why, swaps=((calls[0], f"{calls[0]} {with_them}"),))
    elif "pipx run " in failed.command:
        return
    elif m := _TOOL.search(places[-1][0] + "/" if places else ""):
        if m[2]:
            yield Proposal(why, above=(f"pipx runpip {m[2]} install {quoted}",))
            return
        # uv forgets what it was told before, such as an extra: the README's own line once more.
        lines = re.findall(r"\buv tool install ([^\n;&|#]+)", failed.before)
        same = [x.strip() for x in lines if re.search(rf"(?<![\w-]){re.escape(m[1])}(?![\w-])", x)]
        yield Proposal(why, above=(f"uv tool install {with_them} {same[-1] if same else m[1]}",))
    else:
        run = "poetry run " if "poetry run " in failed.command else ""
        yield Proposal(why, above=(f"{run}{_pip(failed)} {quoted}",))


def _pip(failed: Failure) -> str:
    """How this README installs a package."""
    text = f"{failed.before}\n{failed.command}"
    if re.search(r"\buv\b", text) and not re.search(r"(?<!uv )\bpip3? install", text):
        return "uv pip install"
    return "pip install"


_LONG = re.compile(r"(?<=\s)[\u2013\u2014](?=\w)")
_CURLY = {"\u201c": '"', "\u201d": '"', "\u2018": "'", "\u2019": "'", "\u00a0": " "}


def _typography(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """An editor made a long dash of `--`, and curly quotes of straight ones."""
    swaps = [(m[0], ("--" if len(m[0]) > 2 else "-") + m[0][1:])
             for m in re.finditer(r"(?<=\s)[\u2013\u2014]\w[\w-]*", failed.command)]
    swaps += [(c, _CURLY[c]) for c in failed.command if c in _CURLY]
    if swaps:
        yield Proposal("a character that only looks like the right one", swaps=tuple(swaps))


_NO_OPTION = re.compile(
    r"(?:no such option|unrecognized (?:arguments?|option)|unknown (?:option|argument|flag|shorthand flag)"
    r"|unexpected argument|invalid option|flag provided but not defined)(?: found)?:?[ '\"`]*"
    r"(-{1,2}[A-Za-z][\w-]*)",
    re.IGNORECASE)
_OPTION = re.compile(r"(?<![\w-])--?[A-Za-z][\w-]*")


def _options(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """An option that the program doesn't have (any more)."""
    if (m := re.search(r"arguments are required: (--[\w-]+)", failed.output)) and m[1] not in failed.command:
        # argparse says so before it says which one it doesn't know.
        given = _OPTION.findall(failed.command)
        has = probe.look(f"{_program(failed, given[0])} --help | head -c 60000") if given else ""
        unknown = [o for o in given if has and o not in _OPTION.findall(has)]
        if len(unknown) == 1:
            yield Proposal("the option that the program needs", swaps=((unknown[0], m[1]),), guess=True)
        return
    if (m := _NO_OPTION.search(failed.output)) is None or m[1] not in failed.command:
        return
    program = _program(failed, m[1])
    told = probe.look(f"{program} --help | head -c 60000") if program else ""
    options = _OPTION.findall(f"{failed.output}\n{told}")
    options = [o for o in options if len(o) > 2 or len(m[1]) == 2]
    like = _instead(failed, m[1], options, "an option that the program has")
    longer = [o for o in dict.fromkeys(options) if o.startswith(m[1]) and o != m[1]
              # Which has a value if the README gives one: `--out x`.
              and (re.search(rf"{re.escape(m[1])}[= ][^-]", failed.command) is None) == (
                  re.search(rf"{re.escape(o)}[= ][\[<A-Z]", told) is None)] if len(m[1]) > 4 else []
    if not like and len(longer) == 1:  # `--out`, now `--output-dir`
        like = [Proposal("an option that the program has", swaps=((m[1], longer[0]),), guess=True)]
    yield from like
    if re.search(r"\bpip3? ", failed.command) and "uv pip" not in failed.command:
        yield Proposal("a newer pip may have the option", above=("pip install --upgrade pip",))


def _program(failed: Failure, but: str) -> str:
    """The program and its command that got this word: `demo serve` of `demo serve --prot 80`."""
    call = next((c for c in commands_in(failed.command) if but in [*c.args()]
                 or any(a.startswith(but + "=") for a in c.args())), None)
    if call is None:
        return ""
    words: list[str] = [call.name]
    for word in call.args():
        if word == but or word.startswith("-") and word != "-m":
            break
        words.append(word)
    return shlex.join(words) if all(re.fullmatch(r"[\w./:@-]+", w) for w in words) else ""


_NO_COMMAND = re.compile(
    r"(?:no such command|invalid choice|unknown (?:sub)?command|unrecognized (?:sub)?command"
    r"|command not recognized|no command named|missing script|no rule to make target"
    r"|^error command(?= \"[^\"\n]+\" not found))"
    r":?[ '\"`\u2018]*([A-Za-z][\w:.-]*)", re.IGNORECASE | re.MULTILINE)
_CHOICES = re.compile(r"\(?(?:choose from|possible values:|one of:?)([^)\n]{1,4000})", re.IGNORECASE)
_ONE_OF = re.compile(r"'([\w-]+)' is not one of ([^\n]{1,4000})")
_LISTED = re.compile(r"^[ \t|\u2502*]{1,8}([a-z][\w:-]+)(?=[ \t,:]|$)", re.MULTILINE)


def _words(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """A command, a script or a value that the program doesn't have."""
    if m := _ONE_OF.search(failed.output):
        yield from _instead(failed, m[1], re.findall(r"[\w-]+", m[2]), "one that the error names", 0.55)
        return
    if (m := _NO_COMMAND.search(failed.output)) is None:
        return
    word = m[1].rstrip(".:")
    if choices := _CHOICES.search(failed.output, m.start()):
        names = re.findall(r"[\w:-]+", choices[1])
        yield from _instead(failed, word, names, "one that the error names", 0.55)
        return
    kind = m[0].lower()
    if kind.startswith(("missing script", "error command")):
        listed = probe.look("node -p 'Object.keys(require(\"./package.json\").scripts).join(\" \")'").split()
        why = "a script that package.json has"
    elif kind.startswith("no rule"):
        rules = probe.look("cat [Mm]akefile GNUmakefile")
        listed = re.findall(r"^([A-Za-z][\w.-]*)[ \t]*:(?!=)", rules, re.MULTILINE)
        why = "a target that the Makefile has"
    else:
        program = _program(failed, word)
        listed = _LISTED.findall(probe.look(f"{program} --help | head -c 60000") if program else "")
        why = "a command that the program has"
    yield from _instead(failed, word, listed, why, 0.55)


def _own_program(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """The project's program goes by another name than in the README."""
    if m := re.search(r"([\w.-]+): command not found", failed.output):
        called = _same(m[1])
        if any(called.startswith(n) or n.startswith(called) for n in map(_same, failed.own) if n):
            yield from _instead(failed, m[1], probe.commands_of(failed.own),
                                "the program that the package installs", 0.4)


# Python programs that a README runs and forgets to install: the package of each.
_PROGRAMS = {name: name for name in (
    "alembic bandit black build cookiecutter coverage flake8 gunicorn hatch hypercorn invoke ipython isort "
    "jupyterlab maturin mkdocs mypy nox pre-commit pylint pyright pytest ruff scrapy streamlit tox twine "
    "uvicorn celery flask jupyter cython tensorboard").split()} | {
        "django-admin": "django", "sphinx-build": "sphinx"}


def _programs(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    m = re.search(r"([\w.-]+): command not found", failed.output)
    if m and (package := _PROGRAMS.get(m[1])) and re.search(
            r"\bpip3? install|\buv ", f"{failed.before}\n{failed.command}"):
        yield Proposal("nothing installs that program", above=(f"{_pip(failed)} {package}",))


_MORE_VALUES = re.compile(r"unexpected extra arguments? \(([^)\n]{1,300})\)")


def _repeats(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """`--server a b`, where the program wants `--server a --server b`."""
    if m := _MORE_VALUES.search(failed.output):
        swaps, words = [], failed.command.split()
        option = last = ""
        for word in words:
            if word.startswith("--"):
                option, last = word, ""
            elif option and last and word in m[1].split():
                swaps.append((f"{last} {word}", f"{last} {option} {word}"))
            last = word if option else ""
        if swaps:
            yield Proposal("the option takes one value at a time", swaps=tuple(swaps))


# -- files and folders

_NO_FOLDER = re.compile(r"\bcd: ([^\n]{1,200}?): No such file or directory")
_NO_FILE = [re.compile(p) for p in (
    r"can't open file '([^'\n]+)'", r"Could not open requirements file:[^\n]*'([^'\n]+)'",
    r"No such file or directory: '([^'\n]+)'",
    r"cannot (?:stat|access|open) ['\u2018]?([^'\u2019:\n]+)['\u2019]?:",
    r"File not found: `([^`\n]+)`", r"Cannot find module '(/[^'\n]+)'",
    r"file or directory not found: ([^\s:]+)", r"no required module provides package ([\w./-]+\.go)",
    r"(?:^|\n)stat ([\w./-]+\.go): no such file",
    r"(?:^|[: ])([\w./~-]*[\w-][\w.-]*/?): No such file or directory", r"Path '([^'\n]+)' does not exist")]
# What a tool needs in the folder that it runs in.
_PROJECT = [(re.compile(p, re.IGNORECASE), files) for p, files in (
    (r"does not appear to be a Python project|neither 'setup\.py' nor 'pyproject\.toml' found"
     r"|no `pyproject\.toml` found|could not find a pyproject\.toml", ("pyproject.toml", "setup.py")),
    (r"could not read package\.json|enoent[^\n]*package\.json|no package\.json"
     r"|could ?n[o']t find a package\.json|package\.json: No such file", ("package.json",)),
    (r"no targets specified and no makefile found", ("Makefile", "makefile")),
    (r"go\.mod file not found|cannot find main module", ("go.mod",)),
    (r"could not find `Cargo\.toml`", ("Cargo.toml",)),
    (r"does not appear to contain CMakeLists\.txt", ("CMakeLists.txt",)))]
_BESIDE = r"\( -name .git -o -name node_modules -o -name .venv -o -name venv -o -name site-packages " \
          r"-o -name .cache -o -name .tox \)"


def _find(probe: Probe, names: Iterable[str], folder: bool = False) -> list[str]:
    """Where the project has something of that name, the nearest first, from the current folder."""
    any_of = " -o ".join(f"-name {shlex.quote(n)}" for n in names)
    out = probe.look(
        f'here="$(pwd -P)"; top="$(git rev-parse --show-toplevel || echo "$here")"; '
        f'find "$top" -maxdepth 6 {_BESIDE} -prune -o -type {"d" if folder else "f"} \\( {any_of} \\) -print '
        f'| head -200 | while IFS= read -r p; do realpath --relative-to="$here" "$p"; done')
    found = [p for p in dict.fromkeys(out.split("\n")) if p and re.fullmatch(r"[\w./@+ -]+", p)]
    return sorted(found, key=lambda p: (p.count("/"), len(p), p))


def _missing(failed: Failure, probe: Probe) -> str:
    """The file that the command says isn't there, from the folder that it runs in. Else ""."""
    names = [m[1].strip() for pattern in _NO_FILE for m in pattern.finditer(failed.output)]
    here = probe.look("pwd -P").strip() + "/" if any(n.startswith("/") for n in names) else ""
    names = [n.removeprefix(here).removeprefix("./").rstrip("/") for n in names]
    return next((n for n in names if n and " " not in n and n[0] not in "/~"), "")


def _folders(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """`cd server` for what is in `app/server`, or for a clone that has another name."""
    if (m := _NO_FOLDER.search(failed.output)) is None:
        return
    to = m[1].strip("'\"").rstrip("/")
    name = posixpath.basename(to)
    call = re.search(rf"\bcd\s+([\"']?){re.escape(to)}/?\1(?=[\s;&)]|$)", failed.command)
    if not name or call is None:
        return

    def instead(path: str) -> tuple[tuple[str, str], ...]:
        return ((call[0], f"cd {shlex.quote(path)}"),)

    places = [p for p in _find(probe, [name], folder=True) if p not in (to, ".")][:_MOST_NEAR]
    here = probe.look("ls -d -- */").replace("/\n", "\n").split("\n")
    clones = [g.removesuffix(".git") for g in re.findall(
        r"git clone\s[^\n;&|]*?[/:]([\w.-]+?)/?(?=[\s;&|]|$)", f"{failed.before}\n{failed.command}")]
    clones = [c for c in dict.fromkeys(reversed(clones)) if c in here]
    # `cd mytool` after a clone of my-tool: that has a folder mytool, too, but isn't what is meant.
    named = [c for c in clones if _same(c) == _same(name)]
    sure = len(named) == 1 or not named and len(places) + len(clones) == 1
    for clone in named or clones:
        yield Proposal("the folder that the clone makes", swaps=instead(clone), guess=not sure)
    for p in places if not named else ():
        yield Proposal("where the project has that folder", swaps=instead(p), guess=not sure)
    if places:
        return
    for p in near(name, [h for h in here if h and h not in clones], 0.7):
        yield Proposal("a folder with a similar name", swaps=instead(p), guess=_same(p) != _same(name))


def _enter(folders: list[str]) -> Iterator[Proposal]:
    for f in folders[:_MOST_NEAR]:
        yield Proposal("where the project has that file", above=(f"cd {shlex.quote(f)}",),
                       guess=len(folders) > 1)


def _files(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """The command runs in the wrong folder, or a file has another name."""
    if _NO_FOLDER.search(failed.output):
        return
    wants = next((files for said, files in _PROJECT if said.search(failed.output)), None)
    if wants is not None:
        folders = list(dict.fromkeys(posixpath.dirname(p) for p in _find(probe, wants)))
        folders = [f for f in folders if f]
        yield from _enter(folders)
        return
    if not (path := _missing(failed, probe)):
        return
    name, folder = posixpath.basename(path), posixpath.dirname(path) or "."
    if name == "activate":
        return  # _environment
    beside = probe.look(f"ls -A -- {shlex.quote(folder)}").split("\n")
    if name == "requirements.txt" and not _find(probe, [name]):
        lists = probe.look("ls requirements/*.txt requirements[-_]*.txt").split()
        for other in lists[:_MOST_NEAR]:
            yield Proposal("a list of packages that the project has", swaps=((path, other),), guess=True)
    if re.match(r"(?:dist|build|lib|out)/", path) and probe.look(
            "node -p '!!require(\"./package.json\").scripts.build'").strip() == "true" and (
            "run build" not in failed.before):
        yield Proposal("nothing has built it yet", above=("npm run build",))
    example = re.compile(rf"{re.escape(name)}[._-]?(?:example|sample|template|dist)"
                         rf"|(?:example|sample|template)[._-]?{re.escape(name.lstrip('.'))}"
                         rf"|{re.escape(posixpath.splitext(name)[0])}[._-](?:example|sample|template)"
                         rf"{re.escape(posixpath.splitext(name)[1])}", re.IGNORECASE)
    for other in beside:
        if example.fullmatch(other) and other not in failed.command:
            there = posixpath.normpath(f"{folder}/{other}")
            yield Proposal("the project has an example of it",
                           above=(f"cp {shlex.quote(there)} {shlex.quote(path)}",))
    places = [p for p in _find(probe, [name]) if p != path and f"/{p}".endswith(f"/{path}")]
    folders = [f for f in dict.fromkeys(p[:-len(path)].rstrip("/") for p in places) if f]
    # First what changes nothing for the commands after it.
    if folders and path in failed.command:
        yield Proposal("where the project has that file", swaps=((path, posixpath.join(folders[0], path)),),
                       guess=len(folders) > 1)
    yield from _enter(folders)
    for other in beside if not folders and path in failed.command else ():
        if other != name and _EXAMPLE.search(name) and _EXAMPLE.sub("example", other) == (
                _EXAMPLE.sub("example", name)):
            yield Proposal("the project's example has another name", swaps=((name, other),))
    if not folders and path in failed.command:
        ending = posixpath.splitext(name)[1]
        for other in near(name, [b for b in beside if posixpath.splitext(b)[1] == ending], 0.7):
            yield Proposal("a file with a similar name", swaps=((name, other),),
                           guess=_same(other) != _same(name))


_EXAMPLE = re.compile(r"(?<![a-z])(?:example|sample|template|dist)(?![a-z])")
_CANT_WRITE = [re.compile(p) for p in (
    r"cannot create regular file ['\u2018]([^'\u2019\n]+)['\u2019]: (?:No such|Not a dir)",
    r"cannot move '[^'\n]+' to '([^'\n]+)': No such",
    r"[Ff]ailed to open the file ([^\n:]+): No such", r"tee: ([^\n:]+): No such")]


def _makes_folder(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """`cp a config/`, where nobody has made `config` yet."""
    if re.search(r"mkdir: cannot create directory [^\n]*: No such file", failed.output) and (
            re.search(r"\bmkdir (?!-p)", failed.command)):
        yield Proposal("the folder above it isn't there either", swaps=(("mkdir", "mkdir -p"),))
    to = next((m[1] for p in _CANT_WRITE if (m := p.search(failed.output))), "")
    if not to and (m := re.search(r">>?\s*([\w./~-]+/[\w.-]+)", failed.command)):
        to = m[1] if f"{m[1]}: No such file or directory" in failed.output else ""
    if folder := posixpath.dirname(to):
        yield Proposal("nothing has made the folder yet", above=(f"mkdir -p {shlex.quote(folder)}",))


def _permission(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    if m := re.search(r"(?:^|: )(\.?/?[\w./-]+): Permission denied", failed.output, re.MULTILINE):
        script = m[1]
        if re.match(rf"(?:\./)?{re.escape(script.removeprefix('./'))}(?:\s|$)", failed.command):
            yield Proposal("the file isn't marked as a program", above=(f"chmod +x {script}",))
            return
    outside = re.search(r"(?:permission denied|EACCES|not permitted)[^\n]{0,80}/(?:usr|etc|opt|var)/"
                        r"|/(?:usr|etc|opt|var)/[^\n]{0,120}(?:permission denied|EACCES)",
                        failed.output, re.IGNORECASE)
    first = failed.command.split(" ", 1)[0]
    if outside and first not in ("sudo", "cd", "export", "source") and not is_installer(failed.command):
        yield Proposal("only root may write there", swaps=((first, f"sudo {first}"),))


# -- the Python environment

_NO_MODULE = re.compile(r"No module named ['\"]?([\w.]+)")
_IS_THERE = '[ -z "$VIRTUAL_ENV$CONDA_PREFIX" ] && [ -f .venv/bin/activate ] && '


def _environment(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    enter = "source .venv/bin/activate"
    if "No virtual environment found" in failed.output:
        yield Proposal("said by the error", above=("uv venv", enter))
    elif "externally-managed-environment" in failed.output:
        yield Proposal("this Python only installs into an environment",
                       above=("python3 -m venv .venv", enter))
    if m := re.search(r"([\w.-]+)/bin/activate: No such file", failed.output):
        there = probe.look("ls -d .venv/bin/activate venv/bin/activate env/bin/activate").split()
        if there:
            yield Proposal("where the environment is", swaps=((f"{m[1]}/bin/activate", there[0]),))
        elif not re.search(r"\bvenv\b|virtualenv", failed.before):
            yield Proposal("nothing makes that environment", above=(f"python3 -m venv {m[1]}",))
    module = _NO_MODULE.search(failed.output)
    program = re.search(r"([\w.-]+): command not found", failed.output)
    if module and probe.look(f"{_IS_THERE}.venv/bin/python -c 'import {module[1].split('.')[0]}' && echo yes"
                             ).endswith("yes\n") or program and probe.look(
                                 f"{_IS_THERE}[ -x .venv/bin/{program[1]} ] && echo yes").endswith("yes\n"):
        yield Proposal("the README makes this environment and never enters it", above=(enter,))


# Packages whose module has another name.
_PACKAGES = {
    "attr": "attrs", "bs4": "beautifulsoup4", "crypto": "pycryptodome", "cv2": "opencv-python",
    "dateutil": "python-dateutil", "discord": "discord.py", "docx": "python-docx", "dotenv": "python-dotenv",
    "fitz": "pymupdf", "frontmatter": "python-frontmatter", "git": "gitpython",
    "hydra": "hydra-core", "jose": "python-jose",
    "jwt": "pyjwt", "magic": "python-magic", "multipart": "python-multipart", "openssl": "pyopenssl",
    "pil": "pillow", "pptx": "python-pptx", "psycopg2": "psycopg2-binary", "serial": "pyserial",
    "skimage": "scikit-image", "sklearn": "scikit-learn", "slugify": "python-slugify",
    "socketio": "python-socketio", "telegram": "python-telegram-bot", "usb": "pyusb", "yaml": "pyyaml",
    "zmq": "pyzmq",
}
# Those that nearly everyone means with a module of that name. Any other package that is only called like the
# missing module may be a stranger's: nobody should install it because unrot says so.
_KNOWN = frozenset("""
accelerate aiohttp altair anthropic black bokeh boto3 celery chromadb click colorama cryptography cupy cython
datasets diffusers django duckdb einops fastapi flask gensim gradio gunicorn h5py hatchling httpx
huggingface_hub imageio ipykernel ipython jax jinja2 joblib jupyter keras langchain langchain_openai
langgraph librosa lightgbm litellm loguru lxml matplotlib mcp meson mypy networkx nltk notebook numba numpy
omegaconf onnx onnxruntime openai openpyxl packaging pandas peft plotly polars prompt_toolkit
protobuf psutil psycopg pyarrow pybind11 pydantic pygments pymongo pytest redis requests rich ruff safetensors
scipy seaborn selenium sentence_transformers sentencepiece setuptools six soundfile spacy sqlalchemy starlette
statsmodels streamlit sympy tabulate tenacity tensorboard tensorflow tiktoken timm tokenizers toml tomli torch
torchaudio torchvision tornado tqdm transformers trl typer uvicorn wandb websockets wheel xgboost
""".split())


def _package(module: str) -> str:
    """The package that has it, "" if only its name says so."""
    return _PACKAGES.get(module.lower(), module if module in _KNOWN else "")


_GONE = frozenset({"imp", "distutils", "asynchat", "asyncore", "smtpd", "cgi", "telnetlib", "pipes", "crypt",
                   "imghdr", "sndhdr", "audioop", "pkg_resources"})  # another Python or setuptools has them
_WHOSE_EXTRA = """
import importlib.metadata as meta, re, sys
plain = lambda name: re.sub("[-_.]+", "-", name).lower()
wanted = {plain(name) for name in sys.argv[1:]}
for package in meta.distributions():
    for need in package.requires or []:
        extra = re.search("extra *== *.([^'\\"]+)", need)
        if plain(re.split("[^A-Za-z0-9._-]", need)[0]) in wanted:
            print("needs", package.metadata["Name"], extra[1] if extra else "-")
"""


def _modules(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """A Python module that nothing in the README installs."""
    if is_installer(failed.command) or (m := _NO_MODULE.search(failed.output)) is None:
        return
    if m[1].split(".")[0] == "distutils":
        yield from _install(failed, "Python 3.12 has no distutils any more, setuptools has", "setuptools")
    if "." in m[1] and f"-m {m[1]}" not in failed.command and not m[1].startswith("google."):
        return  # the package is there, and lacks that part: _moved_on
    module = m[1].split(".")[0]
    package = _package(module) or module
    if module in _GONE:
        return
    pip = _pip(failed)
    text = f"{failed.before}\n{failed.command}"
    if package_name(module) in {package_name(n) for n in failed.own} or probe.look(
            f"ls -d {module} src/{module} {module}.py").strip():
        if probe.look("ls pyproject.toml setup.py").strip() and not re.search(r"install (?:-e )?\.", text):
            yield Proposal("the README never installs the project", above=(f"{pip} -e .",))
        if at := probe.look(f"ls -d src/{module} ../{module} ../src/{module} {module}").split("\n")[0]:
            yield Proposal("the module is in the project",
                           above=(f"export PYTHONPATH={posixpath.dirname(at) or '.'}",))
        return
    if re.search(rf"-m {re.escape(m[1])}(?![\w.])", failed.command):
        ours = probe.look("ls -d */__main__.py src/*/__main__.py *.py").split()
        names = [posixpath.basename(posixpath.dirname(p)) or p.removesuffix(".py") for p in ours]
        yield from _instead(failed, m[1], names, "a module that the project has")
    lines = probe.look(f"python3 -I -c {shlex.quote(_WHOSE_EXTRA)} {package} {module}").split("\n")
    known = _package(module) != ""
    for line in lines:
        words = line.split()
        if len(words) == 3 and words[0] == "needs":
            known = known or package_name(words[1]) in {package_name(n) for n in failed.own}
            if words[2] != "-" and re.search(rf"(?<![\w-]){re.escape(package_name(words[1]))}(?![\w-])",
                                             text.lower().replace("_", "-")):
                yield Proposal("an extra of the package has it", above=(f"{pip} '{words[1]}[{words[2]}]'",))
    lists = probe.look(f"grep -lisE '^({re.escape(package)}|{re.escape(module)})([^A-Za-z0-9_-]|$)' "
                       "requirements*.txt requirements/*.txt").split()
    for name in lists[:2]:
        if name not in text:
            yield Proposal("a file of the project lists it", above=(f"{pip} -r {name}",))
    if (known or lists) and probe.on_pypi(package) == ("here",):
        yield from _install(failed, "nothing installs that module", package)


# -- packages that moved on

_HAS_PKG_RESOURCES = "setuptools<82"
_INSTALLED = re.compile(r"(/[^\s'\"]*?/site-packages)/((?:[A-Za-z_][\w-]*/){0,3}[A-Za-z_][\w-]*)")
_CHANGED = re.compile(r"cannot import name '[^'\n]+' from (?:partially initialized module )?"
                      r"'([A-Za-z_][\w.]*)'"
                      r"|module '([A-Za-z_][\w.]*)' has no attribute"
                      r"|No module named '([A-Za-z_]\w*\.[\w.]+)'")
# For each of these modules, whether its package has had a release since that breaks what came before, by its
# number, and which was the newest when the project's own release came out, or else its last commit. PyPI
# only knows the first if the project was installed from there: another one may have its name.
_WHAT_IS_NEWER = """
import datetime, importlib.metadata as meta, json, re, subprocess, sys, urllib.request
folder, own, modules = sys.argv[1], sys.argv[2].split(","), sys.argv[3].split(",")
plain = lambda name: re.sub("[-_.]+", "-", name or "").lower()
def releases(name):
    with urllib.request.urlopen("https://pypi.org/pypi/" + plain(name) + "/json", timeout=15) as told:
        found = json.load(told)["releases"]
    return {v: min(f["upload_time"] for f in files) for v, files in found.items()
            if files and not all(f["yanked"] for f in files)}
def numbers(version):
    if re.fullmatch("[0-9]+([.][0-9]+)*", version):
        return tuple(map(int, version.split("."))) + (0, 0)
packages, when = [], ""
for p in meta.distributions(path=[folder]):
    try:
        name, files = plain(p.metadata["Name"]), {f.as_posix() for f in p.files or ()}
        if name in own:
            if p.read_text("direct_url.json") is None:
                when = releases(name).get(p.version, "")
        elif name:
            packages.append((p.metadata["Name"], p.version, files))
    except Exception:
        continue
if not when:
    told = subprocess.run(["git", "log", "-1", "--format=%ct"], capture_output=True, text=True).stdout
    if told.strip():
        when = datetime.datetime.fromtimestamp(int(told), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
def owner(path):
    parts = path.split("/")
    while parts:
        at = "/".join(parts)
        has = [p for p in packages if at + ".py" in p[2] or any(f.startswith(at + "/") for f in p[2])]
        if has:  # several have a part of `google`: which one isn't known
            return has[0] if len(has) == 1 else None
        parts.pop()
seen = []
for module in modules if when else ():
    try:
        p = owner(module)
        if p is None or p in seen:
            continue
        seen.append(p)
        now = numbers(p[1])
        then = max((numbers(v), v) for v, at in releases(p[0]).items() if numbers(v) and at[:19] <= when[:19])
        if now and now[:2] > then[0][:2]:
            major, minor = then[0][:2]
            limit = str(major + 1) if now[0] > major else str(major) + "." + str(minor + 1)
            print("newer", p[0], p[1], then[1], limit)
    except Exception:
        continue
"""


def _moved_on(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """A package that the project needs has a new release that breaks it, and nothing keeps pip from it."""
    if is_installer(failed.command):
        return
    if m := re.search(r"\bpin ['\"`]([\w.-]+<[\d.]+)['\"`]", failed.output):
        yield from _install(failed, "said by the error", m[1])
    if re.search(r"No module named '?pkg_resources", failed.output):
        yield from _install(failed, "setuptools 82 dropped pkg_resources", _HAS_PKG_RESOURCES)
        return
    # rich breaks long paths into lines, in a box.
    output = re.sub(r"[ \t]*\u2502\n\u2502[ \t]*", "", failed.output)
    places = _INSTALLED.findall(output)
    if not places or not re.search(r"^[\w.]*(?:Error|Exception)\b", output, re.MULTILINE):
        return
    named = [next(filter(None, m.groups())).replace(".", "/") for m in _CHANGED.finditer(output)]
    folder = places[-1][0]
    modules: dict[str, str] = {}  # by package, about: one place in each is enough
    for path in [*reversed(named), *(path for at, path in reversed(places) if at == folder)]:
        modules.setdefault("/".join(path.split("/")[:2]), path)
    own = ",".join(package_name(n) for n in failed.own)
    told = probe.look(f"python3 -I -c {shlex.quote(_WHAT_IS_NEWER)} {shlex.quote(folder)} {shlex.quote(own)} "
                      f"{shlex.quote(','.join([*modules.values()][:_MOST_MODULES]))}", 90)
    for line in told.split("\n")[:3]:
        words = line.split()
        if len(words) == 5 and words[0] == "newer" and all(re.fullmatch(r"[\w.+-]+", w) for w in words):
            _, name, now, then, limit = words
            why = (f"{name} {now} is newer than this project, which came out when {then} was the newest. A "
                   "limit in its own dependencies would repair it for everyone")
            yield from _install(failed, why, f"{name}<{limit}")


_MOST_MODULES = 8

_NODE_MODULE = re.compile(r"Cannot find (?:module|package) '((?:@[\w.-]+/)?[\w-][\w.-]*)")


def _node_modules(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    if (m := _NODE_MODULE.search(failed.output)) or re.search(r"sh: \d*:? ?[\w-]+: not found", failed.output):
        if probe.look("[ -f package.json ] && [ ! -d node_modules ] && echo yes").strip() == "yes":
            yield Proposal("nothing installs what package.json lists", above=("npm install",))
        elif m and probe.look(f"grep -c '\"{m[1]}\"' package.json").strip() not in ("", "0"):
            yield Proposal("package.json lists that module", above=("npm install",))
    if "npm ci" in failed.command and "can only install with an existing package-lock" in failed.output:
        yield Proposal("the project has no package-lock.json", swaps=(("npm ci", "npm install"),))


# -- installs

_BUILDING = re.compile(r"build_meta|pyproject_hooks|requirements to build|[Ff]ailed to build"
                       r"|[Pp]reparing metadata|metadata-generation-failed|build backend|build-env|setup\.py"
                       r"|subprocess-exited-with-error")
_ALONE = re.compile(r"\b(uv pip install|uv sync|pip3? install)\b")


def _builds(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """A package that needs torch, say, to be built, and pip builds each in an empty environment."""
    m = _NO_MODULE.search(failed.output)
    call = _ALONE.search(failed.command)
    if not m or not call or not _BUILDING.search(failed.output):
        return
    module = m[1].split(".")[0]
    if module == "pkg_resources":
        needs = f"'{_HAS_PKG_RESOURCES}' wheel"
    elif module not in _GONE and (package := _package(module)):
        needs = " ".join(dict.fromkeys([package, "setuptools", "wheel"]))
    else:
        return
    if "--no-build-isolation" in failed.command:
        yield Proposal("the build needs it first", above=(f"{_pip(failed)} {needs}",))
    else:
        yield Proposal("the build needs it first", above=(f"{_pip(failed)} {needs}",),
                       swaps=((call[1], f"{call[1]} --no-build-isolation"),))


_NO_EXTRA = re.compile(
    r"(?<![\w.-])([\w.-]{1,100}) [\w.!+]{1,60} does not provide the extra '([\w.-]{1,100})'")
_LACKS_IT = re.compile(r"No module named|command not found")
_FOR_TESTS = ("dev", "develop", "development", "test", "tests", "testing")
_NO_PACKAGE = re.compile(r"No matching distribution found for ([\w.-]+)")
_VERSIONS = re.compile(r"\(from versions: ([^)\n]*)\)")


def _packages(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """PyPI has no such package, or no finished release of it."""
    if m := _lacks_extra(failed.output):
        extras = probe.extras_of(m[1])
        if extras:
            yield from _instead(failed, m[2], extras.named, why := "an extra that the package has")
            if m[2] in _FOR_TESTS and m[2] not in extras.named:
                for name in extras.named:
                    if name in _FOR_TESTS and name not in near(m[2], extras.named):
                        yield Proposal(why, swaps=((m[2], name),), guess=True)
    versions = _VERSIONS.search(failed.output)
    if versions and versions[1] != "none" and "--pre" not in failed.command and all(
            re.search(r"\d(?:a|b|rc|\.dev)\d", v) for v in versions[1].split(", ")):
        yield Proposal("it only has pre-releases", swaps=(("install", "install --pre"),))
        return
    missing = _NO_PACKAGE.search(failed.output)
    if missing is None or versions and versions[1] != "none":
        return
    name = missing[1]
    if package := _PACKAGES.get(name.lower()):
        yield Proposal("the package of that module has another name", swaps=((name, package),))
    if not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", failed.command):
        return
    mine = package_name(name) in {package_name(n) for n in failed.own}
    others = [n for n in failed.own if package_name(n) != package_name(name)]
    for other in near(name, others, 0.5):
        # Someone else may have a package of that name.
        if failed.slug and probe.on_pypi(other) == ("here",) and probe.look(
                f"curl -sfL https://pypi.org/pypi/{shlex.quote(other)}/json "
                f"| grep -ic {shlex.quote(f'github.com/{failed.slug}')}").strip() not in ("", "0"):
            yield Proposal("what the project's own files call it", swaps=((name, other),), guess=True)
    if (mine or near(name, others, 0.7)) and re.search(
            rf"install (?:-\S+ )*{re.escape(name)}(?:\s|$)", failed.command):
        if failed.slug:
            yield Proposal("PyPI doesn't have it, the repository does",
                           swaps=((name, f"git+https://github.com/{failed.slug}"),))
        elif probe.look("ls pyproject.toml setup.py").strip():
            yield Proposal("PyPI doesn't have it, this folder does", swaps=((name, "."),))


_NO_APT = re.compile(
    r"Unable to locate package ([\w.+-]+)|Package '([\w.+-]+)' has no installation candidate")
_LACKS = [(re.compile(p), kind) for p, kind in (
    (r"fatal error: ([\w./+-]+\.h(?:pp)?): No such file", "header"),
    (r"(?<![\w.+-])(lib[\w.+-]{1,80}): cannot open shared object", "library"),
    (r"cannot load library '(lib[\w.+-]+)'", "loaded"), (r"cannot find -l([\w+-]+)", "linked"),
    (r"\b(\w{2,40}) library not found", "linked"),
    (r"No package '([\w.+-]+)' found", "pc"), (r"Package '?([\w.+-]+)'?(?: was)? not found", "pc"),
    (r"Dependency \"?([\w.+-]+)\"? not found|Dependency lookup for ([\w.+-]+) with", "pc"),
    (r"\b(\w{2,40}) executable not found", "program"),
    (r"No such file or directory: '([a-z][\w-]*)'", "program"),
    (r"sh: \d+: ([\w-]+): not found", "program"), (r"line \d+: ([\w-]+): command not found", "program"),
    (r"Did not find (pkg-config)|(?i:(pkg-config) (?:script )?(?:could not be|not) found)", "program"))]
# Programs in a package of another name. For any other, Ubuntu's may not be the one that is meant.
_PACKAGE_OF = {"dot": "graphviz", "pdflatex": "texlive-latex-base", "gs": "ghostscript", "rg": "ripgrep",
               "java": "default-jre-headless", "psql": "postgresql-client", "convert": "imagemagick",
               "ifconfig": "net-tools", "7z": "p7zip-full", "protoc": "protobuf-compiler"}
# To apt-file, `^/?` is an error.
_WHERE = {"header": r"/{}$", "library": r"/{}$", "loaded": r"/{}[.-].*so[.0-9]*$",
          "linked": r"/lib{}\.so[.0-9]*$", "pc": r"/pkgconfig/{}\.pc$", "program": r"^/(usr/)?s?bin/{}$"}


def _system(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """What Ubuntu packages, and the README doesn't say: a header, a library, a program."""
    if m := _NO_APT.search(failed.output):
        name = m[1] or m[2]
        names = [n for n in probe.look("apt-cache pkgnames", 60).split() if n[:3] == name[:3]]
        yield from _instead(failed, name, names, "a package that Ubuntu has", 0.8)
        return
    lacks: list[tuple[str, str]] = []
    for pattern, kind in _LACKS:
        for m in pattern.finditer(failed.output):
            what = next((g for g in m.groups() if g), "")
            what = what.lower() if kind == "linked" else what
            if kind == "program" and _same(what) in map(_same, failed.own):
                continue  # Ubuntu's is another one
            if what and (what, kind) not in lacks and not re.match(
                    r"(?:python3?|pip3?|nvcc|nvidia-smi|docker|torch)$|libcuda|libnvidia", what):
                lacks.append((what, kind))
    if not lacks:
        return
    probe.look("sudo apt-get update; sudo DEBIAN_FRONTEND=noninteractive apt-get install -y apt-file; "
               "sudo apt-file update", 240)
    found: list[tuple[str, list[str]]] = []
    for what, kind in lacks[:3]:
        where = shlex.quote(_WHERE[kind].format(re.escape(what)))
        told = probe.look(f"apt-file search -x {where} | head -200", 60)
        packages = dict.fromkeys(m[1] for m in re.finditer(r"^([\w.+-]+): /", told, re.MULTILINE))
        builds = kind in ("header", "pc") or kind == "linked" and "cannot find -l" in failed.output

        def order(name: str, what: str = what, builds: bool = builds) -> tuple[bool, float, int, str]:
            like = difflib.SequenceMatcher(None, what.lower(), name.removesuffix("-dev")).ratio()
            return name.endswith("-dev") != builds, -like, len(name), name

        best = [n for n in sorted(packages, key=order) if n.endswith("-dev") or not builds]
        # A program of that name may be another one.
        if best and (kind != "program" or best[0] == what or re.search(r"[-_]config$", what)):
            found.append((what, best))
        elif kind == "program" and _PACKAGE_OF.get(what) in best:
            found.append((what, [_PACKAGE_OF[what]]))
    if len(found) > 1:  # most likely it lacks them all
        yield Proposal(f"the Ubuntu packages that have {', '.join(what for what, _ in found)}", above=(
            f"sudo apt-get install -y {' '.join(dict.fromkeys(names[0] for _, names in found))}",))
    for what, names in found:
        for package in names[:2]:
            yield Proposal(f"the Ubuntu package that has {what}",
                           above=(f"sudo apt-get install -y {package}",))


# -- what the error says itself

_REQUIREMENTS = r"(?:uv )?pip3? install (?:-U |--upgrade )?"
_SAID_INSTALL = [re.compile(p, re.MULTILINE) for p in (
    rf"[`'\"]({_REQUIREMENTS}[^`'\"\n]{{1,200}})[`'\"]", rf"^[ \t$>]+({_REQUIREMENTS}[^\n]{{1,200}}?)[ \t]*$",
    rf"(?<![\w`'\"-])({_REQUIREMENTS}(?:\"[^\"\n]+\"|'[^'\n]+'|[\w.\[\],=<>~!-]+))"
    r"(?=[.,;:)]?(?:\s(?!-)|$))")]
_GOES_ON = re.compile(r"[.,;:)]*\s+(?:to|for|and|or|first|in|if|then|before|with|the)\b.*|[.,;:)]+$")
_REQUIREMENT = re.compile(r"[\w'\".\[\],=<>~!/:@+-]+")
_INSTEAD = re.compile(r"(?:use|install) (?:the )?(?:PyPI )?['`\"]([\w-]+)['`\"] "
                      r"(?:package instead|rather than)",
                      re.IGNORECASE)
_SAID_RUN = re.compile(r"\b(?:run|try|execute|use)\b[^\n`']{0,60}[`']([a-z][\w.-]*(?: [\w./:=@\[\]-]+)+)[`']",
                       re.IGNORECASE)
_SAID_NEXT_LINE = re.compile(r"\b(?:run|execute) the following(?: command)?s?:?[^\w]{1,200}?"
                             r"((?:playwright|python3? -m|npx|uv|npm) [\w ./-]+)", re.IGNORECASE)
_SAID_OPTION = re.compile(r"\b(?:use|try|pass|add|with|specify|set|adding|using|passing)\b[^\n]{0,40}?"
                          r"[`'\" ](--[a-z][\w-]+(?:=[\w.-]*\w)?)(?![\w=-])", re.I)
_IN_THE_WAY = re.compile(r"\b(?:already (?:exists?|there|initiali[sz]ed)|not empty|would be (?:over|lost))",
                         re.IGNORECASE)
_SAID_VARIABLE = re.compile(
    r"\b(?:export|set)\s+[`'\"]?([A-Z][A-Z0-9_]{2,})=([\w./:~-]*[\w/])(?=[\s\"'`,;).]|$)")
_IN_BRACKETS = re.compile(r"[<>{}]|your|xxx|\.\.\.", re.I)
_GIT = re.compile(r"git (?:lfs (?:install|pull)|submodule (?:update|init)|init|fetch)\b")  # nothing gets lost


def _quoted(words: list[str]) -> str:
    """Each in quotes that needs them: to bash `a>=2` is `a`, and a file "=2"."""
    return " ".join(f"'{w}'" if w[0] not in "'\"" and re.search(r"[<>*!~\[]", w) else w for w in words)


def _said(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """The error itself says what to do."""
    said, output = "said by the error", failed.output
    if m := _INSTEAD.search(" ".join(output.split())):
        for word in re.findall(r"(?<=\s)[\w-]+", failed.command):
            if word != m[1] and word not in ("install", "pip") and (
                    word in m[1] or _PACKAGES.get(word) == m[1]):
                yield Proposal(said, swaps=((word, m[1]),))
    text = f"{failed.before}\n{failed.command}"
    for m in (m for pattern in _SAID_INSTALL for m in pattern.finditer(output)):
        command = _GOES_ON.sub("", m[1])
        words = command.split("install ", 1)[1].split()
        what = [w for w in words if w not in ("-U", "--upgrade")]
        if (what and command not in text and all(map(_REQUIREMENT.fullmatch, what)) and len(what) < 6
                and not re.search(r"<\w|[{}]|\byour|\.\.\.", command)
                and all(w.count("'") % 2 == w.count('"') % 2 == 0 for w in what)
                and not any(w.startswith("-") or w in ("pip", ".") for w in what)):
            command = " ".join([*command.split("install ", 1)[0].split(), "install", _quoted(words)])
            if command not in text:
                yield Proposal(said, above=(command,))
    names = {c.name for c in commands_in(text)} | {"playwright", "python", "npx", "npm", "uv", "poetry"}
    for m in (*_SAID_RUN.finditer(output), *_SAID_NEXT_LINE.finditer(output)):
        command = " ".join(m[1].split())
        if command.split()[0] in names and command not in text and not (
                _GRAVE | _HIDES).intersection(_words_of(command)) and (
                not command.startswith("git ") or _GIT.match(command)) and (
                not re.search(r"\bpip3?(?: install)?$|--upgrade pip$", command)):
            yield Proposal(said, above=(command,))
    for m in _SAID_VARIABLE.finditer(output):
        if f"{m[1]}=" not in text and not (_IN_BRACKETS.search(m[2]) or _UNSAFE_NAME.search(m[1])):
            yield Proposal(said, above=(f"export {m[1]}={m[2]}",))
    # A program that names many of its options says what else it can do, not what to do.
    # And how to go on although something is there already mostly means: without it.
    end = "\n".join(output.split("\n")[-12:])
    options = dict.fromkeys(m[1] for m in _SAID_OPTION.finditer(end) if m[1] not in failed.command
                            and not _NOT_THESE.match(m[1]) and not _IN_THE_WAY.search(end))
    for option in options if len(options) < 3 else ():
        yield Proposal(said, more=option)
    if "is not a main package" in output and "go install" in failed.command:
        yield Proposal("it is a library, not a program", swaps=(("go install", "go get"),))


# -- downloads

def _downloads(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    if re.search(r"\bcurl ", failed.command) and not re.search(
            r"\bcurl [^|]*(?:\s-[a-zA-Z]*L|--location)", failed.command) and re.search(
                r"Redirecting|30[1278] |Moved Permanently|not in gzip format|syntax error|^Found",
                failed.output, re.MULTILINE):
        yield Proposal("the address has moved, and curl only follows with -L", swaps=(("curl", "curl -L"),))
    if m := re.search(r"https://(?:raw\.githubusercontent\.com|github\.com)/[\w.-]+/[\w.-]+/[\w./-]*",
                      failed.command):
        def is_there(address: str) -> bool:
            return probe.look(f"curl -sfIL -o /dev/null {shlex.quote(address)} && echo yes").strip() == "yes"

        for old, new in (("master", "main"), ("main", "master")):
            there = m[0].replace(f"/{old}/", f"/{new}/", 1)
            if there != m[0] and is_there(there) and not is_there(m[0]):
                yield Proposal("the branch has another name now", swaps=((m[0], there),))
    if m := re.search(r"Remote branch ([\w./-]+) not found|pathspec '([\w./-]+)' did not match",
                      failed.output):
        branch = m[1] or m[2]
        address = re.search(r"https://[\w./-]+", failed.command)
        told = probe.look(f"git ls-remote {shlex.quote(address[0]) if address else 'origin'} 'refs/heads/*'"
                          + ("" if address else " || git for-each-ref 'refs/heads/*'"))
        branches = re.findall(r"refs/heads/(\S+)", told)
        yield from _instead(failed, branch, branches, "a branch that there is")
        other = {"master": "main", "main": "master"}.get(branch, "")
        if other in branches:
            yield Proposal("the branch has another name now", swaps=((branch, other),))


Rule = Callable[[Failure, Probe], Iterator[Proposal]]
_RULES: tuple[Rule, ...] = (
    _typography, _environment, _folders, _files, _makes_folder, _repeats, _options, _words, _own_program,
    _programs, _said, _builds, _packages, _moved_on, _modules, _node_modules, _system, _downloads,
    _permission)
