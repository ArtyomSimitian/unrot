"""Which blocks run, and as what script. A stand-in for the planner.

Until the rule-based planner exists (week 3), this runs only fences whose
language says "shell", honors <!-- unrot: skip --> and turns prompt-style
blocks into scripts. Everything else is skipped with a reason.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

from unrot.parser import Block

SHELL_LANGS = {"bash", "sh", "shell", "zsh", "console", "shell-session", "shellsession"}
_PROMPT_LANGS = {"console", "shell-session", "shellsession"}
# The language is the info string's first word; "bash,no_run" and "{.bash}"
# (Rust and Pandoc styles) name it too.
_LANG = re.compile(r"^\{?\.?([\w+#-]+)")
# <!-- unrot: skip -->, "SKIP", "skip: needs db", 'skip "needs db"', "no-run" (D6).
_SKIP = re.compile(r"^(?:skip|no-?run)\b[\s:]*(.*)$", re.IGNORECASE | re.DOTALL)
# "$ cmd" or "% cmd" (zsh), optionally after "(venv) "; the space (or tab)
# is required so "$HOME/bin" is not a prompt.
_PROMPT = re.compile(r"^\s*(?:\([\w.-]+\)\s*)?[$%](?:[ \t](.*))?$")
# PS2: how a terminal shows the rest of an unfinished command.
_PS2 = re.compile(r"^\s*> ?(.*)$")


@dataclass(frozen=True)
class Step:
    block: Block
    script: str | None
    """What the runner sources; None if the block is skipped."""

    line_map: tuple[int, ...]
    """README line of each script line: line_map[i] is script line i + 1."""

    skip_reason: str | None = None

    def readme_line(self, script_line: int | None) -> int:
        """README line for a 1-based script line, falling back to the
        block's first line when the runner couldn't tell."""
        if script_line is not None and 1 <= script_line <= len(self.line_map):
            return self.line_map[script_line - 1]
        return self.block.start_line


def _lines(text: str) -> list[str]:
    """Lines as bash sees them: split on "\n" only (splitlines() also splits
    on \f, \u2028 and others, which would shift the line map)."""
    return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")


def prepare(block: Block) -> Step:
    if block.directive is not None:
        m = _SKIP.match(block.directive)
        if m:
            reason = m.group(1).strip().strip("\"'")
            return Step(block, None, (), f"directive: skip{f' ({reason})' if reason else ''}")
        # Known later (background, expect output, ...): skipping says so,
        # where running it the wrong way would give a wrong verdict.
        return Step(block, None, (), f"unsupported directive: {block.directive}")
    if block.indented:
        return Step(block, None, (), "indented block")
    m = _LANG.match(block.info)
    lang = m.group(1).lower() if m else ""
    if not lang:
        return Step(block, None, (), "no language tag")
    if lang not in SHELL_LANGS:
        return Step(block, None, (), f"not shell ({block.lang})")
    if not block.text.strip():
        return Step(block, None, (), "empty block")

    lines = _lines(block.text)
    # Prompt style only for console blocks, or when the block opens with a
    # prompt (D4). A `$ ` line further down a plain bash block is more likely
    # a heredoc or output than a sign that every other line is output.
    first = next((line for line in lines if line.strip()), "")
    if lang in _PROMPT_LANGS or _PROMPT.match(first):
        return _from_prompts(block, lines)
    numbers = tuple(block.start_line + i for i in range(len(lines)))
    return Step(block, block.text, numbers)


def _continues(command: str) -> bool:
    """True if a terminal would show a PS2 prompt after this command:
    an odd number of trailing backslashes, an unclosed quote, or a
    trailing pipe or && / ||."""
    stripped = command.rstrip()
    backslashes = len(stripped) - len(stripped.rstrip("\\"))
    if backslashes % 2 == 1:
        return True
    if stripped.endswith(("|", "&&")):
        return True
    try:
        shlex.split(command, comments=True)
    except ValueError:  # "No closing quotation" / "No escaped character"
        return True
    return False


def _from_prompts(block: Block, lines: list[str]) -> Step:
    """Keep `$ cmd` lines (minus the prompt) and the lines that continue
    them: after a trailing backslash, or `> ` lines (PS2) while a quote or
    pipe is still open. Other lines are the output the README shows."""
    script: list[str] = []
    numbers: list[int] = []
    command = ""  # the command being read, joined so far
    for i, line in enumerate(lines):
        readme_line = block.start_line + i
        if command and _continues(command):
            m = _PS2.match(line)
            text = m.group(1) if m and not command.rstrip().endswith("\\") else line
            script.append(text)
            command += "\n" + text
        else:
            m = _PROMPT.match(line)
            if not m or not (m.group(1) or "").strip():
                command = ""
                continue  # shown output (or a bare prompt)
            script.append(m.group(1))
            command = m.group(1)
        numbers.append(readme_line)
    if not script:
        return Step(block, None, (), "no commands after prompts")
    return Step(block, "\n".join(script) + "\n", tuple(numbers))
