"""What the owner of a README should know that no step can show: a command that
isn't in a code block, and one that only works in unrot's container. Notes,
never a verdict."""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Callable, Collection, Iterable
from difflib import SequenceMatcher
from pathlib import Path

from unrot.check import is_installer
from unrot.commands import looks_like_commands
from unrot.parser import paragraphs, read_directive
from unrot.planner import Step
from unrot.rules import commands_by_line
from unrot.script import split_lines

# "ssh config manager", "docker" in a list of what is needed: words, too, unless one of these is there.
_OPTION = re.compile(r"\s--?[A-Za-z]|\\$", re.MULTILINE)
_SENTENCE = re.compile(r"[^\x00-\x7f]|[`*]|[.:,;!?]$|\]\(", re.MULTILINE)
_COMMENT = re.compile(r"<!--((?:(?!-->)[^\n])*)-->\s*$")
MOST = 5


def _skipped(above: str) -> bool:
    """Whether the lines above end with one of the README's comments for unrot."""
    return (m := _COMMENT.search(above)) is not None and read_directive(m[1]) is not None


def outside_blocks(markdown: str, steps: Collection[Step]) -> list[str]:
    """A note for commands that stand in the text like a paragraph of it: nothing runs them, and
    on the page their lines run together. They may have lost their code fence."""
    shown = {line for s in steps for line in range(s.block.start_line, s.block.end_line + 1)}
    all_lines = re.split(r"\r\n?|\n", markdown)
    found = []
    for first, lines in paragraphs(markdown):
        text = "\n".join(line.strip() for line in lines)
        if (looks_like_commands(text.split("\n")) and not _SENTENCE.search(text)
                and (_OPTION.search(text) or any(map(is_installer, text.split("\n"))))
                and shown.isdisjoint(range(first, first + len(lines)))
                and not _skipped("\n".join(all_lines[max(first - 3, 0):first - 1]))):
            found.append(f"lines {first}-{first + len(lines) - 1}" if len(lines) > 1 else f"line {first}")
    if not found:
        return []
    one = len(found) == 1 and "-" not in found[0]
    look, them = (("looks like a command, but isn't", "it") if one else
                  ("look like commands, but aren't", "them"))
    where = ", ".join(found) if len(found) <= MOST else (
        f"{', '.join(found[:MOST])} and {len(found) - MOST} more")
    return [f"{where} {look} in a code block, so unrot doesn't run {them}: is a line with ``` "
            "missing above and below?"]


_BRINGS_PYTHON = re.compile(
    r"conda\b|mamba\b|miniforge|\b(?:pyenv|asdf|mise|pixi|module load|docker run|pacman|dnf|yum)\b"
    r"|--default\b", re.IGNORECASE)


_WINDOWS = re.compile(r"venv\w*[\\/]+Scripts\b|^\W*Scripts[\\/]", re.IGNORECASE)


def python_or_python3(markdown: str, steps: Collection[Step]) -> list[str]:
    """A note for `python -m venv .venv` in a README that never says `python3`: Macs, Debian and
    Ubuntu only have `python` once an environment is active. unrot's container always has both."""
    if "python3" in markdown or _BRINGS_PYTHON.search(markdown):
        return []
    for s in steps:
        for at, commands in commands_by_line(split_lines(s.script or "")):
            if any("activate" in word for c in commands[:1] for word in (c.name, *c.args())):
                return []  # so there is one
            if any(c.name == "python" and c.args()[:2] == ["-m", "venv"] for c in commands):
                line = s.readme_line(at + 1)
                below = next(filter(str.strip, re.split(r"\r\n?|\n", markdown)[line:]), "")
                if _WINDOWS.search(below) and "bin/activate" not in below:
                    return []  # where it is `python`
                return [f"line {line} runs `python`: Macs, Debian and Ubuntu only have "
                        "`python3` until a virtual environment is active, so it can fail there. unrot's "
                        "container has both"]
    return []


_A_PATH = re.compile(r"(?:\./)?((?:(?!\.\./)[\w.-]+/)+[\w.-]+\.\w{1,6})(?=::|$)")
_NOT_THERE = re.compile(r"(?:no such|not found|does(?:n't| not) exist|can(?:'t|not| not) (?:open|find|stat)"
                        r"|could(?:n't| not) (?:open|find))", re.IGNORECASE)
_RUNS_A_FILE = re.compile(r"python[\d.]*|bash|sh|node")
_ELSEWHERE = re.compile(r"(?:--(?:directory|prefix|project|cwd)\b|-C$)")
_MOST_FILES = 50_000


def project_files(top: Path, ignored: Collection[str] = ()) -> dict[str, list[str]]:
    """The files of a project, as paths from its top, by their names, but for what git ignores. {} if it
    has too many."""
    found: dict[str, list[str]] = {}
    count = 0
    for folder, folders, names in os.walk(top):
        inside = Path(folder).relative_to(top)
        folders[:] = [f for f in folders if f not in (".git", "node_modules", ".venv")
                      and (inside / f).as_posix() not in ignored]
        count += len(names)
        if count > _MOST_FILES:
            return {}
        for name in names:
            if (path := (inside / name).as_posix()) not in ignored:
                found.setdefault(name, []).append(path)
    return found


def _alike(folder: str, other: str) -> bool:
    """`test` and `tests`, but not `exp1` and `exp2`."""
    return folder == other or SequenceMatcher(None, folder, other).ratio() > 0.8 and (
        re.sub(r"\D", "", folder) == re.sub(r"\D", "", other))


def _meant(path: str, files: dict[str, list[str]]) -> str | None:
    """The one file of the project that a path must be about which isn't there: `tests/a.yml` for
    `test/a.yml`, `src/demo/examples/a.py` for `examples/a.py`, `boards/a.fen` for `boards/a.board`."""
    *folders, name = path.split("/")
    same = files.get(name, [])
    near = [f for f in same[:1000] if (its := f.split("/")[:-1])[-1:] == folders[-1:]
            or len(its) == len(folders) and all(map(_alike, its, folders))]
    if not same:
        folder, stem = "/".join(folders), name.rpartition(".")[0]
        near = [f"{folder}/{n}" for n, at in files.items()
                if n.rpartition(".")[0] == stem and f"{folder}/{n}" in at]
    return near[0] if len(near) == 1 else None


def files_elsewhere(went_wrong: Iterable[tuple[Step, list[str] | None]],
                    files: dict[str, list[str]], exists: Callable[[str], bool]) -> list[str]:
    """A note for each path in these steps that the project doesn't have, if the file is in another
    folder of it, or has another ending there. With the last lines that a step printed, one of which then
    says that the path isn't there, or None for a step that wasn't run for want of a file: then only for a
    script that it starts."""
    found: dict[str, tuple[int, str]] = {}
    for s, said in went_wrong:
        for at, commands in commands_by_line(split_lines(s.block.text)):
            if any(c.name in ("cd", "pushd") for c in commands):
                break
            for c in commands:
                if c.name in ("mkdir", "touch") or any(map(_ELSEWHERE.match, c.args())):
                    continue
                args = c.args() if said is not None else c.args()[:_RUNS_A_FILE.fullmatch(c.name) is not None]
                for m in filter(None, map(_A_PATH.match, args)):
                    path = posixpath.normpath(m[1])
                    if path in found or exists(path) or said is not None and not any(
                            path in line and _NOT_THERE.search(line) for line in said):
                        continue
                    if there := _meant(path, files):
                        found[path] = s.block.start_line + at, there
    return [f"line {line}: the project has no `{path}`, only `{there}`"
            for path, (line, there) in [*found.items()][:MOST]]


# What Python, pip and bash say at last of a file that they are to run or read.
_NO_FILE = re.compile(
    r"\S*python[\d.]*: can't open file '[^']+': \[Errno 2\] No such file or directory"
    r"|ERROR: Could not open requirements file: \[Errno 2\] No such file or directory: '[^']+'"
    r"|\S+: (?:line \d+: )?\S+: No such file or directory")
_RUNS_IT = re.compile(
    r"(?:\S*python[\d.]* (?:-u )?|(?:ba)?sh |\./|(?:\S*python[\d.]* -m |uv )?pip3? install -r )(?:\./)?"
    r"((?:(?!\.\.?/)[\w.-]+/)*[\w.-]+\.(?:py|sh|txt))(?=\s|$)")
# "my_script.py" and "example.sh" are the reader's.
_OF_THE_READER = re.compile(
    r"(?:my|your?|our|some|foo|bar|baz|examples?|sample|scripts?|file|name|main|app|test|hello|path)\d*(?:[_.-]|$)",
    re.IGNORECASE)
_MAKES_IT = re.compile(
    r"\b(?:creat|writ|sav|generat|download|cop(?:y|ie)|add|put|produc|export|call(?:ed)? it|new file|your)"
    r"|(?:^|\s)(?:>{1,2}|-o|--out(?:put)?|cp|mv|touch|tee|curl|wget|nano|vim?|code)\s", re.IGNORECASE)


def lacks_what_it_runs(command: str, said: list[str], markdown: str,
                       files: dict[str, list[str]]) -> str | None:
    """The file that a command was to run, in a new clone of the project, if that has none: but it has the
    folder that the file should be in, or the file is the `setup.py` that every project once had. `said`: the
    last lines that the command printed. None if the README may have its reader make the file."""
    last = next((line for line in reversed(said) if line.strip()
                 and not line.startswith(("[notice]", "HINT: "))), "")
    m = _RUNS_IT.match(command)
    if m is None or not _NO_FILE.fullmatch(last.strip()) or m[1] not in last:
        return None
    path = posixpath.normpath(m[1])
    folder, name = posixpath.split(path)
    there = files.get(name, [])
    if any(f == path or f.endswith(f"/{path}") for f in there) or _OF_THE_READER.match(name):
        return None
    if folder:
        if not any(f.startswith(f"{folder}/") for at in files.values() for f in at):
            return None
    elif name != "setup.py" or there or not files.get("pyproject.toml"):
        return None
    told = (line for line in re.split(r"\r\n?|\n", markdown) if name in line)
    return None if any(map(_MAKES_IT.search, told)) else path
