"""Markdown -> code blocks, with exact README line numbers.

The parser only records what is in the file. Deciding what a block means
(run it, skip it, is it output?) is the planner's job.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Block:
    index: int
    """0-based position among all code blocks in the file."""

    lang: str | None
    """First word of the fence info string, as written. None if there is none."""

    info: str
    """The whole fence info string, stripped. "" for indented blocks."""

    text: str
    """Block content with fence indentation removed, ending in a newline."""

    start_line: int
    """1-based line of the first content line (not the opening fence)."""

    end_line: int
    """1-based line of the last content line, inclusive."""

    prose_before: str | None
    """Raw markdown of the paragraph directly before the block, if the token
    right before it (HTML comments aside) is a paragraph. None otherwise, so a
    block that directly follows another block has None here."""

    headings: tuple[str, ...]
    """Heading path above the block, e.g. ("Installation", "macOS")."""

    directive: str | None
    """Text after "unrot:" in an <!-- unrot: ... --> comment that sits right
    before the block, with only blank lines between. None otherwise."""

    indented: bool
    """True for 4-space indented code blocks, False for fenced ones."""


def parse(text: str) -> list[Block]:
    raise NotImplementedError("step 2")
