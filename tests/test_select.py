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
        'directive: skip "needs db"',
        "no commands after prompts",
    ]


def test_readme_line_falls_back_to_block_start() -> None:
    [s] = _steps("\n```sh\nfalse\n```\n")
    assert s.readme_line(None) == 3
    assert s.readme_line(99) == 3
