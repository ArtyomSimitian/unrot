"""Which blocks without a language tag count as commands."""

import time

import pytest

from unrot.commands import looks_like_commands, readme_commands
from unrot.parser import parse
from unrot.planner import prepare_all


def _looks(text: str, *names: str) -> bool:
    return looks_like_commands(text.split("\n"), names)


def _steps(md: str):
    return prepare_all(parse(md), md)


@pytest.mark.parametrize("text", [
    "pip install demo",
    "# first\ngit clone https://github.com/a/b\ncd b   # into it\n\nmake",
    "$ anything at all\nits output",
    "% demo run",
    "sudo -H pip install x",
    "PORT=80 python app.py",
    'NAME="a b" make html',
    "VERSION=$(curl -s https://x.y | jq -r .tag)\ncurl -LO https://x.y/$VERSION",
    "docker run \\\n  -p 80:80 \\\n  nginx",
    "cat > a.txt <<EOF\nany text, is it not?\nEOF",
    "./run.sh --fast",
    ".venv/bin/pip list",
    "python3.12 -m venv .venv",
    "for f in *.py; do\n  python $f\ndone",
    "demo <file>",
    "demo <first_id> <second_id> ... --lang en",
    "virtualenv env\n. env/bin/activate\nprek install --install-hooks",
    "demo_server start",
    "echo this is the output",
    "make && make install",
])
def test_commands(text: str) -> None:
    assert _looks(text, "demo")


@pytest.mark.parametrize("text", [
    "",
    "# only a comment",
    "@article{x,\n  title={Demo}\n}",
    '{\n  "a": 1\n}',
    "src/\n├── main.py\n└── app.py",
    "~/.demo/\n  config.toml",
    "./src/\n./docs/",
    "usage: demo [-h]\n\noptions:\n  -h  help",
    "demo [options] <file>",
    "import demo\ndemo.run()",
    "make = 1",
    "python: 3.12",
    "*/20 * * * * /bin/demo",
    "2026-12-21 10:00 INFO started",
    "https://example.com/x",
    "E2B_API_KEY=e2b_***",
    "python >= 3.10\nnode 18.0",
    "git version 2.43.0",
    "demo 1.0.2",
    "make sure you have the tools",
    "docker is required",
    "demo converts the files that you give it",
    "git isn't there",
    "for x in y:\n    print(x)",
    "pip install demo\nSuccessfully installed demo-1.0",
    "!pip install demo",
    "curl → parse → store",
    "$ 100",
    "% a LaTeX comment",
    "POST /ocr",
])
def test_not_commands(text: str) -> None:
    assert not _looks(text, "demo")


def test_unknown_names_do_not_count() -> None:
    assert not _looks("demo run")


def test_names_come_from_tagged_blocks_and_installs() -> None:
    names = readme_commands(["cd x\nsudo mytool go\n"], (
        'Use `pip install "Demo[all]>=1.0"` or\n'
        "pipx install git+https://github.com/a/other-tool.git@main and then relax.\n"
        "    uv tool install -U third\n"))
    assert {"mytool", "demo", "other-tool", "other_tool", "third"} <= names
    assert not {"relax", "then", "and"} & names


def test_untagged_indented_and_console_blocks_run() -> None:
    steps = _steps(
        "```\npip install demo\n```\n\nThen run it.\n\n    demo run\n\n"
        "and\n\n```console\ndemo stop\n```\n\nIt prints this.\n\n```\nstopped\n```\n")
    assert [(s.script, s.action) for s in steps] == [
        ("pip install demo\n", "run"), ("demo run\n", "run"), ("demo stop\n", "run"), (None, "skip")]
    assert [s.reason for s in steps] == [
        "looks like commands (no language tag)",
        "looks like commands (indented block)",
        "looks like commands (console, no prompts)",
        "no language tag, not commands",
    ]


def test_prompts_in_an_untagged_block_show_their_output() -> None:
    [s] = _steps("```\n$ demo\nhi\n```\n")
    assert s.script == "demo\n" and s.expected == ((3, "hi"),)


@pytest.mark.parametrize(("first", "between", "second", "runs"), [
    ("demo --name", "", "demo server", False),             # its output, or a command? output
    ("demo --name", "Output:\n\n", "git status", False),
    ("demo --name", "You should see:\n\n", "demo server", False),
    ("demo --name", "Then run:\n\n", "demo server", True),
    ("demo --name", "", "git status", True),
    ("pip install demo", "", "demo server", True),
])
def test_output_fence_or_next_command(first: str, between: str, second: str, runs: bool) -> None:
    a, b = _steps(f"```bash\n{first}\n```\n\n{between}```\n{second}\n```\n")
    assert (b.script is not None) is runs
    assert bool(a.expected) is not runs


# -- <!-- unrot: run --> and background -------------------------------------


@pytest.mark.parametrize("fence", ["```", "```text", "```bash ignore", "```console"])
def test_run_directive_forces(fence: str) -> None:
    [s] = _steps(f"<!-- unrot: RUN -->\n{fence}\nunheard-of tool\n```\n")
    assert s.script == "unheard-of tool\n" and s.forced and s.action == "run"
    assert s.reason == "directive: run"


def test_background_directive_makes_the_last_command_a_server() -> None:
    [s] = _steps("<!-- unrot: background -->\n```sh\ncd app\n./serve --all && true\n```\n")
    assert s.action == "background" and s.server_line == 1
    assert s.reason == "directive: background, starts a server at line 4"


def test_directives_cannot_run_another_language_or_nothing() -> None:
    a, b, c = _steps("<!-- unrot: run -->\n```python\nx\n```\n\n<!-- unrot: run -->\n```sh\n```\n\n"
                     "<!-- unrot: run -->\n```\n# note\n```\n")
    assert [s.skip_reason for s in (a, b, c)] == ["not shell (python)", "empty block", "only comments"]


def test_long_lines_are_fast() -> None:
    start = time.monotonic()
    for text in ("a " * 200_000, "./" * 200_000, "bin/" * 200_000, 'X="' + "a " * 200_000,
                 "X=1 " * 100_000, "make " + "| " * 100_000, "a.b-" * 100_000):
        _looks(text)
        readme_commands([text], f"pip install {text}")
    assert time.monotonic() - start < 5


def test_a_command_that_cannot_run_is_not_output() -> None:
    md = ("```\npip install my-demo\n```\n\n```\nmy_demo <id>\n```\n\nOr as JSON:\n\n"
          "```\nmy_demo <id> --json\n```\n")
    assert [s.action for s in _steps(md)] == ["run", "couldn't-verify", "couldn't-verify"]
    md = "```sh\ndemo\n```\n\nYou should see:\n\n```\ndemo started\n```\n"
    assert [s.action for s in _steps(md)] == ["run", "skip"]
