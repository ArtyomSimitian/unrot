"""What a README has an app of its reader's start, in the settings that it shows for that app: the project's
own server for an AI assistant, mostly (the Model Context Protocol). No step runs that command, but it is what
the project is for. `usage.start_command` starts it as the app would, up to its first answer.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass

from unrot.check import package_name
from unrot.parser import Block
from unrot.rules import commands_by_line
from unrot.script import SHELL_LANGS, language, split_lines


@dataclass(frozen=True)
class AppStart:
    """A command of the project's own package that an app starts."""
    line: int
    package: str
    """What to install for it, as the README spells it: `demo[mcp]`."""
    program: str
    """Empty for `python -m demo.server`."""
    module: str = ""
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    by_uvx: bool = False
    """uvx starts the program that is called like the package, and no other."""

    def ran_in(self, scripts: Iterable[str]) -> bool:
        """Whether one of these scripts has the same command. `demo --help` says little of `demo`."""
        words = [self.program, *self.args] if self.program else ["-m", self.module, *self.args]
        commands = [[w.text for w in c.words] for script in scripts
                    for _, line in commands_by_line(split_lines(script)) for c in line]
        return any(said[-len(words):] == words and not {*said[:-len(words)][:1]} - _RUNNERS
                   and "install" not in said for said in commands)


_SPEAKS_OF_SERVERS = re.compile(r"\bMCP\b|\bModel Context Protocol\b")
# With their words apart from the command: `claude mcp add demo -- uvx demo`.
_ADDS_SERVER = {"claude", "codex", "gemini", "qwen"}
_FLAGS = {"--refresh", "--upgrade", "-U", "-q", "--quiet", "--isolated", "--no-cache", "-n", "-y", "--yes"}
_WITH_VALUE = {"--python", "-p", "--index-strategy"}
# "--python 3.11": what it needs may have dropped that one, and has an older release for it.
_OLDER_PYTHON = r"\D*3\.(?:\d|1[01])(?!\d)"
# None of these is a program of the project's own. What `uv run` starts is of a clone.
_OTHERS = {"uv", "npx", "npm", "node", "bunx", "docker", "podman", "sh", "bash", "env", "cmd", "wsl", "conda",
           "poetry", "pdm", "hatch", "go", "cargo", "deno", "java"}
_RUNNERS = {"uv", "uvx", "pipx", "python", "python3"}
_SPEC = re.compile(r"([A-Za-z0-9][\w.-]*)(\[[\w, .-]+\])?(?:@latest)?")
_PROGRAM = re.compile(r"[A-Za-z0-9][\w.-]*")
_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.\w+)*")
# Also a string without an end, as looking for that from each of its quotes is slow.
_COMMENT = re.compile(r'("(?:[^"\\\n]|\\.)*"?)|//[^\n]*|/\*.*?\*/', re.DOTALL)
_LAST_COMMA = re.compile(r'("(?:[^"\\\n]|\\.)*"?)|,(?=\s*[\]}])')
_MOST_TEXT = 20_000


def _load(block: Block) -> object:
    """The settings of a block, if it has some: also with comments, or a part of a file."""
    if len(block.text) > _MOST_TEXT:
        return None
    if language(block.info) == "toml":
        try:
            return tomllib.loads(block.text)
        except (ValueError, RecursionError):
            return None
    text = _COMMENT.sub(lambda m: m[1] or "", block.text)
    text = _LAST_COMMA.sub(lambda m: m[1] or "", text).strip().rstrip(",")
    for whole in (text, f"{{{text}}}"):
        try:
            return json.loads(whole)
        except (ValueError, RecursionError):
            continue
    return None


def _commands_in(settings: object, depth: int = 0) -> Iterator[tuple[list[str], dict[str, str], bool]]:
    """Every command of these settings with its arguments, what the app sets for it, and whether it runs
    in a folder of its own, a clone mostly."""
    if depth > 8:
        return
    if isinstance(settings, dict):
        command, args = settings.get("command"), settings.get("args", [])
        words = [*(command if isinstance(command, list) else [command]),
                 *(args if isinstance(args, list) else [None])]
        if command and all(isinstance(w, str) for w in words):
            env = settings.get("env") or settings.get("environment")
            env = env.items() if isinstance(env, dict) else ()
            yield words, {k: v for k, v in env if isinstance(v, str)}, "cwd" in settings
        for value in settings.values():
            yield from _commands_in(value, depth + 1)
    elif isinstance(settings, list):
        for value in settings:
            yield from _commands_in(value, depth + 1)


def _added(text: str) -> Iterator[tuple[int, list[str], dict[str, str], bool]]:
    """The same for `claude mcp add demo -e KEY=x -- uvx demo`, with the line in the block."""
    for at, line in commands_by_line(split_lines(re.sub(r"(?m)^[^\S\n]*[$%] ", "", text))):
        for c in line:
            words = [w.text for w in c.words]
            if words[:1] and words[0] in _ADDS_SERVER and words[1:3] == ["mcp", "add"] and "--" in words:
                end = words.index("--")
                env = dict(w.split("=", 1) for before, w in zip(words, words[1:end], strict=False)
                           if before in ("-e", "--env") and "=" in w)
                if words[end + 1:]:  # else that is for the reader to add
                    yield at, words[end + 1:], env, False


def _read(words: list[str], own: Collection[str],
          installed: str) -> tuple[str, str, str, list[str], bool] | None:
    """package, program, module and arguments of a command, and whether uvx starts it; None if it isn't for
    the newest release of the project's own package and nothing else. `installed`: how the README installs
    that."""
    name, rest = words[0].replace("\\", "/").rpartition("/")[2].removesuffix(".exe"), words[1:]
    if name == "uv" and rest[:2] == ["tool", "run"]:
        name, rest = "uvx", rest[2:]
    if name == "uvx" or name == "pipx" and rest[:1] == ["run"]:
        rest, spec = rest[name == "pipx":], ""
        while rest and rest[0].startswith("-"):
            option, _, value = rest[0].partition("=")
            if option in ("--from", "--spec") and (value or rest[1:]):
                spec, rest = value or rest[1], rest[1 if value else 2:]
            elif option in _WITH_VALUE and (value or rest[1:]):
                if re.match(_OLDER_PYTHON, value or rest[1]):
                    return None
                rest = rest[1 if value else 2:]
            elif option in _FLAGS:
                rest = rest[1:]
            else:
                return None  # `--with x`, say
        if not rest or not (m := _SPEC.fullmatch(spec or rest[0])) or package_name(m[1]) not in own:
            return None
        program = rest[0].removesuffix(".exe") if spec else m[1]
        rest, package = rest[1:], m[1] + (m[2] or "")
        if program not in ("python", "python3"):
            return (package, program, "", rest, name == "uvx") if _PROGRAM.fullmatch(program) else None
        name = program
    else:
        package = installed
    if not package:
        return None
    if re.fullmatch(r"python[\d.]*", name):
        if len(rest) > 1 and rest[0] == "-m" and _MODULE.fullmatch(rest[1]):
            return package, "", rest[1], rest[2:], False
        return None
    others = _OTHERS | _ADDS_SERVER
    return (package, name, "", rest, False) if _PROGRAM.fullmatch(name) and name not in others else None


_INSTALLS = re.compile(r"(?:(?:python[\d.]* -m |uv )?pip[\d.]* install|pipx install|uv tool install|uv add) ")
_INSTALL_FLAGS = _FLAGS | {"--user", "--system", "--dev", "--force", "--reinstall", "--force-reinstall",
                           "--no-cache-dir", "--break-system-packages"}


def installed_as(own: Collection[str], scripts: Iterable[str]) -> str:
    """How these scripts install the newest release of the project's own package, with the most extras that
    any of them names, also from its source; "" if none does."""
    found: list[str] = []
    more: list[str] = []
    for command in (" ".join([c.name, *c.args()]) for script in scripts
                    for _, line in commands_by_line(split_lines(script)) for c in line if c.words):
        if not (m := _INSTALLS.match(command)):
            continue
        rest = [w for w in re.sub(rf"(?:--python|-p)[ =](?!{_OLDER_PYTHON})\S+", "",
                                   command[m.end():]).split()
                if w not in _INSTALL_FLAGS]
        # What is installed with it may keep a third package at an older release.
        if len(rest) == 1 and (m := _SPEC.fullmatch(rest[0])) and package_name(m[1]) in own:
            found.append(m[1] + (m[2] or ""))
        elif m := re.fullmatch(r"(?:(?:-e|--editable) )?\./?\[([\w, .-]+)\]", " ".join(rest)):
            more += [e for e in re.split(r" *, *", m[1]) if e not in ("dev", "test", "docs", *more)]
    spec = max(found, key=lambda spec: spec.count(",") + spec.count("["), default="")
    return f"{spec}[{','.join(more)}]" if spec and more and "[" not in spec else spec


# `/path/to/demo/.venv/bin/demo` may be of a clone then, with the versions of its lock file.
_FROM_CLONE = re.compile(r"\buv sync\b|\b(?:poetry|pdm) install\b"
                         r"|\bpip[\d.]* install(?= )[^\n]{0,200}?"
                         r"(?:(?:-e|--editable) |[ \"']\./?(?![^\s\"'`\[]))")


def app_starts(blocks: Iterable[Block], own: Collection[str], readme: str,
               installed: str) -> list[AppStart]:
    """What the README has an app start of the project's own package, by one of the names in `own`."""
    if not _SPEAKS_OF_SERVERS.search(readme):
        return []
    clones = _FROM_CLONE.search(readme)
    found: dict[tuple[str, str], AppStart] = {}
    for block in blocks:
        lang = language(block.info)
        told = ([(None, *it) for it in _commands_in(_load(block))]
                if not lang or lang in ("json", "jsonc", "json5", "toml") else
                [*_added(block.text)] if lang in SHELL_LANGS else [])
        for at, words, env, in_folder in told:
            of_clone = in_folder or "PYTHONPATH" in env or re.search(r"[/\\]", words[0]) and clones
            if any(name.startswith(("UV_", "PIP_")) for name in env) or (  # another index, say
                    it := _read(words, own, "" if of_clone else installed)) is None:
                continue
            package, program, module, args, by_uvx = it
            line = at if at is not None else _line_of(block, program or module)
            found.setdefault((program, module), AppStart(
                block.start_line + line, package, program, module, tuple(args), tuple(env.items()), by_uvx))
    return [*found.values()]


def _line_of(block: Block, name: str) -> int:
    """The line of the block, from 0, that names the program as a command, or anywhere."""
    lines = split_lines(block.text)
    spelled = re.compile(rf"[\"'/\\]{re.escape(name)}(?:\[[^\]]*\])?(?:@latest)?[\"']")
    said = [n for n, line in enumerate(lines) if spelled.search(line)]
    called = [n for n in said if re.search(r"command|args", "\n".join(lines[max(n - 3, 0):n + 1]))]
    return next(iter(called or said), 0)
