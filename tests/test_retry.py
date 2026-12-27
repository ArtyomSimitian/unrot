"""Running a step again from the command that failed."""

from collections.abc import Collection
from dataclasses import replace

import pytest

from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.retry import Budget, Ran, run_step
from unrot.runner import BlockResult


class FakeShell:
    """Gives each run the next of `results`, and installs whatever it's asked."""

    def __init__(self, *results: BlockResult) -> None:
        self.results = list(results)
        self.ran: list[str] = []
        self.supplied: list[str] = []

    def run(self, text: str, timeout: float, install_timeout: float | None) -> BlockResult:
        self.ran.append(text)
        return self.results.pop(0)

    def supply(self, tool: str) -> bool:
        self.supplied.append(tool)
        return True

    def stop_server_on(self, told: str) -> bool:
        return True

    def commands_of(self, names: Collection[str]) -> tuple[str, ...]:
        return ()

    def answer(self, text: str, failed_line: int, timeout: float) -> BlockResult:
        self.ran.append(f"answer from {failed_line}")
        return self.results.pop(0)


OK = BlockResult(0, "fine\n", None, 0.1)


def _missing(tool: str, line: int, last: int | None = None) -> BlockResult:
    """bash can't find `tool` in `line`; `last` is where the block ended."""
    error = f"/tmp/unrot/block_1.sh: line {line}: {tool}: command not found\n"
    if last is None:
        return BlockResult(127, error, line, 0.1)
    return BlockResult(1, error, last, 0.1, earlier_error=line)


def _run(script: str, *results: BlockResult) -> tuple[FakeShell, Ran]:
    md = f"# T\n\n```sh\n{script}\n```\n"
    steps = prepare_all(parse(md), md)
    shell = FakeShell(*results)
    return shell, run_step(shell, steps[0], steps, Budget(100, None), md, set())  # type: ignore[arg-type]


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


def test_every_missing_tool_is_found() -> None:
    shell, ran = _run("uv sync\njust build\necho ok", _missing("uv", 1), _missing("just", 2), OK)
    assert shell.supplied == ["uv", "just"] and shell.ran[-1] == "\njust build\necho ok\n"
    assert [r.output.split(": ")[2] for r in ran.lacked] == ["uv", "just"]


def test_a_tool_that_is_still_missing_is_not_tried_twice() -> None:
    shell, ran = _run("uv sync", _missing("uv", 1), _missing("uv", 1))
    assert shell.supplied == ["uv"] and len(shell.ran) == 2 and not ran.result.ok


def test_nothing_runs_twice() -> None:
    # bash went on after `uv sync && ...`, and only the last command decided.
    shell, ran = _run("uv sync && echo a\necho b >> log\nfalse", _missing("uv", 1, last=3))
    assert shell.supplied == [] and len(shell.ran) == 1 and ran.lacked == []


def test_a_question_after_a_missing_tool() -> None:
    asks = BlockResult(1, "Proceed? [y/N] \nAborted!\n", 1, 0.1)
    shell, ran = _run("uv run setup", _missing("uv", 1), asks, OK)
    assert shell.ran[-1] == "answer from 1" and ran.result.ok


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
