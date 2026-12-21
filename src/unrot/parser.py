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
    """Block content with fence indentation removed, ending in a newline
    ("" for an empty block)."""

    start_line: int
    """1-based line of the first content line (not the opening fence)."""

    end_line: int
    """1-based line of the last content line, inclusive. For an empty block
    there is none, and end_line is start_line - 1."""

    prose_before: str | None
    """Raw markdown of the paragraph directly before the block, if the token
    right before it (HTML comments and opening tags aside) is a paragraph.
    The text of a <summary> right before it counts too, so
    <details><summary>On macOS</summary> gives "On macOS". None otherwise,
    so a block that directly follows another block has None here."""

    headings: tuple[str, ...]
    """Heading path above the block, e.g. ("Installation", "macOS"). Only
    top-level headings count, not ones inside quotes or lists."""

    heading_levels: tuple[int, ...]
    """Level of each heading in `headings`: 1 for "#" / setext "===", 2 for
    "##", and so on. An <h1> written in HTML isn't a heading here."""

    directive: str | None
    """Text after "unrot:" in an <!-- unrot: ... --> comment that sits right
    before the block, with only blank lines between. None otherwise."""

    indented: bool
    """True for 4-space indented code blocks, False for fenced ones."""


_DIRECTIVE = re.compile(r"unrot\s*:(.*)", re.DOTALL | re.IGNORECASE)

# "commonmark" rather than the default preset, so what counts as a code block
# matches the spec GitHub builds on, plus GitHub's tables: without them a
# table above a block (an OS support matrix, say) would read as its prose.
_md = MarkdownIt("commonmark").enable("table")

# Elements that are, or contain, content of their own: they end a section
# like a closing tag does, rather than wrap the block below.
_ENDS_SECTION = {"hr", "img", "br", "input", "picture", "source", "video", "embed", "link",
                 "meta", "wbr", "iframe", "pre", "audio", "object", "svg"}
_BREAK = re.compile(r"<br\b[^<>]*>", re.IGNORECASE)
_TAG_NAME = re.compile(r"</?([a-zA-Z][\w-]*)")

# All HTML scanning below is linear: README HTML is untrusted input, and
# backtracking regexes over it took seconds on a few dozen KB.


def _split_comments(html: str) -> tuple[str, list[str]]:
    """(the HTML with comments removed, the comments' bodies). Handles the
    short forms <!--> and <!---> and an unclosed comment running to the end."""
    rest: list[str] = []
    bodies: list[str] = []
    pos = 0
    while (start := html.find("<!--", pos)) != -1:
        rest.append(html[pos:start])
        if html.startswith("<!-->", start):
            pos = start + 5
            bodies.append("")
            continue
        if html.startswith("<!--->", start):
            pos = start + 6
            bodies.append("")
            continue
        end = html.find("-->", start + 4)
        if end == -1:
            bodies.append(html[start + 4 :])
            pos = len(html)
            break
        bodies.append(html[start + 4 : end])
        pos = end + 3
    rest.append(html[pos:])
    return "".join(rest), bodies


def _directive(body: str) -> str | None:
    """Text after "unrot:" in a comment body; None if it isn't one or is empty."""
    m = _DIRECTIVE.match(body.strip())
    if not m:
        return None
    return m.group(1).strip() or None


def _tags(html: str) -> list[tuple[str, str, bool, bool]]:
    """Split HTML into ("text", text, _, _) and ("tag", name, closing,
    self_closing) pieces. Quoted attribute values may contain ">"."""
    out: list[tuple[str, str, bool, bool]] = []
    pos, n = 0, len(html)
    while pos < n:
        lt = html.find("<", pos)
        if lt == -1:
            out.append(("text", html[pos:], False, False))
            break
        m = _TAG_NAME.match(html, lt)
        if not m:  # a "<" that doesn't start a tag
            out.append(("text", html[pos : lt + 1], False, False))
            pos = lt + 1
            continue
        out.append(("text", html[pos:lt], False, False))
        i, quote = m.end(), ""
        while i < n:
            ch = html[i]
            if quote:
                if ch == quote:
                    quote = ""
            elif ch in "\"'":
                quote = ch
            elif ch == ">":
                break
            i += 1
        out.append(("tag", m.group(1).lower(), html[lt + 1] == "/", html[i - 1 : i] == "/"))
        pos = i + 1
    return out


def _html_shape(html: str) -> tuple[bool, str | None, bool]:
    """(only opens elements, text of a trailing <summary>, opens <details>).

    "Only opens" is true for <div class="termy"> or <details><summary>On
    macOS</summary>: wrappers around a code block, not prose themselves.
    Closing tags, <hr>, images and any other text end the section they're
    in. The summary counts only if nothing but whitespace follows it."""
    only_opens = True
    summary: list[str] | None = None  # text of the open <summary>, if inside one
    last_summary: str | None = None
    after_summary = False  # anything but whitespace since the last </summary>
    details = False
    for kind, value, closing, self_closing in _tags(html):
        if kind == "text":
            if summary is not None:
                summary.append(value)
            elif value.strip():
                only_opens = False
                after_summary = True
            continue
        if value == "summary":
            if closing and summary is not None:
                last_summary = " ".join("".join(summary).split()) or None
                summary = None
                after_summary = False
            elif not closing:
                summary = []
            continue
        if summary is not None:
            continue  # markup inside <summary>: its text still counts
        if value == "details" and not closing:
            details = True
        if closing or self_closing or value in _ENDS_SECTION:
            only_opens = False
            after_summary = True
    return only_opens, (None if after_summary else last_summary), details


def _plain_text(inline: Token) -> str:
    """Heading text without markup: `code` and **bold** keep their text;
    inline HTML (anchors) and images (badges) are dropped."""
    parts = []
    for child in inline.children or []:
        if child.type in ("text", "code_inline"):
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak") or (
            child.type == "html_inline" and _BREAK.fullmatch(child.content.strip())
        ):
            parts.append(" ")
    return " ".join("".join(parts).split())


def parse(text: str) -> list[Block]:
    """Return every code block in a markdown document, in order.

    Walks markdown-it's flat token stream once, keeping three pieces of
    state: the heading path, the paragraph just before the current
    position, and a pending <!-- unrot: ... --> directive.
    """
    tokens = _md.parse(text.removeprefix("\ufeff"))
    blocks: list[Block] = []

    headings: list[tuple[int, str]] = []  # (level, text)
    prev_para: str | None = None  # set only while the last block token was a paragraph
    directive: str | None = None  # set only while the last block token was a directive

    for i, tok in enumerate(tokens):
        if tok.type == "inline":
            continue  # read through its parent's _open token below

        if tok.type == "heading_open" and tok.level == 0:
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

        elif tok.type == "html_block":
            html, comments = _split_comments(tok.content)
            found = [d for body in comments if (d := _directive(body)) is not None]
            if not html.strip():
                # Comments don't break the link between a paragraph and the
                # next block; a directive comment also attaches to that block.
                if found:
                    directive = found[-1]
                continue
            only_opens, summary, details = _html_shape(html)
            if only_opens:
                # Opening tags let the paragraph above reach the block inside
                # them, or a <summary> takes its place; a <details> with an
                # empty one starts afresh. Only a directive inside the same
                # HTML still sits right on top of the fence.
                prev_para = summary if (summary or details) else prev_para
                directive = found[-1] if found else None
            else:
                # The section ends; a <summary> at the very end still names
                # the block that follows.
                prev_para = summary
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
            # Count "\n" only: splitlines() would also split on \f, \u2028
            # and others, which neither CommonMark nor bash treat as lines.
            # An unclosed fence at the very end of the file has no final "\n".
            content = tok.content if not tok.content or tok.content.endswith("\n") else tok.content + "\n"
            n_lines = content.count("\n")
            path = [(n, h) for n, h in headings if h]  # image-only headings have no text
            blocks.append(
                Block(
                    index=len(blocks),
                    lang=info.split()[0] if info else None,
                    info=info,
                    text=content,
                    start_line=start,
                    end_line=start + n_lines - 1,
                    prose_before=prev_para,
                    headings=tuple(h for _, h in path),
                    heading_levels=tuple(n for n, _ in path),
                    directive=directive,
                    indented=not fenced,
                )
            )
            prev_para = directive = None

        else:
            # Anything else (list or quote boundaries, tables, rules)
            # separates the next block from earlier prose and directives.
            prev_para = directive = None

    return blocks
