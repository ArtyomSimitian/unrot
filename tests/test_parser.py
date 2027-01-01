"""Each directory in tests/fixtures holds README.md and expected.json.

expected.json is the list of blocks parse() must return, written by hand.
"""

import time
import json
from dataclasses import asdict
from pathlib import Path

import pytest

from tests.timing import cpu_limit
from unrot.parser import first_heading, heading_lines, inline_code, parse

FIXTURES = Path(__file__).parent / "fixtures"
CASES = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())


@pytest.mark.parametrize("case", CASES)
def test_fixture(case: str) -> None:
    # Bytes, decoded by hand, keep CRLF line endings as they are on disk.
    # (Path.read_text(newline=...) only exists from Python 3.13.)
    source = (FIXTURES / case / "README.md").read_bytes().decode("utf-8")
    expected = json.loads((FIXTURES / case / "expected.json").read_text(encoding="utf-8"))

    got = [asdict(b) | {"headings": list(b.headings), "heading_levels": list(b.heading_levels)}
           for b in parse(source)]
    for b in got:
        del b["summary"], b["lost"]  # these have tests of their own, below

    assert got == expected


# -- edge cases from the audit (section 2, parser items 1-6) -----------------


def _one(md: str):
    [b] = parse(md)
    return b


def test_closing_tag_ends_the_section() -> None:
    # Prose only inside <details>: without the closing-tag rule it would
    # reach the block after </details>.
    md = "<details>\n\nInside.\n\n</details>\n\n```bash\nb\n```\n"
    assert _one(md).prose_before is None


def test_closed_details_summary_does_not_leak() -> None:
    # Second audit, parser high 6.
    md = (
        "<details><summary>On Windows</summary>\n```powershell\nwinget x\n```\n</details>\n\n"
        "```bash\npip install demo\n```\n"
    )
    assert parse(md)[-1].prose_before is None


@pytest.mark.parametrize(
    "html",
    [
        "<summary>On Windows</summary><hr>",
        "<pre><summary>On Windows</summary></pre>",
        "<div>\n<!-- <summary>On Windows</summary> -->",  # a summary in a comment isn't one
    ],
)
def test_summary_followed_by_more_does_not_name_the_block(html: str) -> None:
    assert _one(f"{html}\n\n```bash\na\n```\n").prose_before is None


def test_empty_summary_does_not_reach_outside_details() -> None:
    md = "Outside.\n\n<details><summary><img src='x.png'></summary>\n\n```bash\na\n```\n"
    assert _one(md).prose_before is None


def test_quoted_angle_brackets_in_attributes() -> None:
    md = 'Run:\n\n<div title="a > b">\n\n```bash\na\n```\n'
    assert _one(md).prose_before == "Run:"
    md = '<details><summary data-x="a > b">On macOS</summary>\n\n```bash\na\n```\n'
    assert _one(md).prose_before == "On macOS"


def test_comments_inside_a_wrapper() -> None:
    assert _one('Run:\n\n<div class="termy">\n<!-- note -->\n\n```bash\na\n```\n').prose_before == "Run:"
    assert _one('<div class="termy">\n<!-- unrot: skip -->\n\n```bash\na\n```\n').directive == "skip"


@pytest.mark.parametrize("comment", ["<!-- unrot:   -->", "<!-->", "<!--->"])
def test_empty_and_short_comments(comment: str) -> None:
    b = _one(f"Para.\n\n{comment}\n```bash\na\n```\n")
    assert b.directive is None and b.prose_before == "Para."


def test_unclosed_fence_at_end_of_file() -> None:
    b = _one("```bash\necho a")
    assert (b.start_line, b.end_line, b.text) == (2, 2, "echo a\n")


def test_image_only_heading_adds_no_empty_heading() -> None:
    assert _one("# ![Logo](x.png)\n## Install\n```bash\na\n```\n").headings == ("Install",)


def test_br_with_attributes_in_heading() -> None:
    assert _one('# Foo<br class="x">Bar\n```sh\nx\n```\n').headings == ("Foo Bar",)


@pytest.mark.parametrize(
    "md",
    [
        "<!-- unrot:" + " " * 20000 + "x\n```bash\na\n```\n",
        "<!--" * 10000 + "\n```bash\na\n```\n",
        "<details>" + "<summary>" * 15000 + "\n\n```bash\na\n```\n",
        "<div " + "a " * 10000 + "\n\n```bash\na\n```\n",
        "<p>" + "<" * 20000 + "\n\n```bash\na\n```\n",
        # third audit: inputs shaped for the old backtracking patterns
        "<!--" + " " * 20000 + "unrot:" + " " * 20000 + "\n```bash\na\n```\n",
        "<summary data-x='" + "a > b " * 5000 + "\n\n```bash\na\n```\n",
        "<div title=\"" + "<!-- " * 5000 + "\n\n```bash\na\n```\n",
    ],
)
def test_hostile_html_is_fast(md: str) -> None:
    with cpu_limit(3):
        parse(md)
        # Linear scanning takes milliseconds; the old patterns took seconds.
        # The bound is loose so a slow CI machine doesn't fail it.


@pytest.mark.parametrize("html", ["<hr>", "<img src='x.png'>", "<br/>", "<p>Some text</p>"])
def test_rules_images_and_text_html_end_the_section(html: str) -> None:
    assert _one(f"Before.\n\n{html}\n\n```bash\na\n```\n").prose_before is None


def test_summary_replaces_earlier_prose() -> None:
    md = "Unrelated.\n\n<details>\n<summary>On <b>macOS</b></summary>\n\n```bash\nbrew x\n```\n"
    assert _one(md).prose_before == "On macOS"


def test_opening_tag_keeps_prose() -> None:
    assert _one('Run:\n\n<div class="termy">\n\n```bash\na\n```\n').prose_before == "Run:"


@pytest.mark.parametrize(
    ("comment", "directive"),
    [
        ("<!-- unrot: skip --> <!-- note -->", "skip"),
        ("<!-- note --> <!-- unrot: skip -->", "skip"),
        ("<!-- UNROT: Skip -->", "Skip"),
        ("<!--unrot:skip: needs db-->", "skip: needs db"),
        ("<!-- just a note -->", None),
        ('<!-- unrot skip "needs db" -->', 'skip "needs db"'),
        ("<!-- unrot No-Run -->", "No-Run"),
        ("<!-- unrot run -->", "run"),
        ("<!-- unrot  background -->", "background"),
        ("<!--- unrot: skip --->", "skip"),
        ("<!-- unrot: skip --->", "skip"),
        ("<!-- unrot: skipp -->", "skipp"),
        # Words about it, no orders.
        ("<!-- unrot runs this README -->", None),
        ("<!-- unrot run by CI -->", None),
        ("<!-- unrot skips this -->", None),
        ("<!-- unrot skip-output -->", None),
        ("<!-- unrot badge -->", None),
        ("<!-- see unrot: skip -->", None),
    ],
)
def test_directive_comments(comment: str, directive: str | None) -> None:
    assert _one(f"{comment}\n```bash\na\n```\n").directive == directive


def test_text_between_comments_is_not_a_comment() -> None:
    b = _one("Para.\n\n<!-- unrot: skip --> Real prose <!-- b -->\n\n```bash\na\n```\n")
    assert (b.directive, b.prose_before) == (None, None)


def test_bom_is_ignored() -> None:
    b = _one("\ufeff# Title\n\n```bash\na\n```\n")
    assert b.headings == ("Title",)
    assert b.start_line == 4


def test_headings_in_quotes_and_lists_do_not_count() -> None:
    md = "# Top\n\n> ## Quoted\n\n- ## Listed\n\n```bash\na\n```\n"
    assert _one(md).headings == ("Top",)


def test_table_is_not_prose() -> None:
    md = "| OS | Works |\n|---|---|\n| Windows | no |\n\n```bash\na\n```\n"
    assert _one(md).prose_before is None


def test_unicode_line_separators_do_not_shift_lines() -> None:
    b = _one("```bash\necho 'a\u2028b'\necho c\f\n```\n")
    assert (b.start_line, b.end_line) == (2, 3)


def test_empty_fence() -> None:
    b = _one("```bash\n```\n")
    assert b.text == ""
    assert b.end_line == b.start_line - 1


def test_heading_text_with_breaks_and_images() -> None:
    [a, b] = parse("# Foo<br>Bar\n```sh\nx\n```\n# Foo ![b](x) Bar\n```sh\nx\n```\n")
    assert a.headings == ("Foo Bar",)
    assert b.headings == ("Foo Bar",)


# -- third audit ---------------------------------------------------------------


@pytest.mark.parametrize("html", ["</details>\n<!-- unrot: skip -->", "<hr>\n<!-- unrot: skip -->"])
def test_directive_after_a_closing_tag_still_applies(html: str) -> None:
    assert _one(f"{html}\n\n```bash\na\n```\n").directive == "skip"


def test_directive_before_a_closing_tag_does_not() -> None:
    assert _one("<div>\n<!-- unrot: skip -->\n</div>\n\n```bash\na\n```\n").directive is None


@pytest.mark.parametrize("before", ["", "<!-- unrot: skip -->\n"])
def test_details_closes_an_unclosed_summary(before: str) -> None:
    # Polish audit: </details> inside an unclosed <summary> was read as
    # summary markup, so the summary and the directive reached the next block.
    b = _one(f"{before}<details><summary>On Windows</details>\n\n```bash\na\n```\n")
    assert b.prose_before is None and b.directive is None


def test_directive_above_a_wrapper_applies_inside() -> None:
    md = '<!-- unrot: skip -->\n<div class="termy">\n\n```console\n$ make\n```\n\n</div>\n'
    assert _one(md).directive == "skip"


@pytest.mark.parametrize(("html", "prose"), [
    ("<details><summary/>", None),  # empty, and doesn't swallow what follows
    ("<details><summary>On macOS", "On macOS"),  # left open
    ("Before.\n\n<div></summary>", None),  # a stray closing tag ends the section
])
def test_summary_edge_forms(html: str, prose: str | None) -> None:
    assert _one(f"{html}\n\n```bash\na\n```\n").prose_before == prose


def test_unclosed_quote_does_not_swallow_the_html() -> None:
    # The <hr> after the broken tag still ends the section.
    assert _one("Prose.\n\n<div title=\"oops>\n<hr>\n\n```bash\na\n```\n").prose_before is None


def test_a_huge_heading_is_cut() -> None:
    # Every block below it carries a copy.
    md = f"# {'x' * 50_000}\n\n```sh\na\n```\n\nRun `b`.\n"
    assert _one(md).headings == ("x" * 500,)
    assert inline_code(md)[0].headings == ("x" * 500,)


@pytest.mark.parametrize(("md", "found"), [
    ("a \\` b `one`\nx `two`", [("one", 1), ("two", 2)]),  # escaped
    ("an ``` odd\none `` b `` and\n`` ` ``", [("b", 2), ("`", 3)]),  # never closed
    ("<a title='`'>`x`\n`y`", [("x", 1), ("y", 2)]),  # in a tag
    ("a\n\\``two\nlines` b\n`c`", [("two lines", 2), ("c", 4)]),
    ("\\\\`a`\n`b`", [("a", 1), ("b", 2)]),  # the backslash is escaped, not the backtick
    ("`a` `a`\n`a`\n\n- `a`", [("a", 1), ("a", 1), ("a", 2), ("a", 4)]),
    ("```\n`no`\n```\n\n[`l`](x`y)\n`z`", [("l", 5), ("z", 6)]),
])
def test_the_lines_of_inline_code(md: str, found: list[tuple[str, int]]) -> None:
    assert [(c.text, c.line) for c in inline_code(md)] == found


def test_first_heading() -> None:
    assert first_heading("```sh\n# no\n```\n\n<p>x</p>\n\nMy *Tool*\n===\n\n# Other\n") == "My Tool"
    assert first_heading("text\n") == ""


def test_a_pre_with_a_language_is_a_block() -> None:
    md = ("# T\n\nBefore:\n\n<pre lang=\"bash\"><code>demo a &amp;&amp; demo b\n# <b>two</b>\n</code></pre>\n"
          "\n<details>\n<summary><b>On Linux</b></summary>\n<pre lang='sh'>\nx --y &lt;z\n</pre>\n<ol>\n"
          "<li>Now <i>start</i> it.\n<pre lang=sh>run it</pre></li>\n</ol>\n</details>\n\n```sh\nlast\n```\n")
    blocks = parse(md)
    assert [(b.lang, b.text, b.prose_before) for b in blocks] == [
        ("bash", "demo a && demo b\n# two\n", "Before:"), ("sh", "x --y <z\n", "On Linux"),
        ("sh", "run it\n", "Now start it."), ("sh", "last\n", None)]
    assert [b.start_line for b in blocks] == [5, 12, 16, 21] and blocks[0].end_line == 6
    assert blocks[0].headings == ("T",) and [b.index for b in blocks] == [0, 1, 2, 3]


@pytest.mark.parametrize("html", [
    "<pre>  _ __\n | '_ \\</pre>", "<pre><code>@Article{x}</code></pre>", "<!-- <pre lang=sh>rm x</pre> -->",
    "<pre lang=sh", "<pre lang=sh>never closed", "</pre>", "<div><pretty lang=sh>x</pretty></div>",
])
def test_other_html_is_no_block(html: str) -> None:
    assert parse(html + "\n") == []


def test_a_directive_above_a_pre() -> None:
    pre = "<pre lang=\"sh\">rm -rf x</pre>\n"
    assert parse(f"<!-- unrot: skip -->\n{pre}")[0].directive == "skip"
    assert parse(f"<!-- unrot: skip -->\n\n{pre}")[0].directive == "skip"
    assert parse(f"<div>\n<!-- unrot: skip -->\n{pre}</div>\n")[0].directive == "skip"
    two = parse(f"<!-- unrot: skip -->\n\n<div>\n{pre}{pre}</div>\n")
    assert [b.directive for b in two] == ["skip", None]


def test_many_pre_tags_are_fast() -> None:
    start = time.perf_counter()
    for html in ("<pre " * 20_000, "<!-- x --><pre lang=sh>a</pre>" * 5_000, "<pre lang=sh>" * 20_000):
        parse(f"<div>{html}\n")
    assert time.perf_counter() - start < 5


@pytest.mark.parametrize(("before", "prose"), [
    ("- Linux\n- Windows:\n", "Windows:"), ("1. a\n2. **Windows:**\n\n", "**Windows:**"),
    ("- a:\n  - Windows:\n\n", "Windows:"), ("- Windows:\n<!-- unrot: skip -->\n", "Windows:"),
    ("- Linux\n- Windows\n\n", None), ("- Windows:\n\n> x\n\n", None), ("- Windows:\n\n---\n\n", None),
])
def test_the_last_item_of_a_list_may_introduce_a_block(before: str, prose: str | None) -> None:
    assert _one(f"{before}```bash\na\n```\n").prose_before == prose


def test_a_directive_in_a_list_ends_with_it() -> None:
    assert _one("- a:\n  <!-- unrot: skip -->\n\n```bash\na\n```\n").directive is None


def test_the_summaries_around_a_block() -> None:
    fence = "\n\n```sh\na\n```\n\n"
    md = (f"{fence}<details>\n<summary>One <b>x</b></summary>{fence}Text.{fence}<details>"
          f"<summary>Two</summary>\n\n> Quoted.{fence}</details>"
          f"{fence}</details>{fence}</details>\n<details>{fence}")
    assert [b.summary for b in parse(md)] == [
        (), ("One x",), ("One x",), ("Two", "One x"), ("One x",), (), ()]
    assert parse("<details><summary>x</summary>\n\n" * 9 + fence)[0].summary == ("x",) * 5


@pytest.mark.parametrize("end", [
    "Get the [installer](https://x.dev/x.msi).</details>", "- Get the installer.</details>",
    "Get `it`.<br/></details>", "Get it <!-- or not -->\nhere.</details>", "Get it.\n\n</details>",
])
def test_details_that_end_within_a_line(end: str) -> None:
    b = parse(f"## X\n\n<details><summary>Windows</summary>\n\n### A\n\n{end}\n\n```sh\na\n```\n")[-1]
    assert (b.summary, b.headings, b.prose_before) == ((), ("X",), None)


@pytest.mark.parametrize("text", [
    "It ends with `</details>`.", "It ends with \\</details>.", "Or not.<!-- </details> -->",
    "A <details><summary>smaller</summary> one</details>.",
])
def test_details_that_a_line_does_not_end(text: str) -> None:
    b = parse(f"<details><summary>Windows</summary>\n\n{text}\n\n```sh\na\n```\n")[-1]
    assert b.summary == ("Windows",)


def test_details_that_open_within_a_line() -> None:
    [b] = parse("For <b>some</b>: <details><summary>On <b>Windows</b></summary>\n\n```sh\na\n```\n")
    assert b.summary == ("On Windows",)


def test_the_headings_in_closed_details_cover_nothing_below() -> None:
    fence = "\n\n```sh\na\n```\n\n"
    md = (f"# X\n\n## Install\n\n<details><summary>Others</summary>\n\n### Windows{fence}<details>"
          f"\n\n#### More{fence}</details>{fence}</details>{fence}Use `a b`.\n\n### pip{fence}")
    paths = [b.headings for b in parse(md)]
    assert paths == [("X", "Install", "Windows"), ("X", "Install", "Windows", "More"),
                     ("X", "Install", "Windows"), ("X", "Install"), ("X", "Install", "pip")]
    assert inline_code(md)[0].headings == ("X", "Install")
    # One in there may end the section above, which then is not for what comes below, either.
    md = f"# X\n\n### Windows\n\n<details>\n\n### 1. Use it{fence}</details>{fence}"
    assert [b.headings for b in parse(md)] == [("X", "1. Use it"), ("X",)]
    # A stray one closes nothing.
    assert parse(f"# X\n\n## Windows\n\n</details>{fence}")[0].headings == ("X", "Windows")


@pytest.mark.parametrize("end", ["-->\n</div>", "--> </div>", "</div>\n-->", "</div> -->", "Old. -->"])
def test_what_a_comment_hides_that_began_below_a_tag(end: str) -> None:
    hidden = "```sh\nold\n```\n\n## Old\n\nUse `old x`.\n\n```mermaid\na --> b\n```\n\n    old\n\n"
    md = f"## X\n\n<div>\n<!-- old way:\n\n{hidden}{end}\n\n```sh\nnew\n```\n"
    [b] = parse(md)
    assert (b.text, b.headings, b.start_line) == ("new\n", ("X",), md.split("\n").index("new") + 1)
    assert inline_code(md) == [] and heading_lines(md) == [1]


def test_a_comment_that_ends_with_its_html_or_never_hides_nothing() -> None:
    for above in ("<div>\n<!-- a -->", "<div>\n<!-- a\nb --></div>", "<div>\n<!-- a", "<div><!---->",
                  "<div><!-->"):
        assert [b.text for b in parse(f"{above}\n\n```sh\na --> b\n```\n")] == ["a --> b\n"]
    md = ("<div><!-- a\n\n</div>--><pre lang=\"sh\">b</pre>\n\n"
          "<div><!-- c\n\n```sh\nc\n```\n\n--></div>\n\n    d\n")
    assert [(b.text, b.start_line) for b in parse(md)] == [("b\n", 3), ("d\n", 13)]


def test_many_open_comments_and_details_are_fast() -> None:
    with cpu_limit(10):
        for piece in ("<div><!-- a\n\n", "<div><!-- a\n\n--> b\n\n", "a <details>\n\n## b\n\n",
                      "a</details>\n\n"):
            parse(piece * 10_000)


@pytest.mark.parametrize(("text", "prose"), [
    ("> [!NOTE]\n> On macOS:\n>\n", "On macOS:"), ("> [!WARNING]  \n> On macOS:\n", "On macOS:"),
    ("> [!NOTE] On macOS:\n", "[!NOTE] On macOS:"), ("> [!x]\n> On macOS:\n", "[!x]\nOn macOS:"),
])
def test_the_title_of_an_alert_is_not_its_text(text: str, prose: str) -> None:
    assert _one(f"{text}> ```sh\n> a\n> ```\n").prose_before == prose


@pytest.mark.parametrize(("md", "lost"), [
    ("<!-- unrot: skip -->\n{}", [()]),
    ("<!-- unrot: skip -->\nFirst:\n\n{}", [(1,)]),
    ("a\n\n<!-- x -->\n<!-- unrot run -->\n\n## X\n\n{}{}", [(4,), ()]),
    ("<!-- unrot: skip -->\n\n<!-- unrot: run -->\n{}", [(1,)]),
    ("Run\nit: <!-- unrot: skip -->\n\n{}", [(2,)]),
    ("Write `<!-- unrot: skip -->`:\n\n{}", [()]),
    ("- <!-- unrot: skip -->\n\n{}", [(1,)]),
    ("{}\nEnd.\n\n<div>\n<!-- unrot: skip -->\n</div>\n", [(8,)]),
    ("<!-- unrot: skip -->\n<pre lang='sh'>a</pre>\n\n{}", [(), ()]),
    ("<!-- unrot is on -->\nFirst:\n\n{}", [()]),
])
def test_a_comment_that_no_block_gets(md: str, lost: list[tuple[int, ...]]) -> None:
    assert [b.lost for b in parse(md.replace("{}", "```sh\na\n```\n"))] == lost
