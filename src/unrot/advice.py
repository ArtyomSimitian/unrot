"""What the owner of a README should know that no step can show: a command that
isn't in a code block, and one that only works in unrot's container. Notes,
never a verdict."""

from __future__ import annotations

import re
from collections.abc import Collection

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
