"""Files that a README shows and tells its reader to make."""

import warnings

import pytest

from tests.timing import cpu_limit
from unrot.parser import parse
from unrot.planner import prepare_all

APP = "import os\n\nprint(os.name)\nprint(1)\n"


def _files(md: str, exists=lambda _: False, has_go=lambda _: False) -> list[tuple[str, int, bool]]:
    """(name, line, guessed) of what the last block needs written."""
    steps = prepare_all(parse(md), md, exists, has_go=has_go)
    return [(f.name, f.line, f.guessed) for f in steps[-1].files]


def _md(lead_in: str, info: str = "python", code: str = APP, then: str = "Run it:",
        command: str = "python main.py") -> str:
    return f"# Demo\n\n{lead_in}\n\n```{info}\n{code}```\n\n{then}\n\n```sh\n{command}\n```\n"


@pytest.mark.parametrize("md, guessed", [
    (_md("Create a file `main.py` with:"), False),
    (_md("Create an app, in `main.py`:", command="uvicorn main:app"), False),
    (_md("Save this as `main.py`:"), False),
    (_md("Create `main.py`:", command="python -m uvicorn main:app"), False),
    (_md("Create `main.py`:", code="def f():\n    ...  # swap for your own\n\n\n"), False),
    (_md("Now update `main.py`:", command="uv run python main.py --help"), False),
    (_md("An app:", 'python title="main.py"'), False),
    (_md("An app:", "python", "# main.py\n" + APP), False),
    (_md("An app:", "python", "# save this as main.py\n" + APP), False),
    (_md("An app:", then="1. Save the code above as `main.py`\n2. Run it:"), False),
    (_md("An app:", then="Save the code as `main.py`, then run:"), False),
    (_md("An app:", then="Save this in `main.py` and run it like so:"), False),
    # Nothing says so, but it comes right before the command.
    (_md("An app:"), True),
    (_md("An app:", then="Run the `app` in `main.py`:", command="uvicorn main:app"), True),
])
def test_shown_files(md: str, guessed: bool) -> None:
    assert _files(md) == [("main.py", 6, guessed)]


@pytest.mark.parametrize(("name", "command", "code"), [
    ("gunicorn.conf.py", "gunicorn -c gunicorn.conf.py", "bind = '0.0.0.0:80'\nworkers = 4\n\ntimeout = 3\n"),
    ("manage.py", "python manage.py check", "import sys\nfrom django.core.management import "
     "execute_from_command_line\n\nexecute_from_command_line(sys.argv)\n"),
])
def test_settings_and_a_manage_py_that_look_like_it(name: str, command: str, code: str) -> None:
    assert _files(_md("In one file:", code=code, command=command)) == [(name, 6, True)]


def test_pythons_warnings_about_the_code_are_not_told(capfd: pytest.CaptureFixture[str]) -> None:
    for action in ("always", "error"):  # as `python -W` sets it
        with warnings.catch_warnings():
            warnings.simplefilter(action)
            assert _files(_md("Settings:", code="A = '\\d'\n\nB = {\n    'a': 1,\n}\n")) == []
            assert _files(_md("Create `main.py`:", code=f"A = '\\d'\n{APP}")) == [("main.py", 6, False)]
    assert capfd.readouterr().err == ""


@pytest.mark.parametrize("md", [
    _md("An app:", command="python my_script.py", code="x = 1\n"),  # one line is no script
    _md("Settings:", code="A = 1\n\nB = {\n    'a': 1,\n}\n"),
    _md("Views:", command="python manage.py migrate"),
    _md("Create `main.py`:", code="def f(:\n" + APP),
    _md("Create `main.py`:", code=">>> import os\n>>> os.name\n"),
    _md("Create `main.py`:", code="import os\n# ...\nprint(1)\n"),
    _md("Create `main.py`:", code='import demo\ndemo.api_key = "abc"\n\n\n'),
    _md("Create `main.py`:", code='import demo\ndemo.run("<your name>")\n\n\n'),
    _md("Create `main.py`:", "text"),
    _md("Create `app/main.py`:", command="python app/main.py"),
    _md("Create `main.py`:", command="cd app\npython main.py"),  # it belongs in there, or not
    _md("Create `other.py`:"),
    _md("An app:").replace("Run it:", "## Later"),
    _md("Create `config.json`:", "json", '{"a": 1,}\n', command="demo --config config.json"),
])
def test_what_is_not_written(md: str) -> None:
    assert _files(md) == []
    assert prepare_all(parse(md), md, lambda _: False)[-1].unverified == "needs your file"


def test_commands_that_make_a_file_are_not_what_it_holds() -> None:
    for info, code, want in (("sh", "echo 'a: 1' > other.yaml\n", []),
                             ("yaml", "a: 1\n", [("demo.yaml", 6, True)])):
        assert _files(_md("Create `demo.yaml`:", info, code, command="cat demo.yaml\npwd")) == want


def test_a_json_file_for_a_tool() -> None:
    md = _md("Metadata looks like this:", "json", '{\n "a": 1\n}\n', "Save this in `metadata.json`:",
             "demo serve -m metadata.json")
    assert _files(md) == [("metadata.json", 6, False)]


def test_the_newest_version_is_written() -> None:
    first, second = _md("Create `main.py`:"), _md("Update `main.py`:")
    assert _files(first + second) == [("main.py", 22, False)]
    # The same file, going by how it begins, though the README doesn't name it.
    assert _files(first + "\n## Two commands\n" + _md("Add a command:")) == [("main.py", 24, True)]
    # Something else.
    other = "```python\nimport json\n\nprint(json)\nprint(2)\n```\n"
    assert _files(f"{first}\n## Library\n\n{other}\n## Again\n\n```sh\npython main.py\n```\n") == [
        ("main.py", 6, True)]


def test_the_files_beside_it_are_written_too() -> None:
    md = _md("Create `tools.py`:", command="ls") + _md("Create `main.py`:", code="import tools\n" + APP)
    assert _files(md) == [("tools.py", 6, False), ("main.py", 22, False)]
    # One with a key to fill in: what fails may come from that.
    config = _md("Create `config.toml`:", "toml", 'key = "YOUR_KEY"\n', command="ls")
    assert _files(config + _md("Create `main.py`:")) == [("main.py", 19, True)]


def test_a_file_that_the_repo_has() -> None:
    md = _md("Create a `main.py`:")
    # A reader who only installs the package makes their own.
    assert _files("```sh\npip install demo\n```\n" + md, lambda _: True) == [("main.py", 9, False)]
    assert _files("```sh\npip install -e .\n```\n" + md, lambda _: True) == []
    assert _files(_md("An app:"), lambda _: True) == []


def test_the_plan_says_so() -> None:
    md = _md("Create `main.py`:")
    assert prepare_all(parse(md), md)[-1].reason == "shell block (sh), writes main.py from line 6"


@pytest.mark.parametrize("code", [
    "from myapp.agents import agent\n\nprint(agent)\n",  # the reader's own
    "import os\nfrom utils import load\n\nload()\n",
    "import os\n\nr.on_error(print)\n",  # the rest of an earlier part
])
def test_a_part_of_a_file_is_not_written(code: str) -> None:
    assert _files(_md("Create `main.py`:", code=code)) == []


@pytest.mark.parametrize("code", [
    "import a.b as c\nfrom x import *\nprint(whatever)\n",
    "def f(a, *b, **c):\n    global d\n    d = [e for e in b]\n    return a, c, d\n\n\n"
    "class G:\n    pass\n\n\nf(G)\n",
    "try:\n    print(__file__, __name__)\nexcept OSError as e:\n    print(e)\n",
    "match [1]:\n    case [a, *rest]:\n        print(a, rest)\n"
    "    case {'k': v, **more}:\n        print(v, more)\n",
])
def test_every_way_to_set_a_name(code: str) -> None:
    assert _files(_md("Create `main.py`:", code=code)) == [("main.py", 6, False)]


def test_what_a_command_makes_is_not_written() -> None:
    md = _md("This creates a `config.yaml`:", "yaml", "a: 1\n", "Check it:", "demo check config.yaml")
    assert _files(md) == []


def test_what_fails_with_a_config_may_need_more_than_the_readme_shows() -> None:
    config = prepare_all(parse(md := _md("Create `c.yaml`:", "yaml", "a: 1\n", "", "demo c.yaml")), md)[-1]
    program = prepare_all(parse(md := _md("Create `main.py`:")), md)[-1]
    env = prepare_all(parse(md := _md("Create `.env`:", "", "A=1\n", command="demo up")), md)[-1]
    assert [f.certain for f in (*config.files, *program.files, *env.files)] == [False, True, False]


def test_an_excerpt_of_a_script_that_the_repo_has() -> None:
    install = "```sh\npip install demo\n```\n\n"
    for lead_in, files in (("See `main.py`:", []), ("Create a `main.py`:", [("main.py", 10, False)])):
        md = _md(install + lead_in)
        assert _files(md, lambda path: path == "main.py") == files


def test_a_huge_file_takes_no_time() -> None:
    blank = "x = 1\n" + "\n" * 60_000
    assert _files(_md("Create `main.py`:", code=blank))
    assert _files(_md("An app:", code="#" + " " * 60_000 + "x\n" + APP)) == [("main.py", 6, True)]


@pytest.mark.parametrize(("lead_in", "command", "written"), [
    ("Create a `demo.yml`:", "demo up", True), ("Create a `demo.yml`:", "ls", False),
    ("Create a `demo.yml`:", "cd app\ndemo up", False), ("A `demo.yml` looks like this:", "demo up", False),
    ("Create a `demo.yml`:", "demo up\n```\n\n## Later\n\n```sh\ndemo down", False),
])
def test_a_file_that_the_tool_finds_by_itself(lead_in: str, command: str, written: bool) -> None:
    md = "```sh\npip install demo\n```\n\n" + _md(lead_in, "yaml", "a: 1\n", command=command)
    assert _files(md) == ([("demo.yml", 10, True)] if written else [])
    assert _files(md, lambda name: name == "demo.yml") == []


GO = 'package main\n\nimport "fmt"\n\nfunc main() {\n\tfmt.Println("hi")\n}\n'


def test_a_go_program() -> None:
    dot = _md("An app:", "go", GO, command="go run . --help")
    assert _files(dot) == [("main.go", 6, True)]
    assert _files(_md("An app:", "go", GO, "Save the code above as `main.go`:", "go run main.go")) == [
        ("main.go", 6, False)]
    assert _files(_md("Create `main.go`:", "go", GO, command="go run main.go -v")) == [("main.go", 6, False)]
    clone = "```sh\ngit clone https://x.dev/demo\n```\n\n"
    for other in (clone + dot, dot.replace("run . --help", "run ./cmd/demo"), dot.replace("run .", "vet ."),
                  dot.replace("package main", "package demo"), dot.replace("}\n", ""),
                  dot.replace("Run it:", "## Work on it")):
        assert _files(other) == [], other
    # A bare clone is no place to work in.
    assert _files(clone.replace("demo\n", "demo --bare\n") + dot) == [("main.go", 10, True)]
    assert _files(dot, lambda path: path == "main.go") == []
    # The repo has a program of its own there, or nobody looked.
    assert _files(dot, has_go=lambda folder: folder == "") == _files(dot, has_go=None) == []


def test_many_programs_with_the_same_code() -> None:
    md = f"# D\n\n```go\n{GO}```\n\n" + "Run it:\n\n```sh\ngo run main.go\n```\n\n" * 1000
    with cpu_limit(4):
        assert _files(md) == [("main.go", 4, True)]


@pytest.mark.parametrize(("command", "code", "written"), [
    ("demo dev", APP, True), ("uv run demo dev", APP, True), ("ls", APP, False),
])
def test_a_file_from_the_part_before(command: str, code: str, written: bool) -> None:
    md = _md("### Create it\n\nCreate a file `main.py` with:", code=code, then="### Run it", command=command)
    for top, line in (("# Demo", 8), ("## Example", 8), ("# Demo\n\n## Example", 10)):
        # Right below the title, it may be any two parts of the README.
        assert _files(md.replace("# Demo", top)) == (
            [("main.py", line, True)] if written and top != "# Demo" else [])


def test_a_comment_that_says_to_save_it() -> None:
    md = _md("An app:", code="# save this as app.py\n" + APP, command="demo run")
    assert _files(md) == [("app.py", 6, True)]
    assert _files(md.replace("save this as ", "")) == []


ENV = "PORT=3000\nDEBUG=true  # or false\n"


@pytest.mark.parametrize(("lead_in", "info", "code", "command", "written"), [
    ("Create a `.env` file:", "", ENV, "npm start", True),
    ("Create a `.env` file:", "bash", ENV, "uvicorn x.y", True),
    ("In the project, create a .env file with:", "dotenv", ENV, "source .env", True),
    ("Now edit `.env` and set:", "ini", ENV, "demo", True),
    ("Create a `.env` file:", "", ENV, "pip install demo", False),
    ("Create a `.env` file:", "", ENV, "cd app && npm start", False),
    ("Create a `.env` file:", "yaml", "PORT: 3000\n", "npm start", False),
    ("Create a `.env` file:", "", "PORT=3000\nAPI_KEY=your-key\n", "npm start", False),
    ("Create a `.env` file:", "", "PORT=3000\nAPI_KEY=\n", "npm start", False),
    ("Create a `.env` file:", "", "ORG=<org>\n", "npm start", False),
    ("Create a `.env` file:", "", 'ORG="ORG"\n', "npm start", False),
    ("Create `~/.config/x/.env`:", "", ENV, "npm start", False),
    ("`.env` is the shape people already write:", "", ENV, "npm start", False),
    ("The demo creates a `.env`:", "", ENV, "npm start", False),
    ("Settings, also in `.env`:", "", ENV, "npm start", False),
    ("SQLite is the default. If you want to use Postgres, set this in `.env`:", "", ENV, "npm start", False),
    ("You can create a `.env` file to override the default port:", "", ENV, "npm start", False),
    ("Optionally, create a `.env` file:", "", ENV, "npm start", False),
    ("For production, create a `.env` file:", "", ENV, "npm start", False),
    ("For example, add to `.env`:", "", ENV, "npm start", False),
    ("Copy .env.example, then edit `.env`:", "", ENV, "npm start", True),
    ("## Production\n\nCreate a `.env` file:", "", ENV, "npm start", False),
    ("## Example\n\nCreate a `.env` file:", "", ENV, "npm start", True),
])
def test_a_dotenv_file(lead_in: str, info: str, code: str, command: str, written: bool) -> None:
    # Whether or not the repo has one, as its lines are added.
    for exists in (lambda _: False, lambda path: path == ".env"):
        assert _files(_md(lead_in, info, code, command=command), exists) == (
            [(".env", 6 + lead_in.count("\n"), False)] if written else [])


@pytest.mark.parametrize(("other", "lines"), [
    ("PROVIDER=local\n", []), ("PROVIDER=local\nAPI_KEY=your-key\n", []),
    ("PROVIDER='openai'  # the same\n", [8, 16]), ("PORT=1\n", [8, 16]),
])
def test_dotenv_files_for_one_or_the_other(other: str, lines: list[int]) -> None:
    md = "# Demo\n\n" + "".join(f"### {name}\n\nCreate a `.env` file:\n\n```\n{env}```\n\n" for name, env in (
        ("OpenAI", "PROVIDER=openai\n"), ("Local", other))) + "## Run\n\n```sh\ndemo run\n```\n"
    assert [line for _, line, _ in _files(md)] == lines
    with cpu_limit(2):
        _files(md.replace("=openai", "=x" + " " * 200_000 + "y"))


def test_each_part_of_a_dotenv_file_once() -> None:
    first = _md("Create a `.env` file:", "", ENV, command="demo a")
    md = first + _md("Add to `.env`:", "", "HOST=x\n", command="demo b") + "\n```sh\ndemo c\n```\n"
    files = [[f.line for f in s.files] for s in prepare_all(parse(md), md) if s.script is not None]
    assert files == [[6], [20], []]


@pytest.mark.parametrize("copy", ["cp .env.example .env", "$ cp .env.example .env  # then edit it"])
def test_what_to_put_in_a_copied_dotenv_file(copy: str) -> None:
    md = f"```sh\n{copy}\n```\n\n```\n{ENV}```\n\n```sh\nnpm start\n```\n"
    first, shown, last = prepare_all(parse(md), md)
    assert (first.expected, shown.action, [f.line for f in last.files]) == ((), "skip", [6])
    asks = md.replace("PORT=3000", "API_KEY=...")
    first, shown, last = prepare_all(parse(asks), asks)
    assert (first.expected, shown.action, last.files) == ((), "skip", ())
