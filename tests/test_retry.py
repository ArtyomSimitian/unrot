"""Running a step again from the command that failed."""

from collections.abc import Collection
from dataclasses import replace
from typing import Any

import pytest

from tests.timing import cpu_limit
from unrot import report
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.published import Published
from unrot.refused import Call, Refusal
from unrot.retry import Budget, Ran, _failed_later, _looked_up, run_step
from unrot.runner import BlockResult
from unrot.usage import Extras


class FakeShell:
    """Gives each run the next of `results`, and installs whatever it's asked."""

    script = "read -p 'Go on? ' x\n"  # what is in install.sh

    def __init__(self, *results: BlockResult) -> None:
        self.results = list(results)
        self.ran: list[str] = []
        self.supplied: list[str] = []
        self.stopped: list[str] = []
        self.asked: list[str] = []

    def run(self, text: str, timeout: float, install_timeout: float | None) -> BlockResult:
        self.ran.append(text)
        return self.results.pop(0)

    def supply(self, tool: str) -> bool:
        self.supplied.append(tool)
        return True

    def reach(self, tool: str) -> bool:
        return tool == "demo"

    startup: dict[str, str] = {}  # what only a new terminal has, and the file that says so

    def begin_step(self) -> None: ...

    def open_terminal_for(self, tool: str) -> str | None:
        return self.startup.get(tool)

    in_venv: frozenset[str] = frozenset()  # the programs and modules in uv's `.venv`

    def enter_venv_with(self, program: str = "", module: str = "") -> bool:
        return (program or module) in self.in_venv

    def make_venv(self) -> bool:
        self.ran.append("a venv")
        return True

    def leave_venv(self) -> None: ...

    def stop_server_on(self, told: str) -> bool:
        self.stopped.append(told)
        return True

    def commands_of(self, names: Collection[str]) -> tuple[str, ...]:
        return ()

    def hides(self, url: str) -> bool:
        return url == "https://github.com/jane/private"

    def shows(self, url: str) -> bool:
        return url == "https://github.com/jane/demo"

    def packages_of(self, names: Collection[str]) -> tuple[str, ...]:
        return tuple(names)

    def enter_environment(self) -> None:
        self.ran.append("an environment")

    def conda_python(self) -> int | None:
        return None

    def script_of(self, text: str, at: int | None) -> str:
        return self.script if "install.sh" in (text if at is None else text.split("\n")[at - 1]) else ""

    def answer(self, text: str, failed_line: int, timeout: float, asked: Collection[str] = ()) -> BlockResult:
        self.ran.append(f"answer from {failed_line}")
        return self.results.pop(0)

    on_index: tuple[str, ...] = ()
    is_down = False

    def on_pypi(self, requirement: str) -> tuple[str, ...]:
        self.asked.append(requirement)
        return self.on_index

    def apt_is_down(self) -> bool:
        return self.is_down

    ours = "x86_64"

    def processor_of(self, program: str = "") -> str:
        return {"": self.ours, "./arm": "arm64", "./mine": self.ours, "demo": "x86_64"}.get(program, "")

    def expanded(self, address: str) -> str:
        return address.replace("$(uname -m)", "aarch64").replace("$A", "aarch64").replace("$V", "1.2")

    there = "https://x.dev/demo-x86_64.tgz"

    def is_there(self, address: str) -> bool:
        return address == self.there

    busy = ("https://api.x.dev/me/demo/latest",)

    def turns_away(self, address: str) -> bool:
        return address in self.busy


OK = BlockResult(0, "fine\n", None, 0.1)


def _missing(tool: str, line: int, last: int | None = None) -> BlockResult:
    """bash can't find `tool` in `line`; `last` is where the block ended."""
    error = f"/tmp/unrot/block_1.sh: line {line}: {tool}: command not found\n"
    if last is None:
        return BlockResult(127, error, line, 0.1)
    return BlockResult(1, error, last, 0.1, earlier_error=line)


def _run(script: str, *results: BlockResult, own: Collection[str] = ()) -> tuple[FakeShell, Ran]:
    md = f"# T\n\n```sh\n{script}\n```\n"
    steps = prepare_all(parse(md), md)
    shell = FakeShell(*results)
    return shell, run_step(shell, steps[0], steps, Budget(100, None), md, own)  # type: ignore[arg-type]


@pytest.mark.parametrize(("script", "line", "again"), [
    ("echo a\nuv sync\necho b", 2, "\nuv sync\necho b\n"),
    # The shell already is in the folder, and an option only lasts for one block.
    ("cd app && uv sync", 1, " uv sync\n"),
    ("set -o pipefail\nmake\nuv run x | tee log", 3, "set -o pipefail\n\nuv run x | tee log\n"),
])
def test_only_what_did_not_run_runs_again(script: str, line: int, again: str) -> None:
    shell, ran = _run(script, _missing("uv", line), OK)
    assert shell.ran[1:] == [again] and shell.supplied == ["uv"]
    assert ran.result.ok and len(ran.lacked) == 1 and ran.since == 3 + line


BAD = "a.md:3: bad link\n"


def _run_shown(md: str, *results: BlockResult) -> tuple[FakeShell, Ran]:
    steps = prepare_all(parse(md), md)
    shell = FakeShell(*results)
    return shell, run_step(shell, steps[0], steps, Budget(100, None), md, ())  # type: ignore[arg-type]


def _console(*lines: str) -> str:
    return "\n".join(["```console", *lines, "```", ""])


@pytest.mark.parametrize(("md", "failed", "rest"), [
    (_console("$ lint docs", BAD[:-1]), 1, None),
    (_console("$ lint docs", BAD[:-1]), None, None),
    (_console("$ cd x", "$ lint docs", BAD[:-1], "$ lint more", "fine"), 2, "\n\nlint more\n"),
    # The next command has another `$?` by then.
    (_console("$ lint docs", BAD[:-1], "$ echo $?", "2", "$ ls"), 1, "\necho 2\nls\n"),
    (_console('$ lint docs; echo "exit=$?"', BAD[:-1], "exit=2"), 1, 'echo "exit=2"\n'),
    ("```sh\nlint docs\necho $?  # prints 2\n```\n", 1, "\necho 2  # prints 2\n"),
    ("```sh\nlint docs\necho $?  # => 2\n```\n", 1, "\necho 2  # => 2\n"),
    (_console("$ lint docs", BAD[:-1], "$ echo $?  # 2 if there are problems", "2"), 1,
     "\necho 2  # 2 if there are problems\n"),
    ("```sh\ncd x\nlint docs\n```\n\nOutput:\n\n```\na.md:3: bad link\n```\n", 2, None),
    ("```sh\nlint docs\necho $?\n```\n\nOutput:\n\n```\na.md:3: bad link\n2\n```\n", 1, "\necho 2\n"),
])
def test_a_failure_that_the_readme_shows_is_none(md: str, failed: int | None, rest: str | None) -> None:
    shell, ran = _run_shown(md, BlockResult(2, BAD, failed, 0.1), OK)
    assert shell.ran[1:] == ([] if rest is None else [rest]) and not shell.supplied
    assert ran.result.ok and ran.result.shown_exit == 2 and ran.since == 0
    assert ran.result.output == BAD + ("" if rest is None else OK.output)


@pytest.mark.parametrize(("md", "result"), [
    (_console("$ lint docs", "b.md:3: bad link"), {}),
    # Only what is shown for this very command counts.
    (_console("$ lint docs", BAD[:-1], "$ lint more"), {"failed_line": 2}),
    ("```sh\nlint docs || true\nlint more\n```\n\nOutput:\n\n```\na.md:3: bad link\n```\n",
     {"failed_line": 2}),
    # Installs and builds.
    (_console("$ make lint", BAD[:-1]), {}), (_console("$ cargo build", BAD[:-1]), {}),
    # No program, killed, or bash went on after another error.
    *[(_console("$ lint docs", BAD[:-1]), changed) for changed in (
        {"exit_code": 126}, {"exit_code": 137}, {"exit_code": 139}, {"earlier_error": 1}, {"truncated": True},
        {"out_of_memory": True}, {"shell_exited": True}, {"exit_code": None, "timed_out": True})],
    # Another number, one for each case, or not what the README wants to fail.
    ("```sh\nlint docs\necho $?  # 1\n```\n", {}), (_console("$ lint docs", BAD[:-1], "$ echo $?", "0"), {}),
    ("```sh\nlint docs\necho $?  # 2 if bad, 0 if not\n```\n", {}),
    # What the number means, not what this one prints.
    *[(f"```sh\nlint docs\necho $?  # {said}\n```\n", {}) for said in (
        "2 if there are problems", "2 when a file is bad", "2 means trouble", "2 = bad")],
    *[("```sh\nlint docs\necho $?  # 2\n```\n", {"output": f"{said}\n"}) for said in (
        "python3: can't open file 'lint'", "Traceback (most recent call last):\nKeyError: 1",
        "Error: LINT_API_KEY is not set", "usage: lint [-h] FILE")],
])
def test_a_failure_that_the_readme_does_not_show(md: str, result: dict[str, Any]) -> None:
    fails = replace(BlockResult(2, BAD, 1, 0.1), **result)
    shell, ran = _run_shown(md, fails)
    assert len(shell.ran) == 1 and not ran.result.ok and ran.result.shown_exit is None


def test_a_failure_shown_above_a_line_of_a_later_block() -> None:
    # `pip install demo` runs in place of `brew install demo`, but what is shown below that is of `demo x`.
    md = _console("$ lint docs", BAD[:-1], "$ brew install demo", "$ demo x", "fine") + (
        "\n```sh\npip install demo\n```\n")
    shell, ran = _run_shown(md, BlockResult(2, BAD, 1, 0.1), OK)
    assert shell.ran[1:] == ["\npip install demo\ndemo x\n"] and ran.result.ok


@pytest.mark.parametrize("error", [
    "ModuleNotFoundError: No module named 'demo'", 'npm error Missing script: "biuld"',
    "python3: can't open file '/home/x/run.py': [Errno 2] No such file or directory",
    "demo: error: unrecognized arguments: --sizes", "Error: No such option: --sizes",
    "demo: error: argument cmd: invalid choice: 'x' (choose from 'up', 'down')"])
def test_an_error_that_a_readme_may_show_by_mistake(error: str) -> None:
    fails, md = BlockResult(1, f"{error}\n", 1, 0.1), "## Usage\n\n" + _console("$ demo x", error)
    assert not _run_shown(md, fails)[1].result.ok
    assert not _run_shown(md.replace("Usage", "Suggested usage"), fails)[1].result.ok
    for says in (md.replace("Usage", "Troubleshooting"), f"{md}\nThis error means: install it.\n"):
        assert _run_shown(says, fails)[1].result.ok


@pytest.mark.parametrize("crash", [
    "TypeError: x is undefined\n    at Object.<anonymous> (/home/x/cli.js:12:32)\n\nNode.js v22.14.0",
    "panic: runtime error: index out of range\n\ngoroutine 1 [running]:",
    "thread 'main' panicked at src/main.rs:3:5:\nboom", "Error: bad.json does not exist"])
def test_a_crash_with_the_exit_code_that_the_readme_tells(crash: str) -> None:
    md = "```sh\nlint docs\necho $?  # 1\n```\n"
    assert not _run_shown(md, BlockResult(1, f"{crash}\n", 1, 0.1))[1].result.ok


def test_what_fails_after_a_shown_failure_is_judged_alone() -> None:
    md = _console("$ lint docs", BAD[:-1], "$ uv sync", "$ demo x")
    last = BlockResult(1, "no\n", 3, 0.1)
    shell, ran = _run_shown(md, BlockResult(2, BAD, 1, 0.1), _missing("uv", 2), last)
    assert shell.supplied == ["uv"] and "bad link" not in ran.lacked[0].output
    assert (ran.result.output, ran.result.failed_line, ran.result.shown_exit) == ("no\n", 3, None)
    # A tool or a port that the README shows as missing stays as it is.
    said = "sudo: uv: command not found\n"
    shell, ran = _run_shown(_console("$ sudo uv x", said[:-1]), BlockResult(1, said, 1, 0.1))
    assert ran.result.ok and not shell.supplied
    said = "OSError: [Errno 98] Address already in use\n"
    shell, ran = _run_shown(_console("$ demo x", said[:-1]), BlockResult(1, said, 1, 0.1))
    assert ran.result.ok and not shell.stopped


def test_it_runs_again_from_the_first_command_that_lacked_the_tool() -> None:
    first, last = _missing("uv", 2), _missing("uv", 3)
    both = replace(last, output=first.output + last.output, earlier_error=2)
    env = "uv venv && . .venv/bin/activate\nuv pip install x"
    assert _run(f"cd app\n{env}", both, OK)[0].ran[1:] == [f"\n{env}\n"]
    # What bash ran in between doesn't run twice.
    both = replace(_missing("uv", 4), output=first.output + _missing("uv", 4).output, earlier_error=2)
    assert _run("cd app\nuv venv && . x\nmkdir y\nuv pip install x", both, OK)[0].ran[1:] == [
        "\n\n\nuv pip install x\n"]
    both = replace(last, output=first.output + last.output, earlier_error=2)
    for script in "cd app\nuv venv && . v; mkdir y\nuv sync", "cd app\nuv venv && . v\nmkdir y && uv sync":
        assert "venv" not in _run(script, both, OK)[0].ran[1], script


def test_every_missing_tool_is_found() -> None:
    shell, ran = _run("uv sync\njust build\necho ok", _missing("uv", 1), _missing("just", 2), OK)
    assert shell.supplied == ["uv", "just"] and shell.ran[-1] == "\njust build\necho ok\n"
    assert [r.output.split(": ")[2] for r in ran.lacked] == ["uv", "just"]


def test_what_an_installer_put_there_for_a_new_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "startup", {"uv": ".bashrc", "thing": ".profile"})
    shell, ran = _run("echo a\nthing run", _missing("thing", 2), OK)
    assert shell.ran == ["echo a\nthing run\n", "\nthing run\n"] and ran.since == 5
    assert ran.new_terminal == ("thing", ".profile", 5) and not ran.lacked and ran.result.ok
    assert ran.without_it == _missing("thing", 2)
    # Before unrot installs its own, and also if the README says that it installs it.
    missing = _missing("uv", 2)
    shell, ran = _run("curl -L https://x.dev/uv/install.sh | sh\nuv sync", missing, missing, OK)
    assert ran.new_terminal == ("uv", ".bashrc", 5) and len(shell.ran) == 2 and not shell.supplied


def test_what_uv_put_into_the_projects_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "in_venv", frozenset({"thing", "pytest", "yaml"}))
    shell, ran = _run("echo a\nthing run\necho b", _missing("thing", 2), OK)
    assert shell.ran[1:] == ["\nthing run\necho b\n"] and ran.in_venv == ("thing", 5) and ran.result.ok
    assert ran.without_it == _missing("thing", 2) and not ran.lacked and not shell.supplied

    def python(command: str, module: str) -> tuple[FakeShell, Ran]:
        said = f"ModuleNotFoundError: No module named '{module}'\n"
        return _run(f"cd app && {command}", BlockResult(1, said, 1, 0.1), OK)

    for command, module in ("python -m pytest", "pytest"), ("python3 a.py", "yaml.nodes"):
        shell, ran = python(command, module)
        assert shell.ran[1:] == [f" {command}\n"] and ran.in_venv == (module.split(".")[0], 4), command
    # Another program has a Python of its own, and what isn't in there is missing for everyone.
    for command, module in ("demo run", "yaml"), ("python a.py", "numpy"):
        shell, ran = python(command, module)
        assert len(shell.ran) == 1 and ran.in_venv is None and not ran.result.ok, command


def test_an_installed_project_without_its_program_isnt_looked_for_elsewhere(
        monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "in_venv", frozenset({"my-demo", "thing"}))
    for tool, own, tries in ("my-demo", {"my_demo"}, 1), ("my-demo", (), 2), ("thing", {"my_demo"}, 2):
        shell, _ = _run(f"{tool} run", _missing(tool, 1), OK, own=own)
        assert len(shell.ran) == tries, (tool, own)


NO_VENV = "error: No virtual environment found; run `uv venv` to create an environment, or pass `--system`\n"


def test_uv_pip_wants_a_virtual_environment() -> None:
    shell, ran = _run("cd app && uv pip install x\nx run", _missing("uv", 1), BlockResult(2, NO_VENV, 1, 0.1),
                      OK)
    assert shell.ran[2:] == ["a venv", " uv pip install x\nx run\n"] and ran.in_venv == ("`uv pip`", 4)
    # Only once, and not if something else says so.
    failed = BlockResult(2, NO_VENV, 1, 0.1)
    assert _run("uv pip install -p 3.9 x", failed, failed)[1].result == replace(failed, duration=0.2)
    assert _run("./install.sh --all", failed)[1].in_venv is None
    other = replace(failed, output=NO_VENV.replace("found;", "found for Python 3.9;"))
    assert _run("uv pip install -p 3.9 x", other)[1].in_venv is None


def test_a_virtual_environment_that_is_there_already() -> None:
    there = BlockResult(2, "error: Failed to create virtual environment\n"
                           "  cause: A virtual environment already exists at: .venv\n", 2, 0.1)
    shell, ran = _run("echo a\nuv venv --python 3.13 && . .venv/bin/activate\nuv pip install x", there, OK)
    assert ran.result.ok and ran.in_venv is None and shell.ran[1:] == [
        "\nuv venv --allow-existing --python 3.13 && . .venv/bin/activate\nuv pip install x\n"]
    # The words after it, in a comment too, stay what they are.
    old = replace(there, output=there.output.replace("cause", "Caused by"))
    shell, _ = _run("echo a\n(uv venv)  # makes .venv; then go & on\nuv pip install x", old, OK)
    assert shell.ran[1:] == ["\n(: uv venv)  # makes .venv; then go & on\nuv pip install x\n"]
    assert len(_run("echo a\n./setup.sh", there)[0].ran) == 1


def test_a_tool_that_is_still_missing_is_not_tried_twice() -> None:
    shell, ran = _run("uv sync", _missing("uv", 1), _missing("uv", 1))
    assert shell.supplied == ["uv"] and len(shell.ran) == 2 and not ran.result.ok


def test_a_tool_that_cannot_be_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    # Nothing ran with it installed, so nothing may say so.
    monkeypatch.setattr(FakeShell, "supply", lambda self, tool: self.supplied.append(tool))
    shell, ran = _run("uv sync", _missing("uv", 1), OK)
    assert shell.supplied == ["uv"] and len(shell.ran) == 1 and ran.lacked == [] and not ran.result.ok


@pytest.mark.parametrize(("code", "said", "asked"), [
    (127, "bash: line 1: demo: command not found\n", True),
    (2, "demo: error: unrecognized arguments: --all\n", True),
    (1, "Something went wrong\n", False),
])
def test_the_commands_that_the_package_has(code: int, said: str, asked: bool,
                                           monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "commands_of", lambda self, names: ("demo-cli",))
    _, ran = _run("demo --all", BlockResult(code, said, 1, 0.1))
    assert ran.result.own_commands == (("demo-cli",) if asked else ())


def test_the_commands_of_a_package_from_npm() -> None:
    md = "# T\n\n```sh\nnpm i -g @demo/sdk\n```\n\n```sh\ndm --all\n```\n"
    steps = prepare_all(parse(md), md)
    for code, said, has in ((2, "dm: error: unrecognized arguments: --all\n", ("dm",)), (1, "boom\n", ())):
        shell = FakeShell(BlockResult(code, said, 1, 0.1))
        ran = run_step(shell, steps[1], steps, Budget(100, None), md, set(),  # type: ignore[arg-type]
                       Published(node={"@demo/sdk": {"dm"}}))
        assert ran.result.own_commands == has


DEMO = Extras("1.0", {"cli"}, {"numpy>=2"})
OURS, IN_REPO = replace(DEMO, placed=True), replace(DEMO, placed=True, in_repo=True)


@pytest.mark.parametrize(("script", "package", "installed", "newest", "found"), [
    ("pip install demo[gui]", "demo", None, DEMO, True),
    ("pip install demo[gui]", "demo", OURS, Extras("1.0", {"gui"}, ()), False),
    ("pip install demo[gui]", "demo", None, Extras("2.0", (), ()), False),  # not for this Python, say
    ("pip install .[gui]", "demo", OURS, None, True),
    ("pip install .[gui]", "demo-core", IN_REPO, None, True),
    # Another project's, or one that the README has made; and it may be a dependency's.
    ("pip install .[gui]", "example", OURS, None, False), ("pip install .[gui]", "demo", DEMO, DEMO, False),
    ("pip install .[gui]", "demo", None, DEMO, False),
    ("pip install .[gui]", "demo", replace(OURS, needs={"demo-gui>=1"}), None, False),
    ("pipx install demo[gui]", "", DEMO, DEMO, True), ("pipx install .[gui]", "", OURS, None, True),
    ("pipx install demo[cli]", "", DEMO, DEMO, False), ("pipx install demo[gui]", "", None, DEMO, False),
])
def test_an_extra_that_no_reader_gets(script: str, package: str, installed: Extras | None,
                                      newest: Extras | None, found: bool,
                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "extras_of", lambda self, name: installed, raising=False)
    monkeypatch.setattr(FakeShell, "lacks_extra", lambda self, name, version, extra: (
        newest is not None and newest.version == version and newest.lacks(extra)), raising=False)
    said = f"WARNING: {package} 1.0 does not provide the extra 'gui'" if package else "done!"
    result = _run(script, replace(OK, output=f"{said}\n"), own={"demo"})[1].result
    line = said if package else "demo 1.0 does not provide the extra 'gui' (pipx doesn't say so)"
    assert (result.lacks_extra, result.extra_line) == (found, line if found else None)


@pytest.mark.parametrize(("above", "script", "python", "found"), [
    ("", "pip install .[gui]", {".": {"cli"}, "server": {"web"}}, True),
    # Another project of the repo has it, or the README speaks of its folder.
    ("", "pip install .[gui]", {".": {"cli"}, "server": {"GUI"}}, False),
    ("", "pipx install .[gui]", {".": {"cli"}, "server": {"gui"}}, False),
    ("In `server`, run:", "pip install .[gui]", {"server": ()}, False),
    ("From `server/`:", "pip install -e '.[gui]'", {"apps/server": ()}, False),
    ("Go to [server](./server):", "pip install .[gui]", {"server": ()}, False),
    ("From apps/server/:", "pip install .[gui]", {"apps/server": ()}, False),
    ("### Server", "pip install .[gui]", {"server": ()}, False),
    ("### Server", "cd server\npip install .[gui]", {"server": ()}, True),
    ("### Server", "cd server && pip install .[gui]", {"server": ()}, True),
    ("From source, with a server:", "pip install .[gui]", {".": (), "server": ()}, True),
    ("In `tests`, there are some:", "pip install .[gui]", {".": ()}, True),
    ("In `server`, run:", "pip install demo[gui]", {"server": {"gui"}}, True),
])
def test_an_extra_that_another_folder_may_have(above: str, script: str, python: dict[str, Collection[str]],
                                               found: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "extras_of", lambda self, name: OURS, raising=False)
    monkeypatch.setattr(FakeShell, "lacks_extra", lambda self, *asked: True, raising=False)
    md = f"# x\n\n{above}\n\n```sh\n{script}\n```\n"
    steps = prepare_all(parse(md), md)
    shell = FakeShell(replace(OK, output="WARNING: demo 1.0 does not provide the extra 'gui'\n"))
    ran = run_step(shell, steps[0], steps, Budget(100, None), md, {"demo"},  # type: ignore[arg-type]
                   Published(python=python))
    assert ran.result.lacks_extra is found


def test_the_extra_that_is_missing_among_others(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "lacks_extra", lambda self, *asked: asked[2] == "gui", raising=False)
    said = [f"WARNING: demo 1.0 does not provide the extra '{extra}'" for extra in ("all", "data", "gui")]
    result = _run("pip install demo[all,data,gui]", replace(OK, output="\n".join(said)))[1].result
    assert result.extra_line == said[2]


def test_conda_installs_into_an_environment() -> None:
    shell, ran = _run("conda install x", _missing("conda", 1), OK)
    assert shell.ran == ["an environment", "conda install x\n"] * 2 and ran.result.ok
    shell, _ = _run("conda create -n a\nconda activate a\nconda install x", _missing("conda", 1), OK)
    assert "an environment" not in shell.ran


@pytest.mark.parametrize("has", [True, False])
def test_a_module_that_only_conda_installed(has: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "conda_python", lambda self: 12)
    monkeypatch.setattr(FakeShell, "machine_imports", lambda self, module: False, raising=False)
    monkeypatch.setattr(FakeShell, "conda_imports", lambda self, module: has and module in ("x", "x.y"),
                        raising=False)

    def other(*modules: str) -> bool:
        errors = "\n".join(f"ModuleNotFoundError: No module named '{m}'" for m in modules)
        _, ran = _run("demo", BlockResult(1, errors + "\n", 1, 0.1))
        assert ran.result.python == 12
        return ran.result.other_python
    assert other("x.y") is other("x") is other("gone", "x") is other("x", "tomllib") is has
    # It has x, but not that part of it. The last one is why it failed, and Python's own don't count.
    assert not other("x.gone") and not other("x", "gone") and not other("tomllib")


def test_a_module_that_only_the_machines_python_has(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(FakeShell, "conda_python", lambda self: 12)
    monkeypatch.setattr(FakeShell, "machine_imports", lambda self, module: module == "x", raising=False)
    monkeypatch.setattr(FakeShell, "conda_imports", lambda self, module: False, raising=False)
    for module, other in (("x", True), ("gone", False)):
        _, ran = _run("demo", BlockResult(1, f"ModuleNotFoundError: No module named '{module}'\n", 1, 0.1))
        assert ran.result.other_python is other


def test_nothing_runs_twice() -> None:
    # bash went on after `uv sync && ...`, and only the last command decided.
    shell, ran = _run("uv sync && echo a\necho b >> log\nfalse", _missing("uv", 1, last=3))
    assert shell.supplied == [] and len(shell.ran) == 1 and ran.lacked == []


def test_a_question_after_a_missing_tool() -> None:
    asks = BlockResult(1, "Proceed? [y/N] \nAborted!\n", 1, 0.1)
    shell, ran = _run("uv run setup", _missing("uv", 1), asks, OK)
    assert shell.ran[-1] == "answer from 1" and ran.result.ok


MENU = "? Language: \u203a - Use arrow-keys. Return to submit.\n\u276f   en\n    ja\n"


@pytest.mark.parametrize("output", ["Proceed? [Y/n] ", MENU])
@pytest.mark.parametrize("script", ["demo setup", "yes | demo setup", "demo setup\nmkdir x"])
def test_a_command_that_exits_0_at_its_question_runs_only_once(script: str, output: str) -> None:
    # It may have taken the default already, or made half of it: a second time could undo that.
    shell, ran = _run(script, BlockResult(0, output, None, 0.1))
    assert len(shell.ran) == 1 and not ran.result.answered


def test_a_step_that_keeps_failing_ends() -> None:
    taken = BlockResult(1, "OSError: [Errno 98] Address already in use\n", 1, 0.1)
    shell, ran = _run("foo", *[taken] * 50)
    assert len(shell.ran) <= 11 and not ran.result.ok


_SERVES = BlockResult(None, "Running\n", None, 30.0, port=8000, kept_terminal=True, lines_left=True)


def test_every_way_to_start_a_server_is_tried() -> None:
    script = "pip install demo\ndemo\npython -m demo\n\n# Another port\ndemo --port 9000\ndemo --help"
    shell, ran = _run(script, _SERVES, _SERVES, _SERVES, OK)
    assert [text.strip().split("\n")[0] for text in shell.ran[1:]] == [
        "python -m demo", "demo --port 9000", "demo --help"]
    assert ran.result.ok and ran.since == 10


@pytest.mark.parametrize("script", [
    "demo\ncurl localhost:8000", "python app.py\npython client.py", "demo && demo2\ndemo", "demo",
    "demo go\ndemo ask", "npm run server\nnpm run client", "PORT=1 demo\ndemo -d", "H=x\ndemo\ndemo -h $H",
    "source start.sh\ndemo\ndemo -d", "demo() { x; }\ndemo\ndemo -d"])
def test_what_talks_to_a_server_is_not_another_way_to_start_it(script: str) -> None:
    shell, ran = _run(script, _SERVES)
    assert len(shell.ran) == 1 and not ran.result.ok


def test_a_server_that_is_needed_or_in_trouble_stays() -> None:
    md = "```sh\ndemo\ndemo -d\n```\n\n```sh\n{}\n```\n"
    trouble = replace(_SERVES, output="Traceback (most recent call last):\n  x\nKeyError: 1\n")
    for later, first, runs in (("ls", _SERVES, 2), ("curl localhost:80", _SERVES, 1),
                               ("x --port 8000", _SERVES, 1), ("ls", trouble, 1)):
        steps = prepare_all(parse(md.format(later)), md.format(later))
        shell = FakeShell(first, OK)
        run_step(shell, steps[0], steps, Budget(100, None), md, set())  # type: ignore[arg-type]
        assert len(shell.ran) == runs, later


def test_a_server_that_lacked_a_tool_does_not_run_beside_the_next_one() -> None:
    shell, ran = _run('BIN="$(yarn global bin)" foo', replace(_missing("yarn", 1, 1), port=8000), OK)
    assert ran.result.ok and shell.supplied == ["yarn"] and shell.stopped == ["port 8000"]
    shell, _ = _run("yarn x", _missing("yarn", 1, 1), OK)
    assert shell.supplied == ["yarn"] and not shell.stopped


def test_only_a_later_step_needs_the_server() -> None:
    md = "```sh\ncurl localhost:80\n```\n\n```sh\ndemo\ndemo -d\n```\n"
    steps = prepare_all(parse(md), md)
    shell = FakeShell(_SERVES, OK)
    assert run_step(shell, steps[1], steps, Budget(100, None), md, set()).result.ok  # type: ignore[arg-type]
    assert len(shell.ran) == 2


def _serves(line: int) -> BlockResult:
    return replace(_SERVES, at_line=line)


def test_what_comes_after_a_server_runs_in_a_second_terminal() -> None:
    shell, ran = _run("demo init\ndemo serve\n\n# Then:\ndemo list\ncurl localhost:8000", _serves(2), OK)
    assert shell.ran[1].split() == "# Then: demo list curl localhost:8000".split() and shell.stopped == []
    r = ran.result
    assert (r.ok, r.port, r.kept_terminal, r.lines_left, r.at_line) == (True, 8000, True, False, 2)
    assert ran.since == 6
    # What fails there fails like anywhere else, with the line it is on.
    shell, ran = _run("demo\ndemo lst", _serves(1), BlockResult(2, "No such command 'lst'\n", 2, 0.1))
    assert (ran.result.ok, ran.result.failed_line, ran.result.port, len(shell.ran)) == (False, 2, 8000, 2)


def test_a_second_server_that_wants_the_same_port() -> None:
    taken = BlockResult(1, "OSError: [Errno 98] Address already in use\n", 3, 0.1)
    up = replace(_serves(3), lines_left=False, exit_code=0)
    shell, ran = _run("python run.py\n# or\n./web", _serves(1), taken, up)
    assert shell.stopped and [t.strip() for t in shell.ran[1:]] == ["# or\n./web", "./web"]
    assert ran.result.ok and ran.result.at_line == 3
    # The shell is still another one than at the start, whoever has the port.
    _, ran = _run("python run.py\n./web\ndemo", _serves(1), replace(taken, failed_line=2), OK)
    assert ran.result.ok and ran.result.kept_terminal


@pytest.mark.parametrize(("script", "line"), [
    ("demo\ndemo list", None),  # nobody knows which command it is
    ("pytest\ndemo list", 1), ("pip install demo\ndemo list", 1),  # a port of its tests, or of its build
    ("H=localhost\ndemo\ncurl $H", 2), ("PORT=1 demo\ndemo list", 1), ("alias d=demo\nd\nd list", 2),
    ("source env.sh\ndemo\ndemo list", 2), ("d() { demo; }\nd\nd list", 2),
    # Which folder it is for, only the README's author knows.
    ("cd backend && python3 app.py\ncd frontend && npm start", 1), ("cd api\npython3 app.py\ncd web", 2),
    ("source v/bin/activate\ndemo\ndeactivate", 2),
    # What is behind it on its own line didn't run, and what it is itself nobody knows.
    ("demo serve; demo add x\ndemo list", 1), ("for i in 1 2; do\n  demo $i\ndone\ndemo list", 1),
    # They are to end first.
    ("python3 train.py\npython3 evaluate.py", 1), ("demo login\ndemo list", 1), ("./run_tests.sh\nls", 1)])
def test_what_no_second_terminal_can_do(script: str, line: int | None) -> None:
    shell, ran = _run(script, replace(_SERVES, at_line=line))
    assert len(shell.ran) == 1 and ran.result.lines_left


@pytest.mark.parametrize(("first", "then", "runs"), [
    ("VERSION=2.0.1", "demo serve\ncurl x.com/$VERSION.zip", 1),
    ("export VERSION=2.0.1", "demo serve\ncurl x.com/$VERSION.zip", 2),
    ("alias demo='python3 -m demo'", "python3 run.py\ndemo list", 1),
    ("alias demo='python3 -m demo'", "demo\ndemo --help", 1),  # another way to start it
    ("source env.sh", "demo serve\ndemo list", 1), ("source v/bin/activate", "demo serve\ndemo list", 2),
    ("cd backend", "python3 run.py\ncd ../web", 1),
    ("git clone https://x.com/demo\ncd demo", "python3 run.py\ncd web", 2),
    ("git clone x.com/a\ngit clone x.com/b\ncd a\ncd api", "python3 run.py\ncd web", 1),
])
def test_what_an_earlier_block_left_in_the_first_terminal(first: str, then: str, runs: int) -> None:
    md = f"```sh\n{first}\n```\n\nThen:\n\n```sh\n{then}\n```\n"
    steps = prepare_all(parse(md), md)
    shell = FakeShell(_serves(1), OK)
    run_step(shell, steps[1], steps, Budget(100, None), md, set())  # type: ignore[arg-type]
    assert len(shell.ran) == runs


def test_time_that_does_not_count() -> None:
    budget = Budget(50, 10)
    assert budget.step() == (10, None) and Budget(50, None).step()[0] <= 50
    left = budget.left()
    with budget.paused():
        sum(range(200_000))
    assert left - budget.left() < 0.001


def test_only_so_much_time_does_not_count(monkeypatch: pytest.MonkeyPatch) -> None:
    now = [0.0]
    monkeypatch.setattr("unrot.retry.time.monotonic", lambda: now[0])
    budget = Budget(1000, None)
    for took, left in ((400, 1000), (150, 1000), (100, 950), (300, 650)):  # 600 s in all are free
        with budget.paused():
            now[0] += took
        assert budget.left() == left


@pytest.mark.parametrize(("script", "line", "error", "again"), [
    ("ls\napt install demo", 2, "E: Unable to acquire the dpkg frontend lock, are you root?",
     "\nsudo apt install demo\n"),
    ("cd x && DEBIAN_FRONTEND=x apt-get update && apt-get install demo", 1,
     "E: Could not open lock file /var/lib/apt/lists/lock - open (13: Permission denied)",
     " sudo apt-get install demo\n"),
    # Its first part failed, for which bash names no line.
    ("ls\napt update && apt install demo", None,
     "E: List directory /var/lib/apt/lists/partial is missing. - Acquire (13: Permission denied)",
     "\nsudo apt update && sudo apt install demo\n"),
    ("dpkg -i demo.deb\ndemo", 1, "dpkg: error: requested operation requires superuser privilege",
     "sudo dpkg -i demo.deb\ndemo\n"),
])
def test_apt_without_sudo_runs_again_as_root(script: str, line: int | None, error: str, again: str) -> None:
    shell, ran = _run(script, BlockResult(100, f"{error}\n", line, 0.1), OK)
    assert shell.ran[1:] == [again]
    assert ran.result.ok and ran.as_root == (3 + (line or 2),)


def test_a_line_that_fails_as_root_too_did_not_only_need_that() -> None:
    root = "E: Unable to acquire the dpkg frontend lock, are you root?"
    lost = "E: Unable to locate package demo"
    script = "apt update\napt install demo\ndemo"
    for line, last, lines in ((2, BlockResult(100, lost, 2, 0.1), ()),
                              (2, BlockResult(1, "", 3, 0.1), (5,)),
                              (1, BlockResult(100, lost, 2, 0.1), (4,)),
                              (2, BlockResult(1, "", None, 0.1), (5,)),
                              (2, BlockResult(100, lost, None, 0.1, shell_exited=True), ())):
        _, ran = _run(script, BlockResult(100, root, line, 0.1), last)
        assert ran.as_root == lines, (line, last)


@pytest.mark.parametrize(("script", "error"), [
    ("sudo apt install demo", "E: Unable to acquire the dpkg frontend lock, are you root?"),
    ("apt install demo", "E: Unable to locate package demo"),
    ("./setup.sh", "E: Unable to acquire the dpkg frontend lock, are you root?"),
    ("demo apt install", "Error: please run as root"),
])
def test_no_sudo_for_anything_else(script: str, error: str) -> None:
    shell, ran = _run(script, BlockResult(100, f"{error}\n", 1, 0.1))
    assert len(shell.ran) == 1 and not ran.result.ok and not ran.as_root


def test_what_the_readme_built_runs_without_a_path() -> None:
    shell, ran = _run("go build\ndemo --all", _missing("demo", 2), OK)
    assert shell.ran[1:] == ["\ndemo --all\n"] and not shell.supplied
    assert ran.result.ok and len(ran.lacked) == 1
    for script in "go build\nother", "ls\ndemo":  # not there, or not built by it
        shell, ran = _run(script, _missing(script.split("\n")[1], 2))
        assert len(shell.ran) == 1 and not ran.lacked


_NONE = ("ERROR: Could not find a version that satisfies the requirement {0} (from versions: none)\n"
         "ERROR: No matching distribution found for {0}\n")


@pytest.mark.parametrize(("says", "strict", "status", "reason"), [
    (("down",), True, "couldn't-verify", "no network"),
    (("elsewhere", "Linux", "aarch64"), True, "couldn't-verify", "no build for this machine"),
    (("here",), False, "couldn't-verify", "unclear error"),  # it was down only for a moment
    ((), False, "fail", "exit code"),  # it isn't there, or PyPI can't be reached
])
def test_what_pypi_says_of_a_package_that_pip_cannot_find(monkeypatch, says, strict, status, reason) -> None:
    monkeypatch.setattr(FakeShell, "on_index", says)
    md = "# T\n\n```sh\npip install x>=2\n```\n"
    steps = prepare_all(parse(md), md)
    shell = FakeShell(BlockResult(1, _NONE.format("x>=2"), 1, 0.1))
    ran = run_step(shell, steps[0], steps, Budget(100, None), md, set())  # type: ignore[arg-type]
    assert shell.asked == ["x>=2"]
    [b] = report.build("README.md", steps, {0: ran.result}, markdown=md, strict=strict).blocks
    assert (b.status, b.reason) == (status, reason)
    if says[1:]:
        assert "no build for this machine: x on Linux aarch64" in b.detail


@pytest.mark.parametrize("output", [
    "Looking in indexes: https://pip.demo.dev/simple\n" + _NONE.format("x"),
    _NONE.format("x").replace("none", "1.0, 1.1"),
    "ERROR: Failed to build 'x'\n",
])
def test_pypi_is_not_asked_about_anything_else(output: str) -> None:
    assert _run("pip install x", BlockResult(1, output, 1, 0.1))[0].asked == []


def test_apt_finds_nothing_while_its_servers_are_down(monkeypatch) -> None:
    md = "# T\n\n```sh\nsudo apt install x\n```\n"
    steps = prepare_all(parse(md), md)
    gone = BlockResult(100, "E: Unable to locate package x\n", 1, 0.1)
    for down, status in ((True, "couldn't-verify"), (False, "fail")):
        monkeypatch.setattr(FakeShell, "is_down", down)
        ran = run_step(FakeShell(gone), steps[0], steps, Budget(100, None), md, set())  # type: ignore[arg-type]
        [b] = report.build("README.md", steps, {0: ran.result}, markdown=md).blocks
        assert b.status == status
        assert (b.reason == "no network") is down


def test_a_program_for_another_processor() -> None:
    error = "bash: line 1: {}: cannot execute binary file: Exec format error\n"
    arm = "arm is for another kind of processor (arm64) than unrot's container (x86_64)"
    for program, build in (("./arm", arm), ("./archive", ""), ("./mine", "")):
        assert _run(program, BlockResult(126, error.format(program), 1, 0.1))[1].result.no_build == build


# Docker Desktop on an ARM Mac, whose container starts programs for x86_64 with Rosetta.
_ROSETTA = ("rosetta error: failed to open elf at /lib64/ld-linux-x86-64.so.2\n"
            " /tmp/unrot/block_1_e4c6f64e.sh: line {}:   134 Trace/breakpoint trap   {}\n")


def test_a_program_that_rosetta_cannot_start(monkeypatch) -> None:
    failed = BlockResult(133, _ROSETTA.format(1, "demo --version"), 1, 0.1)
    assert not _run("demo --version", failed)[1].result.no_build  # an x86_64 container
    monkeypatch.setattr(FakeShell, "ours", "arm64")
    assert _run("demo --version", failed)[1].result.no_build == (
        "demo is for another kind of processor (x86_64) than unrot's container (arm64)")
    bare = replace(failed, output=failed.output.split("\n")[0])  # in a script, say
    assert _run("./x.sh", bare)[1].result.no_build == (
        "the program is for another kind of processor (x86_64) than unrot's container (arm64)")


_GONE = "curl: (22) The requested URL returned error: 404\n"
_ONLY = "demo-aarch64.tgz is only there for another kind of processor (x86_64) than unrot's container (arm64)"


_LATEST = "v=$(curl -s https://api.x.dev/me/demo/latest | grep tag | cut -d: -f2)"


@pytest.mark.parametrize(("script", "asks"), [
    (_LATEST + "\ncurl -fLO https://x.dev/$v/demo.tgz", True),
    (_LATEST + "; curl -fLO https://x.dev/$v/demo.tgz", True),
    ("v=`wget -qO- https://api.x.dev/me/demo/latest`\ncurl -fLO https://x.dev/$v/demo.tgz", True),
    (_LATEST.replace(" |", " \\\n  |") + '\nbase="https://x.dev/v${v}"\ncurl -fLO ${base}/demo.tgz', True),
    ("curl -fLO https://x.dev/$(curl -s https://api.x.dev/me/demo/latest)/demo.tgz", True),
    (_LATEST + "\ncurl -fLO https://x.dev/v1/demo.tgz", False),  # the answer isn't in this address
    (_LATEST + "\nv=v1\ncurl -fLO https://x.dev/$v/demo.tgz", False),
    ("v=$(curl -s https://api.x.dev/other)\ncurl -fLO https://x.dev/$v/demo.tgz", False),  # it answers
    ("v=$(cat VERSION)\ncurl -fLO https://x.dev/$v/demo.tgz", False)])
def test_a_download_whose_address_hangs_on_a_server_that_turns_us_away(script: str, asks: bool) -> None:
    last = script.count("\n") + 1
    md = f"# T\n\n```sh\n{script}\n```\n"
    steps = prepare_all(parse(md), md)
    shell = FakeShell(BlockResult(22, _GONE, last, 0.1))
    ran = run_step(shell, steps[0], steps, Budget(100, None), md, set())  # type: ignore[arg-type]
    assert ran.result.turned_away == ("api.x.dev" if asks else "")
    [b] = report.build("README.md", steps, {0: ran.result}, markdown=md).blocks
    assert (b.status, b.reason) == (("couldn't-verify", "no network") if asks else ("fail", "exit code"))
    assert ("api.x.dev turned unrot away" in b.detail) is asks


def test_the_address_to_look_up_is_in_an_earlier_step(monkeypatch) -> None:
    monkeypatch.setattr(FakeShell, "busy", ("https://api.x.dev/1.2",))
    md = "# T\n\n```sh\nV=1.2\nn=$(curl -s https://api.x.dev/$V)\n```\n\n```sh\ncurl -fLO https://x.dev/$n\n```\n"
    steps = prepare_all(parse(md), md)
    shell = FakeShell(BlockResult(22, _GONE, 1, 0.1))
    ran = run_step(shell, steps[1], steps, Budget(100, None), md, set())  # type: ignore[arg-type]
    assert ran.result.turned_away == "api.x.dev"
    assert _looked_up("a=$b\nb=$a\ncurl $a", 3, "") == []
    for v in "$(rm x)", "${V:=1}", "`rm x`":
        assert _looked_up(f"curl $(curl https://api.x.dev/{v})", 1, "") == ["https://api.x.dev/"]
    with cpu_limit(5):
        _looked_up("a=$(curl " * 7_000 + "\ncurl $a", 2, "a=" * 30_000)


@pytest.mark.parametrize(("script", "build"), [
    ("curl -fLO https://x.dev/demo-$(uname -m).tgz", _ONLY),
    ('A=$(uname -m)\ncurl -fLO "https://x.dev/demo-$A.tgz"', _ONLY),
    ("pip install https://x.dev/demo-$(uname -m).tgz", _ONLY),
    ("curl -fLO https://x.dev/gone-$(uname -m).tgz", ""),  # nor is it there for x86_64
    ("curl -fLO https://x.dev/demo-arm64.tgz", ""),  # the README says that it is
    ("curl -fLO 'https://x.dev/demo-$(uname -m).tgz'", ""),
    ("uname -m\ncurl -fLO https://x.dev/demo-$V.tgz -o $HOME/x", ""),
    ("uname -m\ncurl -fLO https://x.dev/demo.tgz -o $HOME/x", ""),
])
def test_a_download_that_is_only_there_for_x86_64(monkeypatch, script: str, build: str) -> None:
    gone = "  ERROR: HTTP error 404 while getting https://x.dev/demo.tgz\n" if "pip" in script else _GONE
    failed = BlockResult(22, gone, script.count("\n") + 1, 0.1)
    assert not _run(script, failed)[1].result.no_build  # on x86_64 the link is dead
    monkeypatch.setattr(FakeShell, "ours", "arm64")
    assert _run(script, failed)[1].result.no_build == build


def test_a_file_of_a_repository_that_github_hides() -> None:
    for address, hidden in (
            ("https://github.com/jane/private/archive/main.zip", True),
            ("https://github.com/jane/demo/archive/main.zip", False),
            *[(f"https://{host}/jane/private/zip/main", True) for host in (
                "www.github.com", "****@github.com", "codeload.github.com", "api.github.com/repos",
                "raw.githubusercontent.com")]):
        command = f"pip install {address}"
        failed = BlockResult(1, f"  ERROR: HTTP error 404 while getting {command.split()[-1]}\n", 1, 0.1)
        assert _run(command, failed)[1].result.asks_login is hidden


@pytest.mark.parametrize("script", ["pipenv shell", "cd app && pipenv shell  # activates it",
                                    "pipenv install; pipenv shell", "python -m pipenv shell"])
def test_pipenv_shell_goes_on_in_the_same_shell(script: str) -> None:
    [ran] = _run(f"{script}\npython main.py", OK)[0].ran
    first, *rest = ran.split("\n")
    assert "pipenv shell" not in first and "pipenv run bash" in first and rest == ["python main.py", ""]


@pytest.mark.parametrize("script", ["cat >a.sh <<E\npipenv shell\nE", "echo 'run pipenv shell'",
                                    "poetry shell", "pipenv shell python main.py", "pipenv shell --fancy"])
def test_other_commands_stay_as_they_are(script: str) -> None:
    assert _run(script, OK)[0].ran == [f"{script}\n"]


_DOWN = _NONE.format("x")
_APT_NONE = "E: Unable to locate package x\n"


@pytest.mark.parametrize(("script", "output", "line"), [
    # What stopped the block came after it, with an error of its own or without a word.
    ("./setup.sh", _DOWN + "python3: can't open file '/r/a.py': [Errno 2] No such file or directory\n", 1),
    ("./setup.sh", _APT_NONE + "Traceback (most recent call last):\nKeyError: 'a'\n", 1),
    ("./setup.sh", "x.sh: line 1: ./arm: cannot execute binary file: Exec format error\nError: no a\n", 1),
    ("pip install x || true\ntest -f a.txt", _DOWN, 2),
    ("sudo apt install x | tee log\ntest -f a.txt", _APT_NONE, 2),
])
def test_an_install_that_failed_before_does_not_explain_it(monkeypatch, script, output, line) -> None:
    monkeypatch.setattr(FakeShell, "on_index", ("down",))
    monkeypatch.setattr(FakeShell, "is_down", True)
    result = _run(script, BlockResult(1, output, line, 0.1))[1].result
    assert not (result.index_down or result.no_build)


@pytest.mark.parametrize(("script", "output", "line"), [
    ("./setup.sh", _DOWN + "ERROR: failed to install the dependencies\n", 1),
    ("make install", _DOWN + "make: *** [Makefile:2: install] Error 1\n", 1),
    ("python3 setup_env.py", _DOWN + "Traceback (most recent call last):\n  File \"a.py\", line 1, in x\n"
     "    raise CalledProcessError(retcode, process.args)\nsubprocess.CalledProcessError: Command '['pip']' "
     "returned non-zero exit status 1.\n", 1),
    ("pip install y || true\npip install x", _DOWN, 2),
    ("pip install x || true\n./setup.sh", _DOWN * 2, 2),
])
def test_an_install_that_failed_still_explains_these(monkeypatch, script, output, line) -> None:
    monkeypatch.setattr(FakeShell, "on_index", ("down",))
    assert _run(script, BlockResult(1, output, line, 0.1))[1].result.index_down


@pytest.mark.parametrize(("command", "says"), [
    ("pip install x", "Looking in indexes: https://test.pypi.org/simple/\n"),
    ("pip install --no-index --find-links wheels x", "Looking in links: wheels\n"),
    ("pip install --only-binary :all: x", ""), ("pip install --platform=win32 -t lib x", ""),
    ("pip install x", "ERROR: Ignored the following versions that require a different python version: "
                      "1.0 Requires-Python >=3.10\n"),  # PyPI did answer
])
def test_pypi_can_not_explain_these(command: str, says: str) -> None:
    assert _run(command, BlockResult(1, says + _DOWN, 1, 0.1))[0].asked == []


def test_many_empty_lines_are_read_fast() -> None:
    with cpu_limit(3):
        _run("./a", BlockResult(1, "\n" * 65000 + "x", 1, 0.1))


def test_a_step_with_one_very_long_line_is_read_fast() -> None:
    with cpu_limit(3):  # a file in base64, say
        _run(f"echo '{'aGk ' * 25_000}' > x\n./install.sh -y", OK)


def test_pypi_among_other_indexes_is_asked() -> None:
    says = "Looking in indexes: https://pypi.org/simple, https://pip.demo.dev/simple\n"
    assert _run("pip install x", BlockResult(1, says + _DOWN, 1, 0.1))[0].asked == ["x"]


def test_asking_why_does_not_cost_the_readme_its_time(monkeypatch) -> None:
    md = "# T\n\n```sh\npip install x\n```\n"
    steps = prepare_all(parse(md), md)
    clock = [0.0]
    monkeypatch.setattr("unrot.retry.time.monotonic", lambda: clock[0])
    budget = Budget(100, None)

    def slow(self: FakeShell, requirement: str) -> tuple[str, ...]:
        clock[0] += 15
        return ("down",)

    monkeypatch.setattr(FakeShell, "on_pypi", slow)
    run_step(FakeShell(BlockResult(1, _DOWN, 1, 0.1)), steps[0], steps, budget, md, set())  # type: ignore[arg-type]
    assert budget.left() == 100


def test_a_script_with_a_question_gets_enter() -> None:
    silent = BlockResult(1, "Installing\n", 1, 0.1)
    shell, ran = _run("./install.sh", silent, replace(OK, answered=True))
    assert shell.ran[-1] == "answer from 1" and ran.result.answered
    # Enter doesn't help: as it was, and nothing is said of a question.
    _, ran = _run("./install.sh", silent, silent)
    assert ran.result == silent
    # Another script, and one that says why it failed.
    assert len(_run("./other.sh", silent)[0].ran) == 1
    for other in (replace(silent, output="Error: no space left\n"), replace(silent, exit_code=2),
                  replace(silent, output="ModuleNotFoundError: No module named 'x'\nDone\n")):
        assert len(_run("./install.sh", other)[0].ran) == 1


def test_a_script_that_says_it_ends_does_not_run_twice(monkeypatch) -> None:
    script = "[ -f .env ] || {\n  cp a .env\n  echo 'Fill in .env.'\n  exit 1\n}\nread -p 'Go? ' x\n"
    monkeypatch.setattr(FakeShell, "script", script)
    said = BlockResult(1, "Fill in .env.\n", 1, 0.1)
    assert len(_run("./install.sh", said)[0].ran) == 1
    shell, _ = _run("./install.sh", replace(said, output="Ready.\n"), OK)
    assert shell.ran[-1] == "answer from 1"


def test_a_question_that_got_a_no(monkeypatch) -> None:
    fails = BlockResult(1, "", 2, 0.1)

    def said_no(script: str, *results: BlockResult) -> bool:
        return _run(script, *results)[1].result.said_no
    # It got Enter for an answer.
    silent = BlockResult(1, "", 1, 0.1)
    assert said_no("./install.sh", silent, BlockResult(0, "Get it? [y/N] \n", None, 0.1, answered=True))
    asks = replace(silent, output="Get it? [Y/n] EOFError: EOF when reading a line\n")
    yes = BlockResult(0, "Get it? [Y/n] \n", None, 0.1, answered=True)
    assert not said_no("./install.py", asks, yes)
    # What a script does before its question happened twice.
    assert said_no("./install.sh", silent, yes)
    # Nobody answered, and the script went on without.
    assert not said_no("./install.sh", OK)
    monkeypatch.setattr(FakeShell, "script", "read -p 'Get it? [y/N] ' x\n")
    assert said_no("./install.sh", OK) and said_no("./install.sh\npython a.py", fails)
    # The README's own yes, but not another command's.
    assert not said_no("./install.sh -y", OK) and not said_no("cd a && bash install.sh --yes; ls", OK)
    assert said_no("apt-get install -y git && ./install.sh", OK)
    assert not said_no("yes | ./install.sh", OK) and not said_no("./other.sh", OK)
    assert not said_no("python a.py\n./install.sh", BlockResult(1, "Error: no\n", 2, 0.1))


def test_pipenv_shell_after_a_question(monkeypatch) -> None:
    told = []

    def answer(self: FakeShell, text: str, *_: object) -> BlockResult:
        told.append(text)
        return OK
    monkeypatch.setattr(FakeShell, "answer", answer)
    _run("./install.sh\npipenv shell\npython a.py", BlockResult(1, "", 1, 0.1))
    assert "pipenv shell" not in told[0] and "pipenv run" in told[0] and told[0].count("\n") == 3


@pytest.mark.parametrize(("has", "status"), [({"init", "update"}, "couldn't-verify"), ({"init"}, "fail"),
                                             (set(), "fail")])
def test_commands_with_slashes_between_them(has: set[str], status: str, monkeypatch) -> None:
    def refusals(self: FakeShell, asked: list[Call], timeout: float) -> list[Refusal]:
        return [Refusal(c, "command", c.args[-1], "") for c in asked if has and c.args[-1] not in has]

    monkeypatch.setattr(FakeShell, "refusals", refusals, raising=False)
    said = "Usage: demo [OPTIONS] COMMAND [ARGS]...\n\nError: No such command 'init/update'.\n"
    _, ran = _run("demo init/update", BlockResult(2, said, 1, 0.1))
    md = "# T\n\n```sh\ndemo init/update\n```\n"
    b = report.build("README.md", prepare_all(parse(md), md), {0: ran.result}, markdown=md).blocks[0]
    assert (b.status, b.reason) == (status, "unclear error" if status != "fail" else "exit code")


def test_an_install_that_may_fail_is_found_fast() -> None:
    said = "ERROR: No matching distribution found for x"
    for script, later in (("pip install x | cat\nmake", True), ("cat | pip install x\nmake", False),
                          ("pip " * 200_000 + "\nmake", False)):
        with cpu_limit(2):
            assert _failed_later(said, script, 2) is later


HELP = "Usage: demo [OPTIONS] COMMAND [ARGS]...\n\n  Tidies.\n\nOptions:\n  --help  Show this.\n\n"
COMMANDS = "Commands:\n  lint  Lint it.\n  tasks  Show them."


@pytest.mark.parametrize(("command", "said"), [
    ("demo", f"{HELP}{COMMANDS}"), ("uvx demo", f"{HELP}{COMMANDS}"), ("cd x && demo", f"{HELP}{COMMANDS}"),
    ("demo", "usage: demo [-h] {lint,tasks} ...\n\npositional arguments:\n  {lint,tasks}"),
])
def test_a_program_that_only_prints_its_help(command: str, said: str) -> None:
    shell, ran = _run(f"{command}\ndemo lint", BlockResult(2, f"{said}\n", 1, 0.1), OK)
    assert shell.ran[1:] == ["\ndemo lint\n"]
    assert ran.result.ok and (ran.result.shown_exit, ran.result.only_helped) == (2, True)


@pytest.mark.parametrize(("command", "said", "change"), [
    # It was told to do something, and says why it doesn't, or that it did not know it.
    ("demo data.csv", f"{HELP}{COMMANDS}", {}), ("demo | tee x", f"{HELP}{COMMANDS}", {}),
    ("demo > x", f"{HELP}{COMMANDS}", {}), ("demo tsks", f"{HELP}{COMMANDS}", {}),
    # The README may say that it starts something.
    ("demo tasks", f"{HELP.replace('demo', 'demo tasks')}{COMMANDS}", {}),
    ("demo", f"{HELP}{COMMANDS}\nError: no such folder: x", {}),
    ("demo", f"Error: no config\n{HELP}{COMMANDS}", {}),
    ("demo", "usage: demo [-h] {lint,tasks} ...\ndemo: error: the following arguments are required: cmd", {}),
    ("demo", f"Traceback (most recent call last):\nKeyError: 1\n{HELP}{COMMANDS}", {}),
    ("demo", f"Traceback (most recent call last):\nKeyError: 1\n\ndemo 1.0\n{HELP}{COMMANDS}", {}),
    ("demo", f"Unknown option --fast\n\nFor help:\n{HELP}{COMMANDS}", {}),
    ("demo", "usage: demo [-h] [--color {auto,never}] input\n\npositional arguments:\n  input", {}),
    # No commands: it may be that it needs a file that the README leaves out.
    ("demo", "Usage: demo FILE\n\nOptions:\n  --help  Show this.", {}),
    ("make x && demo", f"{HELP}{COMMANDS}", {}),
    *(("demo", f"{HELP}{COMMANDS}", c) for c in (
        {"exit_code": 127}, {"earlier_error": 1}, {"shell_exited": True},
        {"exit_code": None, "timed_out": True})),
])
def test_help_that_tells_of_a_mistake(command: str, said: str, change: dict[str, Any]) -> None:
    _, ran = _run(command, replace(BlockResult(2, f"{said}\n", 1, 0.1), **change))
    assert not ran.result.ok and not ran.result.only_helped
