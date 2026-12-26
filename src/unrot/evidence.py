"""How sure a failure is the README's fault, and whether an earlier step that
wasn't done could be the cause (docs/design.md, section 4).

In the study's review (READMEs unrot's author hadn't annotated), most failures
turned out to be unrot's mistake: it ran a sample, stood in the wrong folder or
lacked something of the reader's. The error tells the two apart fairly well. "No
matching distribution found" or "cannot import name" comes from the packages
themselves, wherever and however they are installed; "No such file" and an exit
code of 1 can be anything. So a failure with an error of the first kind is
`clear`, any other `unclear`.

The same errors say what could have caused them. A package that isn't on PyPI
isn't there because `docker run` was skipped above, but it may be there for the
Python of a skipped `conda create`. So a clear error is the README's also after
a step that couldn't be verified, unless what was left out there does something
that this kind of error can come from.

Both ways, no match only means "can't tell". Pure functions; report.py wires
them in.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass

from unrot.needs import error_lines
from unrot.rules import Simple, commands_by_line
from unrot.script import split_lines
from unrot.verdict import installs

CLEAR, UNCLEAR = "clear", "unclear"

# What a command that wasn't run would have changed for the ones after it.
_PYTHON, _VENV, _PACKAGES, _SOURCES, _FOLDER, _SETUP = (
    "python version", "virtual environment", "packages", "package sources", "folder", "a setup script")


@dataclass(frozen=True)
class Kind:
    what: str
    """For the report: what is wrong."""
    causes: frozenset[str]
    """What could be behind it, if an earlier step didn't do it."""


def _kind(what: str, *causes: str) -> Kind:
    return Kind(what, frozenset(causes))


PACKAGE = _kind("package not found", _PYTHON, _SOURCES, _SETUP)
EXTRA = _kind("the project has no such extra or group", _FOLDER)
BUILD = _kind("a package doesn't build", _PYTHON, _PACKAGES, _SETUP)
NO_VENV = _kind("no virtual environment", _VENV, _PYTHON, _SETUP)
IMPORT = _kind("an import fails", _PYTHON, _VENV, _PACKAGES, _FOLDER, _SETUP)
CLASH = _kind("the installed versions don't fit together", *IMPORT.causes)
WRONG_FOLDER = _kind("wrong folder after its own `git clone`")
OLD_PYTHON = _kind("needs another Python version, which the README doesn't say", _PYTHON)
LIBRARY = _kind("a system library is missing", _PYTHON, _PACKAGES, _SETUP)
LINK = _kind("dead link")
MOVED = _kind("its download address has moved, and the command doesn't follow it")
MISNAMED = _kind("what it installs isn't there under that name")
OPTION = _kind("no such option or command", _PYTHON, _VENV, _PACKAGES, _SETUP)
TOOL = _kind("the README doesn't install it", _SETUP)

_KINDS: tuple[tuple[Kind, re.Pattern[str]], ...] = tuple((kind, re.compile("|".join(patterns), re.MULTILINE))
                                                         for kind, patterns in (
    (NO_VENV, (r"^error: No virtual environment found",)),
    (EXTRA, (r"^error: (?:Extra|Group|Default group) `[^`\n]+` (?:\([^)\n]*\) )?is not defined in ",)),
    (PACKAGE, (
        r"^ERROR: No matching distribution found for ",
        r"^E: Unable to locate package |^E: Package '[^'\n]+' has no installation candidate$",
        r"^npm (?:ERR!|error) code E404$",
        r"^PackagesNotFoundError: ",
        r"^\W*Because [^\n]+ (?:was|were) not found in the package registry\b",
    )),
    (BUILD, (
        r"^\W*(?:ERROR|error): Failed (?:to build|building)\b",
        r"^\W*(?:ERROR|error): (?:failed-wheel-build-for-install|metadata-generation-failed)$",
        r"^\W*Failed to build `[^`\n]+`$|^hint: Build failures usually indicate a problem with the package",
        r"^pip\._vendor\.[\w.]+\.BackendUnavailable: ",
    )),
    (IMPORT, (r"^ImportError: cannot import name ", r"^ModuleNotFoundError: No module named ")),
    (CLASH, (
        r"^AttributeError: module '[\w.]+' has no attribute ",
        r"^TypeError: [\w.<>]+\(\) got an unexpected keyword argument ",
    )),
    (OLD_PYTHON, (r"^ERROR: Package '[^'\n]+' requires a different Python: ",)),
    (LIBRARY, (r"^(?:ImportError|OSError): lib[^\s:]+\.so[.\d]*: cannot open shared object file"
               r"|^OSError: \w+ library not found$",)),
    (LINK, (
        r"^curl: \(22\) [^\n]* 404$|^\S* ?[\d: -]*ERROR 404: Not Found\.$",
        r"^ERROR: HTTP error 404 while getting ",
        r"^fatal: Remote branch [^\n]+ not found in upstream origin$",
        r"^Error: File not found in (?:model|dataset|space) '",
    )),
    (MOVED, (r"^(?:ba|da)?sh: (?:line )?1: Redirecting\b[^\n]*: (?:command )?not found$",)),
    (MISNAMED, (r"^package \S+ is not a main package$",)),
    (OPTION, (
        r"^[\w. -]+: error: unrecognized arguments: ",
        r"^Error: No such (?:option|command)\b|^error: (?:unexpected argument|unrecognized subcommand) '",
        r"^no such option: -|^Error: Got unexpected extra argument",
    )),
))
# A bad connection looks like a package that doesn't exist.
_NETWORK = re.compile(
    r"Retrying \(Retry\(|Temporary failure in name resolution|Could not fetch URL|Read timed out"
    r"|\bConnectionResetError\b|\bETIMEDOUT\b|\bECONNRESET\b|\bEAI_AGAIN\b")
# A build that wants NVIDIA's compiler, or a clone inside pip that went wrong.
_NOT_THE_PACKAGE = re.compile(r"\bCUDA_HOME\b|\bnvcc\b|\bnvidia-smi\b"
                              r"|\bgit (?:clone|fetch|submodule)\b[^\n]* did not run")
# pip and npm mention their own new version, before or after the error.
_NEWS = re.compile(r"^(?:\[notice\]|npm notice\b)")
_NO_SKILL = re.compile(r"^\W*(?:\[\w+\] )?No matching skills found for: ", re.MULTILINE)
_MODULE = re.compile(r"^ModuleNotFoundError: No module named ['\"]([\w.]+)", re.MULTILINE)
# "Please install pytorch manually": it knows that the README leaves it to the reader.
_TOLD = re.compile(r"\b(?:please|you (?:need|have) to) (?:\w+ )?install\b", re.IGNORECASE)
_PYTORCH = re.compile(r"\bpytorch\b[^\n]*(?:\d|\binstall)|\binstall[^\n]*\bpytorch\b", re.IGNORECASE)
_NOT_THERE = re.compile(
    r": cd: [^\n]*: No such file or directory$|^ERROR: Could not open requirements file: "
    r"|^ERROR: (?:File \"setup\.py\"|Directory '[^'\n]*' is not installable"
    r"|[^\n]* does not appear to be a Python project)",
    re.MULTILINE)
_CLONE = re.compile(r"\bgit clone\b")
# The version of Python itself: the image has one, and says so in its own way.
_ONLY_PYTHON = re.compile(
    r"^E: (?:Unable to locate package|Couldn't find any package by \w+) '?python3\.", re.MULTILINE)
_APT = re.compile(r"^E: ", re.MULTILINE)
_NEAR_END = 40  # lines
# A module's package has another name often enough to matter here.
_PACKAGE_OF = {"cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn"}
_TESTS = re.compile(r"(?:^|[\s/])(?:pytest|unittest|tox|nox|mypy|ruff|pre-commit|tests?/\S+"
                    r"|(?:make|npm|npm run) (?:test|lint|check)\w*)(?=\s|$)")


def clear_error(output: list[str], command: str, above: str = "", readme: str = "",
                own: Collection[str] = ()) -> Kind | None:
    """What went wrong, if the error of a failed command (as screen lines)
    can't be from where or how unrot ran it. `above`: the block's commands
    before it. `own`: the names of the repo's package, which can't be imported
    from inside its unbuilt source."""
    if _TESTS.search(command):
        return None  # a test that fails says something about the code
    near = "\n".join(output[-_NEAR_END:])
    if _NETWORK.search(near):
        return None
    text = "\n".join(error_lines([line for line in output if not _NEWS.match(line)]))
    if _CLONE.search(above) and _NOT_THERE.search("\n".join(output[-3:] if not text else [text])):
        return WRONG_FOLDER  # the block says itself where the reader is
    kind = next((kind for kind, pattern in _KINDS if pattern.search(text)), None)
    if kind is None and _NO_SKILL.search(near):
        return MISNAMED  # followed by the ones that there are
    if kind is BUILD and "--no-build-isolation" in command:
        return None  # it needs what the README has the reader install first
    if kind is BUILD and _NOT_THE_PACKAGE.search(near):
        return None
    if kind is PACKAGE and len(_ONLY_PYTHON.findall(text)) == len(_APT.findall(text)) > 0:
        return None
    if kind is IMPORT:
        if _TOLD.search(text) or "partially initialized module" in text:
            return None
        if m := _MODULE.search(text):
            module = m[1].split(".")[0]
            if module == "torch" and _PYTORCH.search(readme):
                return None
            names = {module, module.replace("_", "-"), _PACKAGE_OF.get(module, module)}
            if module.replace("_", "-").lower() in own or any(installs(name, readme) for name in names):
                return None
    return kind


def left_to_reader(tool: str, readme: str) -> bool:
    """Whether the README lets a new user know that they need a tool, or that
    they don't: it links to it ("Prerequisites: [Poetry](...)"), or conda is
    one way to install and pip another."""
    name = re.escape({"uvx": "uv", "bunx": "bun"}.get(tool, tool))
    if tool in _CONDA and re.search(r"\bpip3? install\b", readme):
        return True
    link = rf"\[[^\]\n]*(?<![\w-]){name}(?![\w-])[^\]\n]*\]\(http"
    return re.search(link, readme, re.IGNORECASE) is not None


# -- what a command that wasn't run would have done -----------------------------------

_INSTALLERS = {"pip", "pip3", "pipx", "uv", "conda", "mamba", "micromamba", "apt", "apt-get", "npm", "yarn",
               "pnpm", "bun", "cargo", "go", "gem", "poetry", "pdm", "pipenv", "brew", "dpkg"}
_INSTALLS = {"install", "add", "sync", "i", "ci", "update", "upgrade", "create", "get", "-i"}
_CONDA = {"conda", "mamba", "micromamba"}
# What these install is for one app or assistant; later commands don't see it.
_APART = {"snap", "flatpak", "gh", "claude", "codex", "gemini"}
_SETS_UP = re.compile(r"(?:^|[-_./:])(?:set-?up|install(?:er)?|init|bootstrap|configure|deps|dependencies"
                      r"|build|sync|update|upgrade|activate|env)(?=$|[-_./:])", re.IGNORECASE)
_OLD_PYTHON = re.compile(r"python[23]?\.\d+$|python2$|pyenv$")
_SETTINGS = re.compile(r"(?:PATH|PYTHON\w*|PIP_\w+|UV_\w+|CONDA\w*|LD_\w+|\w*(?:FLAGS|_HOME))$")
_PROMPT = re.compile(r"^\s*(?:\([\w.-]+\) ?)?[$%] ", re.MULTILINE)


def effects(script: str) -> frozenset[str]:
    """What these commands, had they run, could have changed for later ones.
    Running a program (`demo "ask it something"`) or a container, logging in
    or setting a key changes nothing that an error above is about."""
    found: set[str] = set()
    for _, commands in commands_by_line(split_lines(_PROMPT.sub("", script))):
        for c in commands:
            found |= _effects(c)
    return frozenset(found)


def _other_version(arg: str) -> bool:
    """`--python=3.10`, `python=3.8`; `--python=python3` is the one that is there."""
    return re.match(r"(?:--)?python=(?!python3?$)", arg) is not None or arg == "--python"


def _effects(c: Simple) -> set[str]:
    name, args = c.name.rsplit("/", 1)[-1], c.args()
    if name in ("python", "python3") and args[:1] == ["-m"]:
        name, args = (args[1] if len(args) > 1 else ""), args[2:]
        if name in ("venv", "virtualenv"):
            return {_VENV}
    found = {_SETUP} if any(_SETTINGS.match(var) for var, _ in c.assigns) else set()
    if any("sources.list" in path or "/apt/" in path for path in c.writes):
        found.add(_SOURCES)
    if (_OLD_PYTHON.match(name) or args[:1] == ["python"]
            or any(map(_other_version, args))):
        found |= {_PYTHON, _VENV}
    if name in ("virtualenv",) or (name, *args[:1]) == ("uv", "venv"):
        found.add(_VENV)
    elif name in ("cd", "pushd") or name == "git":
        found.add(_FOLDER)
    elif name == "add-apt-repository":
        found.add(_SOURCES)
    elif name in _CONDA:
        found |= {_PYTHON, _VENV, _PACKAGES}
    elif name in _INSTALLERS:
        if any(a in _INSTALLS for a in args):
            found.add(_PACKAGES)
    elif name in ("source", "."):
        found |= {_VENV} if any("activate" in a for a in args) else {_SETUP}
    elif name in ("docker", "docker-compose", "podman", "export", "echo", *_APART):
        pass
    elif (name in ("sh", "bash", "zsh", "make", "just", "eval") or name.endswith(".sh")
          or _SETS_UP.search(c.name) or any(_SETS_UP.search(a) for a in args[:2])):
        found.add(_SETUP)
    return found


def may_come_from(kind: Kind, undone: Iterable[str]) -> bool:
    """Whether commands that weren't run (their scripts) could be the cause."""
    return any(kind.causes & effects(script) for script in undone)


_NEEDS_PYTHON = re.compile(
    r"^ERROR: Package '[^'\n]+' requires a different Python: "
    r"|^The currently activated Python version [\d.]+ is not supported by the project"
    r"|^ModuleNotFoundError: No module named '(?:imp|distutils)(?:\.[\w.]+)?'$", re.MULTILINE)


def needs_python(output: list[str]) -> bool:
    """Whether the error says that the project is for another Python version."""
    return _NEEDS_PYTHON.search("\n".join(output[-_NEAR_END:])) is not None


# -- the Python that a README asks for -----------------------------------------------------

# "Python" and what follows it in the same clause.
_ASKS = re.compile(r"\bpython(?=[^a-z\n]|\s*versions?\b)[^\n;]{0,80}", re.IGNORECASE)
_CLAUSE_END = re.compile(r"\.(?=\s|$)|(?<=.)\bpython\b", re.IGNORECASE)
_VERSION = re.compile(
    r"(?P<before>[<>≥≤]=?|[-–—~]"
    r"|\b(?:less than|lower than|below|under|up to|at least|newer than|to|through|until)\b)?"
    r"\s*v?(?<![\d.])3\.(?P<minor>\d{1,2})(?:\.(?:\d+|x|\*))?(?![\d.]*\d)"
    r"(?P<after>\+|\s*(?:or|and) (?:later|newer|higher|above|up|greater|lower|below|earlier|older)\b)?",
    re.IGNORECASE)


def wants_other_python(readme: str, minor: int) -> bool:
    """Whether the README says which Python 3 versions it is for, and 3.`minor`
    never is one of them. A lone "Python 3.10" is mostly a minimum, so it
    says nothing here."""
    said = []
    for m in _ASKS.finditer(re.sub(r"[`*_]|https?://\S+", "", readme)):
        clause = m.group()
        end = _CLAUSE_END.search(clause, 6)
        if (found := _versions(clause[:end.start()] if end else clause)) is not None:
            said.append(found)
    return bool(said) and not any(low <= minor <= high for low, high in said)


def _versions(clause: str) -> tuple[int, int] | None:
    """The first and last minor version that will do, going by a clause."""
    low, high = 0, 99
    plain: list[int] = []
    for m in _VERSION.finditer(clause):
        n, before, after = int(m["minor"]), (m["before"] or "").lower(), (m["after"] or "").lower()
        if before in ("<", "less than", "lower than", "below", "under", "until"):
            high = n - 1
        elif before in ("<=", "≤", "up to") or after.endswith(("lower", "below", "earlier", "older")):
            high = n
        elif before in ("to", "through", "-", "–", "—", "~") and plain:
            low, high = plain.pop(), n
        elif after or before in (">=", "≥", ">", "at least", "newer than"):
            low = n
        else:
            plain.append(n)
    if len(plain) > 1:  # "3.9, 3.10 or 3.11"
        return min(plain), max(plain)
    if plain and (low, high) != (0, 99):
        low = max(low, plain[0]) if not low else low
    return None if (low, high) == (0, 99) or low > high else (low, high)
