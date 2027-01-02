"""Which blocks without a language tag count as commands."""

import pytest

from tests.timing import cpu_limit
from unrot.commands import (cannot_be_commands, is_folder_tree, is_menu, is_table, looks_like_commands,
                            printed_lines, readme_commands, usage_syntax)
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
    'git commit -m "docs → site"',
    "curl -LO https://x.dev/demo_1.0_amd64.deb\nsudo dpkg -i demo_1.0_amd64.deb",
    "sudo add-apt-repository ppa:x/demo\nsudo apt update",
    "autoreconf -i\n./configure --with-x\nmake\nsudo ldconfig",
    "[ $(uname -m) = x86_64 ] && curl -Lo ./kind https://x.dev/kind\nchmod +x ./kind",
    "[[ -f x ]] || touch x", "test -f x && rm x\nmake", "pip install x\nhash -r",
    'wget -q \\\n  "https://x.dev/v1/x_${V}.deb"\nsudo dpkg -i "./x_${V}.deb"  # or apt\ndemo run',
    "test -f x && rm x || true", "[ -f x ] && . ./x\nmake",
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
    "demo init → /spec → demo run",
    "demo run now fast → demo stop",
    "for x in y:\n    print(x)",
    "pip install demo\nSuccessfully installed demo-1.0",
    "!pip install demo",
    "curl → parse → store",
    "$ 100",
    "[ OK ] Started it", "[ OK ]", "[ 12% ] x\n[ 50% ] y", "test 1 passed", "test: a && b", "hash 3f2a9c",
    "dpkg: error processing archive", "ldconfig 2.39",
    # A file that the reader gets somewhere else.
    "sudo dpkg -i demo_1.0_amd64.deb", "sudo dpkg -i demo_*.deb\nsudo apt-get install -f",
    "curl -LO https://x.dev/a.deb\nsudo dpkg -i b.deb", "make\n# get a.deb\nsudo dpkg -i a.deb",
    "sudo dpkg -i <file>.deb\nmake", "sudo dpkg -r demo",
    # The block ends with 1 if there is no such file, which nobody sees in a `~/.bashrc`.
    "[ -f ~/.x.bash ] && source ~/.x.bash", 'export A="$HOME/.x"\n[ -s "$A/x.sh" ] && \\. "$A/x.sh"  # load',
    "make\n[[ -r x ]] && . x", "make\ntest -f x && rm x\n\n# done", "make\n[ -f x ] && \\\n  rm x",
    "% a LaTeX comment",
    "POST /ocr",
    "make\ngit commit -m it's fine",  # an open quote
])
def test_not_commands(text: str) -> None:
    assert not _looks(text, "demo")


def test_unknown_names_do_not_count() -> None:
    assert not _looks("demo run")


def test_sleep_takes_a_number() -> None:
    assert _looks("sleep 1.5", "sleep") and not _looks("make 1.5")


def test_a_longer_name_of_a_known_tool() -> None:
    assert _looks("my-tool-server start", "my-tool") and _looks("tool_x run", "tool")
    assert not _looks("tools run", "tool") and not _looks("foo-x run", "foo")  # foo: too short to tell


def test_names_come_from_tagged_blocks_and_installs() -> None:
    names = readme_commands(["cd x\nsudo mytool go\n"], (
        'Use `pip install "Demo[all]>=1.0"` or\n'
        "pipx install git+https://github.com/a/other-tool.git@main and then relax.\n"
        "    uv tool install -U third\n"))
    assert {"mytool", "demo", "other-tool", "other_tool", "third"} <= names
    assert not {"relax", "then", "and"} & names
    assert "frob" not in readme_commands([], "Do pip install x and frob it.")


@pytest.mark.parametrize(("package", "said", "known"), [
    ("org-demo", "Run `demo --help` for all options.", True),
    ("demo-cli", "It runs `demo mcp install`.", True),
    ("demo_cli", "It runs `demo mcp`.", True),
    ("org-demo", "The `demo` package.", False), ("org-demo", "Run demo --help.", False),
    ("org-demo", "Run `other start`.", False), ("org-demo", "```demo start```", False),
])
def test_a_command_with_a_part_of_the_packages_name(package: str, said: str, known: bool) -> None:
    assert ({"demo", "other"} & readme_commands([], f"pip install {package}\n\n{said}") == {"demo"}) is known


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


def test_run_directive_beats_every_rule_about_the_block() -> None:
    label = "On macOS:\n\n<!-- unrot: run -->\n"
    [s] = _steps(label + "```sh\nmake\n```\n")
    assert (s.script, s.reason) == ("make\n", "directive: run")
    [s] = _steps("<!-- unrot: run -->\n```sh\nbrew install x\nmake\n```\n")
    assert s.script == "brew install x\nmake\n" and s.left_out == ()
    [s] = _steps("<!-- unrot: run -->\n```sh\ndocker ps\n```\n")
    assert (s.script, s.unverified) == ("docker ps\n", None)


def test_directives_cannot_run_another_language_or_nothing() -> None:
    a, b, c = _steps("<!-- unrot: run -->\n```python\nx\n```\n\n<!-- unrot: run -->\n```sh\n```\n\n"
                     "<!-- unrot: run -->\n```\n# note\n```\n")
    assert [s.skip_reason for s in (a, b, c)] == ["not shell (python)", "empty block", "only comments"]


@pytest.mark.parametrize("text", [
    "Passed checks: 3, Failed checks: 1\n/main.tf:\n\tPassed for: x",
    "# config\nkind: Pod\nmetadata:\n  name: x",
    "tests/\n├── __init__.py\n└── test_a.py",
    "├── a.py",
    "--verbose  # print more\n-q  # print less",
    '# HELP x\nrequests_total{code="200"} 3',
    "@article{x2024,\n  title={A Title},\n}",
    "# py39\nghcr.io/org/app:1.0-py39",
    "*** Downloading x\nDone",
    "demo==0.3.4", "demo @ git+https://x.dev/demo", "demo[cli] @ https://x.dev/demo.whl",
    "# System\n\"$OSTYPE\"", '"${BASH_VERSINFO[@]}"', "demo[cli]==1.0\nother==2", "import demo as d",
    "from demo import run\n\nrun(3)",
    "GET    /api/items/   # List them\nPOST   /api/items/", "demo.build(a, 'b')", "[['005', '1C', 0.1], ...]",
    "Does this and that\n\nUsage: demo <COMMAND>\n\nCommands:\n  init  Set it up",
    "Flushed 10 records from the model.", "Layer times (w/ overlap)\n┏━━━┳━━━┓\n┃ a ┃ 1 ┃",
    "Chatting with demo:latest\nType x", "Traceback (most recent call last):",
    "#!/usr/bin/env bats\n\n@test \"adds\" {\n  run x\n}", "\n#!/usr/bin/python3\nimport x\npip install x",
    "#!/usr/bin/env -S uv run --script\n# /// script\nprint(1)", "#! /usr/bin/env node\nls",
    # Python that has a word of the shell's, or only a class with a decorator
    "from demo import run\n\nfor x in 'ab':\n    run(x)",
    "@demo.step('x')\nclass Step:\n    def run(self):\n        make = 1",
    " _            _ _\n| |_ _ __ ___| (_)\n \\___| '_/ _ \\_|_|",
    "基本释义 >>>\n  a [b]", "src/x.c:6:1: error: y.h\n  6 | #include",
    "%prep\n...\ndemo -a change", "(/home/me/x.py, line 15) :: elapsed 0.01 s", "%expert(Python)",
])
def test_shell_tagged_but_not_commands(text: str) -> None:
    assert cannot_be_commands(text.split("\n"))
    [step] = _steps(f"```bash\n{text}\n```\n")
    what = "a drawing of folders" if "├" in text else "tagged bash"
    assert (step.action, step.reason) == ("skip", f"{what}, not commands")
    assert _steps(f"<!-- unrot: run -->\n```bash\n{text}\n```\n")[0].action != "skip"


@pytest.mark.parametrize("text", [
    "anything --at all", "Rscript x.R", "X=1", ". .venv/bin/activate", "[ -f x ] && rm x", "(cd a; ls)",
    "f() { ls; }",
    "./run.sh: x", "~/bin/x", "% pip install x", "❯ pip install x", "docker image: x", "bin/tool",
    "Install it:\npip install x", "tests/\n$ ls", '"$HOME/x" y',
    '"$PWD/run.sh"', '"$SHELL"', '"$HOSTNAME" x', "demo @ x", "`which x` y", "", "# only a comment",
    "import shot.png", "import -window root x.png",
    "(/opt/demo/bin/demo --x)", "(/opt/demo/bin/demo)", "%1", "f () { ls; }", "demo x==1", "[[ -f x ]] && ls",
    "Demo run all", "Demo start\nDemo stop", "Rscript run.R all done.",
    "#!/bin/bash -e\nx y", "#!/usr/bin/env -S A=1 zsh\nx y", "#!/usr/bin/env nix-shell\nx",
    "#!/usr/bin/env\nx",
    "#! x\nx y", "cat > x.py <<EOF\n#!/usr/bin/env python\nEOF",
    "cat > x.py <<EOF\nimport demo\nEOF", "import demo.png\nmake",
    "demo --help\nUsage: demo.py [-h]\n\nOptions:\n  -h", "from demo import x\npip install demo",
])
def test_shell_tagged_and_maybe_commands(text: str) -> None:
    assert not cannot_be_commands(text.split("\n"))


@pytest.mark.parametrize(("text", "usage"), [
    ("tool [options] FILE", True),
    ("tool [command] --quiet", True),
    ("tool init [PATH]  # one\ntool serve  # two", True),
    ("tool <file>\n<command> | tool", True),
    ("tool \\\n  --size <s | m | l> \\\n  [--fast]", True),
    ("tool --size [s|m|l]", True),
    ("tool [--fast]", False),
    ("tool <file>", False),
    ("tool path/to/config.yml [options]", False),
    ("tool <your-name> [options]", False),
    ("pip install x\ntool [options]", False),
    ("[ -f x ] && tool", False),
    ("pip install 'x [y]'  # or [z]", False),
    ("cat <in.txt | tool >out.txt", False),
    ("cat > a.toml <<EOF\n x [y] z\nEOF", False),
    ("ls [a-z]*", False),
    ("python x.py --input_path [image folder]|[image path]", True),
    ("python x.py --size [small]|<number>", True),
    ("ls [abc]|wc", False), ("ls x[abc]|[ -t 0 ]", False),
    ("tr [a-z] [A-Z]", False),
    ("tr [a-zA-Z] [n-za-m]", False),
    ("sort <in.txt | uniq> out.txt", False),
    ("tool <sub-command | file> x", True),
    ("echo [INFO] starting", False),
    ("printf [done] x && tool [options] FILE", True),
    ("echo '[a]' [b]\ntool --x", False),
    ("log [WARN] low", False),
    ("tool format <path> [<path> ...]", True),
    ("tool your_script.py [script arguments...]", True),
    ("tool your_script.py [1, 2]", False),
    ("pip install tool[cli]\ntool format <path> [<path> ...]", False),
    ("tool scan [--plain | --table | --json] [--output FILE]", True),
    ("tool scan [--name NAME|--all]", True),
    ("tool scan 'a [--x | --y]'", False),
    ("tool [+I x +I ...] [+L] [+RI x +RI ...]", True),
    ("tool scan [--only X ...]", False),
    ("ls [+a]* && echo '[+I x ...]'", False),
])
def test_usage_syntax(text: str, usage: bool) -> None:
    assert usage_syntax(text) is usage
    assert (_steps(f"```sh\n{text}\n```\n")[0].reason == "usage syntax") is usage


@pytest.mark.parametrize(("above", "text", "runs"), [
    ("Or add to your requirements.txt", "demo", False),
    ("Add these to your `pyproject.toml` file:", "demo\nruff", False),
    ("`requirements.txt`:", "# ours\ndemo[cli]", False), ("Or, in your `requirements.txt`:", "demo", False),
    ("After editing `pyproject.toml`:", "demo", True),
    ("Add a key to `pyproject.toml`, then run", "demo", True),
    ("Install all that is in requirements.txt:", "make", True),
    ("It reads your `requirements.txt`:", "demo", True),
    ("Demo adds what is new to requirements.txt:", "demo", True),
    ("To add what is missing to your requirements.txt:", "demo", True),
    ("Add to your requirements.txt:", "demo sync", True), ("Add it to your list:", "demo", True),
])
def test_names_for_a_requirements_file_are_no_commands(above: str, text: str, runs: bool) -> None:
    md = f"```sh\npip install demo\n```\n\n{above}\n\n```TAG\n{text}\n```\n"
    assert (_steps(md.replace("TAG", ""))[1].action == "run") is runs
    # Tagged as shell, only what is to be added to that file by the words above it.
    added = above == "Or add to your requirements.txt"
    assert (_steps(md.replace("TAG", "sh"))[1].action == "run") is not added


@pytest.mark.parametrize("text", [
    "demo one    [question]          run against the built-in data\n"
    "demo two    --url URL [question]  run against your own data\n"
    "demo three  URL                 end-to-end check on a real one",
    "demo list    Data values (all + some).\ndemo make    Only with the [x] extra.\n"
    "demo stop    x/y tools.\ndemo go      Checks and more.",
    "demo set=1  every one of them\ndemo set=2  only the newest, also a-1.5.0 or b",
    "# All of them\ndemo list          List everything\n\ndemo show <x>      Show one\n"
    "demo log <x> <y>   Log it; --to <z> links it\ndemo find [words]  Find some: --all, --one,\n"
    "                   --none\ndemo move <x> <from> [to]   Move one",
    "demo add NAME\tAdd one\ndemo rm NAME\tRemove one",
])
def test_a_menu_with_descriptions_does_not_run(text: str) -> None:
    assert is_menu(text.split("\n"))
    for tag in ("", "sh"):
        steps = _steps(f"```sh\npip install demo\n```\n\n```{tag}\n{text}\n```\n\n```sh\ndemo go\n```\n")
        assert [s.action for s in steps] == ["run", "skip", "run"]
        assert not tag or steps[1].skip_reason == "usage syntax"


@pytest.mark.parametrize("text", [
    "demo a    # what is in the list\ndemo bcd  # what is on it",  # comments
    "demo a       the one for all\ndemo bcd     the other\ndemo init",  # a line without a description
    "demo a  the one for all", "demo a the one for all\ndemo b the other one of them",
    "demo mask  a.txt --min 0.5 -o b.txt\ndemo trim  a.txt --how the -o c.txt",
    "demo --as yaml   list all in one\ndemo --as table  list all in one | sort\ndemo --as x      list -a",
    "task a:lint    task a:test\ntask bc:lint   task bc:test",
    "npm install a    react for web\nnpm install bcd  react and dom", "make a      b c\nmake abc    d e",
    "echo a     is the first\necho bcd   is not the first", "cp a    the.txt\ncp bcd  the.md",
    "demo ask    \"what is the time\"\ndemo tell   'it is on the wall'",
    "demo ask    what is the time\ndemo ask    who is on the list",
    "demo a    the one \\\n          for all\ndemo b    the other of them",
    "demo a    for x in $A\ndemo b    for x in `b`", "one a    the one for all\ntwo b    the other of them",
    "$ demo a    the one for all\n$ demo b    the other of them",
    "cat > a <<EOF\ndemo a    the one for all\ndemo b    the other of them\nEOF",
    "make install    Install all of the parts\nmake check      Look at the code",
    "./demo.sh start    start the server\n./demo.sh stop     stop the server",
    "demo a GET    list all\ndemo b PUT    make one", "demo a    foo bar\ndemo b    bar foo", "", "# a",
])
def test_real_commands_in_columns_are_no_menu(text: str) -> None:
    assert not is_menu(text.split("\n"))


@pytest.mark.parametrize(("text", "commands"), [
    ("pip install x-demo\ndemo --help", True), ("demo init -h  # all of it", True), ("demo --version", True),
    ("demo run x", False), ("demo: a help text --help", False), ("other --help", False),
])
def test_a_program_of_the_repo_that_is_asked_for_help(text: str, commands: bool) -> None:
    assert looks_like_commands(text.split("\n"), (), {"demo"}) is commands
    md = f"```\n{text}\n```\n"
    assert (prepare_all(parse(md), md, programs=["demo"])[0].script is not None) is commands


@pytest.mark.parametrize("text", ["deactivate", "easy_install x", "deactivate\neasy_install x"])
def test_words_that_prove_nothing_on_their_own(text: str) -> None:
    assert not _looks(text) and _looks(f"{text}\nls")
    assert _looks(text, "deactivate", "easy_install")


@pytest.mark.parametrize("text", [
    "python3 -m venv demo\n. demo/bin/activate\npip3 install demo\ndeactivate",
    "# option 1\neasy_install demo\n\n# option 2\npip install demo",
])
def test_an_install_block_without_a_language(text: str) -> None:
    assert _looks(text) and "pip" in (_steps(f"```\n{text}\n```\n")[0].script or "")


ROWS = "name     id    tags\na:new    12ab  x, y\nb-c:1b   34cd  x"


@pytest.mark.parametrize(("text", "table"), [
    (ROWS, True), ("# name size n\nA1\t24\t5\nA2\t44\t4\nA3\t63\t3", True),
    ("a  b  c\nd  e  f", False), (f"{ROWS}\ndemo run", False), (f"{ROWS}\nmake  all  now", False),
    ("cp   a    b\ncp   c    d\ncp   e    f", False), ("one   a   -x\ntwo   b   -y\nsix   c   -z", False),
    ("one a b\ntwo a b\nsix a b", False), ("one   a  # x\ntwo   b  # y\nsix   c  # z", False),
    ("demo   a   b\ntwo    a   b\nsix    a   b", False),
])
def test_rows_of_a_table_are_no_commands(text: str, table: bool) -> None:
    assert is_table(text.split("\n"), {"demo"}) is table


@pytest.mark.parametrize(("lead_in", "text", "action"), [
    ("Output", "# First\na | b | c\n 1 | 2 | 3", "skip"), ("**Output:**", "   x  y\n0  1  2", "skip"),
    ("Output:", "a | b\nmake test", "run"), ("Output:", "$ tool run\nx | y", "run"),
    ("Output:", "Rscript plot.R", "run"), ("Output:", "java -jar x.jar", "run"),
    ("Output:", "scripts/run.sh", "run"), ("Output:", "out/a.csv\nout/b.csv", "skip"),
    ("For more output:", "tool run -v", "run"), ("Generate outputs:", "tool make", "run"),
    ("Run it:", "a | b | c", "run"),
])
def test_what_is_only_called_output_does_not_run(lead_in: str, text: str, action: str) -> None:
    assert _steps(f"{lead_in}\n\n```bash\n{text}\n```\n")[0].action == action


@pytest.mark.parametrize("text", ["my-tool hello", "my-tool  a   b\none  a   b\ntwo  a   b"])
def test_a_package_that_the_readme_installs_is_no_output(text: str) -> None:
    def action(install: str) -> str:
        return str(_steps(f"```bash\n{install}\n```\n\n**Output:**\n\n```bash\n{text}\n```\n")[1].action)
    assert action("pip install my-tool") == "run" and action("pip install other") == "skip"


def test_many_names_are_fast() -> None:
    n = 20_000
    names = frozenset(f"tool{i}" for i in range(n))
    with cpu_limit(10):
        assert not looks_like_commands(["a-" * 200_000], names)
        assert looks_like_commands([f"tool{i}-x go" for i in range(n)], names)


def test_long_lines_are_fast() -> None:
    for text in ("a " * 200_000, "./" * 200_000, "bin/" * 200_000, 'X="' + "a " * 200_000,
                 "X=1 " * 100_000, "make " + "| " * 100_000, "a.b-" * 100_000,
                 "a/b" * 100_000, "a (" * 100_000, "x [" * 100_000, "x <a |" * 50_000, "x [a <b " * 50_000,
                 "[a \n" * 100_000, " " * 200_000 + "[", "a  " * 100_000, "* " * 100_000, "from a" * 100_000,
                 "1 " * 100_000, "SELECT 1;" * 50_000, "UPDATE a " * 50_000 + ";", "CREATE A " * 50_000 + ";",
                 "RUN x\\\n" * 50_000, "[\n" * 20_000, "['a'" + ", 'a'" * 50_000, "[" * 100_000 + "]",
                 "[ a " * 50_000 + "]", "test " + "a " * 100_000, "test a" + " " * 200_000 + "b || c",
                 "dpkg -i a.deb " * 50_000, "curl a.deb\n" * 50_000 + "dpkg -i a.deb\n" * 20_000,
                 "#!/usr/bin/env " + "-S " * 100_000):
        with cpu_limit(3, text[:9]):
            _looks(text)
            cannot_be_commands(text.split("\n"))
            usage_syntax(text)
            is_menu(text.split("\n"))
            is_menu([f"demo {text}"] * 2)
            is_table([text] * 3)
            printed_lines(["demo", f"a|{text}", "-+-" * 50_000 + text])
            looks_like_commands([f"demo {text}"], (), {"demo"})
            readme_commands([text], f"pip install {text}")
            # Each takes under 0.5 s, on a slow CI machine 1.


def test_a_command_that_cannot_run_is_not_output() -> None:
    md = ("```\npip install my-demo\n```\n\n```\nmy_demo <id>\n```\n\nOr as JSON:\n\n"
          "```\nmy_demo <id> --json\n```\n")
    assert [s.action for s in _steps(md)] == ["run", "couldn't-verify", "couldn't-verify"]
    md = "```sh\ndemo\n```\n\nYou should see:\n\n```\ndemo started\n```\n"
    assert [s.action for s in _steps(md)] == ["run", "skip"]


@pytest.mark.parametrize(("text", "tree"), [
    ("user\n├── db\n│   ├── a.jpg\n│   └── b.jpg\n", True), ("./data/\n├── a (86MB)\n└── b\n", True),
    ("# Layout\n├── a\n└── b\n", True), ("$ tree\n├── a\n└── b\n", False), ("tree .\n├── a\n└── b\n", False),
    ("root\n |- a\n |- b\n    |- c.yaml\n", True), ("./\n|-- a/  # x\n|   `-- b/\n`-- c\n", True),
    ("root\n|----a.py\n|----b\n     |----c.py\n", True), ("|-----|-----|\n", False),
    ("root\n├──── a\n└────b\n", True), ("a@1\n├─┬ b@1\n│ └── c@1\n", True),
    ("demo a\n├─────┼────┤\n└─────┴────┘\n", False),
    ("| a | b |\n|---|---|\n|:--|--:|\n", False), ("demo a \\\n  | sort\n", False),
    ("~/.config/demo/\n  sets/      # built in\n  history/   # x-YYYYMMDD.json\n", True),
    ("# Layout\n./.demo/\n    base.yaml\n    ~prod.yaml\n\n/etc/demo/  # for all\n    x\n", True),
    ("~/.config/demo/\n", False), ("~/.config/demo/\nls\n", False), ("cd ~/demo/\n  ls\n", False),
    ("  ~/demo/\n    x\n", False), ("~/demo/run \\\n  x/\n", False), ("$ ~/demo/\n  x\n", False),
    ("├────┤\n└────┘\n", False), ("demo a\ndemo b\n├── x\n", False), ("demo\n", False), ("", False),
])
def test_is_folder_tree(text: str, tree: bool) -> None:
    assert is_folder_tree(text.split("\n")) is tree


def test_a_folder_tree_tagged_as_shell_does_not_run() -> None:
    md = "```bash\nuser\n├── db\n│   ├── a.jpg\n```\n"
    [step] = prepare_all(parse(md), md)
    assert (step.action, step.skip_reason) == ("skip", "a drawing of folders, not commands")


@pytest.mark.parametrize(("text", "is_output"), [
    ('{\n  "response": "hi",\n  "status": 200\n}', True), ('[\n  {\n    "a": 1\n  }\n]', True),
    ('{"response": "hi"}', True), ("http://localhost:7860/", True), ("demo v0.102.0\n- demo", True),
    ("ws://localhost:80/x", True), ("postgresql://demo:x@localhost/demo", True), ("make a://b", False),
    ("{\n  make\n}", False), ('{ "$cmd"; }', False), ('{\n  "$cmd" a\n}', False), ("bump v1.2.3", False),
    ("[\n-f x ]", False),
])
def test_output_that_the_first_lines_tell(text: str, is_output: bool) -> None:
    assert cannot_be_commands(text.split("\n")) is is_output


@pytest.mark.parametrize(("lead_in", "text", "skipped"), [
    ("This is what should be output if successful:", "Starting up demo, serving ./", True),
    ("This is what should be output if successful:", "demo ./ --fast", False),
    ("Start it:", "Starting up demo, serving ./", False), ("Write the output:", "Rscript out.R", False),
    ("Write the output:", "Rscript run.R --out out.txt", False),
    ("Run `x diff`, which should look similar to:", "Resources\n[-] A::B x/y destroy", True),
    ("Run `x diff`, which will show an output like this:", "Resources\n[~] A\n├─ [-] b", True),
    ("Your command should look like:", "acme one two", False),
    ("Run this, it looks like:", "pip install x\n[-] y", False), ("Run:", "Resources\n[-] A::B", False),
    ("A session looks like this:", "# upload\nacme send x", False),
    ("Search for it, or run:", "ext install me.demo", True), ("Run:", "ext install demo", False),
])
def test_shown_output_tagged_as_shell(lead_in: str, text: str, skipped: bool) -> None:
    [step] = _steps(f"{lead_in}\n\n```sh\n{text}\n```\n")
    assert (step.reason == "tagged sh, not commands") is skipped


@pytest.mark.parametrize(("text", "usage"), [
    ("demo --target greatest|newest|minor", True), ("demo --target=a|b|c x", True),
    ("demo --target 'a|b|c'", False), ("demo --all|sort|uniq", False), ("demo --name x|sort|uniq", False),
    ("demo --name x|y", False), ("demo --name x | y | z", False),
])
def test_a_choice_without_brackets(text: str, usage: bool) -> None:
    assert usage_syntax(text) is usage


def test_a_powershell_line_does_not_hide_the_linux_one() -> None:
    [step] = _steps('```\n# On Windows:\npowershell -c "irm https://x.dev/i.ps1 | iex"\n\n'
                    "# On Linux:\ncurl -LsSf https://x.dev/i.sh | sh\n```\n")
    assert step.action == "run" and "i.sh" in (step.script or "") and "ps1" not in (step.script or "")


@pytest.mark.parametrize("text", [
    "FROM python:3.12\nRUN pip install x\nCOPY . /app",
    "# syntax=docker/dockerfile:1\nARG V=3\nFROM x:$V AS x\n\nRUN apt update && \\\n    make\nCMD [\"x\"]",
    "SELECT * FROM t;", "CREATE TABLE t (\n  a int,  -- it's; one\n  b text\n);\n\nselect a\nfrom t;",
    "-- all\nINSERT INTO t VALUES ('a;b');\nDROP TABLE IF EXISTS t;",
    "0 3 * * * /usr/bin/demo --run",
    "# nightly\n*/5 1-3 * jan,feb MON-FRI cd /x && \\\n  demo --run\n@daily demo",
])
def test_text_for_docker_a_database_or_cron(text: str) -> None:
    md = f"```bash\n{text}\n```\n"
    [step] = prepare_all(parse(md), md)
    assert (step.action, step.reason) == ("skip", "tagged bash, not commands")


@pytest.mark.parametrize("text", [
    "FROM python:3.12\nRUN pip install x\nmake", "FROM python:3.12\ndemo build", "RUN pip install x",
    "SELECT * FROM t;\ndemo load;", "SELECT 1; -- don't\ndemo 'x';", "SELECT * FROM t",
    "select x in a b; do demo; done;", "create user bob;", "update x;",
    "cat > crontab <<E\n0 3 * * * demo\nE", "0 3 * * * demo \\\n  --run\ndemo x",
])
def test_what_may_be_a_command_beside_such_text_runs(text: str) -> None:
    md = f"```bash\n{text}\n```\n"
    assert prepare_all(parse(md), md)[0].script == text + "\n"


def test_a_line_for_a_crontab_between_commands() -> None:
    md = "```bash\n0 3 * * * demo run\ndemo init\n0 0 * * 0 demo x\nmystart now\n```\n"
    [step] = prepare_all(parse(md), md)
    assert step.script == "demo init\nmystart now\n"
    assert step.left_out == ((2, "not a command"), (4, "not a command"))
