"""Where a command that spans several lines ends (Scanner), also against bash itself."""

import subprocess
from itertools import product

import pytest

from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.script import Scanner, history_expansion, statements

COMMANDS = [
    "for x in a b; do\necho $x\ndone", "for x in a b\ndo\necho $x\ndone", "for x\ndo\necho $x\ndone",
    "for ((i=0; i<2; i++)); do\necho $i\ndone", "for ((i=0; i<2; i++)) {\necho $i\n}",
    "while true\ndo\nbreak\ndone", "until true\n\n# wait\ndo\nls\ndone", "select x in a b\ndo\nbreak\ndone",
    "while if true; then false; fi\ndo\nls\ndone", "while [[ a ]] do\nbreak\ndone",
    "setup() {\nls\n}", "setup()\n{\nls\n}", "setup ()\n\n# all of it\n{\nls\n}", "function setup {\nls\n}",
    "function setup\n{\nls\n}", "function setup() {\nls\n}", "setup() (\nls\n)", "setup() { ls; }; {\nls\n}",
    "if true\nthen\nls\nfi > log", "if (true) then\nls\nfi", "{ (\nls\n) }", "{\n{\nls\n}\n}",
    "true &&\n\nls", "true ||\n# or else\n\nls", "ls |\n\nwc -l", "true && \\\n\nls",
    "case $1 in\na|b) ls;;\n(c) ls;;\n*)\nls\nesac", "(case $1 in\na) ls;;\nesac)",
    "case $1\nin\nif) ls;;\nesac",
    "case $1 in\na)\ncase $2 in\nb) ls;;\nesac\n;;\nc) ls;;\nesac", "x=$(case $1 in\na) ls;;\n*) ls\nesac)",
    "x=`ls\ndate`", 'x="`ls\ndate`"', "x=`ls  # what's here`", 'x="$(\nls "a b"\n)"',
    "x=(\na # one\nif\ndocker\n)", "x=()", "x+=(a)", "x=$((1<<2))", 'x="$((1 << (2 + 1)))"',
    "(( x = 1\n<< 2 ))",
    "((ls); cat <<E)\na\nE", "x=$(cat <<E\n)\nE\n)", "cat <<E &&\n(\nE\n\nls", "ls &> log",
    "echo a\\#'(' \"b\"#'(' $(ls)#'('", "echo \\\ndone \\\nif", "echo do { if",
]


@pytest.mark.parametrize("command", COMMANDS)
def test_a_command_ends_at_its_last_line(command: str) -> None:
    check = subprocess.run(["bash", "-n"], input=command + "\n", capture_output=True, text=True, check=False)
    assert (check.returncode, check.stderr) == (0, "")
    scan = Scanner()
    lines = command.split("\n")
    for line in lines[:-1]:
        scan.feed(line)
        assert scan.needs_more(), line
    scan.feed(lines[-1])
    assert not scan.needs_more()


@pytest.mark.parametrize("info", ["bash", "console"])
def test_what_is_left_of_a_script_is_still_valid(info: str) -> None:
    """Whatever the rules drop or cut, and wherever."""
    parts = [c.replace("ls", end) for c, end in product(
        COMMANDS, ["docker ps", "brew install jq", "jq .", "tool <your-id>"]) if "ls" in c]
    for part in parts:
        for script in (f"make\n{part}\nmake", f"brew install jq\n{part}", f"{part}\ndocker ps"):
            text = script if info == "bash" else "\n".join(
                f"$ {c}" for c in script.replace(part, "\0").split("\n")).replace("\0", part)
            md = f"```{info}\n{text}\n```\n"
            [step] = prepare_all(parse(md), md)
            left = step.script or ""
            check = subprocess.run(["bash", "-n"], input=left, capture_output=True, text=True, check=False)
            assert check.returncode == 0, (text, left)


def test_a_prompt_that_bash_would_take_for_a_redirection() -> None:
    md = "```bash\n> # first\n> pip install 'x[y]'\nfine\n> x go\n```\n\n```bash\n> log.txt\necho hi\n```\n"
    steps = prepare_all(parse(md), md)
    assert steps[0].script == "# first\npip install 'x[y]'\nx go\n" and steps[0].line_map == (2, 3, 5)
    assert steps[1].script == "> log.txt\necho hi\n"


@pytest.mark.parametrize(("first", "script"), [
    ("➜ x a", "x a\nx b\n"), ("❯ x a", "x a\nx b\n"), ("λ x a", "x a\nx b\n"), ("~ $ x a", "x a\nx b\n"),
    ("➜  ~ x a", "x a\nx b\n"), (">> x a", "x a\nx b\n"), ("$> x a", "x a\nx b\n"),
    ("$> ./x a", "./x a\n./x b\n"),
    ("me@pc~$ x a", "x a\nx b\n"), ("(venv) > make a", "make a\nmake b\n"),
    ("➜  web x a", None),  # in a folder `web`
])
def test_other_prompts(first: str, script: str | None) -> None:
    md = f"```bash\n{first}\nshown\n{first[:-1]}b\n```\n"
    assert prepare_all(parse(md), md)[0].script == script


@pytest.mark.parametrize("where", ["[me@mac ~/src/demo]", "me@pc MINGW64 ~/src/demo (main)", "me@pc ~/demo"])
@pytest.mark.parametrize("info", ["bash", "console"])
def test_a_prompt_of_two_lines(where: str, info: str) -> None:
    md = f"```{info}\n{where}\n$ demo a\nshown\n\n{where}\n$ demo b\n```\n"
    [step] = prepare_all(parse(md), md)
    assert step.script == "demo a\ndemo b\n" and step.line_map == (3, 7)
    assert step.expected == ((4, "shown"), (5, ""))
    # Without a prompt below it, it is a line like any other.
    md = f"```console\n$ demo a\n{where}\nshown\n```\n"
    assert prepare_all(parse(md), md)[0].expected[0] == (3, where)


@pytest.mark.parametrize(("text", "script"), [
    ("source venv/bin/activate\n(venv) pip install x\n(venv) $ tool go", "source venv/bin/activate\n"
     "pip install x\ntool go\n"),
    ("$ source venv/bin/activate\n(venv) pip install x\nDone", "source venv/bin/activate\npip install x\n"),
    ("pip install x\n(optional) pip install y", "pip install x\npip install y\n"),
    # A subshell, a pattern, a text, another system, and what may be output.
    *((text, f"{text}\n") for text in (
        "(make) > log.txt", "(make) | tee x", "(cd x) && make", "case 1 in\n  (a) make ;;\nesac",
        "cat > x <<EOF\n(a) make it\nEOF", "echo '\n(a) make it\n'", "pip install x\n(Windows) python x.py",
        "make\n(float) the sum")),
])
def test_the_prompt_of_an_environment(text: str, script: str) -> None:
    md = f"```sh\n{text}\n```\n"
    assert prepare_all(parse(md), md)[0].script == script


def test_statements() -> None:
    script = "# a\ncd x &&\n  make\n\ncat <<EOF\nif\nEOF\nfor i in 1; do\n  echo $i\ndone\nls\n"
    assert statements(script) == [(1, 3), (4, 7), (7, 10), (10, 11)]
    assert statements("ls\necho 'open\n") == [(0, 1), (1, 3)]
    assert statements("# only this\n\n") == []


@pytest.mark.parametrize(("asked", "typed"), [
    ("demo> list", True), (">>> 1+1", True), ("sqlite> .tables", True), ("mysql> show tables;", True),
    ("db=# select 1;", True), ("In [1]: x", True), ("127.0.0.1:6379> get x", True), ("demo[x]> ", True),
    ("(gdb) run", True), (">>> Building it", False), ("info> ready", False), ("a -> b", False),
    ("x: 1 > 0", False),
])
def test_what_is_typed_into_a_program_is_not_its_output(asked: str, typed: bool) -> None:
    """Nor is what the program says first: without a terminal it may say something else."""
    md = f"```console\n$ demo init\nready\n$ demo shell\nHi!\n{asked}\na, b\n$ demo x\ndone\n```\n"
    [step] = prepare_all(parse(md), md)
    assert step.script == "demo init\ndemo shell\ndemo x\n"
    rest = [] if typed else ["Hi!", asked, "a, b"]
    assert [text for _, text in step.expected] == ["ready", *rest, "done"]


def test_a_fence_with_what_is_typed_into_a_program() -> None:
    md = "```bash\ndemo shell\n```\n\n```\nHi!\ndemo> list\na\n```\n"
    first, second = prepare_all(parse(md), md)
    assert first.expected == ()
    assert second.reason == "output shown for line 2 (with input, not compared)"


def test_what_is_typed_until_ctrl_d_is_no_output() -> None:
    md = "```console\n$ echo a\na\n$ cat > x.txt\nhello\n^D\n$ cat x.txt\nhello\n```\n"
    [step] = prepare_all(parse(md), md)
    assert step.script == "echo a\ncat > x.txt\ncat x.txt\n"
    assert [text for _, text in step.expected] == ["a"]
    fence = "```bash\ncat > x.txt\n```\n\nOutput:\n\n```\nhello\n^D\n```\n"
    first, second = prepare_all(parse(fence), fence)
    assert first.expected == () and "with input, not compared" in str(second.reason)


@pytest.mark.parametrize(("typed", "compared"), [
    ("$ demo\nStop it with ^D", True), ("$ cat > x.txt\nhello^D", False),
    ("$ cat > x.txt\nhello\n  ^D ", False)])
def test_a_program_that_speaks_of_ctrl_d(typed: str, compared: bool) -> None:
    md = f"```console\n{typed}\n$ echo b\nb\n```\n"
    [step] = prepare_all(parse(md), md)
    assert [text for _, text in step.expected] == ["Stop it with ^D", "b"] * compared


def test_a_package_with_the_name_of_an_interpreter() -> None:
    fence = ("```console\n$ sudo apt-get install -y \\\n    sqlite3\n$ demo --count\n```\n\n"
             "Output:\n\n```\n3\n```\n")
    first, second = prepare_all(parse(fence), fence)
    assert [text for _, text in first.expected] == ["3"] and second.reason == "output shown for line 2"
    fence = fence.replace("install -y \\\n    sqlite3\n$ demo --count", "update\n$ sqlite3")
    assert prepare_all(parse(fence), fence)[0].expected == ()


@pytest.mark.parametrize("session", ["demo> make a", "sqlite> .quit", "root@host:/# make a"])
def test_a_command_below_a_session_is_not_its_output(session: str) -> None:
    md = f"```\n$ python3 demo.py\n{session}\n```\n\nYou can see its files:\n\n```\n$ ls sub/\na b\n```\n"
    first, second = prepare_all(parse(md), md)
    assert second.script == "ls sub/\n" and [text for _, text in second.expected] == ["a b"]


@pytest.mark.parametrize(("entered", "asked"), [
    ("cd sub", "sub$ "), ("cd sub/", "~/x/sub$ "), ("mkdir -p a/sub && cd a/sub", "(venv) sub $ "),
    ("cd ./sub", "~/sub$ "),
])
def test_a_prompt_with_the_new_folder_is_one(entered: str, asked: str) -> None:
    md = f"```console\n$ {entered}\n{asked}make x\nok\n{asked}make y\n$ make z\n```\n"
    [step] = prepare_all(parse(md), md)
    assert step.script == f"{entered}\nmake x\nmake y\nmake z\n" and step.line_map == (2, 3, 5, 6)
    assert step.expected == ((4, "ok"),)


@pytest.mark.parametrize(("first", "asked"), [
    ("cd sub", "other$ make"), ("cd sub && pushd a", "sub$ make"), ("(cd sub)", "sub$ make"),
    ("cd ..", "x$ make"), ("demo in", "root@host:~# make"), ("make", "sub$ make"),
])
def test_a_prompt_of_another_shell_is_no_output(first: str, asked: str) -> None:
    md = f"```console\n$ demo\nhi\n$ {first}\nshown\n{asked}\nfine\n$ demo x\nPrice $ 100\n100 $ x\n```\n"
    [step] = prepare_all(parse(md), md)
    assert step.script == f"demo\n{first}\ndemo x\n"
    assert [text for _, text in step.expected] == ["hi", "shown", "Price $ 100", "100 $ x"]


# Each tried in `bash -i`, typed and pasted.
@pytest.mark.parametrize(("command", "event"), [
    ('echo "#!/bin/bash" > run.sh', (0, "!/bin/bash")), ('git commit -m "feat!: x"', (0, "!")),
    ('docker run -e "SA_PASSWORD=yourStrong(!)Password" x', (0, "!")),
    ("""python3 -c "print('hi!')\"""", (0, "!'")), ('echo one\necho "a\\"!x"', (1, "!x")),
    ('echo "one\ntwo!x"', (1, "!x")), ('echo "$(echo "a!b")"', (0, "!b")), ('echo "a! b!c"', (0, "!c")),
    ('cat <<E\na\nE\necho "a!b"', (3, "!b")), ('echo "a!!!b"', (0, "!b")),
])
def test_what_a_terminal_takes_for_an_earlier_command(command: str, event: tuple[int, str]) -> None:
    assert history_expansion(command) == event


@pytest.mark.parametrize("command", [
    'echo "Hello, world!"', 'echo "Hi! there" && echo "a!"&& echo "!" "b!"c', 'echo "a != b" "a!=b"',
    "echo 'a!b' $'a!b'", "awk '!seen[$0]++' x", 'echo "$!" "$!x" "${!HOME}" "[!a]" "a\\!b"', 'ls "!(a|b)"',
    'cat >run.sh <<EOF\n#!/bin/bash\necho "a!b"\nEOF', """git commit -m "$(cat <<'E'\na!b\nE\n)\"""",
    '#!/bin/bash\necho "a!b"', 'echo hi # "a!b"', """echo "one\nit's two!x\"""", 'echo "$(echo \'a!b\')"',
    'if [ "$x" != "y" ] && ! [ -f z ]; then echo "no!"; fi', "echo 'one\n\"two!x\"'", 'echo "Done!!"',
    'echo "Done!!x"',
])
def test_a_mark_that_a_terminal_leaves_alone(command: str) -> None:
    assert history_expansion(command) is None


@pytest.mark.parametrize(("command", "compared"), [
    ("node", False), ("node --no-warnings", False), ("R --no-save  # needs R", False), ("php -a", False),
    ("deno", False), ("lua5.4", False),
    ("node app.js", True), ("node --version", True), ("node -v", True), ("node -p 1+1", True), ("bun", True),
    ("npm run build", True), ("./node", True),
])
def test_what_is_typed_into_an_interpreter_is_no_output(command: str, compared: bool) -> None:
    # npm shows what it runs with the same `> `.
    md = f"```console\n$ echo a\na\n$ {command}\n> demo@1.0.0 build\n2\n$ echo b\nb\n```\n"
    [step] = prepare_all(parse(md), md)
    assert [text for _, text in step.expected] == ["a", *["> demo@1.0.0 build", "2"] * compared, "b"]
