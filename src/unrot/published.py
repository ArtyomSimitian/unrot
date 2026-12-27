"""What a repo publishes for Node.js, Go and Rust, by its own package.json,
go.mod and Cargo.toml files (docs/design.md, section 3.2). A stranger's files:
read, never run, and none through a link."""

from __future__ import annotations

import json
import os
import re
import tomllib
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_BYTES = 5 * 1024 * 1024
_MOST_FOLDERS, _MOST_FILES = 20_000, 2_000  # a study must not hang on one repo
# What others wrote, or what only a test needs.
_NOT_ITS_OWN = {"node_modules", "vendor", "third_party", "testdata", "fixtures", "__fixtures__", "target"}
_MODULE = re.compile(r"^module[ \t]+\"?([^\s\"]+)", re.MULTILINE)


@dataclass(frozen=True)
class Published:
    node: Mapping[str, Collection[str]] = field(default_factory=dict)
    """The npm packages, and the commands of each."""
    go: Mapping[str, str] = field(default_factory=dict)
    """The Go modules, and the folder of each."""
    rust: Mapping[str, Collection[str]] = field(default_factory=dict)
    """The crates, and the programs that they name."""


def published(root: Path) -> Published:
    """The packages of a repo, in any of its folders: a repo with an SDK for
    each language has them side by side."""
    node: dict[str, Collection[str]] = {}
    go: dict[str, str] = {}
    rust: dict[str, Collection[str]] = {}
    folders = files = 0
    for folder, below, names in os.walk(root):  # follows no links
        below[:] = sorted(d for d in below if d not in _NOT_ITS_OWN and not d.startswith("."))
        folders += 1
        for name in sorted({"package.json", "go.mod", "Cargo.toml"} & {*names}):
            files += 1
            path = Path(folder, name)
            if name == "go.mod":
                if m := _MODULE.search(_text(path)):
                    go.setdefault(m[1], path.parent.relative_to(root).as_posix())
            elif name == "package.json":
                it = read_settings(path)
                if isinstance(own := it.get("name"), str) and it.get("private") is not True:
                    node.setdefault(own.lower(), _commands(own, it.get("bin")))
            else:
                it = read_settings(path)
                about = it.get("package")
                if (isinstance(about, dict) and isinstance(own := about.get("name"), str)
                        and about.get("publish") is not False):
                    bins = it.get("bin")
                    bins = bins if isinstance(bins, list) else []
                    named = [b.get("name") for b in bins if isinstance(b, dict)]
                    rust.setdefault(own.lower().replace("_", "-"),
                                    tuple(n for n in (own, *named) if isinstance(n, str)))
        if folders >= _MOST_FOLDERS or files >= _MOST_FILES:
            break
    return Published(node, go, rust)


def _commands(name: str, bins: object) -> tuple[str, ...]:
    if isinstance(bins, dict):
        return tuple(k for k in bins if isinstance(k, str))
    return (name.rpartition("/")[2],) if isinstance(bins, str) else ()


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
    try:
        text = _text(file)
        value = json.loads(text) if file.name.endswith(".json") else tomllib.loads(text)
    except (ValueError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}
