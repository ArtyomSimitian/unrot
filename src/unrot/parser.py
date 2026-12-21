"""Markdown -> code blocks, with exact README line numbers.

The parser only records what is in the file. Deciding what a block means
(run it, skip it, is it output?) is the planner's job.
"""

import re
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.token import Token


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


_DIRECTIVE = re.compile(r"<!--\s*unrot:\s*(.*?)\s*-->", re.DOTALL)

# "commonmark" rather than the default preset: no tables or other extensions,
# so what counts as a code block matches the spec GitHub builds on.
_md = MarkdownIt("commonmark")


_SUMMARY = re.compile(r"<summary\b.*?</summary>", re.DOTALL | re.IGNORECASE)
_TAG = re.compile(r"<[^>]*>")


def _is_comment(token: Token) -> bool:
    body = token.content.strip()
    return body.startswith("<!--") and body.endswith("-->")


def _is_wrapper(token: Token) -> bool:
    """True for HTML blocks that only open or close elements, such as
    <div class="termy">, </div>, or <details><summary>...</summary>.
    These wrap a code block without being prose themselves."""
    body = _SUMMARY.sub("", token.content)
    return _TAG.sub("", body).strip() == ""


def _plain_text(inline: Token) -> str:
    """Heading text without markup: `code` and **bold** keep their text;
    inline HTML (anchors) and images (badges) are dropped."""
    parts = []
    for child in inline.children or []:
        if child.type in ("text", "code_inline"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
    return "".join(parts).strip()


def parse(text: str) -> list[Block]:
    """Return every code block in a markdown document, in order.

    Walks markdown-it's flat token stream once, keeping three pieces of
    state: the heading path, the paragraph just before the current
    position, and a pending <!-- unrot: ... --> directive.
    """
    tokens = _md.parse(text)
    blocks: list[Block] = []

    headings: list[tuple[int, str]] = []  # (level, text)
    prev_para: str | None = None  # set only while the last block token was a paragraph
    directive: str | None = None  # set only while the last block token was a directive

    for i, tok in enumerate(tokens):
        if tok.type == "inline":
            continue  # read through its parent's _open token below

        if tok.type == "heading_open":
            level = int(tok.tag[1])  # "h2" -> 2
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, _plain_text(tokens[i + 1])))
            prev_para = directive = None

        elif tok.type == "paragraph_open":
            prev_para = tokens[i + 1].content
            directive = None

        elif tok.type == "paragraph_close":
            pass  # keep prev_para for a block right after this paragraph

        elif tok.type == "html_block" and _is_comment(tok):
            # Comments don't break the link between a paragraph and the next
            # block; a directive comment additionally attaches to that block.
            match = _DIRECTIVE.fullmatch(tok.content.strip())
            if match:
                directive = match.group(1)

        elif tok.type == "html_block" and _is_wrapper(tok):
            # Wrappers let the paragraph above reach the block inside them,
            # but a directive must still sit directly on top of its fence.
            directive = None

        elif tok.type in ("fence", "code_block"):
            assert tok.map is not None
            fenced = tok.type == "fence"
            info = tok.info.strip() if fenced else ""
            # map is 0-based [first line, line after last). A fence's first
            # line is the opening ```, so content starts one line later.
            # The end is counted from the content, not from map[1], because
            # map[1] includes the closing fence only when there is one.
            start = tok.map[0] + (2 if fenced else 1)
            n_lines = len(tok.content.splitlines())
            blocks.append(
                Block(
                    index=len(blocks),
                    lang=info.split()[0] if info else None,
                    info=info,
                    text=tok.content,
                    start_line=start,
                    end_line=start + n_lines - 1,
                    prose_before=prev_para,
                    headings=tuple(h for _, h in headings),
                    directive=directive,
                    indented=not fenced,
                )
            )
            prev_para = directive = None

        else:
            # Anything else (list or quote boundaries, other HTML, rules)
            # separates the next block from earlier prose and directives.
            prev_para = directive = None

    return blocks
