"""`unrot fix`: which corrections the rules propose, how each goes into the README, and what is said of it."""

import json
import subprocess
from collections.abc import Collection
from pathlib import Path

import pytest

from tests.test_checkout import _make_repo
from tests.test_cli import FakeShell, _write
from unrot import cli
from unrot.cli import EXIT_FAIL, EXIT_PASS, main
from unrot.fix import (MOST_TRIES, Corrected, Failure, Outcome, Proposal, correct, failure, near, outcome,
                       proposals)
from unrot.parser import parse
from unrot.planner import Step, prepare_all
from unrot.report import RunReport, build
from unrot.runner import BlockResult
from unrot.suggest import Search, Try, as_json, search, text
from unrot.usage import Extras

OK = BlockResult(0, "fine\n", None, 0.1)


class Probe:
    """Runs what the rules ask in a folder of the test's, but for what is `told`."""

    def __init__(self, folder: Path, told: dict[str, str] | None = None, commands: tuple[str, ...] = (),
                 on_pypi: Collection[str] = (), extras: Collection[str] = ()) -> None:
        self.folder, self.told, self.commands, self.has = folder, told or {}, commands, on_pypi
        self.extras = extras

    def look(self, command: str, timeout: float = 30) -> str:
        for part, answer in self.told.items():
            if part in command:
                return answer
        if any(word in command for word in ("sudo ", "curl ", "ls-remote", "--help")):
            return ""
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/nowhere"}
        return subprocess.run(["bash", "--norc", "-c", command], cwd=self.folder, capture_output=True,
                              text=True, check=False, timeout=30, env=env).stdout

    def commands_of(self, names: Collection[str]) -> tuple[str, ...]:
        return self.commands

    def extras_of(self, name: str) -> Extras | None:
        return Extras("1.0", self.extras, ())

    def on_pypi(self, requirement: str) -> tuple[str, ...]:
        return ("here",) if requirement in self.has else ()


def _failed(markdown: str, output: str, line: int = 1, own: Collection[str] = ("demo",),
            slug: str | None = None, block: int = 0, code: int = 1) -> tuple[Failure, RunReport]:
    """The failure of the README's step `block`, on that line of its script; those before it passed."""
    steps = prepare_all(parse(markdown), markdown)
    results = {s.block.index: OK for s in steps[:block]}
    results[steps[block].block.index] = BlockResult(code, output, line, 0.1)
    report = build(Path("README.md"), steps, results, markdown=markdown, own=set(own), strict=True)
    found = failure(report, steps, own, slug)
    assert found is not None
    return found, report


def _fixes(command: str, output: str, probe: Probe, **more: object) -> list[tuple[str, bool]]:
    """What each proposal makes of a README that has this command, and whether it is a guess."""
    markdown = f"```sh\n{command}\n```\n"
    failed, _ = _failed(markdown, output, line=command.count("\n") + 1, **more)  # type: ignore[arg-type]
    made = [(correct(markdown, failed, p), p.guess) for p in proposals(failed, probe)]
    return [("\n".join(c.added), guess) for c, guess in made if c is not None]


# -- the rules -------------------------------------------------------------------------------------


def _files(folder: Path, *names: str) -> None:
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    for name in names:
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text("x\n")


NO_CD = "bash: cd: server: No such file or directory\n"


def test_a_folder_that_is_somewhere_else(tmp_path) -> None:
    _files(tmp_path, "app/server/main.py")
    assert _fixes("cd server", NO_CD, Probe(tmp_path)) == [("cd app/server", False)]
    # In two places nobody knows which one is meant.
    _files(tmp_path, "old/app/server/main.py", "node_modules/server/a.js")
    assert _fixes("cd server", NO_CD, Probe(tmp_path)) == [
        ("cd app/server", True), ("cd old/app/server", True)]


def test_the_folder_that_the_clone_makes(tmp_path) -> None:
    (tmp_path / "TaskMatrix").mkdir()
    readme = "git clone https://github.com/microsoft/TaskMatrix.git\ncd visual-chatgpt"
    assert _fixes(readme, "bash: cd: visual-chatgpt: No such file or directory\n",
                  Probe(tmp_path)) == [("cd TaskMatrix", False)]


def test_a_folder_with_a_similar_name(tmp_path) -> None:
    _files(tmp_path, "Server/a", "servers/a")
    assert _fixes("cd server", NO_CD, Probe(tmp_path)) == [("cd Server", False), ("cd servers", True)]


def test_a_file_that_is_in_another_folder(tmp_path) -> None:
    _files(tmp_path, "examples/run.py", "web/package.json", "server/requirements.txt", "py/pyproject.toml")
    probe = Probe(tmp_path)
    missing = "python3: can't open file '/home/x/run.py': [Errno 2] No such file or directory\n"
    assert _fixes("python3 run.py", missing.replace("/home/x", str(tmp_path)), probe) == [
        ("cd examples", False), ("python3 examples/run.py", False)]
    assert _fixes("pip install -r requirements.txt", "ERROR: Could not open requirements file: [Errno 2] No "
                  "such file or directory: 'requirements.txt'\n", probe)[0] == ("cd server", False)
    assert _fixes("npm install", "npm error enoent Could not read package.json: Error: ENOENT: no such file "
                  f"or directory, open '{tmp_path}/package.json'\n", probe)[0] == ("cd web", False)
    assert _fixes("pip install -e .", "ERROR: file:///x does not appear to be a Python project: neither "
                  "'setup.py' nor 'pyproject.toml' found.\n", probe)[0] == ("cd py", False)


def test_a_file_above_the_folder(tmp_path) -> None:
    _files(tmp_path, "run.py", "docs/a.md")
    out = "python3: can't open file 'run.py': [Errno 2] No such file or directory\n"
    assert _fixes("python3 run.py", out, Probe(tmp_path / "docs"))[0] == ("cd ..", False)


def test_a_file_that_the_project_has_an_example_of(tmp_path) -> None:
    _files(tmp_path, ".env.example", "config.sample.yaml")
    probe = Probe(tmp_path)
    assert _fixes("python3 a.py", "FileNotFoundError: [Errno 2] No such file or directory: '.env'\n",
                  probe) == [("cp .env.example .env", False)]
    assert _fixes("python3 a.py", "FileNotFoundError: [Errno 2] No such file or directory: 'config.yaml'\n",
                  probe) == [("cp config.sample.yaml config.yaml", False)]


def test_a_file_with_a_similar_name(tmp_path) -> None:
    _files(tmp_path, "run_demo.py", "run-demo.sh")
    out = "python3: can't open file 'rundemo.py': [Errno 2] No such file or directory\n"
    assert _fixes("python3 rundemo.py", out, Probe(tmp_path)) == [("python3 run_demo.py", False)]
    assert _fixes("python3 run_dem.py", out.replace("rundemo", "run_dem"),
                  Probe(tmp_path)) == [("python3 run_demo.py", True)]


def test_a_folder_that_nothing_has_made(tmp_path) -> None:
    probe = Probe(tmp_path)
    assert _fixes("cp a.txt conf/a.txt", "cp: cannot create regular file 'conf/a.txt': No such file or "
                  "directory\n", probe) == [("mkdir -p conf", False)]
    assert _fixes("mkdir a/b", "mkdir: cannot create directory \u2018a/b\u2019: No such file or directory\n",
                  probe) == [("mkdir -p a/b", False)]


def test_an_option_that_is_called_otherwise(tmp_path) -> None:
    told = {"demo serve --help": "usage: demo serve [--port PORT] [--host HOST]\n"}
    out = "demo: error: unrecognized arguments: --prot 80\n"
    assert _fixes("demo serve --prot 80", out, Probe(tmp_path, told)) == [("demo serve --port 80", True)]
    # The same but for a dash is no guess.
    told = {"demo --help": "  --log_level TEXT\n"}
    assert _fixes("demo --log-level 3", "Error: No such option: --log-level\n",
                  Probe(tmp_path, told)) == [("demo --log_level 3", False)]
    assert _fixes("pip install --group dev", "no such option: --group\n",
                  Probe(tmp_path)) == [("pip install --upgrade pip", False)]


def test_a_command_or_a_value_that_is_called_otherwise(tmp_path) -> None:
    out = "demo: error: argument c: invalid choice: 'start' (choose from 'stat', 'restart')\n"
    assert _fixes("demo start", out, Probe(tmp_path)) == [("demo stat", True), ("demo restart", True)]
    told = {"demo --help": "Commands:\n  create-repo  Make one\n  delete       Remove it\n"}
    assert _fixes("demo create", "Error: No such command 'create'.\n",
                  Probe(tmp_path, told)) == [("demo create-repo", True)]
    out = "Error: Invalid value for '--to': 'jsn' is not one of 'json', 'yaml'.\n"
    assert _fixes("demo --to jsn", out, Probe(tmp_path)) == [("demo --to json", True)]


def test_a_script_of_package_json_and_a_target(tmp_path) -> None:
    told = {"package.json": "dev build start\n"}
    assert _fixes("npm run develop", 'npm error Missing script: "develop"\n', Probe(tmp_path, told)) == [
        ("npm run dev", True)]
    (tmp_path / "Makefile").write_text("X := 1\ninstall: a\n\techo\ntests:\n")
    assert _fixes("make test", "make: *** No rule to make target 'test'.  Stop.\n", Probe(tmp_path)) == [
        ("make tests", True)]


def test_the_programs_own_name(tmp_path) -> None:
    probe = Probe(tmp_path, commands=("demo-cli",))
    out = "bash: line 1: demo_cli: command not found\n"
    assert _fixes("demo_cli run", out, probe, code=127) == [("demo-cli run", False)]


def test_an_option_that_takes_one_value(tmp_path) -> None:
    assert _fixes("demo --server a b c", "Error: Got unexpected extra arguments (b c)\n",
                  Probe(tmp_path)) == [("demo --server a --server b --server c", False)]


def test_dashes_and_quotes_of_an_editor(tmp_path) -> None:
    assert _fixes("demo \u2013port 80 \u2014name \u201cx\u201d", "demo: error: x\n", Probe(tmp_path)) == [
        ('demo --port 80 --name "x"', False)]


def test_the_virtual_environment(tmp_path) -> None:
    out = "error: No virtual environment found; run `uv venv` to create an environment\n"
    assert _fixes("uv pip install demo", out, Probe(tmp_path))[0] == (
        "uv venv\nsource .venv/bin/activate", False)
    told = {".venv/bin/python -c": "yes\n"}
    out = "ModuleNotFoundError: No module named 'demo2'\n"
    assert _fixes("python3 a.py", out, Probe(tmp_path, told))[0] == ("source .venv/bin/activate", False)


def test_a_module_that_nothing_installs(tmp_path) -> None:
    out = "ModuleNotFoundError: No module named 'yaml'\n"
    assert _fixes("python3 a.py", out, Probe(tmp_path, on_pypi=["pyyaml"])) == [("pip install pyyaml", False)]
    assert _fixes("uv pip install demo\npython3 a.py", out, Probe(tmp_path, on_pypi=["pyyaml"])) == [
        ("uv pip install pyyaml", False)]
    # A package that is only called like the module may be anybody's.
    assert _fixes("python3 a.py", out.replace("yaml", "tools"), Probe(tmp_path, on_pypi=["tools"])) == [
        ("pip install tools", True)]
    (tmp_path / "requirements.txt").write_text("PyYAML>=6\n")
    assert _fixes("python3 a.py", out, Probe(tmp_path)) == [("pip install -r requirements.txt", False)]
    told = {"importlib.metadata": "needs demo web\n"}
    assert _fixes("pip install demo\npython3 a.py", out, Probe(tmp_path, told))[0] == (
        "pip install 'demo[web]'", False)
    # Only another Python has these.
    assert _fixes("python3 a.py", out.replace("yaml", "imp"), Probe(tmp_path, on_pypi=["imp"])) == []


def test_a_project_that_the_readme_never_installs(tmp_path) -> None:
    _files(tmp_path, "pyproject.toml", "src/demo/__init__.py")
    out = "ModuleNotFoundError: No module named 'demo'\n"
    assert _fixes("python3 a.py", out, Probe(tmp_path)) == [
        ("pip install -e .", False), ("export PYTHONPATH=src", False)]


def test_a_build_that_needs_a_package_first(tmp_path) -> None:
    out = "  ModuleNotFoundError: No module named 'torch'\nerror: subprocess-exited-with-error\n"
    assert _fixes("pip install flash-attn", out, Probe(tmp_path)) == [
        ("pip install torch setuptools wheel\npip install --no-build-isolation flash-attn", False)]
    assert _fixes("pip install --no-build-isolation -e .", out, Probe(tmp_path)) == [
        ("pip install torch setuptools wheel", False)]


NOT_THERE = "ERROR: No matching distribution found for demo\n"


def test_a_package_that_pypi_does_not_have(tmp_path) -> None:
    pre = "ERROR: Could not find a version that satisfies demo (from versions: 1.0a1, 1.0rc2)\n"
    assert _fixes("pip install demo", pre + NOT_THERE, Probe(tmp_path)) == [("pip install --pre demo", False)]
    none = "ERROR: Could not find a version that satisfies the requirement demo (from versions: none)\n"
    assert _fixes("pip install demo", none + NOT_THERE, Probe(tmp_path), slug="me/demo") == [
        ("pip install git+https://github.com/me/demo", False)]
    # Not a package of another project.
    assert _fixes("pip install other", (none + NOT_THERE).replace("demo", "other"), Probe(tmp_path),
                  slug="me/demo") == []
    probe = Probe(tmp_path, on_pypi=["demo-tool"])
    assert _fixes("pip install demo", none + NOT_THERE, probe, own=["demo", "demo-tool"]) == [
        ("pip install demo-tool", True)]
    out = "WARNING: demo 1.0 does not provide the extra 'postgre'\n"
    assert _fixes("pip install demo[postgre]", out, Probe(tmp_path, extras=["postgres", "all"])) == [
        ("pip install demo[postgres]", True)]


def test_a_package_of_ubuntu(tmp_path) -> None:
    told = {"pkgnames": "cmake\ncmake-data\nzip\n"}
    assert _fixes("sudo apt install cmake3", "E: Unable to locate package cmake3\n",
                  Probe(tmp_path, told)) == [("sudo apt install cmake", True)]
    told = {"apt-file search": "libcairo2-dev: /usr/include/cairo/cairo.h\nother: /usr/x/cairo.h\n"}
    assert _fixes("pip install pycairo", "x.c:1: fatal error: cairo.h: No such file or directory\n",
                  Probe(tmp_path, told))[0] == ("sudo apt-get install -y libcairo2-dev", False)


def test_what_the_error_says(tmp_path) -> None:
    probe = Probe(tmp_path)
    assert _fixes("demo", "Error: run `pip install demo[web]` first\n", probe) == [
        ("pip install demo[web]", False)]
    assert _fixes("pip install psycopg2", "please install 'psycopg2-binary' package instead.\n", probe) == [
        ("pip install psycopg2-binary", False)]
    assert _fixes("demo up", "Error: DB is empty. Run `demo init --all` first.\n", probe) == [
        ("demo init --all", False)]
    assert _fixes("demo up  # start", "Error: no home. Try adding --local to the command\n", probe) == [
        ("demo up --local  # start", False)]
    assert _fixes("demo", "Set it: export DEMO_HOME=/tmp/demo\n", probe) == [
        ("export DEMO_HOME=/tmp/demo", False)]


def test_a_program_that_lists_its_options(tmp_path) -> None:
    out = "".join(f"[Launch] no {x} bot (use --{x} to start it)\n" for x in ("tg", "qq", "line")) + "Error\n"
    assert _fixes("demo up", out, Probe(tmp_path)) == []


@pytest.mark.parametrize("says", [
    "use --break-system-packages to go on", "try --insecure", "add --force", "export API_KEY=<your-key>",
    "export API_KEY=your-key", "run `pip install <package>`", "run `rm -rf /tmp/x`"])
def test_what_is_nothing_for_a_readme(tmp_path, says: str) -> None:
    assert _fixes("demo up", f"Error: {says}\n", Probe(tmp_path)) == []


def test_downloads(tmp_path) -> None:
    assert _fixes("curl https://x.dev/i.sh | sh", "sh: 1: Syntax error: Redirecting...\n",
                  Probe(tmp_path)) == [("curl -L https://x.dev/i.sh | sh", False)]
    told = {"/me/demo/main/i.sh": "yes\n", "/me/demo/master/i.sh": ""}
    old = "curl -fsSL https://raw.githubusercontent.com/me/demo/master/i.sh"
    assert _fixes(old, "curl: (22) The requested URL returned error: 404\n", Probe(tmp_path, told)) == [
        (old.replace("master", "main"), False)]


def test_permissions(tmp_path) -> None:
    assert _fixes("./run.sh", "bash: ./run.sh: Permission denied\n", Probe(tmp_path), code=126) == [
        ("chmod +x ./run.sh", False)]


def test_guesses_come_last_and_the_most_similar_first() -> None:
    assert near("serve", ["server", "servers", "x", "serve"]) == ["server", "servers"]


def test_long_output_takes_no_time(tmp_path) -> None:
    for said in ("a " * 40000, "run " * 20000, "'" * 40000, "use --" * 10000, "/a" * 9000, "\u2013a " * 9000):
        _fixes("demo up", said, Probe(tmp_path, {"": ""}))


# -- into the README -------------------------------------------------------------------------------


def _correct(markdown: str, proposal: Proposal, line: int = 1, block: int = 0) -> Corrected | None:
    return correct(markdown, _failed(markdown, "x\n", line, block=block)[0], proposal)


def test_the_corrected_line_keeps_what_is_around_it() -> None:
    in_list = "1. Do\n\n   ```console\n   $ demo a  # now\n   fine\n   ```\n"
    done = _correct(in_list, Proposal("", above=("cd x",), more="--b"))
    assert done == Corrected(in_list.replace("   $ demo a  #", "   $ cd x\n   $ demo a --b  #"), 5, 5,
                             ("   $ demo a  # now",), ("   $ cd x", "   $ demo a --b  # now"))
    quote = "> ```sh\n> demo a\n> ```\n"
    done = _correct(quote, Proposal("", above=("cd x",)))
    assert done is not None and done.markdown == "> ```sh\n> cd x\n> demo a\n> ```\n"


def test_a_command_on_several_lines() -> None:
    markdown = "```sh\necho a\ndemo --a 1 \\\n  --prot 2\n```\n"
    done = _correct(markdown, Proposal("", above=("cd x",), swaps=(("--prot", "--port"),), more="-v"), line=2)
    assert done is not None
    assert done.markdown == "```sh\necho a\ncd x\ndemo --a 1 \\\n  --port 2 -v\n```\n"
    assert (done.line, done.end) == (4, 5)


def test_a_line_goes_in_after_what_leads_to_the_command() -> None:
    done = _correct("```sh\ncd app && pip install .\n```\n", Proposal("", above=("uv venv",)))
    assert done is not None and done.added == ("cd app && uv venv && pip install .",)


def test_a_command_in_prose() -> None:
    markdown = "# Demo\n\nInstall it with `pip install demo`, then go.\n"
    steps = prepare_all(parse(markdown), markdown)
    assert steps[0].in_prose
    done = _correct(markdown, Proposal("", above=("pip install torch",)))
    assert done is not None and done.added == (
        "Install it with `pip install torch && pip install demo`, then go.",)


def test_nothing_to_change() -> None:
    markdown = "```sh\ndemo a\n```\n"
    assert _correct(markdown, Proposal("", swaps=(("b", "c"),))) is None
    assert _correct(markdown, Proposal("", swaps=(("a", "a"),))) is None
    assert _correct(markdown, Proposal("", swaps=(("em", "c"),))) is None  # not in the middle of a word


# -- what came of it -------------------------------------------------------------------------------

TWO = "```sh\ndemo a\ndemo b\n```\n\n```sh\ndemo c\n```\n"


def _outcome(*results: BlockResult) -> Outcome | None:
    """After a `cd x` above line 2 of TWO."""
    failed, before = _failed(TWO, "error: bad\n")
    corrected = correct(TWO, failed, Proposal("", above=("cd x",)))
    assert corrected is not None
    steps = prepare_all(parse(corrected.markdown), corrected.markdown)
    after = build(Path("README.md"), steps, dict(enumerate(results)), markdown=corrected.markdown,
                  strict=True)
    return outcome(before, after, failed, corrected)


def test_it_works_if_the_command_passes() -> None:
    assert _outcome(OK, OK) == Outcome(True, None)
    later = _outcome(BlockResult(2, "error: worse\n", 3, 0.1))
    assert later is not None and later.works and later.then is not None and later.then.line == 4
    next_block = _outcome(OK, BlockResult(2, "error: worse\n", 1, 0.1))
    assert next_block is not None and next_block.works and next_block.then is not None


def test_it_does_not_if_that_fails_in_any_way() -> None:
    assert _outcome(BlockResult(2, "error: another\n", 2, 0.1)) is None
    assert _outcome(BlockResult(2, "error: the new line\n", 1, 0.1)) is None


def test_it_only_gets_past_the_error() -> None:
    past = _outcome(BlockResult(1, "Error: OPENAI_API_KEY is not set\n", 2, 0.1))
    assert past is not None and not past.works
    assert _outcome(BlockResult(1, "Error: OPENAI_API_KEY is not set\n", 1, 0.1)) is None  # the new line


def _search(found: list[Proposal], works: Collection[str], seconds: float = 900) -> Search:
    markdown = "```sh\ndemo a\n```\n"
    failed, before = _failed(markdown, "error: bad\n")

    def again(proposal: Proposal, corrected: Corrected) -> RunReport | None:
        if "never run" in corrected.markdown:
            return None
        ok = any(w in corrected.markdown for w in works)
        steps = prepare_all(parse(corrected.markdown), corrected.markdown)
        last = corrected.end - 1
        return build(Path("README.md"), steps, {0: OK if ok else BlockResult(2, "error: bad\n", last, 0.1)},
                     markdown=corrected.markdown, strict=True)

    return search(before, failed, markdown, found, again, lambda: seconds, lambda what: None)


def _to(*names: str, guess: bool = False) -> list[Proposal]:
    return [Proposal("why", swaps=(("a", n),), guess=guess) for n in names]


def test_it_stops_at_the_first_that_works_but_lists_every_guess() -> None:
    sure = _search([*_to("b1", "b2", "b3"), *_to("b4", guess=True)], ["b2", "b3", "b4"])
    assert [t.corrected.added[0] for t in sure.tries] == ["demo b1", "demo b2"]
    guesses = _search([*_to("b1"), *_to("b2", "b3", "b4", guess=True)], ["b2", "b4"])
    assert [t.corrected.added[0] for t in guesses.helped] == ["demo b2", "demo b4"]


def test_it_has_so_many_tries_and_so_much_time() -> None:
    many = _search(_to(*(f"b{n}" for n in range(8))), [])
    assert (len(many.tries), many.left) == (MOST_TRIES, 8 - MOST_TRIES)
    assert _search(_to("b1", "b2"), ["b"], seconds=10) == Search([], 2)
    assert _search(_to("b1", "b1", "never run"), []).tries[1:] == []


def _text(result: Search, readme: str = "README.md") -> str:
    failed, before = _failed("```sh\ndemo a\n```\n", "error: bad\n")
    before.readme = readme
    return "\n".join(text(before, failed, result))


def test_what_it_prints() -> None:
    assert _text(_search(_to("b1"), ["b1"])) == """\
In README.md, line 2 fails: error: bad
The command: demo a

Suggestion, tested in a fresh container:
- demo a
+ demo b1
Why: why.
Line 2 now works.

Read it before you use it: running isn't proof that it's what you meant."""
    said = _text(_search(_to("b1", "b2", guess=True), ["b"]))
    assert "Did you mean one of these? Each ran in a fresh container:" in said
    assert "Read them before you use one: running isn't proof" in said
    assert "Did you mean this? It ran in a fresh container:" in _text(_search(_to("b1", guess=True), ["b"]))
    assert "No correction that unrot tried works:\n  - demo a\n  + demo b1" in _text(_search(_to("b1"), []))
    assert "unrot's rules know no correction for it." in _text(Search())


def test_no_text_of_the_readme_is_a_command_to_github_or_the_terminal() -> None:
    markdown = "```sh\n::error::x \x1b[31m\n```\n"
    failed, before = _failed(markdown, "::error::y\n")
    corrected = Corrected(markdown, 2, 2, ("::error::x \x1b[31m",), ("::error::z",))
    result = Search([Try(Proposal("::error::why"), corrected, Outcome(True, None))])
    before.readme = "::error::x.md"
    said = "\n".join(text(before, failed, result))
    assert not any(line.lstrip().startswith("::") for line in said.split("\n")) and "\x1b" not in said
    assert "\x1b" not in json.dumps(as_json(before, failed, result)).replace("\\u001b", "\x1b")


# -- the command -----------------------------------------------------------------------------------


class Shell(FakeShell):
    def look(self, command: str, timeout: float = 30) -> str:
        return {"demo --help": "--name\n"}.get(command.partition(" |")[0], "")


@pytest.fixture
def fix(tmp_path, monkeypatch, capsys):
    """`unrot fix` on a README whose steps come to these results: exit code, stdout, the scripts that ran."""
    def run(readme: str, *results: BlockResult, options: tuple[str, ...] = ()):
        monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
        monkeypatch.setattr(cli, "ShellSession", Shell)
        FakeShell.results, FakeShell.calls = list(results), []
        repo = tmp_path / "demo"
        if not repo.exists():
            repo = _make_repo(tmp_path)
        _write(repo, readme)
        code = main(["fix", *options, str(repo)])
        assert (repo / "README.md").read_text() == readme  # as it was
        return code, capsys.readouterr().out, [c[1] for c in FakeShell.calls if c[0] == "run"]
    return run


BAD = BlockResult(2, "demo: error: unrecognized arguments: --nmae x\n", 1, 0.1)
README = "# Demo\n\n```sh\ndemo --nmae x\n```\n"


def test_fix_runs_a_corrected_copy_from_the_start(fix) -> None:
    code, out, ran = fix("```sh\npip install demo\n```\n\n" + README, OK, BAD, OK, OK)
    assert code == EXIT_FAIL
    assert ran == ["pip install demo\n", "demo --nmae x\n", "pip install demo\n", "demo --name x\n"]
    assert "- demo --nmae x\n+ demo --name x\n" in out and "Line 8 now works." in out
    assert "Did you mean this?" in out


def test_fix_with_json(fix) -> None:
    code, out, _ = fix(README, BAD, BAD, options=("--json",))
    said = json.loads(out)
    assert code == said["exit_code"] == EXIT_FAIL and said["verdict"] == "fail"
    assert said["fix"]["line"] == 4 and said["fix"]["not_tried"] == 0
    assert said["fix"]["tries"] == [{
        "line": 4, "remove": ["demo --nmae x"], "add": ["demo --name x"],
        "why": "an option that the program has", "guess": True, "result": "still fails", "then": None}]


def test_fix_has_nothing_to_do(fix) -> None:
    code, out, ran = fix(README, OK)
    assert (code, len(ran)) == (EXIT_PASS, 1)
    assert out == "Nothing in README.md fails, so there is nothing to correct.\n"


def test_fix_moves_the_lines_to_skip(fix) -> None:
    readme = "```sh\ndemo a\n```\n\n```sh\ndemo b\n```\n"
    no_env = BlockResult(1, "Error: export DEMO_HOME=/tmp/x\n", 1, 0.1)
    _, out, ran = fix(readme, no_env, OK, options=("--strict", "--skip-line", "6"))
    assert ran == ["demo a\n", "export DEMO_HOME=/tmp/x\ndemo a\n"]
    assert "+ export DEMO_HOME=/tmp/x\n" in out


def test_a_failure_has_a_command() -> None:
    markdown = "```sh\ndemo a\n```\n"
    steps: list[Step] = prepare_all(parse(markdown), markdown)
    passed = build(Path("README.md"), steps, {0: OK}, markdown=markdown)
    assert failure(passed, steps, (), None) is None


@pytest.mark.docker
def test_fix_in_a_container(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "app/server").mkdir(parents=True)
    (repo / "app/server/main.sh").write_text("echo served\n")
    _write(repo, "# Demo\n\n```console\n$ cd server\n$ bash main.sh\nserved\n```\n")
    assert main(["fix", "--strict", str(repo)]) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "- $ cd server\n+ $ cd app/server\n" in out and "Line 4 now works." in out
