"""What to do with each code block of a README: run it, start it in the
background, or skip it, always with a reason (docs/design.md, 3.2).

Rules are deterministic and look only at the README's text, so `unrot plan`
needs no Docker and gives the same answer every time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from unrot.check import is_installer
from unrot.parser import Block
from unrot.script import (PROMPT_LANGS, SHELL_LANGS, Scanner, fence_language, from_prompts, language, prompt,
                          split_lines)

RUN, BACKGROUND, SKIP, COULDNT_VERIFY = "run", "background", "skip", "couldn't-verify"

# <!-- unrot: skip -->, "SKIP", "skip: needs db", 'skip "needs db"', "no-run".
# "skip" must be the whole first word: "skip-output" is another directive.
_SKIP = re.compile(r"^(?:skip|no[-_]?run)(?=$|[\s:])[\s:]*(.*)$", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class Step:
    block: Block
    script: str | None
    """What the runner sources; None if nothing in the block runs."""

    line_map: tuple[int, ...]
    """README line of each script line: line_map[i] is script line i + 1."""

    skip_reason: str | None = None

    server_line: int | None = None
    """0-based script line where a dev server's command starts, if the
    block's last command is one (see SERVERS): the runner starts it in the
    background and waits for it to listen."""

    unverified: str | None = None
    """Why the block can't be checked here: `placeholder`, `secret`, `GPU`,
    `needs Docker`, `needs your file`. `script` then holds only the commands
    before the one that can't run (None if it is the first)."""

    stop_line: int | None = None
    """With `unverified`: README line of the first command that isn't run."""

    @property
    def background(self) -> bool:
        return self.server_line is not None

    expected: tuple[tuple[int, str], ...] = ()
    """Output the README shows for this block, as (README line, text), in
    order: the non-prompt lines of a prompt-style block, or an output fence
    right after the block (see prepare_all). Empty: nothing to compare."""

    def readme_line(self, script_line: int | None) -> int:
        """README line for a 1-based script line. Past the end (bash reports
        a missing `fi` on the line after the last) means the last line; no
        line at all means the block's first line."""
        if script_line is None or not self.line_map:
            return self.block.start_line
        if script_line > len(self.line_map):
            return self.line_map[-1]
        if script_line >= 1:
            return self.line_map[script_line - 1]
        return self.block.start_line

    @property
    def action(self) -> str:
        if self.unverified is not None:
            return COULDNT_VERIFY
        if self.script is None:
            return SKIP
        return BACKGROUND if self.background else RUN

    @property
    def reason(self) -> str:
        """Why the block gets this action, for `unrot plan`."""
        if self.unverified is not None:
            return f"{self.unverified} at line {self.stop_line}"
        if self.script is None:
            return self.skip_reason or ""
        why = f"shell block ({language(self.block.info)})"
        if self.server_line is not None:
            return f"{why}, starts a server at line {self.readme_line(self.server_line + 1)}"
        if self.expected:
            return f"{why}, output compared with line {self.expected[0][0]}"
        return why


def _unquote(text: str) -> str:
    """'"needs db"' -> 'needs db'; 'skip "a" and "b"' stays as it is."""
    text = " ".join(text.split())
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'" and text[0] not in text[1:-1]:
        return text[1:-1]
    return text


# Fences that hold output, not code: no language, or one that says so. A
# console block without prompts is shown output too.
_OUTPUT_LANGS = {"", "text", "txt", "output", "plaintext", "plain", "stdout"} | PROMPT_LANGS
# What may sit between a block and its output fence: nothing but blank
# lines, or one short lead-in sentence ending in a colon ("Output:",
# "You should see:"). Anything longer is prose about something else.
_LEAD_IN = re.compile(r"^[^\n]{1,80}:[*_`\s]*$")
# A line that starts something other than a paragraph: heading (its setext
# underline too), list item, quote, table, thematic break, HTML.
_LIST_ITEM = re.compile(r"(?:[-*+]|\d+[.)])(?:\s|$)")
_NOT_PROSE = re.compile(rf"#|>|\||<|=+$|-+$|([-*_])(?:\s*\1){{2,}}\s*$|{_LIST_ITEM.pattern}")


def prepare_all(blocks: list[Block], markdown: str) -> list[Step]:
    """prepare() for every block, then attach output fences: a block with
    no shown output of its own, followed directly by an output fence, gets
    that fence's lines as its expected output, and the fence is skipped as
    output. Installer and server blocks keep the fence as output but aren't
    compared (a server's output goes to its log)."""
    steps = [prepare(b) for b in blocks]
    lines_md = split_lines(markdown.replace("\r\n", "\n"))
    for i in range(len(steps) - 1):
        step, nxt = steps[i], steps[i + 1]
        if step.script is None or step.expected or not _is_output_fence(step.block, nxt.block, lines_md):
            continue
        shown_from = f"output shown for line {step.block.start_line}"
        if step.background:
            steps[i + 1] = replace(nxt, skip_reason=f"{shown_from} (server output, not compared)")
            continue
        if any(is_installer(line) for line in step.script.split("\n")):
            steps[i + 1] = replace(nxt, skip_reason=f"{shown_from} (installer output, not compared)")
            continue
        lines = split_lines(nxt.block.text.replace("\r\n", "\n"))
        steps[i] = replace(step, expected=tuple((nxt.block.start_line + j, ln) for j, ln in enumerate(lines)))
        steps[i + 1] = replace(nxt, skip_reason=shown_from)
    return steps


def _is_output_fence(block: Block, nxt: Block, markdown: list[str]) -> bool:
    if block.indented or nxt.indented or nxt.directive is not None or block.headings != nxt.headings:
        return False
    lang = language(nxt.info)
    if lang not in _OUTPUT_LANGS or not nxt.text.strip():
        return False
    # A console fence with prompts in it is code, not output.
    if lang in PROMPT_LANGS and any(prompt(ln) for ln in split_lines(nxt.text)):
        return False
    # The lines between the first block's closing fence and the second's
    # opening fence (README lines are 1-based).
    start = block.end_line + 1
    between = [ln.strip() for ln in markdown[start : max(start, nxt.start_line - 2)]]
    if any(_NOT_PROSE.match(ln) for ln in between) or _LIST_ITEM.match(markdown[nxt.start_line - 2].strip()):
        return False  # another section, list item, ...: not about this block
    text = "\n".join(between).strip()
    return not text or ("\n\n" not in text and bool(_LEAD_IN.match(text.replace("\n", " "))))


def prepare(block: Block) -> Step:
    if block.directive is not None:
        m = _SKIP.match(block.directive)
        if m:
            reason = _unquote(m.group(1))
            return Step(block, None, (), f"directive: skip{f' ({reason})' if reason else ''}")
        # Known later (background, expect output, ...): skipping says so,
        # where running it the wrong way would give a wrong verdict.
        return Step(block, None, (), f"unsupported directive: {' '.join(block.directive.split())}")
    if block.indented:
        return Step(block, None, (), "indented block")
    lang, no_run = fence_language(block.info)
    if not lang:
        if block.info.strip():
            return Step(block, None, (), f"not shell ({block.info.split()[0]})")
        return Step(block, None, (), "no language tag")
    if lang not in SHELL_LANGS:
        return Step(block, None, (), f"not shell ({lang})")
    if no_run:
        return Step(block, None, (), f"marked not to run ({block.info})")
    if not block.text.strip():
        return Step(block, None, (), "empty block")

    text = block.text.replace("\r\n", "\n")
    lines = split_lines(text)
    if all(not ln.strip() or ln.lstrip().startswith("#") for ln in lines) and lang not in PROMPT_LANGS:
        return Step(block, None, (), "only comments")
    # Prompt style only for console blocks, or when the block's first command
    # line (comments aside) is a prompt with a command. A `$ ` line further
    # down a plain bash block is more likely a heredoc or output.
    first = next((ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")), "")
    m = prompt(first)
    if lang in PROMPT_LANGS or (m and (m.group("cmd") or "").strip()):
        found = from_prompts(lines, block.start_line)
        if found is None:
            return Step(block, None, (), "no commands after prompts")
        return _with_server(Step(block, found.text, found.line_map, expected=found.expected))
    numbers = tuple(block.start_line + i for i in range(len(lines)))
    return _with_server(Step(block, text, numbers))


# Dev servers: commands that run until stopped, which a new user starts and
# leaves running in another terminal (design doc, 3.2 rule 8). Matched
# against the block's last command, after env assignments and a runner
# prefix (`uv run`, `poetry run`, `npx`, ...). Kept short on purpose: grow
# it from what the study finds.
SERVERS: tuple[str, ...] = (
    r"(?:uvicorn|gunicorn|hypercorn|daphne)\b",
    r"(?:python3?\s+-m\s+)?flask\s+run\b",
    r"python3?\s+-m\s+http\.server\b",
    r"python3?\s+(?:\./)?manage\.py\s+runserver\b",
    r"(?:npm|yarn|pnpm)\s+(?:run\s+)?(?:dev|serve)\b",
    r"(?:npm|yarn|pnpm)\s+start\b",
    r"(?:docker\s+compose|docker-compose)\s+up\b(?!.*\s(?:-d|--detach)\b)",
    r"jekyll\s+serve\b",
    r"hugo\s+serv(?:er|e)\b",
    r"mkdocs\s+serve\b",
    r"streamlit\s+run\b",
)
_SERVER = re.compile(
    r"(?:[A-Za-z_]\w*=\S*\s+)*"  # FLASK_APP=app PORT=8000
    r"(?:(?:uv|poetry|pipenv|pdm|hatch|rye)\s+run\s+|bundle\s+exec\s+|npx\s+|exec\s+)?"
    r"(?:" + "|".join(SERVERS) + r")"
)

# A list or pipeline (`cd app && uvicorn`, `uvicorn | tee`), or a server the
# README already sends to the background with `&`.
_NOT_ALONE = re.compile(r"[;|]|&&|(?<![>&])&(?!>)")
# What the two patterns above must not look into: escaped characters,
# quoted strings and comments (`uvicorn app:app  # http://localhost/?a=1&b=2`).
_OPAQUE = re.compile(
    r"""\\\n|(?P<word>\\.|'[^']*'|"(?:\\.|[^"\\])*")|(?<![^\s;|&(])#[^\n]*""", re.DOTALL)


def _with_server(step: Step) -> Step:
    """Mark the step as starting a dev server if its last command is one.
    Only the last: a server in the middle of a block would leave the rest
    of the block waiting on it, as it would in a terminal, and a block that
    starts its server with `&` already runs it in the background."""
    assert step.script is not None
    lines = split_lines(step.script)
    start: int | None = None
    scan: Scanner | None = None
    for i, line in enumerate(lines):
        if scan is not None and scan.needs_more():
            scan.feed(line)
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        start = i
        scan = Scanner()
        scan.feed(line)
    if start is None:
        return step
    bare = _OPAQUE.sub(lambda m: "_" if m["word"] else " ", "\n".join(lines[start:]))
    command = " ".join(bare.split())
    if not _SERVER.match(command) or _NOT_ALONE.search(command):
        return step
    # Its output goes to the server's log: nothing to compare.
    return replace(step, server_line=start, expected=())
