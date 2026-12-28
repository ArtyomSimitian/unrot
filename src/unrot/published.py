"""What a repo publishes for Node.js, Go and Rust, by its own package.json,
go.mod and Cargo.toml files, and which commands it has (docs/design.md, section 3.2). A stranger's files:
read, never run, and none through a link."""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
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
    python = False
    folders = files = size = 0
    for folder, below, names in os.walk(root):  # follows no links
        below[:] = sorted(d for d in below if d not in _NOT_ITS_OWN and not d.startswith("."))
        folders += 1
        for name in sorted({"package.json", "go.mod", "Cargo.toml", *_PYTHON} & {*names}):
            path = Path(folder, name)
            text = _text(path)
            files, size = files + 1, size + len(text)
            if files > _MOST_FILES or size > _MOST_BYTES:
                return Published(node, go, rust, frozenset(programs), maybe_more=True)
            if name == "go.mod":
                if m := _MODULE.search(text):
                    go.setdefault(m[1], path.parent.relative_to(root).as_posix())
            elif name in _PYTHON:
                python = True
                programs |= _python_commands(name, text)
            elif name == "package.json":
                it = _settings(name, text)
                if isinstance(own := it.get("name"), str):
                    has = _commands(own, it.get("bin"))
                    programs.update(has)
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
    return Published(node, go, rust, frozenset(programs), maybe_more=python or folders >= _MOST_FOLDERS)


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


def _text(file: Path) -> str:
    try:
        # A link in a stranger's repo could go anywhere, /dev/zero say.
        if file.is_symlink() or not file.is_file() or file.stat().st_size > MAX_BYTES:
            return ""
        return file.read_text("utf-8")
    except (OSError, ValueError):
        return ""


def read_settings(file: Path) -> dict[str, Any]:
    """What a TOML or JSON file says; {} if it isn't there, or not one to go by."""
    return _settings(file.name, _text(file))


def _settings(name: str, text: str) -> dict[str, Any]:
    try:
        value = json.loads(text) if name.endswith(".json") else tomllib.loads(text)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}
