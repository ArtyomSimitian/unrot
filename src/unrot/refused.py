"""Whether the project's own, installed program takes the lines of the README that nobody could run here, for
want of a key, a file or a GPU, say (docs/design.md, section 4). A line whose subcommand or option the program
doesn't have can't work, whatever the reader has.

The program isn't asked for its help: its script starts as it always does, up to where argparse, click or
Typer gets the words of the line, and then only the parser that it has built is asked.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from functools import lru_cache
from importlib.resources import files
from pathlib import Path
from shlex import quote

from unrot.check import package_name
from unrot.parser import Block, InlineCode
from unrot.rules import commands_by_line
from unrot.script import language, split_lines
from unrot.usage import NOT_NOW, for_another_version, installs

TIMEOUT = 60  # for all of them
MARK = "unrot-refused"
_MOST_LINES = 200
_BY_MODULE = "python -m "


@dataclass(frozen=True)
class Call:
    """A line of the README that starts one of the project's programs."""
    line: int
    program: str
    args: tuple[str, ...]


@dataclass(frozen=True)
class Refusal:
    call: Call
    kind: str
    """`command`, `option` or `module` (of `python -m`)."""
    word: str
    """What the program doesn't have, as the README spells it."""
    has: str
    """For a command: some that it has."""

    def of(self) -> str:
        """The program, or that of its commands which doesn't have it: `demo db`."""
        args = self.call.args
        above = args[:args.index(self.word)] if self.kind == "command" and self.word in args else ()
        return " ".join((self.call.program, *above))


    def says(self) -> str:
        """What is wrong, for the report."""
        if self.kind == "module":
            return f"the installed package has no module `{self.word}` to run"
        return f"`{self.of()}` has no {self.kind} `{self.word}`"


# Extras that bring no command.
_FOR_THE_DEVELOPER = {"dev", "test", "tests", "docs", "lint"}
_PROMPT = re.compile(r"\s*(?:\([\w.-]+\) ?)?[$%] ")
# Syntax, not a command: `demo add [NAME] ...`, `demo run|stop`. An address or a text in quotes may have them.
_SYNTAX = re.compile(r"[\[\]{}|]|\.\.\.|…")
_A_COMMAND = re.compile(r"[a-z][a-z0-9]*(?:[-_:][a-z0-9]+)*")
_AN_OPTION = re.compile(r"--?[A-Za-z][\w-]*")
_AN_OPTION_OF_YOURS = re.compile(r"--(?:option|flag|arg)s?\d*|--(?:your|my|some)[-_].*")
# Stand-ins that look like a command.
_STANDS_FOR_ONE = re.compile(r"(?:sub)?(?:command|cmd|task)\d*|args?|options?|flags?|name|action|foo|bar|x+"
                             r"|(?:do-)?something|my[a-z]+|(?:your|my|some)[-_].*")

# "With the demo-web plugin installed:", "New in 1.2:", "After a typo:", above a block.
_GONE = re.compile(
    r"\b(?:removed|dropped|replac(?:ed|es|ing)|formerly|instead of|soon|todo|there(?: is|['’]s) no"
    r"|does(?:n['’]t| not)|is(?:n['’]t| not) (?:an?|there|available|supported|implemented)"
    r"|not implemented|will be|wip|in development|(?:in|for) a (?:future|later))\b"
    r"|\b(?:is now|not|no|than|unlike) `", re.IGNORECASE)
_BROUGHT_BY = re.compile(
    r"\b(?:(?:plug-?in|extension|add-?on|(?:separate|companion|optional) package|typo)s?"
    r"|(?:your(?: own)?|custom) (?:commands?|tasks?|recipes?|scripts?|config\w*|settings)"
    r"|(?:new|coming|added|available|since) (?:in |with |from )?v?\d+\.\d+|unknown)\b", re.IGNORECASE)
# A text with a version, in any language, may be about another one. Not `demo --below 0.5`.
_A_VERSION = re.compile(r"(?<![\w./-])v?\d+\.\d+(?![\w.]*:)")
_CODE = re.compile(r"`[^`]*`")
_PLANS = re.compile(r"\b(?:road ?map|planned|milestones?|upcoming|coming soon)\b", re.IGNORECASE)
_IN_A_LIST = re.compile(r"\s|[-*+] |\d+[.)] |\||$")


# The Python or the address to install with. Not `-e`, `--with` or `-r`, which bring more.
_TAKES_A_VALUE = re.compile(
    r"(?<!\S)(?:--(?:python|(?:extra-)?index-url|index|find-links)|-[pif])(?:[ =]\S+|$)")
_INSTALLERS = {"pip", "setuptools", "wheel", "uv", "poetry", "pipx", "hatch"}
# They get libraries and tools, but nothing that a program in Python asks for commands.
_NOT_FOR_PYTHON = re.compile(
    r"(?:sudo (?:-\S+ )*)?(?:\w+=\S* )*(?:npm|yarn|pnpm|bun|vlt|apt|apt-get|brew|cargo|go|gem"
    r"|composer|bundle|dnf|yum|apk|pacman|choco|winget)\b")
_FROM_A_FOLDER = re.compile(r"\s['\"]?\.|^(?:uv sync|(?:poetry|pdm) install)\b")


def may_bring_more(line: str, own: Collection[str]) -> bool:
    """Whether a line that wasn't run may install something that adds commands to a program of the project,
    which is in Python and installed: a plugin, say."""
    ours, elsewhere = {*map(package_name, own), "", "py", "python", "src"}, False
    for part in map(str.strip, re.split(r"&&|\|\||[;|]", line)):
        if m := re.match(r"(?:cd|pushd)\s+(\S+)", part):
            elsewhere = package_name(m[1].strip("'\"./").rpartition("/")[2]) not in ours
        elif _NOT_FOR_PYTHON.match(part) and "py" not in part.partition("install")[2]:
            continue
        elif installs(part) and (elsewhere and _FROM_A_FOLDER.search(part) or not only_gets(part, own)):
            return True
    return False


def only_gets(line: str, own: Collection[str]) -> bool:
    """Whether a command installs the project itself and nothing else, by one of these names, its address or
    from its folder, or only what installs other things."""
    if re.match(r"(?:uv sync|(?:poetry|pdm) install)\b", line):
        return True
    m = re.match(r"(?:python[\d.]* -m |uv )?(?:pip[\d.]*|pipx|tool) (?:install|upgrade|reinstall) ([^;&|#]+)",
                 line)
    words = [w.strip("'\"") for w in _TAKES_A_VALUE.sub(" ", m[1] if m else "").split()
             if not w.startswith("-")]
    names = [re.sub(r"\[.*|[=<>~!@].*|(?:\.git)?(?:[@#].*)?$", "", w.split("://", 1)[-1].rpartition("/")[2])
             for w in words]
    ours = {*map(package_name, own), *_INSTALLERS}
    return bool(names) and all(re.fullmatch(r"\./?(?:\[.*\])?", w) or package_name(n) in ours
                               for w, n in zip(words, names, strict=True))


_MODULE = re.compile(r"[A-Za-z_]\w*(?:\.\w+)*")


def calls(block: Block, programs: Collection[str], first: int = 0, own: Collection[str] = ()) -> list[Call]:
    """The lines of a block, from README line `first` on, that start one of these programs, or with
    `python -m` a module of a package in `own`."""
    ours = {package_name(name) for name in own}
    lines = split_lines(block.text)
    if any(map(_PROMPT.match, lines)):  # the others are output
        lines = [_PROMPT.sub("", line, count=1) if _PROMPT.match(line) else "" for line in lines]
    found = []
    elsewhere = _ELSEWHERE.search(block.text) is not None
    for at, line in commands_by_line(lines):
        for c in line if block.start_line + at >= first else []:
            words = [w.text for w in c.words]
            words = words[2:] if words[:2] == ["uv", "run"] else words
            if not words or any(_SYNTAX.search(w.text) for w in c.words[-len(words):] if not w.quoted):
                continue
            if words[0] in programs:
                if not c.assigns:  # `DEMO_BETA=1 demo x`: that may be what brings it
                    found.append(Call(block.start_line + at, words[0], tuple(words[1:])))
            elif (len(words) > 2 and re.fullmatch(r"python[\d.]*", words[0]) and words[1] == "-m"
                  and not elsewhere and _MODULE.fullmatch(words[2])
                  and package_name(words[2].split(".")[0]) in ours):
                found.append(Call(block.start_line + at, f"{_BY_MODULE}{words[2]}",
                                  () if c.assigns else tuple(words[3:])))
    return found


# Python looks for modules in the folder that a block goes to, too.
_ELSEWHERE = re.compile(r"(?:^|[;&|]\s*|\$ )\s*(?:cd|pushd)\s|\bPYTHONPATH\b", re.MULTILINE)


def has_module(folder: Path, call: Call) -> bool:
    """Whether the project has, in any of its folders, the module that `python -m` is to run: then that is
    the one that the README may mean."""
    module = Path(*call.program.removeprefix(_BY_MODULE).split("."))
    return any(f"/{at}/".endswith(f"/{module}/") for path in folder.rglob(f"{module.name}*")
               for at in [path.relative_to(folder).with_suffix("")])


def inline_calls(codes: Iterable[InlineCode], programs: Collection[str]) -> list[Call]:
    """What a sentence or a table has one of these programs do, as `demo pull [--all]`, up to where it stops
    being a command. Not what the text calls old, planned or wrong."""
    found = []
    for code in codes:
        if _not_as_it_is(" ".join([*code.headings[-2:], code.prose])):
            continue
        text = _PROMPT.sub("", code.text, count=1).split("\n")[0]
        if m := _SYNTAX.search(text):  # `demo run|stop`: neither
            text = text[:m.start()] if text[:m.start()].endswith(" ") else text[:m.start()].rpartition(" ")[0]
        commands = [c for _, line in commands_by_line([text]) for c in line]
        words = [w.text for w in commands[0].words] if len(commands) == 1 and not commands[0].assigns else []
        words = words[2:] if words[:2] == ["uv", "run"] else words
        if len(words) > 1 and words[0] in programs and _A_COMMAND.fullmatch(words[1]):
            found.append(Call(code.line, words[0], tuple(words[1:])))
    return [*dict.fromkeys(found)]


@lru_cache(maxsize=2)  # a long paragraph has many commands
def _not_as_it_is(text: str) -> bool:
    """Whether a text may be about what was, will be, is wrong or comes with something else."""
    return any(said.search(text) for said in (NOT_NOW, _GONE, _BROUGHT_BY)) or (
        _A_VERSION.search(_CODE.sub("", text)) is not None)


def _above_list(readme: str, line: int) -> tuple[str, str]:
    """If a README line is in a list or a table: the paragraph above that, "Planned:", and all of its section
    up to there."""
    above = re.split(r"\r\n?|\n", readme)[:line]
    if not above or not _IN_A_LIST.match(above[-1]):
        return "", ""
    start = next((i for i in range(len(above) - 1, -1, -1) if re.match(r"#{1,6} ", above[i])), 0)
    section = above[start:]
    while above and _IN_A_LIST.match(above[-1]):
        above.pop()
    start = next((i for i in range(len(above) - 1, -1, -1) if not above[i].strip()), -1)
    return "\n".join(above[start + 1:]), "\n".join(section)


def brought_otherwise(block: Block) -> bool:
    """Whether the heading or the text above a block says that a plugin or another version has it."""
    return for_another_version(block) or _BROUGHT_BY.search(
        f"{block.headings[-1] if block.headings else ''} {block.prose_before or ''}") is not None


def may_know_better(refusal: Refusal, readme: str, blocks: Collection[Block], own: Collection[str],
                    worked: Iterable[str]) -> bool:
    """Whether the README may say why the program doesn't have it: the block is about another version, shows a
    mistake or needs a plugin. Or for a command, that an extra or a package brings it that no step which
    `worked` installed, or the reader's settings or code do (`"up": "x up"`, `[tasks.up]`, `def up():`,
    `commands/up.py`)."""
    of = next((b for b in blocks if b.start_line <= refusal.call.line <= b.end_line), None)
    if of and brought_otherwise(of):
        return True
    if of is None:
        above, section = _above_list(readme, refusal.call.line)
        if _not_as_it_is(above) or _PLANS.search(section):
            return True
    if refusal.kind == "module":  # `demo-server` may bring `demo.server`, or the reader writes it
        *_, above, last = ["", *refusal.word.split(".")]
        last = re.escape(last)
        return re.search(rf"(?<![\w-])(?<!-m ){re.escape(above)}[-_/.]{last}(?![\w-])|\b{last}\.py\b",
                         readme) is not None
    if refusal.kind != "command":
        return False
    text, word = readme, re.sub("[-_]", "[-_]", refusal.word)  # it has only letters and digits else
    for b in blocks:
        if language(b.info) in ("python", "py", "python3"):  # `gone = demo.gone()` is no setting
            text = text.replace(b.text, "")
    names = "|".join("[-_.]".join(map(re.escape, re.split("[-_.]", n))) for n in (*own, refusal.call.program))
    if re.search(rf"""(?m)["']{word}["']|^[^\w\n]*{word}["`*]*[ \t]*[:=]|[:=][ \t]*{word}[ \t]*$"""
                 rf"|^[ \t]*\[[^]\n]*\b{word}\]|\b(?:{names})[-_]{word}\b", text) or re.search(
            rf"(?i)\b(?:def|class|function) {word}\b|\b{word}\.(?:py|js|ts|sh|md|toml|ya?ml|json)\b", readme):
        return True
    extras = {e.strip() for found in re.findall(rf"(?i)(?:\b(?:{names})|[\s'\"]\.)\[([\w, -]+)\]", readme)
              for e in found.split(",")} - _FOR_THE_DEVELOPER
    # `uv sync --extra x` puts it in an environment that may not be the one asked.
    also = {*re.findall(r"--extra[ =]([\w-]+)|`([\w-]+)`\W{0,50} extra\b", readme)}
    installed = "\n".join(worked)
    return bool({e for pair in also for e in pair if e} - _FOR_THE_DEVELOPER) or not all(
        re.search(rf"\[[^\[\]]*\b{re.escape(e)}\b", installed) for e in extras)


def shorthand(command: str, output: str, line: int) -> list[Call]:
    """If a program refused `a/b/c`, which may be short for three of its commands, as in `demo skill a/b/c`:
    what tells. It takes the line with each of them, but not the last one of these, with `a-b-c`."""
    for c in (c for _, found in commands_by_line([command]) for c in found):
        words = [w.text for w in (c.words[2:] if [w.text for w in c.words[:2]] == ["uv", "run"] else c.words)]
        for n, word in enumerate(words[1:], 1):
            parts = word.split("/")
            if len(parts) > 1 and f"'{word}'" in output and all(
                    _A_COMMAND.fullmatch(p) and not _STANDS_FOR_ONE.fullmatch(p) for p in parts):
                return [Call(line, words[0], (*words[1:n], p)) for p in (*parts, "-".join(parts))]
    return []


def ask_command(asked: Iterable[Call]) -> str:
    """For the README's shell: what these programs' parsers don't have. Each runs with the Python that its
    script in `bin` names, pipx's say. That one starts in an empty folder, so that no file here is taken for a
    module of its own."""
    of: dict[str, list[tuple[int, tuple[str, ...]]]] = {}
    for n, c in enumerate([*asked][:_MOST_LINES]):
        of.setdefault(c.program, []).append((n, c.args))
    script = (files("unrot") / "parsers.py").read_text(encoding="utf-8")

    def its_python(program: str) -> str:
        if program.startswith(_BY_MODULE):
            return r'py="$(\builtin type -P python)" && '
        return (rf'p="$(\builtin type -P {quote(program)})" || p="$PWD/.venv/bin/"{quote(program)}; '
                r'''py="$(\builtin command -p head -n 3 -- "$p" 2>/dev/null | '''
                r'''\builtin command -p grep -aom1 '/[^ "'"'"']*python[0-9.]*')" && ''')

    ask = "; ".join(
        its_python(program) +
        r'( here=$PWD; \builtin cd -- "$(\builtin command -p mktemp -d)" && '
        rf'\builtin command -p timeout -s KILL {TIMEOUT // 2} "$py" -c {quote(script)} "$here" '
        rf"{quote(program)} {quote(json.dumps(lines))} </dev/null 2>/dev/null )"
        for program, lines in of.items())
    return f"( {ask} )"


def read_refusals(output: str, asked: Iterable[Call]) -> list[Refusal]:
    """What ask_command() printed, but only of what the README spells out."""
    these, found = [*asked], []
    for n, kind, word, has in re.findall(
            rf"^{MARK}\t(\d{{1,4}})\t(command|option|module)\t([^\t\n]*)\t([^\t\n]*)$", output,
            re.MULTILINE):
        call = these[int(n)] if int(n) < len(these) else None
        if call is None:
            continue
        if kind == "module":
            if call.program == _BY_MODULE + word:
                found.append(Refusal(call, kind, word, has))
            continue
        if not any(word == a or a.startswith(f"{word}=") for a in call.args):
            continue
        if (_AN_OPTION.fullmatch(word) and not _AN_OPTION_OF_YOURS.fullmatch(word) if kind == "option" else
                _A_COMMAND.fullmatch(word) and not _STANDS_FOR_ONE.fullmatch(word)):
            found.append(Refusal(call, kind, word, has))
    return found


def not_there(refusals: Iterable[Refusal]) -> list[str]:
    """The notes on commands that a sentence or a table names and the program doesn't have."""
    of: dict[tuple[str, str, str], set[int]] = {}
    for x in refusals:
        of.setdefault((x.of(), x.word, x.has), set()).add(x.call.line)
    said = [f"line{'s' * (len(at) > 1)} {', '.join(map(str, sorted(at)[:5]))}: the installed `{program}` has "
            f"no command `{word}`" + (f", only {has}" if has else "")
            for (program, word, has), at in of.items()]
    more = len(said) - 5
    return [*said[:4], f"{said[4]} (and {more} more like these)"] if more > 0 else said
