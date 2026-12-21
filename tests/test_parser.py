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
