import pytest

from unrot.parser import parse
from unrot.select import prepare


def _steps(md: str):
    return [prepare(b) for b in parse(md)]


def test_shell_block_runs_as_is_with_line_map() -> None:
    [s] = _steps("# X\n\n```bash\npip install x\nx --help\n```\n")
    assert s.script == "pip install x\nx --help\n"
    assert s.line_map == (4, 5)
    assert s.readme_line(2) == 5


def test_prompt_lines_only_and_continuations() -> None:
    md = (
        "```console\n"           # 1
        "$ pip install x \\\n"   # 2
        "    --quiet\n"          # 3
        "Successfully installed x\n"  # 4
        "$\n"                    # 5
        "$ x --version\n"        # 6
        "x 1.0\n"                # 7
        "```\n"
    )
    [s] = _steps(md)
    assert s.script == "pip install x \\\n    --quiet\nx --version\n"
    assert s.line_map == (2, 3, 6)
    assert s.readme_line(3) == 6


def test_prompts_detected_in_bash_block_but_not_dollar_vars() -> None:
    [a, b] = _steps("```bash\n$ make\n```\n\n```bash\n$HOME/bin/x\necho $X\n```\n")
    assert a.script == "make\n"
    assert b.script == "$HOME/bin/x\necho $X\n"


def test_skips_with_reasons() -> None:
    md = (
        "```python\nprint(1)\n```\n\n"
        "```\nls\n```\n\n"
        "    indented\n\n"
        "<!-- unrot: skip \"needs db\" -->\n```bash\npsql\n```\n\n"
        "```console\nonly output\n```\n"
    )
    reasons = [s.skip_reason for s in _steps(md)]
    assert reasons == [
        "not shell (python)",
        "no language tag",
        "indented block",
        "directive: skip (needs db)",
        "no commands after prompts",
    ]


def test_readme_line_falls_back_to_block_start() -> None:
    [s] = _steps("\n```sh\nfalse\n```\n")
    assert s.readme_line(None) == 3
    assert s.readme_line(99) == 3


# -- prompt style (D4; audit 1.6) ------------------------------------------


def test_dollar_line_inside_bash_block_is_not_a_prompt() -> None:
    [s] = _steps("```bash\ncat <<'EOF' > notes\n$ not a prompt\nEOF\nmake\n```\n")
    assert s.script == "cat <<'EOF' > notes\n$ not a prompt\nEOF\nmake\n"


def test_bash_block_that_opens_with_a_prompt() -> None:
    [s] = _steps("```bash\n\n$ make\nok\n```\n")
    assert s.script == "make\n"


def test_ps2_continuations() -> None:
    md = (
        "```console\n"  # 1
        '$ echo "one\n'  # 2
        '> two"\n'  # 3
        "one\n"  # 4
        "$ ls |\n"  # 5
        "> wc -l\n"  # 6
        "> not a continuation\n"  # 7
        "```\n"
    )
    [s] = _steps(md)
    assert s.script == 'echo "one\ntwo"\nls |\nwc -l\n'
    assert s.line_map == (2, 3, 5, 6)


def test_backslash_parity() -> None:
    [s] = _steps("```console\n$ echo a\\\\\nshown\n$ echo b \\\n  c\n```\n")
    assert s.script == "echo a\\\\\necho b \\\n  c\n"


@pytest.mark.parametrize("prompt", ["(venv) $ ", "$\t", "% "])
def test_prompt_forms(prompt: str) -> None:
    [s] = _steps(f"```console\n{prompt}pip list\nshown\n```\n")
    assert s.script == "pip list\n"


# -- directives, languages, empty blocks (D6; audit 7 and section 4) -------


@pytest.mark.parametrize(
    ("comment", "reason"),
    [
        ("<!-- unrot: SKIP -->", "directive: skip"),
        ("<!-- unrot: skip: needs db -->", "directive: skip (needs db)"),
        ("<!-- unrot: no-run -->", "directive: skip"),
        ("<!-- unrot: background -->", "unsupported directive: background"),
    ],
)
def test_directives(comment: str, reason: str) -> None:
    [s] = _steps(f"{comment}\n```bash\nmake\n```\n")
    assert s.script is None
    assert s.skip_reason == reason


@pytest.mark.parametrize("info", ["bash,no_run", "{.bash}", "shellsession", "Bash"])
def test_language_forms(info: str) -> None:
    [s] = _steps(f"```{info}\n$ make\n```\n")
    assert s.script == "make\n"


@pytest.mark.parametrize("body", ["", "\n", "   \n\n"])
def test_empty_blocks_are_skipped(body: str) -> None:
    [s] = _steps(f"```bash\n{body}```\n")
    assert s.script is None and s.skip_reason == "empty block"


def test_line_map_ignores_unicode_separators() -> None:
    [s] = _steps("```bash\necho 'a\u2028b'\necho c\n```\n")
    assert s.line_map == (2, 3)
