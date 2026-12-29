"""Markdown -> code blocks, with exact README line numbers.

The parser only records what is in the file. Deciding what a block means
(run it, skip it, is it output?) is the planner's job.
"""

import html as html_lib
import re
from collections.abc import Collection, Iterator
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.token import Token

from unrot.check import package_name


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
    so a block that directly follows another block has None here. The last
    paragraph of a list above the block counts if it ends in a colon."""

    headings: tuple[str, ...]
    """Heading path above the block, e.g. ("Installation", "macOS"). Only
    top-level headings count, not ones inside quotes or lists."""

    heading_levels: tuple[int, ...]
    """Level of each heading in `headings`: 1 for "#" / setext "===", 2 for
    "##", and so on. An <h1> written in HTML isn't a heading here."""

    directive: str | None
    """Text after "unrot:" (any case) in an <!-- unrot: ... --> comment that
    sits right before the block: only blank lines, or HTML that only opens
    tags (e.g. `<details>`), may come between. None otherwise; the
    planner decides what the text means."""

    indented: bool
    """True for 4-space indented code blocks, False for fenced ones."""

    summary: tuple[str, ...] = ()
    """The <summary> of each <details> that the block is in, innermost first."""


@dataclass(frozen=True)
class InlineCode:
    """A `code span` in a paragraph."""

    text: str
    line: int
    """1-based README line it starts on."""
    prose: str
    """Raw markdown of its paragraph."""
    headings: tuple[str, ...]
    heading_levels: tuple[int, ...]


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
    for start, body, end in _comments(html):
        rest.append(html[pos:start])
        bodies.append(body)
        pos = end
    rest.append(html[pos:])
    return "".join(rest), bodies


def _comments(html: str) -> list[tuple[int, str, int]]:
    """(start, body, end) of each comment, in order."""
    out: list[tuple[int, str, int]] = []
    pos = 0
    while (start := html.find("<!--", pos)) != -1:
        if html.startswith("<!-->", start):
            out.append((start, "", start + 5))
        elif html.startswith("<!--->", start):
            out.append((start, "", start + 6))
        elif (end := html.find("-->", start + 4)) == -1:
            out.append((start, html[start + 4 :], len(html)))
        else:
            out.append((start, html[start + 4 : end], end + 3))
        pos = out[-1][2]
    return out


def _trailing_directive(html: str) -> str | None:
    """The last directive in an HTML block, if only opening tags (or
    nothing) follow it: `</details>\n<!-- unrot: skip -->` still sits right
    on top of the next fence, `<!-- unrot: skip -->\n<hr>` doesn't."""
    for _, body, end in reversed(_comments(html)):
        if (found := _directive(body)) is not None:
            after, _ = _split_comments(html[end:])
            return found if not after.strip() or _html_shape(after)[0] else None
    return None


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
        if i >= n:
            # No ">" outside quotes: an unclosed quote must not swallow the
            # rest of the HTML, so end the tag at the next ">" if any.
            i = html.find(">", m.end())
            if i == -1:
                out.append(("text", html[lt:], False, False))
                break
        out.append(("tag", m.group(1).lower(), html[lt + 1] == "/", html[i - 1 : i] == "/"))
        pos = i + 1
    return out


@dataclass(frozen=True)
class _Pre:
    """A `<pre lang="bash">` and what is right above it."""

    lang: str
    text: str
    line: int
    """0-based line of the HTML that its text starts on."""
    prose: str | None
    directive: str | None


# GitHub colours it like a fence with that language.
_LANG = re.compile(r"""\slang\s*=\s*["']?([\w+-]+)""", re.IGNORECASE)
_PRE = re.compile(r"</?pre(?=[\s>])", re.IGNORECASE)
# What its text can't be separated from: `<li>Now run <b>this</b>:`.
_INLINE = {"a", "b", "i", "em", "strong", "code", "span", "kbd", "sub", "sup", "small", "tt", "u"}


def _pres(html: str) -> list[_Pre]:
    """Every <pre> with a language in an HTML block. Without one, it is as
    often a drawing or a citation as a command."""
    seen, pos = [], 0  # the HTML with its comments blanked out
    for start, _, end in _comments(html):
        seen += [html[pos:start], re.sub(r"[^\n]", " ", html[start:end])]
        pos = end
    source, html = html, "".join([*seen, html[pos:]])
    out: list[_Pre] = []
    last = line = counted = 0
    opened: tuple[int, int, str] | None = None  # where the tag starts and its text does, its language
    for m in _PRE.finditer(html):
        if opened is None and html[m.start() + 1] != "/":
            end = html.find(">", m.end())
            if end == -1:
                break
            if (lang := _LANG.search(html, m.end(), end)):
                opened = m.start(), end + 1, lang[1]
        elif opened is not None and html[m.start() + 1] == "/":
            at, inside, name = opened
            pieces = _tags(html[inside:m.start()])
            text = html_lib.unescape("".join(value for kind, value, _, _ in pieces if kind == "text"))
            first = inside
            if text.startswith("\n"):
                text, first = text[1:], html.index("\n", inside) + 1
            line += html.count("\n", counted, first)
            counted = first
            out.append(_Pre(name, text, line, _text_above(html[last:at]),
                            _trailing_directive(source[last:at])))
            opened, last = None, m.end()
    return out


def _text_above(html: str) -> str | None:
    """The last paragraph, list item or summary of some HTML."""
    said = ""
    fresh = True  # whether the next text starts another one
    for kind, value, _, _ in _tags(html):
        if kind == "tag":
            fresh = fresh or value not in _INLINE
        elif value.strip():
            said, fresh = value if fresh else said + value, False
    return html_lib.unescape(" ".join(said.split())) or None


def _enter_details(html: str, inside: list[str]) -> None:
    """Note which <details> an HTML block opens and closes, by their summaries."""
    text: list[str] | None = None
    for kind, value, closing, _ in _tags(html):
        if kind == "text":
            if text is not None:
                text.append(value)
        elif value == "details" and closing:
            text = None
            del inside[-1:]
        elif value == "details":
            inside.append("")
        elif value == "summary":
            if closing and text is not None and inside:
                inside[-1] = " ".join("".join(text).split())[:_HEADING_CHARS]
            text = None if closing else []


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
            elif closing:  # a stray </summary> closes something: the section ends
                only_opens = False
                after_summary = True
            elif self_closing:  # <summary/>: empty
                last_summary, after_summary = None, False
            else:
                summary = []
            continue
        if summary is not None:
            if not (value == "details" and closing):
                continue  # markup inside <summary>: its text still counts
            summary = None  # </details> closes an unclosed <summary> with it
        if value == "details" and not closing:
            details = True
        if closing or self_closing or value in _ENDS_SECTION:
            only_opens = False
            after_summary = True
    if summary is not None:  # <summary> left open at the end: its text so far
        last_summary, after_summary = " ".join("".join(summary).split()) or None, False
    return only_opens, (None if after_summary else last_summary), details


_HEADING_CHARS = 500  # each block under it gets a copy
_MOST_DETAILS = 5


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
    return " ".join("".join(parts).split())[:_HEADING_CHARS]


def first_heading(text: str, tag: str = "h") -> str:
    """The README's title, or "" if it has no heading near its top. With `tag`
    "h1", the first of that level."""
    tokens = _md.parse(text.removeprefix("\ufeff")[:20_000])
    return next((_plain_text(tokens[i + 1]) for i, tok in enumerate(tokens)
                 if tok.type == "heading_open" and tok.level == 0 and tok.tag.startswith(tag)), "")


def heading_lines(text: str) -> list[int]:
    """The README lines of its headings, as they count for Block.headings."""
    return [tok.map[0] + 1 for tok in _md.parse(text.removeprefix("\ufeff"))
            if tok.type == "heading_open" and tok.level == 0 and tok.map]


def _spans(content: str, codes: list[Token]) -> Iterator[int]:
    """Where each code span of a paragraph starts: it is a run of
    backticks up to the next one of the same length. One in an HTML tag or a
    link's address opens none, so the text has to be the span's too. If one
    can't be found, it and the rest are put after the one before."""
    runs = [(m.start(), m.end()) for m in re.finditer("`+", content)]
    after: dict[int, int] = {}  # by length, the last run seen from the end
    closes = [0] * len(runs)  # the run that would end a span opened here, or 0
    for i in reversed(range(len(runs))):
        start, end = runs[i]
        size = end - start
        before = content[max(0, start - 100):start]
        escaped = (len(before) - len(before.rstrip("\\"))) % 2  # then its first backtick isn't one
        closes[i] = after.get(size - escaped, 0)
        after[size] = i
    i = at = 0
    for code in codes:
        size, text = len(code.markup), code.content.split()
        while i < len(runs):
            (start, inside), close = runs[i], closes[i]
            i += 1
            if close and runs[close][1] - runs[close][0] == size and (
                    content[inside:runs[close][0]].split() == text):
                at, i = runs[close][1], close + 1
                yield start
                break
        else:
            yield at


# "> python -m pip install demo", which may be all there is under "## Installation".
_QUOTED_INSTALL = re.compile(r"(?:python3? -m )?(?:pip3?|pipx|uv tool|uv pip) install [\w.-]+")
_AN_INSTALL = re.compile(r"\b(?:install|uv add|npm i|docker (?:run|pull))\s+[\w.\"'@/-]")
_INSTALL_TITLE = re.compile(r"\W*(?:how to )?install(?:ation|ing)?\W*", re.IGNORECASE)


def _is_the_install(tokens: list[Token], i: int, headings: list[tuple[int, str]], quoted: bool) -> bool:
    """Whether the paragraph at `i` is an install command, in a quote if `quoted`, and that is
    the whole of a section "Installation": no word says that it's old, planned or not to be run."""
    before, after = tokens[max(0, i - 2):i], tokens[i + 2:i + 5]
    if not quoted:
        before, after = before[1:], after[:2]
    around = [t.type for t in (*before, *after)]
    wanted = ["heading_close", "blockquote_open", "paragraph_close", "blockquote_close"]
    wanted = wanted if quoted else wanted[::2]
    return (around[:len(wanted)] == wanted
            and around[len(wanted):] in ([], ["heading_open"]) and len(headings) < 3
            and all(level == 1 for level, _ in headings[:-1])
            and _INSTALL_TITLE.fullmatch(headings[-1][1]) is not None
            and _QUOTED_INSTALL.fullmatch(tokens[i + 1].content.strip()) is not None)


def inline_code(text: str, tables: bool = False, own: Collection[str] = ()) -> list[InlineCode]:
    """Every code span in a paragraph (also in lists and quotes; not in
    headings, code blocks or HTML), or in the cells of `tables`, where the
    text around it is the whole row, in order. An install command in a quote
    counts, too, if that is all there is under "Installation" and the README has no other,
    and one of the project's `own` names as a paragraph of its own under that heading."""
    tokens = _md.parse(text.removeprefix("\ufeff"))
    out: list[InlineCode] = []
    headings: list[tuple[int, str]] = []
    row, says = 0, ""
    for i, tok in enumerate(tokens):
        if tok.type == "tr_open" and tok.map is not None:
            row = tok.map[0]
            end = next((j for j in range(i, len(tokens)) if tokens[j].type == "tr_close"), i)
            says = " | ".join(t.content for t in tokens[i:end] if t.type == "inline") if tables else ""
        if tok.type == "heading_open" and tok.level == 0:
            level = int(tok.tag[1])
            while headings and headings[-1][0] >= level:
                headings.pop()
            headings.append((level, _plain_text(tokens[i + 1])))
        elif tok.type == "td_open" if tables else tok.type == "paragraph_open" and tok.map is not None:
            paragraph = tokens[i + 1]
            first = row if tables or tok.map is None else tok.map[0]
            path = [(n, h) for n, h in headings if h]
            pos = newlines = 0
            codes = [c for c in paragraph.children or [] if c.type == "code_inline"]
            if not codes and tok.level < 2 and _is_the_install(tokens, i, headings, tok.level == 1) and (
                    len(_AN_INSTALL.findall(text)) == 1 if tok.level
                    else package_name(paragraph.content.split()[-1]) in own):
                out.append(InlineCode(paragraph.content.strip(), first + 1, paragraph.content,
                                      tuple(h for _, h in path), tuple(n for n, _ in path)))
            for code, start in zip(codes, _spans(paragraph.content, codes), strict=True):
                newlines += paragraph.content.count("\n", pos, start)
                out.append(InlineCode(code.content.strip().removeprefix("$ "), first + 1 + newlines,
                                      says or paragraph.content, tuple(h for _, h in path),
                                      tuple(n for n, _ in path)))
                pos = start
    return out


_ONLY_OR = re.compile(r"[\W_]*or[\W_]*$", re.IGNORECASE)
_INTRODUCES = re.compile(r"[:：][*_]{0,3}\s*$")


def paragraphs(text: str) -> Iterator[tuple[int, list[str]]]:
    """The paragraphs of a markdown document, as (line of the first one, lines)."""
    lines = re.split(r"\r\n?|\n", text.removeprefix("\ufeff"))
    for tok in _md.parse("\n".join(lines)):
        if tok.type == "paragraph_open" and tok.map is not None:
            yield tok.map[0] + 1, lines[tok.map[0]:tok.map[1]]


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
    details: list[str] = []  # the summaries of the open <details>

    def add(text: str, info: str, start: int, fenced: bool, prose: str | None, says: str | None) -> None:
        # Count "\n" only: splitlines() would also split on \f, \u2028
        # and others, which neither CommonMark nor bash treat as lines.
        # An unclosed fence at the very end of the file has no final "\n".
        content = text if not text or text.endswith("\n") else text + "\n"
        path = [(n, h) for n, h in headings if h]  # image-only headings have no text
        blocks.append(
            Block(
                index=len(blocks),
                lang=info.split()[0] if info else None,
                info=info,
                text=content,
                start_line=start,
                end_line=start + content.count("\n") - 1,
                prose_before=prose,
                headings=tuple(h for _, h in path),
                heading_levels=tuple(n for n, _ in path),
                directive=says,
                indented=not fenced,
                summary=tuple(s for s in reversed(details[-_MOST_DETAILS:]) if s),
            )
        )

    for i, tok in enumerate(tokens):
        if tok.type == "inline":
            continue  # read through its parent's _open token below

        if tok.type == "heading_open" and tok.level == 0 and _ONLY_OR.match(tokens[i + 1].content):
            prev_para = tokens[i + 1].content  # "# or" between two blocks
            directive = None

        elif tok.type == "heading_open" and tok.level == 0:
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
            _enter_details(html, details)
            only_opens, summary, opens = _html_shape(html)
            if only_opens:
                # Opening tags let the paragraph above reach the block inside
                # them, or a <summary> takes its place; a <details> with an
                # empty one starts afresh. A directive just above the
                # wrapper, or inside it, still applies to the fence inside.
                prev_para = summary if (summary or opens) else prev_para
                directive = found[-1] if found else directive
            else:
                # The section ends; a <summary> or a directive at the very
                # end still belongs to the block that follows.
                over, waiting = prev_para, directive
                prev_para = summary
                directive = _trailing_directive(tok.content)
                assert tok.map is not None
                for n, pre in enumerate(_pres(tok.content)):
                    # The first one may follow a Markdown paragraph.
                    first = n == 0
                    add(pre.text, pre.lang, tok.map[0] + 1 + pre.line, True,
                        pre.prose or (over if first else None), pre.directive or (waiting if first else None))

        elif tok.type in ("fence", "code_block"):
            assert tok.map is not None
            fenced = tok.type == "fence"
            info = tok.info.strip() if fenced else ""
            # map is 0-based [first line, line after last). A fence's first
            # line is the opening ```, so content starts one line later.
            # The end is counted from the content, not from map[1], because
            # map[1] includes the closing fence only when there is one.
            start = tok.map[0] + (2 if fenced else 1)
            add(tok.content, info, start, fenced, prev_para, directive)
            prev_para = directive = None

        elif tok.type in ("list_item_close", "bullet_list_close", "ordered_list_close"):
            # "- Windows:" introduces the block below it, indented or not.
            # Without a colon it is the last of a list of features or systems.
            if prev_para is not None and not _INTRODUCES.search(prev_para):
                prev_para = None
            directive = None

        else:
            # Anything else (list or quote boundaries, tables, rules)
            # separates the next block from earlier prose and directives.
            prev_para = directive = None

    return blocks
