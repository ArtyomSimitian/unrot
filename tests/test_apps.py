"""apps.py, and what usage.start_command does with it: the commands that an app of the reader's starts."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.timing import cpu_limit
from unrot import usage
from unrot.apps import AppStart, app_starts, installed_as
from unrot.parser import parse
from unrot.usage import Start, cant_start, read_starts, start_command, why_not

MCP = "An MCP server.\n\n"


def _found(readme: str, installed: str = "demo-x") -> list[AppStart]:
    return app_starts(parse(readme), {"demo-x"}, readme, installed)


@pytest.mark.parametrize(("command", "args", "found"), [
    ("uvx", ["demo-x"], ("demo-x", "demo-x", "", (), True)),
    ("uvx", ["demo_x@latest", "--db", "x"], ("demo_x", "demo_x", "", ("--db", "x"), True)),
    ("uvx", ["--python", "3.12", "--from", "demo-x[mcp]", "demo-srv", "go"],
     ("demo-x[mcp]", "demo-srv", "", ("go",), True)),
    ("uvx", ["--from", "demo-x@latest", "demo-srv.exe"], ("demo-x", "demo-srv", "", (), True)),  # Windows
    ("uvx", ["--from=demo-x", "python", "-m", "demo_x.srv"], ("demo-x", "", "demo_x.srv", (), False)),
    ("/home/you/.local/bin/uvx", ["demo-x"], ("demo-x", "demo-x", "", (), True)),
    ("uv", ["tool", "run", "demo-x"], ("demo-x", "demo-x", "", (), True)),
    ("pipx", ["run", "--spec", "demo-x", "demo-srv"], ("demo-x", "demo-srv", "", (), False)),
    ("demo-srv", ["--stdio"], ("demo-x[all]", "demo-srv", "", ("--stdio",), False)),
    ("C:\\Users\\you\\Scripts\\demo-srv.exe", [], ("demo-x[all]", "demo-srv", "", (), False)),
    (".venv/bin/python", ["-m", "demo_x"], ("demo-x[all]", "", "demo_x", (), False)),
    # A release that isn't the newest, more packages, another one, a clone or no program.
    ("uvx", ["demo-x==1.0"], None), ("uvx", ["demo-x@1.0"], None), ("uvx", ["other"], None),
    ("uvx", ["--python", "3.11", "demo-x"], None), ("claude", ["mcp", "serve"], None),
    ("uvx", ["--with", "more", "demo-x"], None), ("uvx", ["--from", "git+https://x/demo-x", "demo-x"], None),
    ("uvx", [], None), ("uvx", ["--from"], None), ("uvx", ["<name>"], None),
    ("uv", ["--directory", "/path/to/demo", "run", "demo-x"], None), ("python", ["server.py"], None),
    ("docker", ["run", "demo-x"], None), ("path/to/it here", [], None), ("npx", ["demo-x"], None),
])
def test_what_an_app_starts(command: str, args: list[str], found: tuple[object, ...] | None) -> None:
    settings = json.dumps({"mcpServers": {"demo": {"command": command, "args": args}}}, indent=2)
    got = _found(f"{MCP}```json\n{settings}\n```\n", "demo-x[all]")
    assert [(a.package, a.program, a.module, a.args, a.by_uvx) for a in got] == ([found] if found else [])


def test_where_a_readme_shows_it() -> None:
    one = '"demo": {\n  "command": "uvx", // here\n  "args": ["demo-x",],\n  "env": {"KEY": "x", "N": 1},\n},'
    [got] = _found(f"{MCP}```jsonc\n{one}\n```\n")
    assert (got.line, got.env) == (6, (("KEY", "x"),))
    toml = '[mcp_servers.demo]\ncommand = "uvx"\nargs = ["demo-x"]\n'
    assert [a.line for a in _found(f"{MCP}```toml\n{toml}```\n")] == [6]
    add = "$ claude mcp add demo -e KEY=x -- uvx demo-x --all"
    [got] = _found(f"{MCP}```sh\n{add}\n```\n")
    assert (got.line, got.args, got.env) == (4, ("--all",), (("KEY", "x"),))
    assert [a.line for a in _found(f"{MCP}```sh\n$ ls\n\n{add}\n```\n")] == [6]
    assert _found(f"{MCP}```sh\nclaude mcp add demo --\n```\n") == []  # the reader's own goes there
    # One command each, however often it is shown; a list of words is one too.
    words = '{"mcp": {"demo": {"command": ["uvx", "demo-x"]}}}'
    assert len(_found(f"{MCP}```json\n{words}\n```\n\n```json\n{words}\n```\n")) == 1
    # No settings, not JSON, not for such an app, and nothing that installs it.
    for text in ('{"command": 1}', '{"command": "uvx", "args": "demo-x"}', "{", "[" * 3000, "x" * 30_000):
        assert _found(f"{MCP}```json\n{text}\n```\n") == []
    assert _found(f"```json\n{words}\n```\n") == []
    assert _found(f'{MCP}```json\n{{"command": "demo-srv"}}\n```\n', "") == []


@pytest.mark.parametrize(("script", "spec"), [
    ("pip install demo-x", "demo-x"), ("python -m pip install -U 'demo_x[mcp]'", "demo_x[mcp]"),
    ("uv tool install --python 3.13 --force demo-x", "demo-x"),
    # `lib-more` may need an older release of what `demo-x` needs.
    ("pip install demo-x lib-more", ""), ("uv tool install demo-x --with 'lib<2'", ""),
    ("pip install --pre demo-x", ""), ("pip install -i https://example.com/simple demo-x", ""),
    ("pip install demo-x\nuv add 'demo-x[a,b]'", "demo-x[a,b]"), ("uv tool install demo-x", "demo-x"),
    ("uv tool install --python '>=3.10' demo-x", ""), ("pipx install demo-x", "demo-x"),
    ("pip install demo-x\npip install '.[dev]'\npip install -e '.[mcp]'", "demo-x[mcp]"),
    ("pip install -e '.[mcp]'", ""),
    ("pip install 'demo-x[a]'\npip install '.[dev]'", "demo-x[a]"),
    ("pip install demo-x==1.0", ""), ("pip install -e .", ""),
    ("echo demo-x", ""), ("pip install git+https://github.com/o/demo-x", "")])
def test_how_a_readme_installs_it(script: str, spec: str) -> None:
    assert installed_as({"demo-x"}, [script]) == spec


def test_what_an_app_may_not_get_from_pypi() -> None:
    def found(settings: dict[str, object], more: str = "") -> int:
        return len(_found(f"{MCP}```json\n{json.dumps(settings)}\n```\n{more}"))
    module: dict[str, object] = {"command": "python", "args": ["-m", "demo_x.srv"]}
    uvx: dict[str, object] = {"command": "uvx", "args": ["demo-x"]}
    path: dict[str, object] = {"command": "/path/to/demo-x/.venv/bin/demo-srv"}
    clone = "\n```sh\ngit clone https://github.com/o/demo-x\nuv sync\n```\n"
    assert (found(module), found(uvx), found(path)) == (1, 1, 1)
    # A clone has the versions of its lock file, or a fix that isn't released.
    assert (found(module, clone), found(uvx, clone), found(path, clone)) == (1, 1, 0)
    for line in ("pip install .", "pip install '.[mcp]'", "pip3 install -e .", "uv pip install ./"):
        assert found(path, f"\n`{line}`") == 0, line
    assert found(path, "\n`pip install demo-x`, then restart.") == 1
    assert (found({**module, "cwd": "/path/to/demo-x"}), found({**uvx, "cwd": "/tmp"})) == (0, 1)
    assert found({**module, "env": {"PYTHONPATH": "/path/to/demo-x/src"}}) == 0
    assert found({**uvx, "env": {"UV_INDEX_URL": "https://example.com/simple"}}) == 0


def test_a_long_readme_is_read_fast() -> None:
    with cpu_limit(1):
        assert _found(MCP + '```json\n' + '\\"' * 9_000 + '\n```\n' + "pip install " * 20_000) == []


def test_whether_a_step_has_run_it() -> None:
    it = AppStart(1, "demo-x", "demo-x", "")
    assert it.ran_in(["uvx demo-x"]) and it.ran_in(["cd x\ndemo-x"]) and it.ran_in(["uv run demo-x &"])
    assert not it.ran_in(["demo-x --help", "which demo-x", "pip install demo-x", "claude mcp add demo-x"])
    assert AppStart(1, "demo-x", "", "demo_x.srv").ran_in(["python -m demo_x.srv"])


_LIB = """
import os
class Server:
    def run(self, transport): pass
def launch(): pass
class Client:
    def login(self): self.session = 1
class Settings:
    def __getattr__(self, name): raise AttributeError(f"'Settings' object has no attribute '{name}'")
"""


@pytest.fixture
def tried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for name in ("demo_x", "lib_y"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "__init__.py").touch()
        info = tmp_path / f"{name}-1.0.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name.replace('_', '-')}\nVersion: 1.0\n")
        (info / "top_level.txt").write_text(f"{name}\n")
    (tmp_path / "lib_y" / "server.py").write_text(_LIB)
    (tmp_path / "demo_x-1.0.dist-info" / "entry_points.txt").write_text(
        "[console_scripts]\ndemo-srv = demo_x.srv:main\n")
    monkeypatch.setattr(usage, "_START_SCRIPT", usage._START_SCRIPT.replace(
        "alarm(20)", "alarm(3)").replace("[], 5)", "[], .2)"))
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)

    def tried(code: str, program: str = "demo-srv", *args: str, by_uvx: bool = False) -> list[Start]:
        lines = "\n".join(f"    {line}" for line in code.split("\n"))
        (tmp_path / "demo_x" / "srv.py").write_text(
            f"import asyncio, os, sys\nfrom lib_y.server import *\nimport lib_y.server\n"
            f"def main():\n{lines}\n"
            "if __name__ == '__main__': main()\n")
        it = AppStart(1, "demo-x", program, "" if program else "demo_x.srv", args, (("KEY", "k"),), by_uvx)
        return read_starts(subprocess.run(["bash", "-c", start_command({"demo-x"}, [], [], it)], text=True,
                                          capture_output=True, check=False).stdout)
    return tried


def test_what_another_package_lacks_when_it_starts(tried) -> None:
    for program in ("demo-srv", ""):
        for code, error, says in (
                ("Server().list_tools()", "AttributeError: 'Server' object has no attribute 'list_tools'",
                 "`Server.list_tools`"),
                ("Server().run(1, stateless=True)", "TypeError: Server.run() got an unexpected keyword "
                 "argument 'stateless'", "`Server.run(stateless=...)`"),
                ("launch(fast=1)", "TypeError: launch() got an unexpected keyword argument 'fast'",
                 "`launch(fast=...)`"),
                ("print('x'); lib_y.server.gone()",
                 "AttributeError: module 'lib_y.server' has no attribute 'gone'",
                 "`lib_y.server.gone`"),
                ("raise ExceptionGroup('x', [ExceptionGroup('y', [ImportError(\"cannot import name 'a' from "
                 "'lib_y.server'\", name='lib_y.server')])])",
                 "ImportError: cannot import name 'a' from 'lib_y.server'", "`lib_y.server.a`")):
            assert tried(code, program) == [
                Start(program, "demo_x.srv", error, "lib_y", "lib-y", "1.0")], code
            [start] = tried(code, program)
            assert cant_start(start, "", {"demo-x"}) and not cant_start(start, "lib-y<2", {"demo-x"})
            assert why_not(start) == (f"`{program or 'demo_x.srv'}` needs {says}, which the installed "
                                      "lib-y 1.0 doesn't have")


@pytest.mark.parametrize("code", [
    # The app's question, its settings and its arguments are there.
    "import json\nassert json.loads(sys.stdin.readline())['method'] == 'initialize'\n"
    "assert (sys.argv[1:], os.environ['KEY']) == (['--stdio'], 'k')",
    "sys.exit(1)", "raise ValueError('no key')", "None.x", "Settings().api_key", "main(1)",
    "class Mine: pass\nMine().gone", "def mine(): pass\nmine(x=1)", "raise TypeError('odd')",
    "raise ExceptionGroup('x', [ValueError(), AttributeError()])",
    # Only without a key, or a network.
    "try: raise OSError('no key')\nexcept OSError as e: lib_y.server.gone(e)",
    "if len(sys.argv) > 9: Client().login()\nClient().session",
    "it = Server()\nif len(sys.argv) > 9: it.db = 1\nit.db",
    # It has answered, and only stopping it goes wrong.
    "import json\nit = json.loads(sys.stdin.readline())\n"
    "print(json.dumps({'jsonrpc': '2.0', 'id': it['id'], 'result': {}}), flush=True)\n"
    "sys.stdin.read()\nServer().close()",
    "import threading, time\nthreading.Thread(target=time.sleep, args=(600,)).start()"])
def test_what_may_be_for_the_reader_to_mend(code: str, tried) -> None:
    assert [s for s in tried(code, "demo-srv", "--stdio") if cant_start(s, "", {"demo-x"})] == []


def test_a_server_that_fails_while_it_still_reads(tried) -> None:
    assert tried("import threading\nt = threading.Thread(target=sys.stdin.read)\nt.start()\n"
                 "try: Server().gone()\nfinally: t.join()")


def test_what_uvx_finds_elsewhere(tried) -> None:
    assert tried("pass", "sh", by_uvx=True) == []  # on the PATH
    assert tried("pass", "PyTest", by_uvx=True) == []  # there as `pytest`, on macOS and Windows


def test_a_program_that_uvx_does_not_find(tried) -> None:
    [start] = tried("pass", "demo-x", by_uvx=True)
    assert start == Start("demo-x", "", "uvx: no program `demo-x` in its package", others="demo-srv")
    assert cant_start(start, "", {"demo-x"}) and why_not(start) == (
        "uvx finds no program `demo-x` in its package, only `demo-srv`")
    assert why_not(Start("a", "", "", others="")) == "uvx finds no program `a` in its package, which has none"
    assert tried("pass", "demo-x") == []


def test_a_part_of_its_own_that_the_release_lacks(tried) -> None:
    [start] = tried("import demo_x.schema")
    assert cant_start(start, "", {"demo-x"}, alone=True) and not cant_start(start, "", {"demo-x"})
    assert not cant_start(start, "Its `--provider schema` stands for yours.", {"demo-x"}, alone=True)
    [start] = tried("import demo_x.settings")  # the reader's to write
    assert not cant_start(start, "", {"demo-x"}, alone=True)
    # Whoever writes tests has it, but not whoever starts a program.
    lacks = "ModuleNotFoundError: No module named 'hypothesis'"
    assert cant_start(Start("demo-x", "demo_x", lacks), "", {"demo-x"})
    assert not cant_start(Start("", "demo_x.testing", lacks), "", {"demo-x"})


@pytest.mark.parametrize(("code", "args", "says"), [
    ("import argparse\np = argparse.ArgumentParser()\np.add_argument('--key')\np.parse_args()",
     ("--fast", "x"),
     "has no option `--fast`"),
    ("import argparse\np = argparse.ArgumentParser()\np.add_argument('--key', required=True)\np.parse_args()",
     (), ""),  # it may come from a variable
    ("print(\"Error: No such command 'serve'.\", file=sys.stderr)\nsys.exit(2)", ("serve",),
     "has no command `serve`"),
    ("print('Error: no key', file=sys.stderr)\nsys.exit(2)", ("serve",), ""),
    ("print(\"Error: No such command 'other'.\", file=sys.stderr)\nsys.exit(2)", ("serve",), ""),
])
def test_a_program_that_refuses_what_the_app_gives_it(
        code: str, args: tuple[str, ...], says: str, tried) -> None:
    found = tried(code, "demo-srv", *args)
    assert [why_not(s) for s in found if cant_start(s, "", {"demo-x"}, alone=True)] == (
        [f"`demo-srv` ends at once: it {says}"] if says else [])
