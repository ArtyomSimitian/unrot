"""Files that a README shows in full and tells its reader to make: "Create
`main.py` with:", a block titled `main.py`, "save the code as `counter.py`".
unrot writes them, as the reader would, so that `python main.py` can be tried
(design doc, 3.2). Rules only: what isn't clearly the whole file isn't
written, and the command that needs it can't be verified."""

import ast
import builtins
import json
import posixpath
import re
import tomllib
import warnings
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from functools import lru_cache

from unrot.parser import Block
from unrot.script import SHELL_LANGS, language, split_lines


@dataclass(frozen=True)
class ShownFile:
    name: str
    text: str
    line: int
    """README line of its first line."""
    guessed: bool = False
    """The README doesn't say that this code is the file: it only comes right
    before the command. What fails with it isn't the README's fault."""
    made: bool = False
    """The README says to make it, not only "See `demo.py`:"."""

    @property
    def certain(self) -> bool:
        """Whether this is all there is to the file. Of a config, there's no
        telling what else it needs."""
        return not self.guessed and _extension(self.name) in _PROGRAMS

    @property
    def is_env(self) -> bool:
        """A `.env`: it belongs where the commands run, and what the README
        shows is added to one that is there."""
        return self.name in _ENV_FILES


# The languages a fence may name for a file with this extension.
_LANGS = {
    "py": {"python", "py", "python3"}, "js": {"javascript", "js"}, "mjs": {"javascript", "js", "mjs"},
    "ts": {"typescript", "ts"}, "rb": {"ruby", "rb"}, "yaml": {"yaml", "yml"}, "yml": {"yaml", "yml"},
    "json": {"json", "jsonc", "json5"}, "toml": {"toml"}, "ini": {"ini", "cfg", "conf"},
    "cfg": {"ini", "cfg", "conf"}, "html": {"html"}, "sql": {"sql"}, "csv": {"csv"},
    "go": {"go", "golang"},
}
_PROGRAMS = {"py", "js", "mjs", "ts", "rb", "go"}
_ENV_FILES = {".env", ".env.local"}
_ENV_LANGS = {"", "env", "dotenv", "ini", "properties", "conf", "text", "txt", "plaintext"} | SHELL_LANGS
_ENV_NAME = re.compile(r"(?<![\w./~\\-])\.env(?:\.local)?(?![\w/-]|\.\w)")
_ENV_LINE = re.compile(r"\s*(?:#.*)?|([A-Z][A-Z0-9_]*)\s*=\s*(.*)")
# "Create a `.env` file:", "Now edit `.env` and set:", not "`.env` is what people already write:".
_FILL_ENV = re.compile(
    r"(?i)(?:^|[^\w\s]\s*|\b(?:and|or|then|to|now|next|first|please|must|should|just|let's)\s+)"
    r"(?:create|save|write|paste|put|add|edit|open|update|change|fill|set)\b")
# "If you want to use Postgres, set this in `.env`:": not every reader does it.
_NOT_FOR_ALL = re.compile(
    r"(?i)(?<![.\w-])(?:if|option(?:al|ally|s)?|can|could|may|might|want|prefer|overrid(?:e|es|ing)"
    r"|production|examples?|e\.g|instead|alternative(?:ly|s)?"
    r"|to (?:use|enable|disable|change|customi[sz]e))(?![\w-])")
_PART_NOT_FOR_ALL = re.compile(r"(?i)\b(?:optional(?:ly)?|production|alternatives?|if)\b")
_TO_ENV = re.compile(r"(?:cp|mv|copy)\s+\S+\s+(?:\./)?(\.env(?:\.local)?)\s*(?:#.*)?")
# What the reader is to fill in: `KEY=`, `KEY=...`, `KEY=<key>`, `ORG="ORG"`.
_FILL_IN = re.compile(
    r"(?i)\.\.\.|…|\*\*\*|<[^<>]+>|\$\(|`|x{3,}|(?<![a-z])you(?:r(?:user|name)?)?(?![a-z])"
    r"|change[-_ ]?(?:me|this)|replace|(?<![a-z])example\.|_here\b|/path/|path[-_]to")
_KEY_NAME = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|PASS|CREDENTIALS?|ID)S?$")
_KEY_VALUE = re.compile(
    r"(?i)\W*|(?:sk|pk|ghp|gho|hf|key|token|api[-_]?key|secret|github_pat|nvapi|gsk)[-_]?\w{0,12}")
_NAME = re.compile(r"(?<![\w./\\-])[A-Za-z][\w-]*(?:\.[\w-]+)*\.(?:" + "|".join(_LANGS) + r")(?![\w/-]|\.\w)",
                   re.ASCII)
_COMMENT = re.compile(
    r"\s*(?:#|//|<!--|/\*)\s*"
    r"(?:file(?:name)?\s*[:=]\s*|(?:save|put|store) (?:this|it)(?: code| file)? (?:as|in|to) )?"
    r"[`'\"]?([\w.-]+)[`'\"]?\s*(?:-->|\*/)?\s*",
    re.IGNORECASE)
_WITH = re.compile(
    r"(?i)\b(?:creat|sav|writ|past|put|updat|chang|edit|add|make|new file|named|called|contents?)")
_MAKE = re.compile(r"(?i)\b(?:creat(?:e|ing)|sav(?:e|ing)|writ(?:e|ing)|past(?:e|ing)|put|new file)\b")
_RUST_MAIN = re.compile(r"(?<![\w./-])(?:src/)?main\.rs(?![\w/-])")
_APPENDS = re.compile(r"(?i)\b(?:add|append|insert|edit)\b(?!\s+(?:an?\s+)?(?:new\s+)?(?:\S+\s+)?file\b)")
# "This creates a `config.yaml`:" shows what a command makes, not what to write.
_MADE = re.compile(r"(?i)\b(?:creates|generate[sd]|writes|produce[sd]|(?:will|to) (?:generate|produce))\b")
_SAVE_ABOVE = re.compile(
    r"(?i)\b(?:sav(?:e|ing)|put|past(?:e|ing)|copy|store)\s+"
    r"(?:this|that|it|the\s+(?:above\s+)?(?:code|script|example|snippet|file|program))\b")
# "... your code here", or a value that only the reader has.
_NOT_WHOLE = re.compile(
    r"(?im)^(?:[ \t]*(?:#|//)[ \t]*)?(?:\.\.\.|…)|^[ \t]*(?:#|//).*(?:\.\.\.|…)[ \t]*$"
    r"|\byour[\s_-]+(?:code|api|key|token|secret|password|username|account|project|model|data|file|path|email)"
    # a module of the reader's own
    r"|^[ \t]*(?:from|import)\s+(?:(?:my|your|our)_\w+|my(?:app|project|module|package|agent|lib)\w*"
    r"|app|src|project|services|handlers|routes|models|utils|settings|config)\b"
    r"|<your\b|\bYOUR_|\bsk-|\bxxx+|path/to/|\b(?:api_?key|token|password|secret)\s*[=:]\s*[\"']")
_MAX_CHARS = 100_000
_MOST_LINES = 200  # to look through for "Save the code above as ..."


def _extension(name: str) -> str:
    return posixpath.splitext(name)[1][1:].lower()


_A_COMMAND = re.compile(r"\s*(?:\$ )?(?:python3?|pip3?|uv|node|npm|npx|yarn|pnpm|bun|deno)[ \t]+[\w./-]")
# Also "your training script", but not "your config file".
_YOUR_SCRIPT = re.compile(r"\byour (?:(?:own |python |node )*(?:scripts?|programs?|code|files?|solutions?"
                          r"|apps?|bot)"
                          r"|(?:[\w-]+ ){1,2}(?:scripts?|programs?))\b", re.IGNORECASE)


def _fits(b: Block, name: str) -> bool:
    lang = language(b.info)
    return not b.indented and lang not in SHELL_LANGS and lang in _LANGS.get(_extension(name), ())


def _names_env(b: Block, above: Block | None) -> str | None:
    """`.env`, if the README has its reader put these lines in one: it says
    so, or the block right above is `cp .env.example .env`."""
    if language(b.info) not in _ENV_LANGS or not _sets_only(b.text):
        return None
    prose = b.prose_before or ""
    parts = [h for h, level in zip(b.headings, b.heading_levels, strict=True) if level > 1]
    if _NOT_FOR_ALL.search(prose) or any(_PART_NOT_FOR_ALL.search(text) for text in (*parts, *b.summary)):
        return None
    if not prose and above is not None and above.headings == b.headings:
        ran = [ln.strip().removeprefix("$ ") for ln in split_lines(above.text) if ln.strip()]
        if ran and (m := _TO_ENV.fullmatch(ran[-1])):
            return str(m[1])
    names = set(_ENV_NAME.findall(prose))
    if len(names) != 1 or len(prose) > 300 or _MADE.search(prose) or not _FILL_ENV.search(prose):
        return None
    return str(names.pop())


def _sets_only(text: str) -> bool:
    """Whether every line is a comment or `NAME=value`."""
    found = [_ENV_LINE.fullmatch(ln) for ln in split_lines(text)]
    return all(found) and any(m is not None and m[1] for m in found)


def _env_value(value: str) -> str:
    return re.sub(r"\s+#.*", "", value[:2000]).strip().strip("\"'")


def _env_values(text: str) -> dict[str, str]:
    found = (_ENV_LINE.fullmatch(ln) for ln in split_lines(text))
    return {m[1]: _env_value(m[2]) for m in found if m is not None and m[1]}


def _is_whole_env(text: str) -> bool:
    for line in split_lines(text):
        m = _ENV_LINE.fullmatch(line)
        if m is None or len(line) > 2000:
            return False
        if m[1]:
            value = _env_value(m[2])
            if _FILL_IN.search(value) or value == m[1] or (
                    _KEY_NAME.search(m[1]) and _KEY_VALUE.fullmatch(value)):
                return False
    return True


def _is_whole_go(text: str) -> bool:
    package = re.search(r"^package (\w+)", text, re.MULTILINE)
    return package is not None and text.count("{") == text.count("}") and (
        package[1] != "main" or re.search(r"^func main\(\)", text, re.MULTILINE) is not None)


def _is_whole_rust(text: str) -> bool:
    return text.count("{") == text.count("}") and (
        re.search(r"^(?:async )?fn main\(", text, re.MULTILINE) is not None)


def _undefined(tree: ast.AST) -> bool:
    """Whether Python code uses a name that it never sets: a part of a file."""
    used: set[str] = set()
    known = {*dir(builtins), "__file__", "__class__", "__annotations__"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            (used if isinstance(node.ctx, ast.Load) else known).add(node.id)
        elif isinstance(node, ast.alias):
            if node.name == "*":
                return False
            known.add(node.asname or node.name.split(".")[0])
        elif isinstance(node, ast.arg):
            known.add(node.arg)
        else:  # functions, classes, `except ... as e`, `case [*rest]`
            known |= {v for f in ("name", "rest") if isinstance(v := getattr(node, f, None), str)}
    return not used <= known


@lru_cache(maxsize=2000)
def is_whole(name: str, text: str) -> bool:
    """Whether this can be all of the file, with nothing left to fill in."""
    if not text.strip() or len(text) > _MAX_CHARS:
        return False
    if name in _ENV_FILES:
        return _is_whole_env(text)
    if _NOT_WHOLE.search(text):
        return False
    if _extension(name) == "go":
        return _is_whole_go(text)
    if _extension(name) == "rs":
        return _is_whole_rust(text)
    try:
        if _extension(name) == "py":
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                tree = ast.parse(text, name)
                compile(tree, name, "exec", dont_inherit=True)
            return not _undefined(tree)
        elif _extension(name) == "json":
            json.loads(text)
        elif _extension(name) == "toml":
            tomllib.loads(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return True


def _is_other_file(name: str, text: str) -> bool:
    """Whether Python code right above a command can't be the file `name` that it needs:
    settings, unless that is a settings file, or not what Django's manage.py has."""
    if name == "manage.py":
        return not re.search(r"\bexecute_from_command_line\b|\bsys\.argv\b|\bManager\(", text)
    return not re.search(r"(?:conf|config|settings)\.py$", name) and _only_sets_values(text)


def parse_python(code: str) -> ast.Module:
    """The README's Python code, without Python's own warnings about it (`"\\d"`) in unrot's output."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return ast.parse(code)


def _only_sets_values(text: str) -> bool:
    """Whether Python code does nothing when it runs: lines for a settings file."""
    try:
        body = parse_python(text).body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    return all(isinstance(s, (ast.Assign, ast.AnnAssign)) and not any(
        isinstance(n, (ast.Call, ast.Await)) for n in ast.walk(s)) for s in body)


def _first_line(b: Block) -> str:
    return next((ln.strip() for ln in split_lines(b.text) if ln.strip()), "")


def _names(text: str) -> set[str]:
    return set(_NAME.findall(text))


def told_name(b: Block) -> str | None:
    """The file that a README says a block is: in its fence, in a comment on
    its first line, or in the sentence above it."""
    names = _names(b.info.partition(" ")[2] or b.info.partition(":")[2])
    if not names and (m := _COMMENT.fullmatch(split_lines(b.text)[0][:300] if b.text else "")):
        names = _names(m[1])
    prose = b.prose_before or ""
    leads_in = prose.rstrip().endswith((":", "："))
    if not names and len(prose) <= 300 and not _APPENDS.search(prose) and not _MADE.search(prose) and (
            leads_in or _WITH.search(prose) and not _SAVE_ABOVE.search(prose)):
        names = _names(prose)
    name = next(iter(names)) if len(names) == 1 else None
    return name if name and _fits(b, name) else None


class ShownFiles:
    """The files that one README shows."""

    def __init__(self, blocks: Sequence[Block], markdown: str = "") -> None:
        self._lines = split_lines(markdown)
        self._blocks = [b for b in blocks if not b.indented]
        self._told = {b.index: told_name(b) for b in self._blocks}
        self._env = self._env_files()
        self._fitting: dict[str, list[Block]] = {}  # by extension

    def _env_files(self) -> list[tuple[int, ShownFile]]:
        """What to put in a `.env`, and where the README is done with it. Not if
        another block sets the same name to something else: one for each provider, say."""
        found = [(b, name) for above, b in zip([None, *self._blocks], self._blocks, strict=False)
                 if (name := _names_env(b, above)) is not None]
        values: dict[tuple[str, str], set[str]] = {}
        for b, name in found:
            for key, value in _env_values(b.text).items():
                values.setdefault((name, key), set()).add(value)
        return [(b.end_line, ShownFile(name, text, b.start_line, made=True)) for b, name in found
                if is_whole(name, text := b.text.replace("\r\n", "\n"))
                and all(len(values[name, key]) == 1 for key in _env_values(b.text))]

    def _before(self, line: int) -> list[Block]:
        return self._blocks[:bisect_left(self._blocks, line, key=lambda b: b.end_line)]

    def code_above(self, name: str, line: int) -> Iterator[Block]:
        """The code above README line `line` that is of the kind of the file `name`:
        not `python demo.py`, which some put in a fence for Python."""
        return (b for b in self._before(line) if _fits(b, name) and not _A_COMMAND.match(b.text))

    def says_yours(self, line: int) -> bool:
        """Whether "Run your script:" is above the block at README line `line`."""
        return any(_YOUR_SCRIPT.search((b.prose_before or "")[-300:]) for b in self._blocks
                   if b.start_line <= line <= b.end_line)

    def shares_part(self, code: Block, line: int) -> bool:
        """Whether that code and the block at README line `line` are under one heading."""
        return any(b.headings == code.headings for b in self._blocks if b.start_line <= line <= b.end_line)

    def file(self, name: str, line: int) -> ShownFile | None:
        """The file `name` as a reader has it at README line `line`, where a
        command needs it; None if the README doesn't show it."""
        before = self._before(line)
        here = next((b for b in self._blocks[len(before):][:1] if b.start_line <= line), None)
        ext = _extension(name)
        if ext not in self._fitting:
            self._fitting[ext] = [b for b in self._blocks if _fits(b, name)]
        fitting = self._fitting[ext][:bisect_left(self._fitting[ext], line, key=lambda b: b.end_line)]
        told = next((b for b in reversed(fitting) if self._told[b.index] == name), None)
        # The newest code of that kind that isn't said to be another file.
        last = next((b for b in reversed(fitting) if self._told[b.index] in (None, name)
                     and not _MADE.search((b.prose_before or "")[-300:])), None)
        if last is None:
            return None
        if last is told:
            return self._shown(name, last, guessed=False)
        if told is not None and _first_line(told) == _first_line(last):
            return self._shown(name, last, guessed=True)  # its next version
        if here is None or last.headings != here.headings:
            # Code further up: an example of something else, if the file is known.
            return self._shown(name, told, guessed=True) if told else None
        # Also in a list: "1. Save the code above as `main.go`", "2. Run it:".
        start = here.start_line - 1
        lines = [here.prose_before or "", *self._lines[max(last.end_line + 1, start - _MOST_LINES):start]]
        says = any(_SAVE_ABOVE.search(p) and _names(p) == {name} for p in (ln[:1000] for ln in lines))
        # Only an install may come in between.
        between = any(language(b.info) not in SHELL_LANGS
                      for b in before[bisect_right(before, last.end_line, key=lambda b: b.start_line):])
        if between or not (says or last.text.count("\n") >= 3):
            return None
        if not says and ext == "py" and _is_other_file(name, last.text):
            return None
        if says:
            self._told[last.index] = name
        return self._shown(name, last, guessed=not says, said=says)

    def main_file(self, name: str, line: int) -> ShownFile | None:
        """The program that `cargo run`, `go run .` or `node .` at README line `line` runs
        without naming it: `src/main.rs`, which the README has to name, `main.go` or `index.js`."""
        if name != "src/main.rs":
            shown = self.file(name, line)
            is_go = _extension(name) == "go"
            return shown if shown is None or not is_go or re.search(
                r"^package main\b", shown.text, re.MULTILINE) else None
        for b in reversed(self._before(line)):
            prose = b.prose_before or ""
            if language(b.info) in ("rust", "rs") and (
                    _RUST_MAIN.search(f"{b.info}\n{_first_line(b)[:300]}") or _RUST_MAIN.search(prose)
                    and len(prose) <= 300 and not _APPENDS.search(prose) and not _MADE.search(prose)):
                return self._shown(name, b, guessed=False)
        return None

    def made_before(self, line: int) -> Iterator[ShownFile]:
        """The files that the README had its reader make in the same section, for a
        command at README line `line` that may read them without naming them:
        `demo up` after "Create a `demofile.py`:"."""
        here = next((b for b in self._blocks if b.start_line <= line <= b.end_line), None)
        newest = {name: b for b in self._before(line) if (name := self._told[b.index]) is not None}
        for name, b in newest.items():
            # "Create it" and "Run it" under "Example", but not two parts of the whole README.
            beside = here is not None and here.headings[1:] and (
                here.headings[2:] or here.heading_levels[-2] > 1) and b.headings[:-1] == here.headings[:-1]
            if here is not None and (b.headings == here.headings or beside) and (
                    shown := self._shown(name, b, guessed=True)) is not None and shown.made:
                yield shown

    def env(self, line: int) -> Iterator[ShownFile]:
        """What the README had its reader put in a `.env` before README line
        `line`, in order. One with a key to fill in isn't written."""
        for end, shown in self._env:
            if end < line:
                yield shown

    def _shown(self, name: str, b: Block, guessed: bool, said: bool = False) -> ShownFile | None:
        text = b.text.replace("\r\n", "\n")
        first = text.partition("\n")[0][:300]
        made = said or _MAKE.search(b.prose_before or "") is not None or (
            _COMMENT.fullmatch(first) is not None and _MAKE.search(first) is not None)
        return ShownFile(name, text, b.start_line, guessed, made) if is_whole(name, text) else None

    def beside(self, line: int) -> Iterator[ShownFile | None]:
        """The other files the README has had its reader make by then, which
        that one may read; None for one that isn't whole."""
        newest = {name: b for b in self._before(line) if (name := self._told[b.index]) is not None}
        for name, b in newest.items():
            yield self._shown(name, b, guessed=False)
