from typing import Any

import pytest

from tests.timing import cpu_limit
from unrot.parser import parse
from unrot.planner import _calls_what_uvx_runs, notes, prepare, prepare_all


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
        "```\nls: no such file\n```\n\n"
        "    indented\n\n"
        "<!-- unrot: skip \"needs db\" -->\n```bash\npsql\n```\n\n"
        "```console\nonly output\n```\n"
    )
    reasons = [s.skip_reason for s in _steps(md)]
    assert reasons == [
        "not shell (python)",
        "no language tag, not commands",
        "indented block, not commands",
        "directive: skip (needs db)",
        "no prompts, not commands",
    ]


def test_readme_line_falls_back_to_block_start() -> None:
    [s] = _steps("\n```sh\nfalse\ntrue\n```\n")
    assert s.readme_line(None) == 3  # no line: the block's first
    assert s.readme_line(99) == 4  # past the end: the last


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
        ("<!-- unrot: run fast -->", "unsupported directive: run fast"),
    ],
)
def test_directives(comment: str, reason: str) -> None:
    [s] = _steps(f"{comment}\n```bash\nmake\n```\n")
    assert s.script is None
    assert s.skip_reason == reason


def test_a_note_for_a_comment_that_does_nothing() -> None:
    md = ("<!-- unrot: skip -->\n## Use\n\n```sh\nmake\n```\n"
          "<!-- unrot: skip -->\n```sh\n<!-- unrot run -->\n```\n")
    inside, lost = notes(_steps(md))
    assert lost.startswith("the unrot comment on line 1 does nothing: put it on a line of its own")
    assert "line 9 is inside the code block" in inside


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


@pytest.mark.parametrize("cmd", ['wc -w <<< "hello world"', "tr a-z A-Z <<< hello", "cat <<<'x'"])
def test_here_string_is_not_a_heredoc(cmd: str) -> None:
    # Third-audit follow-up: `<<<` was read as `<< <word>`, swallowing the rest.
    [s] = _steps(f"```console\n$ {cmd}\nOUT\n$ ls\nfile\n```\n")
    assert s.script == f"{cmd}\nls\n"
    assert s.line_map == (2, 4)


def test_many_operators_on_one_line_are_fast() -> None:
    md = "```console\n$ " + "true; " * 50000 + "\n```\n"
    with cpu_limit(3):
        _steps(md)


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
    md = "```console\n$ echo \"" + "\nx" * 20000 + "\n```\n"
    with cpu_limit(3):  # loose: CI is slow; quadratic would take minutes
        _steps(md)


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
    assert s.skip_reason == f"marked not to run ({info})"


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
    [s] = _steps("\n\n```bash\nif true; then\n  echo\n```\n")
    assert s.readme_line(3) == 5


# -- third audit, item 9 and select Medium items --------------------------------


def test_indented_prompts_strip_their_ps2() -> None:
    [s] = _steps("```console\n  $ pip install \\\n  >   requests\n```\n")
    assert s.script == "pip install \\\n  requests\n"


def test_output_or_bare_prompt_before_the_first_prompt() -> None:
    [s] = _steps("```console\n    $ 100.00 total\n$\n$ ls\nfile\n```\n")
    assert s.script == "ls\n"
    assert s.line_map == (4,)


@pytest.mark.parametrize("info", ['bash title="Add to git ignore list"', "bash title='no-run'"])
def test_no_run_words_inside_quoted_values_do_not_count(info: str) -> None:
    [s] = _steps(f"```{info}\nmake\n```\n")
    assert s.script == "make\n"


@pytest.mark.parametrize(("info", "runs"), [
    ("{.numberLines .bash}", True),
    ("bash{1,3}", True),
    ("{bash}", True),
    ("{.python .numberLines}", False),
])
def test_more_info_string_forms(info: str, runs: bool) -> None:
    [s] = _steps(f"```{info}\nmake\n```\n")
    assert (s.script is not None) is runs, s.skip_reason


def test_blank_info_and_crlf_from_direct_callers() -> None:
    from dataclasses import replace

    from unrot.planner import prepare
    [b] = parse("```bash\nmake\n```\n")
    assert prepare(replace(b, info="   ", lang=None)).reason == "looks like commands (no language tag)"
    assert prepare(replace(b, text="echo a\r\necho b\r\n")).script == "echo a\necho b\n"


@pytest.mark.parametrize(("directive", "reason"), [
    ("no_run", "directive: skip"),
    ('skip "a" and "b"', 'directive: skip ("a" and "b")'),
])
def test_more_skip_directives(directive: str, reason: str) -> None:
    [s] = _steps(f"<!-- unrot: {directive} -->\n```bash\nmake\n```\n")
    assert s.skip_reason == reason


def test_comment_only_block_is_skipped_not_passed() -> None:
    [s] = _steps("```bash\n# Run this in your own terminal\n\n```\n")
    assert s.script is None and s.skip_reason == "only comments"


@pytest.mark.parametrize("line", [
    "user@host ~ % ls",
    "root@host:~# ls",
    "bash-5.2$ ls",
    "[user@host ~]$ ls",
    "(venv) user@host:~/app$ ls",
])
def test_common_prompts(line: str) -> None:
    [s] = _steps(f"```console\n{line}\nfile\n```\n")
    assert s.script == "ls\n"


def test_hash_alone_is_a_comment_not_a_root_prompt() -> None:
    [s] = _steps("```console\n# install it\n$ make\n```\n")
    assert s.script == "make\n"


# -- dev servers (week 2: background blocks) ---------------------------------

@pytest.mark.parametrize("text", [
    "uvicorn main:app --reload\n",
    "python -m uvicorn main:app\n",
    "pip install -e .\ngunicorn app:app\n",
    "FLASK_APP=hello flask run\n",
    "python -m flask run --port 5000\n",
    "python3 -m http.server 8000\n",
    "python manage.py runserver\n",
    "npm install\nnpm run dev\n",
    "npm start\n",
    "yarn dev\n",
    "pnpm run serve\n",
    "docker compose up\n",
    "docker-compose up --build\n",
    "bundle exec jekyll serve\n",
    "hugo server -D\n",
    "uv run mkdocs serve\n",
    "poetry run uvicorn app:app\n",
    "streamlit run app.py\n",
    "npx vite preview --port 4000\n",
    "uvicorn app:app \\\n  --host 0.0.0.0 \\\n  --port 8000\n",
    "flask run\n# then open http://localhost:5000\n",
    # week 2 audit: comments and quoted strings aren't operators or options
    "uvicorn app:app # http://localhost:8000/?a=1&b=2\n",
    "uvicorn app:app  # serves; reloads\n",
    "docker compose up # pass -d to detach\n",
    "hugo server --baseURL 'http://localhost/?a=1&b=2'\n",
    "FLASK_APP=\"my app\" flask run --cert \"a;b|c\"\n",
    "flask run --prefix a\\&b\n",
    "uvicorn app:app \\\n  --port 8000  # a & b\n",
])
def test_last_command_that_starts_a_server_is_background(text: str) -> None:
    [s] = _steps(f"```bash\n{text}```\n")
    assert s.background


@pytest.mark.parametrize("text", [
    "uvicorn main:app & sleep 1\n",
    "(uvicorn main:app &)\n",
    "uvicorn main:app & disown\n",
    "docker compose up -d\n",
    "docker compose up --detach\n",
    "uvicorn main:app\ncurl localhost:8000\n",  # not the last command
    "cd app && uvicorn main:app\n",  # one command with a cd: not supported
    "docker compose up -d # detached\n",
    "uvicorn 'main:app' | tee log\n",
    "npm run build\n",
    "npm install\n",
    "echo uvicorn\n",
    "pip install uvicorn\n",
])
def test_other_commands_are_not_background(text: str) -> None:
    [s] = _steps(f"```bash\n{text}```\n")
    assert not s.background and s.script is not None


@pytest.mark.parametrize("command", [
    "uvicorn main:app &", "uvicorn main:app & # in the background", "nohup uvicorn main:app > app.log 2>&1 &",
    "npm run dev&", "tool serve --port 8000 &", "uvicorn main:app#1&",  # "#" is inside a word
])
def test_a_known_server_that_the_readme_sends_to_the_background(command: str) -> None:
    [s] = _steps(f"```bash\ncd app\n{command}\n```\n")
    assert (s.server_line, s.server_guessed, s.server_detached) == (1, False, True)
    assert s.script == f"cd app\n{command}\n"  # with its `&`, for a `kill %1` further down


@pytest.mark.parametrize("command", [
    "./start-worker.sh &", "python worker.py &", "celery -A app worker &", "python app.py --port 8000 &",
    "nohup python train.py > train.log 2>&1 &", "./start.sh &", "docker compose up -d &",
])
def test_what_may_be_no_server_is_left_alone_in_the_background(command: str) -> None:
    [s] = _steps(f"```bash\n{command}\n```\n\nThen open http://localhost:8000\n")
    assert not s.background and not s.server_detached


def _planned(md: str):
    return prepare_all(parse(md), md)


@pytest.mark.parametrize("before", [
    "```bash\npython3 api.py &\n```\n\nor with Node:\n\n",  # another way to start it
    "```bash\ncd app && npm start &\n```\n\n",
    "```bash\nnpm start &\necho $! > app.pid\n```\n\n",
    "```bash\nnpm start &\nsleep 2\ncurl localhost:3000\n```\n\n",
])
def test_a_server_after_an_ampersand_that_nobody_waited_for(before: str) -> None:
    s = _planned(f"{before}```bash\nnpm run dev &\n```\n")[-1]
    assert (s.script, s.background, s.server_detached) == ("npm run dev &\n", False, False)
    [*_, s] = _planned(f"{before}<!-- unrot: background -->\n```bash\nnpm run dev &\n```\n")
    assert s.background  # as the README's author says


def test_a_server_that_may_need_what_the_same_block_started() -> None:
    [s] = _planned("```bash\npython3 api.py 8001 &\nnpm start &\n```\n")
    assert s.script is not None and not s.background


@pytest.mark.parametrize("before", [
    "npm run dev &",  # which unrot did wait for
    "npm install 2>&1 | tee log && npm test &> test.log",
    "make |& tee log",
    "echo 'a & b' # c & d",
    "cat > page.html <<EOF\n<p>Don't &amp; & do</p>\nEOF",
    "docker run -d redis && ./worker.sh &",  # not run here
])
def test_a_server_with_an_ampersand_after_other_commands(before: str) -> None:
    s = _planned(f"```bash\n{before}\n```\n\n```bash\nnpm start &\n```\n")[-1]
    assert (s.server_line, s.server_detached) == (0, True)


def test_only_a_server_with_an_ampersand_is_detached() -> None:
    [s] = _steps("```bash\nuvicorn main:app\n```\n")
    assert s.background and not s.server_detached


def test_server_line_of_multiline_and_prompt_blocks() -> None:
    [s] = _steps("```bash\npip install x\nuvicorn app \\\n  --port 8000\n```\n")
    assert s.server_line == 1
    [s] = _steps("```console\n$ pip install x\nok\n$ python -m http.server\nServing HTTP\n```\n")
    assert s.script == "pip install x\npython -m http.server\n"
    assert s.server_line == 1 and s.readme_line(2) == 4


def test_server_output_is_never_compared() -> None:
    # week 2 audit: a server's output goes to its log
    md = "```bash\nuvicorn app:app\n```\n\nOutput:\n\n```\nUvicorn running\n```\n"
    server, shown = prepare_all(parse(md), md)
    assert server.background and server.expected == ()
    assert shown.script is None
    assert shown.skip_reason == "output shown for line 2 (server output, not compared)"
    [s] = _steps("```console\n$ python3 -m http.server\nServing HTTP\n```\n")
    assert s.background and s.expected == ()


def test_prompts_with_blocks_that_open_on_the_next_line() -> None:
    md = ("```console\n$ for x in 1 2\n> do\n>   echo $x\n> done\n1\n2\n$ v=`echo a\n> date`\n"
          "$ make &&\n>\n> # then\n> ls\na\n$ f()\n> {\n> ls\n> }\n```\n")
    [s] = _steps(md)
    assert s.script == ("for x in 1 2\ndo\n  echo $x\ndone\nv=`echo a\ndate`\nmake &&\n\n# then\nls\n"
                        "f()\n{\nls\n}\n")
    assert [text for _, text in s.expected] == ["1", "2", "a"]


def _plan(md: str):
    return prepare_all(parse(md), md)


def test_prompts_without_a_command() -> None:
    [s] = _steps("```console\n$\n$\n```\n")
    assert s.script is None and s.skip_reason == "no commands after prompts"


@pytest.mark.parametrize("command", [
    "python app.py --config c.yml --port 8000", "tool --client-id 3 --service x --port 8000",
    "tool --no-build --test-mode on --port 8000",
])
def test_an_options_name_does_not_rule_out_a_server(command: str) -> None:
    [s] = _steps(f"```sh\n{command}\n```\n")
    assert s.background and s.server_guessed


@pytest.mark.parametrize("command", [
    "tool --help --port 80", "tool --install --port 80", "tool config --port 80",
    "docker_build.sh --port 80"])
def test_a_command_that_prepares_is_no_server(command: str) -> None:
    [s] = _steps(f"```sh\n{command}\n```\n")
    assert not s.background and not s.server_guessed


@pytest.mark.parametrize(("command", "guessed"), [
    ("fcc-server", True), ("./bin/my_server --debug", True), ("uvx some-server", True), ("server", True),
    ("mcp-server install", False), ("my-server --help", False), ("ls server", False), ("observer", False),
    ("npm install some-server", False),
    ("npm run preview", True), ("yarn preview -- --port 4000", True),
    ("npm run preview:build", False), ("npm run build && npm run preview", False), ("git preview", False),
    # From the study's first READMEs.
    ("mpt webui", True), ("python webui.py", True), ("uv run webui.py --model_dir m", True),
    ("python3 gradio_app.py --model x", True), ("python examples/web/webui.py", True), ("./start.sh", True),
    ("sh webui.sh", True), ("nanobot gateway", True), ("prefect server start", True),
    ("unsloth studio", True), ("tool serve", True), ("rm -rf web", False), ("ls web", False),
    ("python -m fastchat.serve.gradio_web_server", True), ("ollama serve", True), ("skill-seekers ui", True),
    ("python apply.py", False), ("python train.py", False), ("mpt cli", False), ("git web", False),
    ("cat start.sh", False), ("tool server install", False), ("python webui.py --help", False),
    ("pip install webui", False), ("source start.sh", False),
])
def test_a_command_called_a_server_may_be_one(command: str, guessed: bool) -> None:
    [s] = _steps(f"```sh\n{command}\n```\n")
    assert s.server_guessed == guessed


def test_a_guessed_server_keeps_the_output_shown() -> None:
    shown = "\n```\ndone\n```\n"
    for command, after in (("python seed.py --port 5432", ""),
                           ("python seed.py  # fills http://localhost:9200", ""),
                           ("python seed.py", "\nIt fills localhost:5432, and prints:\n")):
        step, fence = _plan(f"```sh\n{command}\n```\n{after}{shown}")
        assert step.background and step.server_guessed, command
        assert [text for _, text in step.expected] == ["done"]
        assert step.reason == "shell block (sh), starts a server at line 2"
        assert fence.skip_reason == "output shown for line 2"
    [s] = _plan("```console\n$ python seed.py --port 5432\ndone\n```\n")
    assert s.server_guessed and s.expected == ((3, "done"),)


@pytest.mark.parametrize("md", ["```sh\nuvicorn a:b\n```\n", "```sh\ntool serve --port 80\n```\n",
                                "<!-- unrot: background -->\n```sh\ntool\n```\n"])
def test_a_known_server_is_not_a_guess(md: str) -> None:
    [s] = _plan(f"{md}\nThen open http://localhost:80\n")
    assert s.background and not s.server_guessed


@pytest.mark.parametrize(("before", "command", "after", "may_end"), [
    ("Count the words:", "npm start", "", True), ("", "npm install\nyarn dev", "", True),
    ("Rebuild on every change:", "NODE_ENV=x pnpm run dev", "", True),
    # The README says that it is one, here or elsewhere, or its name does.
    ("Start the development server:", "npm run dev", "", False), ("", "npm run dev:server", "", False),
    ("", "npm run dev  # opens your browser", "", False), ("", "npm run serve", "", False),
    ("", "npm start", "It is the web interface.", False),
    ("", "npm start", "## Use\n\nIt uses port 3000.", False),
    ("", "npm start", "## Use\n\nAsk http://localhost:3000/words for them.", False),
    ("", "npm start", "## Settings\n\n`postgres://localhost:5432`, port 5432", True),
    ("<!-- unrot: background -->", "npm start", "", False),
    ("", "uvicorn app:app", "", False), ("", "npm run build", "", False),
])
def test_a_start_script_may_be_a_program_that_ends(before: str, command: str, after: str,
                                                   may_end: bool) -> None:
    [s] = _planned(f"# Words\n\n{before}\n```sh\n{command}\n```\n\n{after}\n")
    assert s.server_may_end is may_end and not s.server_guessed
    assert s.background is (command != "npm run build")


def test_a_guess_goes_with_its_command() -> None:
    [s] = _plan("```sh\nmake\ntool --port 80 <your-file>\n```\n")
    assert s.unverified and not s.background and not s.server_guessed


def test_the_last_command_left_may_be_a_server() -> None:
    [s] = _plan("```sh\nnpm run dev\nbrew services start x\n```\n")
    assert s.script == "npm run dev\n" and s.background


def test_text_right_below_an_indented_block_tells_a_server() -> None:
    [s] = _plan("Run it:\n\n    ./web\nOpen http://localhost:8000\n")
    assert s.background


@pytest.mark.parametrize(("label", "fence"), [
    ("On Windows:", "choco install jq"), ("On Windows:", "md data"), ("macOS:", "brew install jq"),
    ("Or:", "tool x [options]"),
])
def test_the_same_step_for_another_os_is_not_output(label: str, fence: str) -> None:
    step, other = _plan(f"```sh\ntool x\n```\n\n{label}\n\n```\n{fence}\n```\n")
    assert step.expected == () and other.script is None
    assert "output" not in other.reason


def test_an_alternative_is_not_output() -> None:
    steps = _plan("```sh\npip install foo\n```\n\n```sh\nls\n```\n\n```\nconda install foo\n```\n")
    assert steps[1].expected == () and steps[2].reason == "alternative to line 2"


def test_output_on_another_os_is_still_output() -> None:
    step, _ = _plan("```sh\ntool x\n```\n\nOutput on macOS:\n\n```\ntwo\n```\n")
    assert step.expected == ((8, "two"),)


@pytest.mark.parametrize("end", ["\r", "\r\n", "\r\r\n"])
def test_other_line_ends(end: str) -> None:
    md = "# T\n\n```sh\necho hi\n```\n\n```\nhi\n```\n\nUse `x`.\n".replace("\n", end)
    step, shown = _plan(md)
    assert "hi" in [text for _, text in step.expected]
    assert shown.reason == f"output shown for line {step.block.start_line}"


@pytest.mark.parametrize("lead_in", ["Usage:\n\n", "General usage:\n\n"])
def test_a_usage_line_is_not_output(lead_in: str) -> None:
    step, usage = _plan(f"```sh\nls /tmp\n```\n\n{lead_in}```\ndemo [options] FILE\n```\n")
    assert step.expected == () and usage.script is None


@pytest.mark.parametrize(("lead_in", "runs"), [
    ("To get the dependencies:", True), ("Then, to see all options, run:", True), ("Get the data:", True),
    ("You should see:", False), ("This shows the tools:", False), ("Get this output:", False),
    ("to see:", False),
])
def test_a_lead_in_that_says_what_to_do(lead_in: str, runs: bool) -> None:
    step, nxt = _plan(f"```sh\nls /tmp\n```\n\n{lead_in}\n\n```\npip list\n```\n")
    assert (nxt.script is not None) is runs and (step.expected == ()) is runs


@pytest.mark.parametrize(("lead_in", "text", "shown"), [
    ("Open the project in your assistant and tell it what you want:", '"Make a short video"', False),
    ("Add to `~/.config/x`:", "[Service]\nPORT=1", False), ("For example:", "some text", False),
    ("Output:", "done", True), ("This gives:", "done", True), ("Expected:", "done", True), ("", "done", True),
])
def test_only_a_lead_in_about_output_makes_a_fence_output(lead_in: str, text: str, shown: bool) -> None:
    step, nxt = _plan(f"```sh\n./demo\n```\n\n{lead_in}\n\n```\n{text}\n```\n")
    assert bool(step.expected) is shown and nxt.script is None


def test_a_setting_with_an_address_is_no_server() -> None:
    [s] = _plan("```sh\nexport LLM_URL=$HOME  # default: http://localhost:11434\n```\n")
    assert not s.background


def test_a_block_goes_on_after_a_case_in_an_if() -> None:
    script = "if true; then\ncase x in\na) ls;;\nesac\nfi\n"
    [s] = _plan("```console\n$ " + script.replace("\n", "\n> ").rstrip("> ") + "out\n$ ls\n```\n")
    assert s.script == script + "ls\n" and [t for _, t in s.expected] == ["out"]


@pytest.mark.parametrize(("lead_in", "output"), [
    ("", "INFO [main] started\ndone"), ("", "web [Running] 1/1"),
    ("Which gives:\n\n", "Downloading [done] ..."),
    ("", "Usage: mytool [OPTIONS] COMMAND [ARGS]..."),
])
def test_output_with_brackets_is_no_usage_line(lead_in: str, output: str) -> None:
    step, _ = _plan(f"```sh\npython3 demo.py\n```\n\n{lead_in}```\n{output}\n```\n")
    assert [t for _, t in step.expected] == output.split("\n")


def test_usage_that_the_command_prints_is_output() -> None:
    step, _ = _plan("```sh\npython3 foo.py --help\n```\n\n```\nfoo [options] FILE\n```\n")
    assert len(step.expected) == 1


def test_a_tool_whose_name_starts_like_cd_can_be_a_server() -> None:
    [s] = _plan("```sh\ncd-server run  # http://localhost:3000\n```\n")
    assert s.background


@pytest.mark.parametrize("command", [
    "/plugin marketplace add a/b", "/setup", "/claude-seo:audit https://x.com", '/research "a; b"', "/a:b:c"])
def test_a_command_for_an_ai_assistant_is_skipped(command: str) -> None:
    step = prepare(parse(f"```bash\n# In Claude Code:\n{command}\n/plugin install x\n```\n")[0])
    assert (step.action, step.reason) == ("skip", "typed in an AI assistant")


def test_only_the_commands_for_an_ai_assistant_are_left_out() -> None:
    md = "```bash\ngit clone https://x.y/z\n\n# in the chat\n/init a \\\n  b\nls\n```\n"
    step = prepare(parse(md)[0])
    assert step.script == "git clone https://x.y/z\n\n# in the chat\nls\n"
    assert step.line_map == (2, 3, 4, 7) and step.left_out == ((5, "typed in an AI assistant"),)


def test_what_is_typed_in_the_program_above_is_left_out() -> None:
    md = ('```bash\n# Start the shell\ndemo shell --fast\n\ndemo> ls  # all\ndemo:/My Project> cd "a b"\n\n'
          '# More\npwd\n```\n')
    step = prepare(parse(md)[0])
    assert step.script == "# Start the shell\ndemo shell --fast\n\n" and step.line_map == (2, 3, 4)
    assert step.left_out == tuple((n, "typed in the program above") for n in range(5, 10))


@pytest.mark.parametrize("script", [
    "demo list\ndemo> out.txt", "demo list\ndemo > list", "demo ls\nother> ls", "demo> ls", "echo a> b.txt"])
def test_a_command_that_writes_a_file_is_no_prompt(script: str) -> None:
    step = prepare(parse(f"```bash\n{script}\n```\n")[0])
    assert (step.script or "").rstrip("\n") == script


@pytest.mark.parametrize("script", [
    "/bin/ls", "./setup", "/opt/x/run a", "ls /tmp", "cat <<EOF\n/plugin x\nEOF", "echo a \\\n  /b"])
def test_a_path_is_a_command(script: str) -> None:
    step = prepare(parse(f"```bash\n{script}\n```\n")[0])
    assert step.script is not None and step.script.rstrip("\n") == script and not step.left_out


def test_a_directive_runs_a_command_for_an_ai_assistant() -> None:
    assert prepare(parse("<!-- unrot: run -->\n```bash\n/setup\n```\n")[0]).script is not None


NOTED = "```sh\nmake a\nmake \\\n  b\nmake c\n```\n\n```sh\nmake d\n```\n"  # lines 2 to 5, and 9


def test_a_line_noted_by_hand() -> None:
    def noted(skip: list[int], stop: list[int], md: str = NOTED) -> list[Any]:
        steps = prepare_all(parse(md), md, None, skip, stop)
        return [s.script if s.script is not None else s.reason for s in steps]
    assert noted([], []) == ["make a\nmake \\\n  b\nmake c\n", "make d\n"]
    assert noted([3], []) == ["directive: skip (noted by hand)", "make d\n"]
    assert noted([1], []) == noted([3], [])  # the line with the ```, which the report names
    # Before the whole command, also if the note is on its second line.
    for line in (3, 4):
        assert noted([], [line]) == ["make a\n", "make d\n"]
    assert noted([], [9])[1] == "noted by hand at line 9"
    [first, _] = prepare_all(parse(NOTED), NOTED, None, [], [4])
    assert (first.unverified, first.stop_line) == ("noted by hand", 3)
    # A line between two commands is about the one below it.
    md = "```sh\nmake a\n\nmake \\\n  b\n\n# about c\nmake c\n# the end\n```\n"
    for line, left in ((2, "noted by hand at line 2"), (3, "make a\n\n"), (5, "make a\n\n"),
                       (6, "make a\n\nmake \\\n  b\n\n# about c\n"),
                       (7, "make a\n\nmake \\\n  b\n\n# about c\n")):
        assert noted([], [line], md) == [left]
    with pytest.raises(ValueError, match="no command is on line 9 or below it"):
        noted([], [9], md)
    # What an earlier rule stops at stays the reason.
    [s] = prepare_all(parse(md := "```sh\ndemo <your-file>\nmake\n```\n"), md, None, [], [3])
    assert s.unverified == "placeholder"
    # An install that is only in prose is a step too.
    assert noted([3], [], "# X\n\nInstall it with `pip install x`.\n") == ["directive: skip (noted by hand)"]
    for line in (1, 7, 99):
        with pytest.raises(ValueError, match=f"line {line} isn't in a code block"):
            noted([], [line])


def test_a_block_left_out_by_hand_gives_way_to_the_other_way_to_install() -> None:
    md = "```sh\npip install demo\n```\n\nor\n\n```sh\nuv tool install demo\n```\n"
    assert [s.action for s in prepare_all(parse(md), md)] == ["run", "skip"]
    assert [s.action for s in prepare_all(parse(md), md, None, [2])] == ["skip", "run"]


@pytest.mark.parametrize(("remove", "later", "skipped"), [
    ("pip uninstall my-demo -y", "my-demo run", True),
    ("pip uninstall my_demo", "python -m my_demo", True),
    ("pipx uninstall my-demo  # gone", "uv run my-demo", True),
    ("pip uninstall my-demo", "other run my-demo-x", False),
    ("pip uninstall old-demo", "my-demo run", False),
    ("pip uninstall my-demo\npip install my-demo", "my-demo run", False),
    ("pip uninstall my-demo", "pip install 'my-demo>=2'\nmy-demo run", False),
    ("pip uninstall old-demo  # then use my-demo", "my-demo run", False),
    ("pip uninstall my-demo", "npm run my-demo", False),
    ("pip uninstall -y my-demo && pip install 'my-demo[full]'", "my-demo run", False),
    ("pip uninstall my-demo", "pip uninstall other \\\n  my-demo", False),
    ("npm uninstall -g my-demo", "my-demo run", True), ("npm rm -g @me/my-demo", "my-demo run", True),
    ("cargo uninstall my-demo", "my-demo run", True), ("yarn global remove my-demo", "my-demo run", True),
    ("npm uninstall -g my-demo", "npm i -g @me/my-demo@2\nmy-demo run", False),
    # npm puts no program where another package has one.
    ("npm uninstall -g my-demo", "npm install -g my-demo-cli\nmy-demo run", False),
    ("npm uninstall left-pad", "my-demo run", False), ("cargo remove serde", "my-demo run", False),
])
def test_an_uninstall_above_the_steps_that_use_it(remove: str, later: str, skipped: bool) -> None:
    step, use = _plan(f"```sh\n{remove}\n```\n\n```sh\n{later}\n```\n")
    assert (step.skip_reason == "uninstalls what later steps use") is skipped and use.script is not None


@pytest.mark.parametrize(("block", "later", "left"), [
    ("pip install -U my-demo\npip uninstall my-demo", "my-demo run", "pip install -U my-demo\n"),
    ("my-demo stop  # it\npip uninstall my-demo  # gone\n", "python -m my_demo", "my-demo stop  # it\n"),
    ("pip uninstall my-demo\npip install 'my-demo[gpu]'", "my-demo run", None),
    ("my-demo stop\npip uninstall my-demo\nrm -r ~/.my-demo", "my-demo run", None),
    ("my-demo stop\npip uninstall my-demo", "pip install my-demo\nmy-demo run", None),
    ("my-demo stop\npip uninstall my-demo other", "other run", "my-demo stop\n"),
    ("my-demo stop\npip uninstall old-demo", "my-demo run", None),
    ("my-demo stop &&\npip uninstall my-demo", "my-demo run", None),
])
def test_an_uninstall_at_the_end_of_a_block(block: str, later: str, left: str | None) -> None:
    step, use = _plan(f"```sh\n{block}\n```\n\n```sh\n{later}\n```\n")
    assert use.script is not None and (step.script or "").strip() == (left or block).strip()
    assert [why for _, why in step.left_out] == ["uninstalls what later steps use"] * (left is not None)


def test_an_uninstall_of_a_project_whose_program_has_another_name() -> None:
    def skipped(remove: str) -> bool:
        md = "".join(f"```sh\n{x}\n```\n\n" for x in ("pip install my-demo", remove, "mydm run"))
        return prepare_all(parse(md), md, own={"my-demo"}, programs={"mydm"})[1].script is None

    assert skipped("pip uninstall my_demo") and not skipped("pip uninstall other")


@pytest.mark.parametrize(("blocks", "skipped"), [
    (["pip install my-demo", "pip uninstall -y my_demo"], [False, True]),
    (["pip install my-demo", "pip uninstall my-demo", "pipx uninstall my-demo"], [False, True, True]),
    (["npm install -g @me/my-demo", "npm uninstall -g @me/my-demo"], [False, True]),
    (["pip install my-demo", "pip uninstall my-demo", "git clone https://x.dev/a"], [False, False, False]),
    (["pip install my-demo", "pip uninstall my-demo other"], [False, False]),
    (["pip install my-demo", "pip uninstall my-demo\nrm -r ~/.my-demo"], [False, False]),
    (["pip uninstall my-demo"], [False]),
])
def test_the_project_stays_for_the_checks_after_the_last_step(blocks: list[str], skipped: list[bool]) -> None:
    md = "".join(f"```sh\n{x}\n```\n\n" for x in blocks)
    reasons = [s.skip_reason for s in prepare_all(parse(md), md, own={"my-demo"})]
    assert reasons == ["uninstalls the project" if gone else None for gone in skipped]


def test_what_a_command_prints_below_it_does_not_run() -> None:
    def left(script: str) -> tuple[str | None, list[int]]:
        [s] = _plan(f"```sh\n{script}\n```\n")
        assert all(why == "not a command" for _, why in s.left_out)
        return s.script, [line for line, _ in s.left_out]
    table = "┏━━━┓\n┃ a ┃\n┗━━━┛"
    assert left(f"demo find x\nQuery: x\n{table}\n\n# Then\ndemo list") == (
        "demo find x\n\n# Then\ndemo list\n", [3, 4, 5, 6])
    assert left("demo init\nRunning init!\nCreating bucket x\n3 files left\ndemo test") == (
        "demo init\ndemo test\n", [3, 4, 5])
    assert left("demo --help\n\nOptions:\n  --port  The port") == ("demo --help\n\n", [4, 5])
    assert left("demo --help\n\npositional arguments:\n  file  The file\n  path here") == (
        "demo --help\n\n", [4, 5, 6])
    assert left("demo test\n-----+-----\n a.yml | ok\n\n✅ 2 of 2") == ("demo test\n\n", [3, 4, 6])
    assert left("demo build\n[INFO] done in 3s")[1] == [3]
    assert left("demo test\n\nPlay  | Result\n------+-------\n a.yml | ok") == ("demo test\n\n", [4, 5, 6])
    assert left("demo test\n| A | B |\n|---|:--|\n| `a` | b |")[1] == [3, 4, 5]
    assert left("demo test\ntool a | other\n-----")[1] == [4]  # no titles of columns
    # After a blank line that ends it, an unknown word may be a command.
    assert left("demo run\nUploading x\n\nother go")[0] == "demo run\n\nother go\n"


@pytest.mark.parametrize("text", [
    "[run] with args: ['a'], x: 1\n=== done ===", "[settings]\ndebug = true\nfolder = \"a\"",
    "from demo import run",
    "import demo as d\nres = d.run([\"a\"])\nprint(res.code, res.log)  # 0", "import demo, sys",
    "demo.run(x)",
    " * Serving x (lazy loading)\n * Mode: y", "+ 'A' (date)\n- 'B' 1",
    "安装依赖：", "输出版本，检查更新",
    "src/x.c:60:10: fatal error: y.h"])
def test_what_no_shell_knows_does_not_run(text: str) -> None:
    [s] = _plan(f"```sh\ntool go\n{text}\ntool go on\n```\n")
    assert s.script == "tool go\ntool go on\n" and {why for _, why in s.left_out} == {"not a command"}
    if text[0] not in " +s":  # also at the top of a block
        [s] = _plan(f"```sh\n# A\n{text}\n\npip install x\n```\n")
        assert s.script == "# A\n\npip install x\n"


@pytest.mark.parametrize("line", [
    "KEY = value", "[uv] pip install x", "import shot.png", "import -window root x.png", "* pip install y",
    "- pip install y", "./启动.sh", "python 脚本.py", "  --jobs auto", "安装: pip install y",
    "安装：pip install y",
    "\u0440ip install y"])
def test_what_looks_like_it_but_is_the_readmes(line: str) -> None:
    """A mistake of the README's among them, which bash then tells."""
    [s] = _plan(f"```sh\npip install x\n{line}\n```\n")
    assert s.left_out == () and (s.unverified or s.script == f"pip install x\n{line}\n")


@pytest.mark.parametrize("value", [
    "42", "-1.5", "97%", "1.2.3", "[10, 20]", "[]", '{"a": [1, {"b": null}]}', "['a', 'b c']",
    "[[1, 2], [3]]",
    '[\n  {"a": [\n    1\n  ]},\n  {"b": 2}\n]', "{\n}", '  {\n    "a": 1\n  }'])
def test_a_number_or_a_list_below_a_command_is_printed(value: str) -> None:
    [s] = _plan(f"```sh\ntool go\n{value}\ntool go on\n```\n")
    assert s.script == "tool go\ntool go on\n" and {why for _, why in s.left_out} == {"not a command"}


@pytest.mark.parametrize("line", [
    "{\n  ls\n}", "[\n  ls", "{\n\"a\": 1,\n}", "2to3 x.py", "[ -f x ]", "[ -f x ] && rm x", "[x]* y",
    "{ ls; }", '"tool" x',
    "7z x a.7z", "[a] tool",
    "42 | tool", "'tool'"])
def test_these_are_not_only_a_value(line: str) -> None:
    [s] = _plan(f"```sh\ntool go\n{line}\n```\n")
    assert s.script == f"tool go\n{line}\n"
    # The text of a heredoc, or of a string, isn't below a command.
    [s] = _plan('```sh\ncat > x <<EOF\n42\nEOF\ntool "a\n42\n"\n```\n')
    assert s.left_out == ()


@pytest.mark.parametrize(("above", "below"), [
    ("Then set it up", "tool init"), ("Then set it up", "Pip install ."), ("Running init!", "config done"),
    ("Then build it:", "  xmake all"), ("Now:", "\n  xmake all"), ("Created the file", "A=1 tool init"),
    ("Then run it", "tool | other")])
def test_what_may_be_a_command_runs_below_what_is_none(above: str, below: str) -> None:
    [s] = _plan(f"```sh\npip install .\n{above}\n{below}\ntool go\n```\n")
    assert s.script == f"pip install .\n{below}\ntool go\n"
    assert s.left_out == ((3, "not a command"),) and "line 3 left out" in s.reason


@pytest.mark.parametrize(("tag", "text", "script"), [
    ("session", "$ pip install demo", "pip install demo\n"),
    ("log", "$ pip install demo\n$ demo run\nIt runs", "pip install demo\ndemo run\n"),
    ("log", "$ demo run\nIt runs", None), ("log", "It runs\n$ pip install demo", None),
    ("powershell", "$ pip install demo\n$ demo run", None), ("yaml", "$ pip install demo", None),
])
def test_a_prompt_with_an_install_in_another_language(tag: str, text: str, script: str | None) -> None:
    assert _plan(f"```{tag}\n{text}\n```\n")[0].script == script


def test_a_program_of_the_repo_is_no_output() -> None:
    md = "```sh\nmake\nTask: list\nTool said it\nTool: x\n```\n"
    script = {tuple(own): prepare_all(parse(md), md, programs=own)[0].script for own in ([], ["tool"])}
    assert script == {(): "make\n", ("tool",): "make\nTool said it\n"}


@pytest.mark.parametrize("script", [
    "pip install demo\nRscript run.R", "pip install demo\nDemo --all", "cat <<E\nRunning x now!\nE",
    "demo a \\\n  Running b", "pip install demo\nDemo start", "ls\nPip install .", "make\nTask default",
    "pip install demo\nFlask run", "echo 'a\nOptions:\n'", "make\n➜ make b",
    "demo a\nother b", "demo a\n./x.sh: b"])
def test_what_may_be_a_command_runs(script: str) -> None:
    [s] = _plan(f"```sh\n{script}\n```\n")
    assert s.script == f"{script}\n" and not s.left_out


def test_a_prompt_below_a_comment() -> None:
    [a, b] = _plan("```sh\n# Build it\n> make build\n```\n\n```sh\n[demo]$ make run\nRunning it now\n```\n")
    assert a.script == "make build\n" and b.script == "make run\n"


@pytest.mark.parametrize(("address", "gets"), [
    ("https://github.com/yourusername/demo.git", "https://github.com/unrot-copy/demo.git"),
    ("--depth 1 https://github.com/YOUR_USERNAME/Demo", "--depth 1 https://github.com/unrot-copy/Demo"),
    ("https://github.com/<your-username>/demo", "https://github.com/unrot-copy/demo"),
    ("https://github.com/your-org/demo.git src", "https://github.com/unrot-copy/demo.git src"),
    ("https://github.com/your-org/demo.git  # x", "https://github.com/unrot-copy/demo.git  # x"),
    ("https://github.com/your-org/demo && ls", "https://github.com/unrot-copy/demo && ls"),
    # Another project, a real owner, a branch, or no https: git has to get those.
    ("https://github.com/yourusername/other.git", None),
    ("https://github.com/username/repository-name.git", None),
    ("https://github.com/yourtool/demo.git", None),
    ("-b dev https://github.com/yourusername/demo.git", None),
    ("https://github.com/yourusername/demo.git -b dev", None),
    ("https://github.com/yourusername/demo.git src --branch dev", None),
    ("https://github.com/yourusername/demo.git \\\n  -b dev", None),
    ("git@github.com:yourusername/demo.git", None),
    ("https://gitlab.com/yourusername/demo.git", None),
])
def test_a_blank_in_the_address_of_the_project_itself(address: str, gets: str | None) -> None:
    md = f"# My Tool\n\n## Install\n\n```sh\ngit clone {address}\ncd demo\npip install .\n```\n"
    step = prepare_all(parse(md), md, own={"demo"})[0]
    if gets is None:
        assert step.blank_clone is None and "unrot-copy" not in (step.script or "")
        return
    assert step.script == f"git clone {gets}\ncd demo\npip install .\n" and step.unverified is None
    assert step.blank_clone is not None and step.blank_clone[0] == 6 and "line 6" in notes([step])[0]
    fork = md.replace("## Install", "## Contributing")
    step = prepare_all(parse(fork), fork, own={"demo"})[0]
    assert (step.script, step.unverified) == (None, "placeholder")


def test_what_the_project_lacks_after_a_blank_clone() -> None:
    clone = "git clone https://github.com/yourusername/demo.git\ncd demo\n"
    md = f"# Demo\n\n```sh\n{clone}python my_script.py\n```\n"
    for there, line in ((set(), 6), ({"my_script.py"}, None)):
        step = prepare_all(parse(md), md, there.__contains__, own={"demo"})[0]
        assert step.stop_line == line


@pytest.mark.parametrize(("path", "blank"), [
    ("github.com/author/dependency", True), ("github.com/authors/dependency", False)])
def test_a_go_module_of_nobody(path: str, blank: bool) -> None:
    [s] = _plan(f"```sh\ngo get {path}\ngo mod tidy\n```\n")
    assert (s.unverified == "placeholder") is blank


def test_uvx_with_many_options_is_fast() -> None:
    md = f"```bash\nuvx {'-uvx ' * 100_000}\nuvx -q --from x demo init\ndemo run\n```\n"
    with cpu_limit(3):
        assert _calls_what_uvx_runs([prepare(b) for b in parse(md)])


def test_the_reason_when_only_the_way_for_windows_is_left() -> None:
    script = "curl -LsSf https://x.dev/my-demo/install.sh | sh"
    linux = f"# On macOS and Linux.\n{script}"
    windows = '# On Windows.\npowershell -c "irm https://x.dev/i.ps1 | iex"'

    def reason(block: str) -> str:
        md = ("# My-demo\n\n## Installation\n\n```sh\npip install my-demo\n```\n\n"
              f"Or:\n\n```sh\n{block}\n```\n")
        return str(_plan(md)[1].reason)

    assert reason(f"{linux}\n\n{windows}") == reason(linux) == "alternative to line 6"
    assert reason(windows) == reason(f"# On macOS\nbrew install my-demo\n\n{windows}") == "other OS"


@pytest.mark.parametrize(("md", "runs"), [
    ("Add to your Docker requirements file:\n\n```bash\n# requirements-extra.txt\ndemo\n```\n", False),
    ("or by adding to your `local_requirements.txt` or `plugins_requirements.txt` (Docker):\n\n"
     "```bash\ndemo\n```\n", False),
    ("Add your key to `requirements.txt`, then run:\n\n```bash\ndemo\n```\n", True),
    ("Start it:\n\n```bash\n# starts demo\ndemo\n```\n", True),
    ("Add it to your `requirements.txt`:\n\n```bash\necho demo >> requirements.txt\n```\n", True),
])
def test_lines_for_a_list_of_requirements(md: str, runs: bool) -> None:
    step, = prepare_all(parse(md), md)
    assert (step.script is not None) == runs


@pytest.mark.parametrize("lines", [
    ["$ demo plan", "(1) pip install x"], ["$ demo up --dry-run", "(dry-run) make up"],
    ["(gpu) pip install x[gpu]"],
    ["(Win) pip install x"]])
def test_words_in_brackets_that_are_no_environment(lines: list[str]) -> None:
    [s] = _plan("```sh\n" + "\n".join(lines) + "\n```\n")
    assert "pip install x" not in (s.script or "").split("\n") and "make up" not in (s.script or "")


def test_a_label_in_another_language_hides_no_command() -> None:
    [s] = _plan("```sh\n示例：\nmytool run\n```\n")
    assert s.script == "mytool run\n"
