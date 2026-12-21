"""Which blocks run, and as what script. A stand-in for the planner.

Until the rule-based planner exists (week 3), this runs only fences whose
language says "shell", honors <!-- unrot: skip --> and turns prompt-style
blocks into scripts. Everything else is skipped with a reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from unrot.parser import Block

SHELL_LANGS = {"bash", "sh", "shell", "zsh", "console", "shell-session"}
_PROMPT_LANGS = {"console", "shell-session"}
# "$ cmd" or "% cmd" (zsh); the space is required so "$HOME/bin" is not a prompt.
_PROMPT = re.compile(r"^\s*[$%](?: (.*))?$")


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


def prepare(block: Block) -> Step:
    if block.directive is not None and block.directive.split()[:1] == ["skip"]:
        return Step(block, None, (), f"directive: {block.directive}")
    if block.indented:
        return Step(block, None, (), "indented block")
    lang = (block.lang or "").lower()
    if not lang:
        return Step(block, None, (), "no language tag")
    if lang not in SHELL_LANGS:
        return Step(block, None, (), f"not shell ({block.lang})")

    lines = block.text.splitlines()
    if lang in _PROMPT_LANGS or any(_PROMPT.match(line) for line in lines):
        return _from_prompts(block, lines)
    numbers = tuple(block.start_line + i for i in range(len(lines)))
    return Step(block, block.text, numbers)


def _from_prompts(block: Block, lines: list[str]) -> Step:
    """Keep `$ cmd` lines (minus the prompt) and their backslash
    continuations. Other lines are the output the README shows."""
    script: list[str] = []
    numbers: list[int] = []
    continuing = False
    for i, line in enumerate(lines):
        readme_line = block.start_line + i
        if continuing:
            script.append(line)
        else:
            m = _PROMPT.match(line)
            if not m or not (m.group(1) or "").strip():
                continue  # shown output (or a bare prompt)
            script.append(m.group(1))
        numbers.append(readme_line)
        continuing = script[-1].endswith("\\")
    if not script:
        return Step(block, None, (), "no commands after prompts")
    return Step(block, "\n".join(script) + "\n", tuple(numbers))
