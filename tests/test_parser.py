"""Each directory in tests/fixtures holds README.md and expected.json.

expected.json is the list of blocks parse() must return, written by hand.
"""

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from unrot.parser import parse

FIXTURES = Path(__file__).parent / "fixtures"
CASES = sorted(p.name for p in FIXTURES.iterdir() if p.is_dir())


@pytest.mark.parametrize("case", CASES)
def test_fixture(case: str) -> None:
    # Bytes, decoded by hand, keep CRLF line endings as they are on disk.
    # (Path.read_text(newline=...) only exists from Python 3.13.)
    source = (FIXTURES / case / "README.md").read_bytes().decode("utf-8")
    expected = json.loads((FIXTURES / case / "expected.json").read_text(encoding="utf-8"))

    got = [asdict(b) | {"headings": list(b.headings)} for b in parse(source)]

    assert got == expected


# -- edge cases from the audit (section 2, parser items 1-6) -----------------


def _one(md: str):
    [b] = parse(md)
    return b


def test_closing_tag_ends_the_section() -> None:
    md = "<details>\n\nInside.\n\n```bash\na\n```\n\n</details>\n\n```bash\nb\n```\n"
    first, second = parse(md)
    assert first.prose_before == "Inside."
    assert second.prose_before is None  # audit 1: "Inside." used to leak out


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
