"""refused.py and parsers.py: the lines that the project's own program doesn't take, asked of its parser."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.timing import cpu_limit
from unrot.parser import inline_code, parse
from unrot.refused import (Call, Refusal, ask_command, calls, has_module, inline_calls, may_bring_more,
                           may_know_better, not_there, only_gets, read_refusals, shorthand)

# argparse is Python's own. Of click, only what is asked here, in the same words.
_CLICK = '''
class NoSuchOption(Exception):
    def __init__(self, option_name): self.option_name = option_name
class Context:
    ignore_unknown_options = False
    def __init__(self, command, info_name=None, parent=None): self.command, self.parent = command, parent
    def find_root(self): return self.parent.find_root() if self.parent else self
class Parser:
    def __init__(self, options): self.options = options
    def parse_args(self, args):
        while args and args[0].startswith("--"):
            if args[0] not in self.options: raise NoSuchOption(args[0])
            del args[:2]
        return {}, args, []
class Command:
    context_class, context_settings = Context, {}
    def __init__(self, *options, **commands): self.options, self.commands = options, commands
    def make_parser(self, context): return Parser(self.options)
    def make_context(self): return self
    def main(self, args=None, prog_name=None, standalone_mode=True):
        self.make_context() and open("ran", "w").close()
    def __call__(self): return self.main()
class Group(Command):
    def get_command(self, context, name): return self.commands.get(name)
    def list_commands(self, context): return [*self.commands]
    def resolve_command(self, context, args):
        name = args[0].replace("_", "-")
        if name not in self.commands: raise ValueError(f"No such command {name!r}")
        return name, self.commands[name], args[1:]
'''
_DEMO = '''
import argparse, socket, sys
from click.core import Command, Group
sys.modules["demo_x.gone"] = sys.modules["click.gone"] = None
def main():
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True)
    run = commands.add_parser("run")
    run.add_argument("file", type=argparse.FileType())
    run.add_argument("--key", required=True, type=int)
    if sys.platform == "none": commands.add_parser("tray")
    parser.parse_args()
    open(__file__ + ".ran", "w").close()
app = Group("--all", infra=Group(up=Command("--gpu")), go=Command(), **{"a-b": Command()})
class Own(Group):
    def get_command(self, context, name): return None
own = Own()
def rich():
    from rich_click.rich_group import RichGroup
    RichGroup(go=Command())()
class Mine(Group):
    def main(self, args=None): self.make_context() and open("ran", "w").close()
mine = Mine()
if "no_such" in sys.modules:
    @app.command()
    def log_in(): pass
def online():
    socket.create_connection(("127.0.0.1", 9))
    main()
def catches():
    try: main()
    except BaseException: open("ran", "w").close()
class Tells(argparse.ArgumentParser):
    def error(self, message): raise ValueError(message)
def fallback(parser=Tells):
    parser = parser()
    parser.add_subparsers().add_parser("run")
    try: parser.parse_args()
    except (ValueError, argparse.ArgumentError): open("ran", "w").close()
def returns(): fallback(lambda: argparse.ArgumentParser(exit_on_error=False))
def inside():
    app.main(standalone_mode=False)
def by_hand():
    open("ran", "w").close()
    main()
def others():
    import fire, os
    os.mkdir("ran")
def deaf():
    import signal, time
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGALRM, signal.SIG_IGN)
    time.sleep(60)
def wide():
    Group(**{f"c{n}": Command() for n in range(10)}).main()
def alias():
    import sys
    sys.argv[1:] = ["no", "such"]
    main()
'''


@pytest.fixture
def asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "bin").mkdir()
    (tmp_path / "click").mkdir()
    (tmp_path / "click/__init__.py").touch()
    (tmp_path / "click/core.py").write_text(_CLICK)
    (tmp_path / "rich_click").mkdir()
    (tmp_path / "rich_click/__init__.py").write_text("from rich_click.rich_group import RichGroup\n")
    (tmp_path / "rich_click/rich_group.py").write_text(
        "from click.core import Group\nclass RichGroup(Group):\n"
        "    def main(self, args=None): open('ran', 'w').close()\n")
    (tmp_path / "fire.py").touch()
    (tmp_path / "demo_x.py").write_text(_DEMO)
    (tmp_path / "plain_x.py").write_text("def main(): open(__file__ + '.ran', 'w').close()\n")
    info = tmp_path / "demo_x-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: demo-x\nVersion: 1.0\n")
    programs = {"demo": "demo_x:main", "app": "demo_x:app", "own": "demo_x:own", "rich": "demo_x:rich",
                "mine": "demo_x:mine", "online": "demo_x:online", "alias": "demo_x:alias",
                "wide": "demo_x:wide",
                "others": "demo_x:others", "deaf": "demo_x:deaf",
                "catches": "demo_x:catches", "fallback": "demo_x:fallback",
                "returns": "demo_x:returns", "inside": "demo_x:inside",
                "by-hand": "demo_x:by_hand", "plain": "plain_x:main", "lost": "no_such:main"}
    (info / "entry_points.txt").write_text(
        "[console_scripts]\n" + "".join(f"{name} = {at}\n" for name, at in programs.items()))
    for name in programs:
        (tmp_path / "bin" / name).write_text(f"#!{sys.executable}\n")
        (tmp_path / "bin" / name).chmod(0o755)

    def ask(script: str) -> list[tuple[int, str, str, str]]:
        found = calls(parse(f"```sh\n{script}\n```\n")[0], programs)
        env = {**os.environ, "PATH": f"{tmp_path}/bin:{os.environ['PATH']}", "PYTHONPATH": str(tmp_path)}
        out = subprocess.run(["bash", "-c", ask_command(found)], env=env, cwd=tmp_path, check=False,
                             capture_output=True, text=True).stdout
        assert not [*tmp_path.glob("*.ran"), *tmp_path.glob("ran")]  # only asked
        return [(r.call.line - 1, r.kind, r.word, r.has) for r in read_refusals(out, found)]

    return ask


def test_what_a_programs_parser_does_not_know(asked) -> None:
    # Neither a missing file, a missing option nor a wrong value.
    assert asked("demo run no-such.txt\ndemo run x.txt --key abc") == []
    assert asked("demo run x.txt --key 1 --fast\ndemo stop\ndemo run x.txt -z=1") == [
        (1, "option", "--fast", ""), (2, "command", "stop", "run"), (3, "option", "-z", "")]
    assert asked("app go x.txt\napp --all 1 infra up --gpu auto\napp a_b\napp") == []
    assert asked("app deploy --gpu auto\napp infra down\napp infra up --fast\nuv run app gone") == [
        (1, "command", "deploy", "infra, go, a-b"), (2, "command", "down", "up"), (3, "option", "--fast", ""),
        (4, "command", "gone", "infra, go, a-b")]
    # The library's own subclass, which the program loads only when it starts.
    assert asked("rich go\nrich stop") == [(2, "command", "stop", "go")]
    assert asked("catches stop\ncatches run x") == [(1, "command", "stop", "run")]
    assert asked("wide stop") == [(1, "command", "stop", "c0, c1, c2, c3, c4, c5, c6, c7 and 2 more")]
    # It has these elsewhere, or with another package.
    assert asked("demo tray\napp log-in\napp up") == [(3, "command", "up", "infra, go, a-b")]


def test_which_programs_are_not_asked(asked) -> None:
    # Its commands may come from the reader's settings, it talks to others before it reads its words, it puts
    # others in their place, it writes a file, it has no parser or another kind too, or it can't start.
    # One with a `main` of its own stops there.
    assert asked("own x\nmine x\nonline stop\nalias stop\nby-hand stop\nplain stop\nlost stop\n"
                 "others stop") == []


def test_a_program_that_copes_with_an_unknown_command(asked) -> None:
    # `demo hello` may be short for `demo run hello` there, but it knows an option or not.
    assert asked("fallback hello\nreturns hello\ninside hello") == []
    assert asked("inside --fast go") == [(1, "option", "--fast", "")]


def test_a_program_that_no_signal_ends_is_killed(asked, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("unrot.refused.TIMEOUT", 4)
    assert asked("deaf stop") == []  # and comes back


@pytest.mark.parametrize("line", [
    "demo <command>", "demo COMMAND", "demo command", "demo my-task", "demo ./x", "demo add [--fast]",
    "demo add ... --fast", "demo run|stop", "other stop", "DEMO_BETA=1 demo stop",
    "demo task1", "demo mytask", "demo --option x", "demo --your-key x"])
def test_a_blank_is_not_the_readmes_word(line: str) -> None:
    said = "\n".join(f"unrot-refused\t0\t{kind}\t{word}\tx" for word in line.split()[1:]
                     for kind in ("command", "option"))
    assert read_refusals(said, calls(parse(f"```sh\n{line}\n```\n")[0], {"demo"})) == []


def test_the_lines_of_a_block_that_start_a_program() -> None:
    block = parse("```console\n$ cd x && demo a '[1]' | wc\ndemo b\n$ demo c\n```\n")[0]
    assert calls(block, {"demo"}) == [Call(2, "demo", ("a", "[1]")), Call(4, "demo", ("c",))]
    assert calls(block, {"demo"}, 3) == [Call(4, "demo", ("c",))]


@pytest.mark.parametrize(("readme", "knows"), [
    ("```sh\ndemo gone\n```\n", False),
    ("## Coming soon\n\n```sh\ndemo gone\n```\n", True),
    ("A typo gives an error:\n\n```sh\ndemo gone  # wrong\n```\n", True),
    ("```sh\ndemo gone\n```\n\nIt needs `pip install 'demo[more]'`.\n", True),
    ("```sh\ndemo gone\n```\n\nIt needs the `more` extra.\n", True),
    ("```sh\ndemo gone\n```\n\nOr `uv sync --extra more`.\n", True),
    ("```sh\ndemo gone\n```\n\nIt is in demo-gone, on PyPI.\n", True),
    ("With the web plugin installed:\n\n```sh\ndemo gone\n```\n", True),
    ("```sh\ndemo gone\n```\n\n```python\n@task\ndef gone(c): ...\n```\n", True),
    ("```sh\ndemo gone\n```\n\n```toml\n[tasks.gone]\nrun = 'x'\n```\n", True),
    ("```sh\ndemo gone\n```\n\n```yaml\ntasks:\n  - name: gone\n```\n", True),
    ("New in 1.2:\n\n```sh\ndemo gone\n```\n", True),
    ("Your own commands work too:\n\n```sh\ndemo gone\n```\n", True),
    ("```sh\ndemo gone\n```\n\nSave this as `commands/gone.py`.\n", True),
    ("```sh\ndemo gone\n```\n\nTo test it, `pip install -e '.[dev]'`.\n", False),
    ("```sh\ndemo gone\n```\n\n```python\ngone = demo.all('gone')\n```\n", False),
    ("```sh\ndemo gone\n```\n\n```toml\n[aliases]\ngone = 'go -x'\n```\n", True)])
def test_whether_the_readme_says_why_it_is_not_there(readme: str, knows: bool) -> None:
    blocks = parse(readme)
    call = next(c for b in blocks for c in calls(b, {"demo"}))
    refusal = Refusal(call, "command", "gone", "go")
    assert may_know_better(refusal, readme, blocks, {"demo"}, ["pip install demo"]) is knows


@pytest.mark.parametrize("text", ["\n" * 200_000, "- " * 100_000, "[" * 200_000, "|\n" * 100_000,
                                  "`-`--" * 40_000])
def test_a_long_readme_is_searched_fast(text: str) -> None:
    readme = f"```sh\ndemo gone\n```\n\n{text}"
    refusal = Refusal(Call(2, "demo", ("gone",)), "command", "gone", "go")
    with cpu_limit(2):
        may_know_better(refusal, f"{readme}\ndemo[more]", [], {"demo"}, [text])


def test_a_paragraph_with_many_commands_is_read_fast() -> None:
    codes = inline_code(" and ".join(f"`demo go{n}`" for n in range(2000)))
    with cpu_limit(1):
        assert len(inline_calls(codes, {"demo"})) == 2000


@pytest.mark.parametrize(("line", "only"), [
    ("pip install demo-x==VERSION", True), ("pip install git+https://github.com/o/Demo_X.git@<tag>", True),
    ("uv pip install -e '.[dev]'", True), ("uv sync", True), ("pip install demo-x demo-x-more", False),
    ("pip install -r x.txt", False), ("npm install demo-x", False),
    ("uv tool upgrade demo-x  # or pipx upgrade demo-x", True),
    ("pipx install --python python3.13 demo-x", True),
    ("pip install --extra-index-url https://<host>/simple demo-x", True), ("pip install -U pip uv", True),
    ("pip install demo-x --with more", False), ("uv tool install demo-x --with demo-more", False)])
def test_what_installs_only_the_project_itself(line: str, only: bool) -> None:
    assert only_gets(line, {"demo-x"}) is only


@pytest.mark.parametrize(("line", "may"), [
    ("npm ci", False), ("sudo apt-get install -y jq", False), ("which uv || brew install uv", False),
    ("git clone https://github.com/o/demo-x && pip install -U ./demo-x", False), ("demo-x run", False),
    ("pip install demo-x && pip install demo-x-more", True), ("pip install torch", True),
    ("conda env create -f environment.yml", True), ("uv add demo-more", True), ("make install", True),
    ("git clone https://github.com/o/more && cd more && pip install -e .", True),
    ("cd plugins/extra && uv sync", True), ("cd demo-x && pip install -e '.[all]'", False),
    ("sudo apt install python3-demo-more", True), ("cd web && npm ci", False)])
def test_what_may_bring_commands_to_the_project(line: str, may: bool) -> None:
    assert may_bring_more(line, {"demo-x"}) is may


@pytest.mark.parametrize(("text", "words"), [
    ("Run `demo pull x`.", ("pull", "x")), ("Run `$ demo pull [--all]`.", ("pull",)),
    ("Run `uv run demo pull <x>`.", ("pull", "<x>")), ("Run `demo set|get x`, `demo pull {a}`.", ("pull",)),
    ("Run `demo run|stop`.", None), ("Run `demo <x>`.", None), ("Run `demo --all`.", None),
    ("Run `demo`.", None), ("Run `other pull`.", None), ("Run `demo a && demo b`.", None),
    ("Run `KEY=1 demo pull`.", None), ("`demo pull` was removed.", None), ("Soon: `demo pull`.", None),
    ("With the web plugin, `demo pull`.", None), ("`demo.pull x`", None),
    ("## Roadmap\n`demo pull`", None), ("## Demo 0.4\n### Fixed\n`demo pull`", None),
    ("Seit 0.4 hei\u00dft `demo pull` nun `demo get`.", None),
    ("Run `demo pull --below 0.5`.", ("pull", "--below", "0.5")),
    ("Replacing `x/demo` with `demo pull`.", None), ("`demo pull` is now `demo get`.", None),
    ("There's no `demo pull`.", None), ("Run `demo get`, not `demo pull`.", None),
    ("`demo pull` isn't there.", None), ("`demo pull` isn't implemented.", None),
    ("`demo pull` will be next.", None), ("Run `demo pull` to start.", ("pull",))])
def test_what_a_sentence_has_a_program_do(text: str, words: tuple[str, ...] | None) -> None:
    found = inline_calls(inline_code(f"# Demo\n\n{text}\n"), {"demo"})
    assert [c for c in found if c.args[0] != "get"] == ([Call(3, "demo", words)] if words else [])


@pytest.mark.parametrize(("text", "knows"), [
    ("Planned:\n\n- `demo go`\n- `demo gone`", True), ("Commands:\n\n- `demo go`\n- `demo gone`", False),
    ("From the web\nplugin:\n\n| | |\n|---|---|\n| `demo gone` | x |", True),
    ("# Status\n\nIt has two milestones.\n\nTests:\n\n| | |\n|---|---|\n| `demo gone` | M2 |", True),
    ("# Planned\n\nx\n\n# Use\n\n- `demo gone`", False),
    ("1. Planned:\n   `demo gone`", True),
    ("Planned: `demo go`.\n\nRun `demo gone`.", False), ("- `demo gone`", False)])
def test_what_the_text_above_a_list_says(text: str, knows: bool) -> None:
    line = text.split("`demo gone")[0].count("\n") + 1
    refusal = Refusal(Call(line, "demo", ("gone",)), "command", "gone", "go")
    assert may_know_better(refusal, text, [], {"demo"}, []) is knows


def test_the_notes_on_commands_that_are_not_there() -> None:
    lost = [Refusal(Call(n, "demo", ("gone",)), "command", "gone", "go, run") for n in (3, 9)]
    more = Refusal(Call(5, "demo", ("old",)), "command", "old", "")
    assert not_there([*lost, more]) == [
        "lines 3, 9: the installed `demo` has no command `gone`, only go, run",
        "line 5: the installed `demo` has no command `old`"]
    # The command of a command, and only so many.
    down = Refusal(Call(3, "demo", ("db", "down", "x")), "command", "down", "up")
    assert not_there([down, down]) == ["line 3: the installed `demo db` has no command `down`, only up"]
    many = [Refusal(Call(n, "demo", (f"x{n}",)), "command", f"x{n}", "") for n in range(8)]
    assert len(said := not_there(many)) == 5 and said[4].endswith("`x4` (and 3 more like these)")


@pytest.mark.parametrize(("line", "parts", "stand_for_it"), [
    ("app infra/go --all", ["infra", "go"], True), ("uv run app go/a-b", ["go", "a-b"], True),
    ("cd x && app infra up/down", ["up", "down"], False), ("app src/go", ["src", "go"], False),
    ("app jane/infra", ["jane", "infra"], False)])
def test_a_word_for_several_commands(asked, line: str, parts: list[str], stand_for_it: bool) -> None:
    word = "/".join(parts)
    these = shorthand(line, f"Error: No such command '{word}'.", 1)
    assert [c.args[-1] for c in these] == [*parts, "-".join(parts)]
    refused = [n for n, *_ in asked("\n".join(" ".join((c.program, *c.args)) for c in these))]
    assert (refused == [len(these)]) == stand_for_it
    assert shorthand(line, "Error: No such command 'x'.", 1) == []


def test_a_path_or_an_address_is_no_word_for_several_commands() -> None:
    for word in ("src/app.py", "./go/infra", "/go/infra", "go/", "https://x.dev/go/infra", "Jane/go", "go",
                 "command/task"):
        assert shorthand(f"app {word}", f"Error: No such command '{word}'.", 1) == []


def test_modules_that_are_started_by_python() -> None:
    def found(line: str) -> list[Call]:
        return calls(parse(f"```sh\n{line}\n```\n")[0], {"demo"}, own={"demo-x"})
    for line in ("docker compose exec web python -m demo_x.srv", "cd src && python -m demo_x.srv",
                 "export PYTHONPATH=.\npython -m demo_x.srv"):
        assert found(line) == [], line
    assert found("KEY=x python3 -m demo_x.srv --fast") == [
        Call(2, "python -m demo_x.srv", ())]
    assert found("uv run python -m demo_x --fast") == [Call(2, "python -m demo_x", ("--fast",))]
    assert found("python -m http.server") == []


@pytest.mark.parametrize(("line", "said"), [
    ("python -m demo_y.gone", [("module", "demo_y.gone")]), ("python -m demo_y.gone.more", [
        ("module", "demo_y.gone.more")]),
    ("python -m demo_y.srv --fast", [("option", "--fast")]), ("python -m demo_y.srv --key 1", []),
    ("python -m demo_y.odd --fast", []), ("python -m demo_y", []),  # the folder has it
    ("python -m demo_y.mine", []), ("python -m demo_z.gone", []),
])
def test_a_module_that_is_started(tmp_path: Path, line: str, said: list[tuple[str, str]]) -> None:
    package = tmp_path / "site-packages" / "demo_y"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "odd.py").write_text("import no_such\n")
    (package / "srv.py").write_text(
        "import argparse\nif __name__ == '__main__':\n    parser = argparse.ArgumentParser()\n"
        "    parser.add_argument('--key')\n    parser.parse_args()\n    open('ran', 'w').close()\n")
    here = tmp_path / "here"
    (here / "demo_y").mkdir(parents=True)
    (here / "demo_y" / "mine.py").touch()
    bin = tmp_path / "bin"
    bin.mkdir()
    (bin / "python").symlink_to(sys.executable)
    found = calls(parse(f"```sh\n{line}\n```\n")[0], set(), own={"demo-y", "demo-z"})
    out = subprocess.run(
        ["bash", "-c", ask_command(found)], cwd=here, check=False, capture_output=True, text=True,
        env={**os.environ, "PATH": f"{bin}:{os.environ['PATH']}", "PYTHONPATH": str(package.parent)}).stdout
    assert [(r.kind, r.word) for r in read_refusals(out, found)] == said
    assert not [*tmp_path.rglob("ran")]


def test_what_a_refusal_says() -> None:
    call = Call(3, "demo", ("go", "x", "y"))
    assert Refusal(call, "command", "x", "").says() == "`demo go` has no command `x`"
    assert Refusal(Call(3, "python -m demo.x", ()), "module", "demo.x", "").says() == (
        "the installed package has no module `demo.x` to run")


@pytest.mark.parametrize(("readme", "knows"), [
    ("`python -m demo.srv`, `demo/other/srv/README.md`", False), ("`demo-srv` comes with it", True),
    ("See `demo.srv`.", True), ("Your own `srv.py`", True), ("my-demo-srv", False)])
def test_a_module_that_the_reader_may_have(readme: str, knows: bool) -> None:
    refusal = Refusal(Call(9, "python -m demo.srv", ()), "module", "demo.srv", "")
    assert may_know_better(refusal, readme, [], {"demo"}, []) is knows


def test_a_package_that_lacks_something_or_lies_elsewhere(tmp_path: Path) -> None:
    for at, name in ((tmp_path / "site-packages", "demo_a"), (tmp_path / "src", "demo_b")):
        (at / name).mkdir(parents=True)
        (at / name / "__init__.py").write_text("import no_such\n" if name == "demo_a" else "")
    bin = tmp_path / "bin"
    bin.mkdir()
    (bin / "python").symlink_to(sys.executable)
    (tmp_path / "here").mkdir()
    asked = [Call(1, "python -m demo_a.gone", ()), Call(2, "python -m demo_b.gone", ())]
    out = subprocess.run(
        ["bash", "-c", ask_command(asked)], cwd=tmp_path / "here", check=False, capture_output=True,
        text=True, env={**os.environ, "PATH": f"{bin}:{os.environ['PATH']}",
             "PYTHONPATH": f"{tmp_path / 'site-packages'}:{tmp_path / 'src'}"}).stdout
    assert read_refusals(out, asked) == []


def test_a_module_that_only_the_project_has(tmp_path: Path) -> None:
    (tmp_path / "backend" / "demo" / "jobs").mkdir(parents=True)
    (tmp_path / "backend" / "demo" / "seed.py").touch()
    (tmp_path / "demo" / "more" / "gone").mkdir(parents=True)
    for module, there in (("demo.seed", True), ("demo.jobs", True), ("demo.gone", False),
                          ("demo.see", False)):
        assert has_module(tmp_path, Call(3, f"python -m {module}", ())) is there, module
