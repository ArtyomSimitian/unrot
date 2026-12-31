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
from dataclasses import dataclass
from typing import NamedTuple, Protocol

from unrot.check import is_installer, package_name
from unrot.needs import NETWORK, ONLY_THE_READER, commands_in
from unrot.planner import COULDNT_VERIFY, Step
from unrot.report import BlockReport, RunReport, screen_lines
from unrot.runner import SessionError
from unrot.script import statements
from unrot.usage import Extras
from unrot.verdict import UNCLEAR_ERROR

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


class Corrected(NamedTuple):
    markdown: str
    line: int
    """Where the corrected command starts now."""
    end: int
    removed: tuple[str, ...]
    added: tuple[str, ...]


# -- which step, and how a proposal changes the README ---------------------------------------------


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
    start, end = next(((a, z) for a, z in statements(step.script) if a <= at < z), (at, at + 1))
    readme_lines = step.line_map[start:end] or (b.line,)
    before = [s.script or "" for s in steps if s.block.index < b.index] + ["\n".join(lines[:start])]
    return Failure(b, min(readme_lines), max(readme_lines),
                   " ".join(re.sub(r"\\\n", " ", "\n".join(lines[start:end])).split()), lines[start].strip(),
                   "\n".join(screen_lines(b.output or ""))[-_MOST_OUTPUT:], "\n".join(before), own, slug)


_PROMPT = re.compile(r"[ \t>]*(?:(?:\([\w.-]+\) ?)?[$%#\u276f] )?")
# What a line does before the command that needs something: `cd demo && pip install .`
_FIRST = re.compile(r"(?:cd|pushd|mkdir|source|\.|export|git clone)\s[^;&|\n]*(?:&&|;)\s*")


def correct(markdown: str, failed: Failure, proposal: Proposal) -> Corrected | None:
    """The README with that proposal in it. None if its text isn't where the command should be."""
    lines = markdown.split("\n")
    old = lines[failed.line - 1:failed.end]
    if not old:
        return None
    at = old[0].find(failed.first)
    if failed.block.in_prose and at < 0:
        return None
    head = old[0][:at] if at >= 0 else (_PROMPT.match(old[0]) or [""])[0]
    new = [old[0][len(head):], *old[1:]]
    for before, after in proposal.swaps:
        word = re.compile((r"(?<![\w-])" if re.match(r"[\w-]", before) else "") + re.escape(before)
                          + (r"(?![\w-])" if before[-1:].isalnum() else ""))
        n = next((i for i, line in enumerate(new) if word.search(line)), None)
        if n is None:
            return None
        new[n] = word.sub(after.replace("\\", r"\\"), new[n], count=1)
    if proposal.more:
        new[-1] = _added(new[-1], proposal.more, failed)
    above: list[str] = []
    if proposal.above:
        begins = 0
        while m := _FIRST.match(new[0], begins):
            begins = m.end()
        if failed.block.in_prose or begins:
            new[0] = f"{new[0][:begins]}{' && '.join(proposal.above)} && {new[0][begins:]}"
        else:
            above = [head + text for text in proposal.above]
    new[0] = head + new[0]
    if [*above, *new] == old:
        return None
    lines[failed.line - 1:failed.end] = [*above, *new]
    same = [a == b for a, b in zip(old, new, strict=True)]
    return Corrected("\n".join(lines), failed.line + len(above), failed.end + len(above),
                     tuple(a for a, keep in zip(old, same, strict=True) if not keep),
                     (*above, *(b for b, keep in zip(new, same, strict=True) if not keep)))


def _added(line: str, more: str, failed: Failure) -> str:
    """The line with that at the end of its command: before a comment, or the text around `code`."""
    if failed.block.in_prose:
        return line.replace(failed.first, f"{failed.first} {more}", 1)
    m = re.search(r"\s+#\s.*$|\s*$", line)
    at = m.start() if m else len(line)
    return f"{line[:at]} {more}{line[at:]}"


# -- what became of it -----------------------------------------------------------------------------


class Outcome(NamedTuple):
    works: bool
    """Whether the command works now. Else it only gets past the error, to something that nobody
    but the reader has."""
    then: BlockReport | None
    """What goes wrong further down now, or, if it doesn't work yet, the step itself."""


def _wrong(b: BlockReport) -> bool:
    return b.status == "fail" or b.reason == UNCLEAR_ERROR and bool(b.exit_code)


def outcome(before: RunReport, after: RunReport, failed: Failure, corrected: Corrected) -> Outcome | None:
    """How the step did with the correction in it, None if that didn't help. Something above it that went
    well before and doesn't now is no help either."""
    was = {b.start_line: b for b in before.blocks}
    here = next((b for b in after.blocks if b.index == failed.block.index), None)
    if here is None or here.start_line not in was:
        return None
    if any(_wrong(b) and not _wrong(was.get(b.start_line, b)) for b in after.blocks if b.index < here.index):
        return None
    later = next((b for b in after.blocks if b.index > here.index and _wrong(b)), None)
    if here.status == "pass":
        return Outcome(True, later)
    if here.status not in ("fail", COULDNT_VERIFY) or here.line is None:
        return None
    if here.line > corrected.end:  # it got to a later command of the step
        return Outcome(True, here if _wrong(here) else later)
    if corrected.line <= here.line and (here.reason in ONLY_THE_READER or (
            here.reason == NETWORK and not is_installer(failed.command))):
        return Outcome(False, here)
    return None


# -- the rules -------------------------------------------------------------------------------------


def proposals(failed: Failure, probe: Probe) -> list[Proposal]:
    """What may repair it, the likeliest first, and guesses after all that the error or the project says."""
    found: list[Proposal] = []
    for rule in _RULES:
        with contextlib.suppress(SessionError):
            found += [p for p in rule(failed, probe) if p not in found]
    return sorted(found, key=lambda p: p.guess)


def _plain(name: str) -> str:
    return re.sub(r"[-_. ]+", "", name).lower()


def near(name: str, names: Iterable[str], least: float = 0.6) -> list[str]:
    """The names like this one, the most similar first."""
    def like(other: str) -> float:
        return difflib.SequenceMatcher(None, name.lower().strip("-"), other.lower().strip("-")).ratio()
    found = {n: like(n) for n in names if n != name}
    return sorted((n for n in found if found[n] >= least), key=lambda n: (-found[n], n))[:_MOST_NEAR]


def _instead(failed: Failure, name: str, names: Iterable[str], why: str,
             least: float = 0.6) -> list[Proposal]:
    """Similar names in place of this one. The same but for its dashes is no guess."""
    if not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", failed.command):
        return []
    like = near(name, names, least)
    return [Proposal(why, swaps=((name, n),), guess=_plain(n) != _plain(name)) for n in like]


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
    if (m := _NO_OPTION.search(failed.output)) is None or m[1] not in failed.command:
        return
    program = _program(failed, m[1])
    said = _OPTION.findall(failed.output)
    has = _OPTION.findall(probe.look(f"{program} --help | head -c 60000")) if program else []
    yield from _instead(failed, m[1], [o for o in (*said, *has) if len(o) > 2 or len(m[1]) == 2],
                        "an option that the program has")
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
    r"|command not recognized|no command named|missing script|no rule to make target)"
    r":?[ '\"`\u2018]*([A-Za-z][\w:.-]*)", re.IGNORECASE)
_CHOICES = re.compile(r"\(?(?:choose from|possible values:|one of:?)([^)\n]{1,4000})", re.IGNORECASE)
_ONE_OF = re.compile(r"'([\w-]+)' is not one of ([^\n]{1,4000})")
_LISTED = re.compile(r"^[ \t|\u2502*]{1,8}([a-z][\w:-]+)(?=[ \t,:]|$)", re.MULTILINE)


def _words(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """A command, a script or a value that the program doesn't have."""
    if m := _ONE_OF.search(failed.output):
        yield from _instead(failed, m[1], re.findall(r"[\w-]+", m[2]), "one that the error names", 0.3)
        return
    if (m := _NO_COMMAND.search(failed.output)) is None:
        return
    word = m[1].rstrip(".:")
    if choices := _CHOICES.search(failed.output, m.start()):
        yield from _instead(failed, word, re.findall(r"[\w:-]+", choices[1]), "one that the error names", 0.3)
        return
    kind = m[0].lower()
    if kind.startswith("missing script"):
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
        called = _plain(m[1])
        if any(called.startswith(_plain(n)) or _plain(n).startswith(called) for n in failed.own if n):
            yield from _instead(failed, m[1], probe.commands_of(failed.own),
                                "the program that the package installs", 0.4)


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
    r"(?:^|: )([\w./~-]*[\w-][\w.-]*): No such file or directory", r"Path '([^'\n]+)' does not exist")]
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
    names = [n.removeprefix(here).removeprefix("./") for n in names]
    return next((n for n in names if n and " " not in n and n[0] not in "/~" and n[-1] != "/"), "")


def _folders(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """`cd server` for what is in `app/server`, or for a clone that has another name."""
    if (m := _NO_FOLDER.search(failed.output)) is None:
        return
    to = m[1].strip("'\"")
    name = posixpath.basename(to.rstrip("/"))
    if not name or not re.search(rf"\bcd\s+[\"']?{re.escape(to)}", failed.command):
        return

    def instead(path: str) -> tuple[tuple[str, str], ...]:
        return ((f"cd {to}", f"cd {path}"),)

    here = probe.look("ls -d -- */").replace("/\n", "\n").split()
    clones = [g.removesuffix(".git") for g in re.findall(
        r"git clone\s[^\n;&|]*?[/:]([\w.-]+?)/?(?=[\s;&|]|$)", f"{failed.before}\n{failed.command}")]
    for clone in reversed(clones):
        if clone in here:
            yield Proposal("the folder that the clone makes", swaps=instead(clone))
    places = [p for p in _find(probe, [name], folder=True) if p != to.rstrip("/")]
    for p in places[:_MOST_NEAR]:
        yield Proposal("where the project has that folder", swaps=instead(p), guess=len(places) > 1)
    if not places:
        for p in near(name, here, 0.7):
            yield Proposal("a folder with a similar name", swaps=instead(p), guess=_plain(p) != _plain(name))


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
    beside = probe.look(f"ls -A -- {shlex.quote(folder)}").split("\n")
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
    yield from _enter(folders)
    if folders and path in failed.command:
        yield Proposal("where the project has that file", swaps=((path, posixpath.join(folders[0], path)),),
                       guess=len(folders) > 1)
    if not folders and path in failed.command:
        ending = posixpath.splitext(name)[1]
        for other in near(name, [b for b in beside if posixpath.splitext(b)[1] == ending], 0.7):
            yield Proposal("a file with a similar name", swaps=((name, other),),
                           guess=_plain(other) != _plain(name))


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
    module = _NO_MODULE.search(failed.output)
    program = re.search(r"([\w.-]+): command not found", failed.output)
    if module and probe.look(f"{_IS_THERE}.venv/bin/python -c 'import {module[1].split('.')[0]}' && echo yes"
                             ).endswith("yes\n") or program and probe.look(
                                 f"{_IS_THERE}[ -x .venv/bin/{program[1]} ] && echo yes").endswith("yes\n"):
        yield Proposal("the README makes this environment and never enters it", above=(enter,))


# Packages whose module has another name.
_PACKAGES = {
    "attr": "attrs", "bs4": "beautifulsoup4", "crypto": "pycryptodome", "cv2": "opencv-python",
    "dateutil": "python-dateutil", "docx": "python-docx", "dotenv": "python-dotenv", "fitz": "pymupdf",
    "git": "gitpython", "jwt": "pyjwt", "magic": "python-magic", "openssl": "pyopenssl", "pil": "pillow",
    "pptx": "python-pptx", "psycopg2": "psycopg2-binary", "serial": "pyserial", "skimage": "scikit-image",
    "sklearn": "scikit-learn", "usb": "pyusb", "yaml": "pyyaml", "zmq": "pyzmq",
}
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
    module = m[1].split(".")[0]
    package = _PACKAGES.get(module.lower(), module)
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
    lines = probe.look(f"python3 -I -c {shlex.quote(_WHOSE_EXTRA)} {package} {module}").split("\n")
    known = False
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
    if probe.on_pypi(package) == ("here",):
        yield Proposal("nothing installs that module", above=(f"{pip} {package}",),
                       guess=not (known or lists or module.lower() in _PACKAGES))


_NODE_MODULE = re.compile(r"Cannot find (?:module|package) '((?:@[\w.-]+/)?[\w-][\w.-]*)")


def _node_modules(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    if (m := _NODE_MODULE.search(failed.output)) or re.search(r"sh: \d*:? ?[\w-]+: not found", failed.output):
        if probe.look("[ -f package.json ] && [ ! -d node_modules ] && echo yes").strip() == "yes":
            yield Proposal("nothing installs what package.json lists", above=("npm install",))
        elif m:
            yield Proposal("nothing installs that module", above=(f"npm install {m[1]}",), guess=True)
    if "npm ci" in failed.command and "can only install with an existing package-lock" in failed.output:
        yield Proposal("the project has no package-lock.json", swaps=(("npm ci", "npm install"),))


# -- installs

_ALONE = re.compile(r"\b(uv pip install|uv sync|pip3? install)\b")


def _builds(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """A package that needs torch, say, to be built, and pip builds each in an empty environment."""
    m = _NO_MODULE.search(failed.output)
    call = _ALONE.search(failed.command)
    if not m or not call or m[1].split(".")[0] in _GONE:
        return
    module = m[1].split(".")[0]
    package = _PACKAGES.get(module.lower(), module)
    needs = " ".join(dict.fromkeys([package, "setuptools", "wheel"]))
    if "--no-build-isolation" in failed.command:
        yield Proposal("the build needs it first", above=(f"{_pip(failed)} {needs}",))
    else:
        yield Proposal("the build needs it first", above=(f"{_pip(failed)} {needs}",),
                       swaps=((call[1], f"{call[1]} --no-build-isolation"),))


_NO_PACKAGE = re.compile(r"No matching distribution found for ([\w.-]+)")
_VERSIONS = re.compile(r"\(from versions: ([^)\n]*)\)")


def _packages(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """PyPI has no such package, or no finished release of it."""
    if m := re.search(r"([\w.-]+) [\w.!+]+ does not provide the extra '([\w.-]+)'", failed.output):
        extras = probe.extras_of(m[1])
        if extras:
            yield from _instead(failed, m[2], extras.named, "an extra that the package has")
    versions = _VERSIONS.search(failed.output)
    if versions and versions[1] != "none" and "--pre" not in failed.command and all(
            re.search(r"\d(?:a|b|rc|\.dev)\d", v) for v in versions[1].split(", ")):
        yield Proposal("it only has pre-releases", swaps=(("install", "install --pre"),))
        return
    missing = _NO_PACKAGE.search(failed.output)
    if missing is None or versions and versions[1] != "none":
        return
    name = missing[1]
    if not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", failed.command):
        return
    mine = package_name(name) in {package_name(n) for n in failed.own}
    others = [n for n in failed.own if package_name(n) != package_name(name)]
    for other in near(name, others, 0.5):
        if probe.on_pypi(other) == ("here",):
            yield Proposal("what the project's own files call it", swaps=((name, other),), guess=True)
    if (mine or near(name, others, 0.7)) and re.search(rf"install {re.escape(name)}(?:\s|$)", failed.command):
        if failed.slug:
            yield Proposal("PyPI doesn't have it, the repository does",
                           swaps=((name, f"git+https://github.com/{failed.slug}"),))
        elif probe.look("ls pyproject.toml setup.py").strip():
            yield Proposal("PyPI doesn't have it, this folder does", swaps=((name, "."),))


_NO_APT = re.compile(
    r"Unable to locate package ([\w.+-]+)|Package '([\w.+-]+)' has no installation candidate")
_LACKS = [(re.compile(p), kind) for p, kind in (
    (r"fatal error: ([\w./+-]+\.h(?:pp)?): No such file", "header"),
    (r"(lib[\w.+-]+\.so[\w.]*): cannot open shared object", "library"),
    (r"cannot load library '(lib[\w.+-]+)'", "loaded"), (r"cannot find -l([\w+-]+)", "linked"),
    (r"(\w+) library not found", "linked"),
    (r"No package '([\w.+-]+)' found", "pc"), (r"Package '?([\w.+-]+)'?(?: was)? not found", "pc"),
    (r"Dependency \"?([\w.+-]+)\"? not found|Dependency lookup for ([\w.+-]+) with", "pc"),
    (r"(\w+) executable not found", "program"), (r"No such file or directory: '([a-z][\w-]*)'", "program"),
    (r"sh: \d+: ([\w-]+): not found", "program"), (r"line \d+: ([\w-]+): command not found", "program"),
    (r"Did not find (pkg-config)|(?i:(pkg-config) (?:script )?(?:could not be|not) found)", "program"))]
_WHERE = {"header": r"/{}$", "library": r"/{}$", "loaded": r"/{}[.-].*so[.0-9]*$",
          "linked": r"/lib{}\.so[.0-9]*$", "pc": r"/pkgconfig/{}\.pc$", "program": r"^/?(usr/)?s?bin/{}$"}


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

        if packages:
            found.append((what, sorted(packages, key=order)))
    if len(found) > 1:  # most likely it lacks them all
        yield Proposal(f"the Ubuntu packages that have {', '.join(what for what, _ in found)}", above=(
            f"sudo apt-get install -y {' '.join(dict.fromkeys(names[0] for _, names in found))}",))
    for what, names in found:
        for package in names[:2]:
            yield Proposal(f"the Ubuntu package that has {what}",
                           above=(f"sudo apt-get install -y {package}",))


# -- what the error says itself

_SAID_INSTALL = re.compile(r"(?<![\w-])((?:uv )?pip3? install (?:-U |--upgrade )?"
                           r"(?:\"[^\"\n]+\"|'[^'\n]+'|[\w.\[\],=<>~!-]+))")
_INSTEAD = re.compile(r"(?:use|install) (?:the )?(?:PyPI )?['`\"]([\w-]+)['`\"] "
                      r"(?:package instead|rather than)",
                      re.IGNORECASE)
_SAID_RUN = re.compile(r"\b(?:run|try|execute|use)\b[^\n`']{0,60}[`']([a-z][\w.-]*(?: [\w./:=@\[\]-]+)+)[`']",
                       re.IGNORECASE)
_SAID_NEXT_LINE = re.compile(r"\b(?:run|execute) the following(?: command)?s?:?[^\w]{1,200}?"
                             r"((?:playwright|python3? -m|npx|uv|npm) [\w ./-]+)", re.IGNORECASE)
_SAID_OPTION = re.compile(r"\b(?:use|try|pass|add|with|specify|set|adding|using|passing)\b[^\n]{0,40}?"
                          r"[`'\" ](--[a-z][\w-]+(?:=[\w.-]*\w)?)(?![\w=-])", re.I)
_SAID_VARIABLE = re.compile(r"\b(?:export|set)\s+[`'\"]?([A-Z][A-Z0-9_]{2,})=(\$\([^)\n]*\)|[^\s\"'`,;)]+)")
_IN_BRACKETS = re.compile(r"[<>{}]|your|xxx|\.\.\.", re.I)
# What makes an install or a download less safe, or hides an error, is nothing to put into a README.
_NOT_THESE = re.compile(r"--(?:help|version|verbose|debug|dry-run|list|quiet|force|insecure|trusted-host"
                        r"|no-check-\w+|no-verify\S*|break-system-packages|allow-\w+|disable-\w+|skip-\w+|ignore-\w+|yes)")


def _said(failed: Failure, probe: Probe) -> Iterator[Proposal]:
    """The error itself says what to do."""
    said, output = "said by the error", failed.output
    if m := _INSTEAD.search(" ".join(output.split())):
        for word in re.findall(r"(?<=\s)[\w-]+", failed.command):
            if word != m[1] and word not in ("install", "pip") and (
                    word in m[1] or _PACKAGES.get(word) == m[1]):
                yield Proposal(said, swaps=((word, m[1]),))
    text = f"{failed.before}\n{failed.command}"
    for m in _SAID_INSTALL.finditer(output):
        command = m[1].rstrip(".,")
        what = command.split()[-1].strip("'\"")
        if (command not in text and what not in ("install", "pip", "-r", "-e", "-U", "--upgrade", ".")
                and not what.startswith("-") and not _IN_BRACKETS.search(what)):
            yield Proposal(said, above=(command,))
    names = {c.name for c in commands_in(text)} | {"playwright", "python", "npx", "npm", "uv", "poetry"}
    for m in (*_SAID_RUN.finditer(output), *_SAID_NEXT_LINE.finditer(output)):
        command = " ".join(m[1].split())
        if command.split()[0] in names and command not in text and not _NOT_THESE.search(command) and (
                not re.search(r"\bpip3?(?: install)?$|--upgrade pip$", command)):
            yield Proposal(said, above=(command,))
    for m in _SAID_VARIABLE.finditer(output):
        if f"{m[1]}=" not in text and not _IN_BRACKETS.search(m[2]):
            yield Proposal(said, above=(f"export {m[1]}={m[2]}",))
    # A program that names many of its options says what else it can do, not what to do.
    options = dict.fromkeys(m[1] for m in _SAID_OPTION.finditer("\n".join(output.split("\n")[-12:]))
                            if m[1] not in failed.command and not _NOT_THESE.match(m[1]))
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
        told = probe.look(f"git ls-remote {shlex.quote(address[0]) if address else 'origin'} 'refs/heads/*'")
        branches = re.findall(r"refs/heads/(\S+)", told)
        yield from _instead(failed, branch, branches, "a branch that there is")
        other = {"master": "main", "main": "master"}.get(branch, "")
        if other in branches:
            yield Proposal("the branch has another name now", swaps=((branch, other),))


Rule = Callable[[Failure, Probe], Iterator[Proposal]]
_RULES: tuple[Rule, ...] = (
    _typography, _environment, _folders, _files, _makes_folder, _repeats, _options, _words, _own_program,
    _said, _builds, _packages, _modules, _node_modules, _system, _downloads, _permission)
