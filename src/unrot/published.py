"""What a repo publishes for Node.js, Go and Rust, by its own package.json,
go.mod and Cargo.toml files, and which commands it has (docs/design.md, section 3.2). A stranger's files:
read, never run, and none through a link."""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from functools import cache
from pathlib import Path
from typing import Any

MAX_BYTES = 256 * 1024  # of one file: tomllib takes seconds for a few megabytes
# A study must not hang on one repo, and no limit of the README's covers this.
_MOST_FOLDERS, _MOST_FILES, _MOST_BYTES = 20_000, 200, 1024 * 1024
# What others wrote, or what only a test needs.
_NOT_ITS_OWN = {"node_modules", "vendor", "third_party", "testdata", "fixtures", "__fixtures__", "target"}
_PYTHON = {"pyproject.toml", "setup.cfg", "setup.py"}
# "demo = demo.cli:main", in a string or on a line of its own
_ENTRY_POINT = re.compile(r"(?:^[ \t]*|['\"])([\w.-]+)[ \t]*=[ \t]*[\w.]+:\w", re.MULTILINE)
_EXAMPLES = re.compile(r"(?:examples?|demos?|samples?)", re.IGNORECASE)  # often without "private": true
_MODULE = re.compile(r"^module[ \t]+\"?([^\s\"]+)", re.MULTILINE)


@dataclass(frozen=True)
class Published:
    node: Mapping[str, Collection[str]] = field(default_factory=dict)
    """The npm packages, and the commands of each."""
    go: Mapping[str, str] = field(default_factory=dict)
    """The Go modules, and the folder of each."""
    rust: Mapping[str, Collection[str]] = field(default_factory=dict)
    """The crates, and the programs that they name."""
    programs: Collection[str] = frozenset()
    """The commands of all that is in the repo, published or not, Python's too."""
    python: Mapping[str, Collection[str]] = field(default_factory=dict, compare=False)
    """Its folders with a Python project ("." for itself), and the extras that each names. An empty one
    is a submodule that isn't here."""
    has: Mapping[str, Collection[str]] = field(default_factory=dict, compare=False)
    """Its folders with a package.json or a pyproject.toml, and the scripts, extras and groups of each."""
    packages: Collection[str] = field(default=frozenset(), compare=False)
    """What its Python projects are called, and all its npm packages, the private ones too."""
    maybe_more: bool = False
    """It has a file of a Python package, which may be published, or more files than were read."""

    @property
    def nothing(self) -> bool:
        """Whether it is only an app: people get it by its repo, and run it there."""
        return not (self.node or self.go or self.rust or self.maybe_more)


def published(root: Path) -> Published:
    """The packages of a repo, in any of its folders: a repo with an SDK for
    each language has them side by side."""
    node: dict[str, Collection[str]] = {}
    go: dict[str, str] = {}
    rust: dict[str, Collection[str]] = {}
    programs: set[str] = set()
    python: dict[str, set[str]] = {}
    asked_for: dict[str, set[str]] = {}
    packages: set[str] = set()
    has_python = False
    folders = files = size = 0
    for folder, below, names in os.walk(root):  # follows no links
        below[:] = sorted(d for d in below if d not in _NOT_ITS_OWN and not d.startswith("."))
        folders += 1
        here = Path(folder).relative_to(root).as_posix()
        if not below and not names:
            python[here] = set()
        for name in sorted({"package.json", "go.mod", "Cargo.toml", *_PYTHON} & {*names}):
            path = Path(folder, name)
            text = _text(path)
            files, size = files + 1, size + len(text)
            if files > _MOST_FILES or size > _MOST_BYTES:
                return Published(node, go, rust, frozenset(programs), python, asked_for, packages,
                                 maybe_more=True)
            if name == "go.mod":
                if m := _MODULE.search(text):
                    go.setdefault(m[1], here)
            elif name in _PYTHON:
                has_python = True
                python.setdefault(here, set()).update(_extras(name, text))
                if name == "pyproject.toml":
                    groups = _settings(name, text).get("dependency-groups")
                    asked_for.setdefault(here, set()).update(
                        _extras(name, text), groups if isinstance(groups, dict) else ())
                programs |= _python_commands(name, text)
                packages |= _python_names(name, text)
            elif name == "package.json":
                it = _settings(name, text)
                scripts = it.get("scripts")
                asked_for.setdefault(here, set()).update(scripts if isinstance(scripts, dict) else ())
                if isinstance(own := it.get("name"), str):
                    has = _commands(own, it.get("bin"))
                    programs.update(has)
                    packages.add(own)
                    if it.get("private") is not True:
                        node.setdefault(own.lower(), has)
            else:
                it = _settings(name, text)
                about = it.get("package")
                if isinstance(about, dict) and isinstance(own := about.get("name"), str):
                    bins = it.get("bin")
                    bins = bins if isinstance(bins, list) else []
                    named = [b.get("name") for b in bins if isinstance(b, dict)]
                    has = tuple(n for n in (own, *named) if isinstance(n, str))
                    programs.update(has)
                    if about.get("publish") is not False:
                        rust.setdefault(own.lower().replace("_", "-"), has)
        if folders >= _MOST_FOLDERS:
            break
    return Published(node, go, rust, frozenset(programs), python, asked_for, packages,
                     maybe_more=has_python or folders >= _MOST_FOLDERS)


def with_neighbours(ours: Published, folder: Path, top: Path) -> Published:
    """What a folder of a repo publishes, with the npm packages of the whole repo if npm would
    link those in there, unbuilt as they are: in a workspace. Only for a package that is
    published itself. In an example or an app, `npm install <neighbour>` is for the folder, as
    `go get` is in any. So is `cargo add`, but in a library of a workspace, such as demo-derive:
    there `cargo add demo` may make the two need each other, which cargo refuses. Not the
    `programs` of the rest: they are other packages', which this README may well have to install."""
    within = folder.relative_to(top)
    if any(map(_EXAMPLES.fullmatch, within.parts)):
        return ours
    node = ours.node and _in_workspace(within, read_settings(top / "package.json"))
    rust = (ours.rust and (folder / "src/lib.rs").is_file() and not (folder / "src/main.rs").exists()
            and "workspace" in read_settings(top / "Cargo.toml"))
    if not node and not rust:
        return ours
    around = published(top)
    return replace(ours, node={**around.node, **ours.node} if node else ours.node,
                   rust={**around.rust, **ours.rust} if rust else ours.rust)


def _in_workspace(folder: Path, settings: Mapping[str, Any]) -> bool:
    """Whether a folder of the repo is in the workspace of its top package.json, npm's or yarn's."""
    globs = settings.get("workspaces")
    globs = globs.get("packages") if isinstance(globs, dict) else globs
    found = False
    for glob in globs if isinstance(globs, list) else []:
        if isinstance(glob, str) and _fits(folder.parts, glob.removeprefix("!")):
            found = not glob.startswith("!")
    return found


def _fits(folder: tuple[str, ...], glob: str) -> bool:
    """Whether a glob names a folder. `*` stays in one folder, `**` is any number of them."""
    at = {0}  # how much of the path the glob can have used so far
    for part in Path(glob).parts:
        if part == "**":
            at = {*range(min(at, default=len(folder) + 1), len(folder) + 1)}
        else:
            at = {i + 1 for i in at if i < len(folder) and fnmatchcase(folder[i], part)}
    return len(folder) in at


def _commands(name: str, bins: object) -> tuple[str, ...]:
    if isinstance(bins, dict):
        return tuple(k for k in bins if isinstance(k, str))
    return (name.rpartition("/")[2],) if isinstance(bins, str) else ()


def _python_commands(name: str, text: str) -> set[str]:
    """The commands of a Python package, by what one of its files says."""
    if name != "pyproject.toml":
        return {*_ENTRY_POINT.findall(text)} if "_scripts" in text else set()
    it = _settings(name, text)
    project, tool = it.get("project"), it.get("tool")
    project = project if isinstance(project, dict) else {}
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    tables = (project.get("scripts"), project.get("gui-scripts"),
              poetry.get("scripts") if isinstance(poetry, dict) else None)
    return {name for table in tables if isinstance(table, dict) for name in table}


def _python_names(name: str, text: str) -> set[str]:
    """What one of a Python package's files says that it is called."""
    if name != "pyproject.toml":
        return {*re.findall(r"(?:^|[(,])[ \t]*name[ \t]*=[ \t]*['\"]?([\w.-]+)", text, re.MULTILINE)}
    it: Any = _settings(name, text)
    tool = it.get("tool")
    tables = it.get("project"), tool.get("poetry") if isinstance(tool, dict) else None
    return {own for table in tables if isinstance(table, dict) and isinstance(own := table.get("name"), str)}


# "[options.extras_require]" of a setup.cfg, up to the next table
_CFG_EXTRAS = re.compile(r"^\[options\.extras_require\][^\n]*\n((?:(?!\[)[^\n]*(?:\n|\Z))*)", re.MULTILINE)


def _extras(name: str, text: str) -> set[str]:
    """The extras that one of a Python package's files names; of a setup.py, any that it may."""
    if name == "setup.py":
        return {*re.findall(r"['\"]([\w.-]+)['\"]\s*(?::|\]\s*=)", text)} if "extras" in text else set()
    if name == "setup.cfg":
        m = _CFG_EXTRAS.search(text)
        return {*re.findall(r"^([\w.-]+)[ \t]*=", m[1], re.MULTILINE)} if m else set()
    it: Any = _settings(name, text)
    found: set[str] = set()
    for keys in ("project", "optional-dependencies"), ("tool", "poetry", "extras"):
        table = it
        for key in keys:
            table = table.get(key) if isinstance(table, dict) else None
        found |= {*table} if isinstance(table, dict) else set()
    return found


def _text(file: Path) -> str:
    try:
        # A link in a stranger's repo could go anywhere, /dev/zero say.
        if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_BYTES:
            return ""
        return file.read_text("utf-8")
    except (OSError, ValueError):
        return ""


# A place for packages that a repo sets for pip, uv, Poetry, npm or yarn. PyPI's test server has no more,
# and PyTorch's index only what goes with it.
_ELSEWHERE = re.compile(
    r"(?:index\]\]|index-url|(?:poetry|pdm)\.source|registry[ \t]*=|npmRegistryServer)(?:(?!https?://)[\s\S]){0,200}"
    r"https?://(?!\S{0,200}(?:\bpypi\.org|\bnpmjs\.org|\bdownload\.pytorch\.org))")


def other_index(folder: Path) -> bool:
    """Whether a folder has a setting for an index of its own, which may have what PyPI and npm lack."""
    return any(_ELSEWHERE.search(_text(folder / name)) for name in (
        "pyproject.toml", "uv.toml", "pip.conf", ".npmrc", ".yarnrc.yml"))


def read_settings(file: Path) -> dict[str, Any]:
    """What a TOML or JSON file says; {} if it isn't there, or not one to go by."""
    return _settings(file.name, _text(file))


def _settings(name: str, text: str) -> dict[str, Any]:
    try:
        value = json.loads(text) if name.endswith(".json") else tomllib.loads(text)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


_BUILD_FILES = {"makefile", "gnumakefile", "makefile.am", "justfile", "cmakelists.txt", "meson.build",
                "install.sh"}
_LONGEST = 300  # line of one: the patterns below take quadratic time
_COMPILED = (".c", ".cc", ".cpp", ".go", ".rs")
_ANY = (".sh", ".py", ".pl", ".rb", ".in", *_COMPILED)
# Not scripts/terraform.sh or src/redis.py: those are as often about another program.
_SOURCES = {".": _ANY, "bin": _ANY, "cmd": _ANY, "src": _COMPILED, "scripts": ()}
_BUILDS = (
    # TARGET := demo, BIN = $(BUILD)/demo. Not TOOLS or PACKAGES: those are what it needs.
    r"^[ \t]*(?:export[ \t]+)?(?:TARGET|BIN|PROG|PROGRAM|EXE|EXECUTABLE|CMD|bin_PROGRAMS"
    r"|(?:APP|PROJECT|BINARY|PACKAGE)(?:_?NAME)?|NAME)[ \t]*[:?+]?="
    r"[ \t]*[\"']?(?:[\w.$(){{}}/-]+/)?{}[\"']?\s*$",
    # demo: main.c
    r"^(?:[\w.$(){{}}/-]+/)?{}[ \t]*:[^=\n]*\.(?:c|cc|cpp|go|rs|o)\b",
    # install -m 755 build/demo $(PREFIX)/bin/
    r"(?:^|[;&])[ \t@-]*(?:sudo[ \t]+)?(?:install|cp|ln|mv)[ \t][^\n]*[/ \t\"']{}(?![\w./-])",
    r"^(?![^\n]*\b(?:curl|wget)\b)[^\n]*[ \t]-o[ \t]*[\"']?(?:[\w.$(){{}}-]{{1,60}}/){{0,9}}{}(?![\w.-])",
    r"^[ \t]*(?:add_executable|executable|project)[ \t]*\([ \t]*['\"]?{}(?![\w.-])",
)


def built_here(root: Path) -> Callable[[str], bool]:
    """Whether a program seems to be the repo's own, by its name: a source file near the top or a folder
    in cmd/ is called that, or what builds and installs the project names it. No proof: `published` has the
    commands that a package says it has."""
    @cache
    def files() -> tuple[frozenset[str], str]:
        names: set[str] = set()
        texts: list[str] = []
        size = 0
        for n, (folder, below, here) in enumerate(os.walk(root)):  # follows no links
            below[:] = sorted(d for d in below if d not in _NOT_ITS_OWN and not d.startswith("."))
            if n >= _MOST_FOLDERS or size >= _MOST_BYTES:
                break
            within = Path(folder).relative_to(root).as_posix()
            if within == "cmd":
                names.update(below)
            for name in here:
                if within in _SOURCES:
                    end = next((e for e in _SOURCES[within] if name.endswith(e)), "")
                    names.add(name.removesuffix(end))
                if name.lower() in _BUILD_FILES and size < _MOST_BYTES:
                    text = _text(Path(folder, name))
                    texts += [line for line in text.split("\n") if len(line) <= _LONGEST]
                    size += len(text)
        return frozenset(names), "\n".join(texts)

    @cache
    def built(program: str) -> bool:
        names, text = files()
        return program in names or any(
            re.search(b.format(re.escape(program)), text, re.MULTILINE) for b in _BUILDS)

    return built
