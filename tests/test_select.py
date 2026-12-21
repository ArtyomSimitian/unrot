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


# -- prompt style (audit 1.6) ------------------------------------------------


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


# -- directives, languages, empty blocks (audit 7 and section 4) -------------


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


@pytest.mark.parametrize(
    "info", ["{.bash}", "{ .bash }", "{#setup .bash}", "shellsession", "Bash", "sh-session"]
)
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


# -- second audit, parser and selector PR -------------------------------------


def test_ps2_after_backslash_is_stripped() -> None:
    [s] = _steps("```console\n$ pip install \\\n>   requests\n```\n")
    assert s.script == "pip install \\\n  requests\n"


def test_redirections_are_not_ps2() -> None:
    [s] = _steps('```console\n$ cat <<EOF\n  > out.txt\n>>x\nEOF\n```\n')
    assert s.script == "cat <<EOF\n  > out.txt\n>>x\nEOF\n"


def test_zsh_ps2() -> None:
    [s] = _steps('```console\n% echo "a\ndquote> b"\n```\n')
    assert s.script == 'echo "a\nb"\n'


def test_comment_before_first_prompt() -> None:
    # Second audit, real yt-dlp README.
    [s] = _steps('```bash\n# Download and merge\n$ yt-dlp -f "bv+ba/b" URL\n```\n')
    assert s.script == 'yt-dlp -f "bv+ba/b" URL\n'


def test_heredoc_in_console_block() -> None:
    md = "```console\n$ cat << 'EOF' > s.sh\nexit 1\nEOF\n$ bash s.sh\n```\n"
    [s] = _steps(md)
    assert s.script == "cat << 'EOF' > s.sh\nexit 1\nEOF\nbash s.sh\n"
    assert s.line_map == (2, 3, 4, 5)


def test_compound_commands_in_console_block() -> None:
    md = (
        "```console\n$ for x in 1 2; do\n>   echo $x\n> done\n1\n2\n"
        "$ if true; then\n> echo y\n> fi\ny\n```\n"
    )
    [s] = _steps(md)
    assert s.script == "for x in 1 2; do\n  echo $x\ndone\nif true; then\necho y\nfi\n"


def test_trailing_space_after_backslash_does_not_continue() -> None:
    [s] = _steps("```console\n$ echo hi \\ \nhi\n```\n")
    assert s.script == "echo hi \\ \n"


def test_quotes_bash_accepts() -> None:
    md = (
        """```console\n$ echo "$(echo "don't")"\ndon't\n$ echo $'it\\'s'\nit's\n"""
        "$ echo ${#arr[@]} https://ex.com/#top\n0 x\n```\n"
    )
    [s] = _steps(md)
    assert s.line_map == (2, 4, 6)


def test_long_unclosed_quote_is_fast() -> None:
    import time

    md = "```console\n$ echo \"" + "\nx" * 20000 + "\n```\n"
    start = time.monotonic()
    _steps(md)
    assert time.monotonic() - start < 1.0


def test_indented_output_is_not_a_prompt() -> None:
    md = "```console\n$ curl -O x\n  % Total    % Received\n  $ 100.00\n$ ls\n```\n"
    [s] = _steps(md)
    assert s.script == "curl -O x\nls\n"


@pytest.mark.parametrize("prompt", ["user@host:~/dir$ ", "(base) (venv) $ ", "dev@box$ "])
def test_more_prompt_forms(prompt: str) -> None:
    [s] = _steps(f"```console\n{prompt}make\nok\n```\n")
    assert s.script == "make\n"


def test_bare_dollar_does_not_start_prompt_mode_in_bash() -> None:
    [s] = _steps("```bash\n$\necho hi\n```\n")
    assert s.script == "$\necho hi\n"


def test_shellsession_without_a_prompt_on_line_one() -> None:
    [s] = _steps("```shellsession\nsome output\n$ make\n```\n")
    assert s.script == "make\n"


@pytest.mark.parametrize("info", ["shell.nix", "sh.py", "sh.ps1", "console.log"])
def test_file_names_are_not_shell(info: str) -> None:
    [s] = _steps(f"```{info}\nrm -rf x\n```\n")
    assert s.script is None
    assert s.skip_reason == f"not shell ({info})"


@pytest.mark.parametrize("info", ["bash,no_run", "bash,ignore", "{.bash .no-run}"])
def test_no_run_modifiers(info: str) -> None:
    [s] = _steps(f"```{info}\nmake\n```\n")
    assert s.script is None


@pytest.mark.parametrize("directive", ["skip-output", "skip=false"])
def test_directives_that_only_start_with_skip(directive: str) -> None:
    [s] = _steps(f"<!-- unrot: {directive} -->\n```bash\nmake\n```\n")
    assert s.skip_reason == f"unsupported directive: {directive}"


def test_directive_reason_quotes_and_whitespace() -> None:
    [s] = _steps("<!-- unrot: skip 'needs\n   a db' -->\n```bash\nmake\n```\n")
    assert s.skip_reason == "directive: skip (needs a db)"
    [s] = _steps("<!-- unrot: skip it's fine' -->\n```bash\nmake\n```\n")
    assert s.skip_reason == "directive: skip (it's fine')"


def test_readme_line_past_the_end_is_the_last_line() -> None:
    [s] = _steps("```bash\nif true; then\n  echo\n```\n")
    assert s.readme_line(3) == 3
