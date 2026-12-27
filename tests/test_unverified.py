"""Blocks that can't be verified: the run stops before the command that
can't run here, goes on with later blocks, and doesn't blame the README for
what fails after it (docs/design.md, section 4)."""

from functools import partial
from dataclasses import replace

import pytest

from tests.test_checkout import _make_repo
from unrot import cli, report
from unrot.check import Mismatch
from unrot.cli import EXIT_FAIL, EXIT_PASS, main
from unrot.parser import parse
from unrot.planner import Step, prepare_all
from unrot.runner import BlockResult

# These are about the other rules: every failure counts here.
_strict = partial(report.build, strict=True)

OK = BlockResult(0, "fine\n", None, 0.1)
BAD = BlockResult(1, "boom\n", 1, 0.1)
NO_KEY = BlockResult(128, "git@github.com: Permission denied (publickey).\n", 1, 0.1)


def _cut(step: Step, reason: str = "placeholder") -> Step:
    """What the planner makes of a block whose STOP line can't run."""
    lines = (step.script or "").split("\n")
    at = next((i for i, line in enumerate(lines) if "STOP" in line), None)
    if at is None:
        return step
    return replace(step, script="\n".join([*lines[:at], ""]) if at else None, line_map=step.line_map[:at],
                   unverified=reason, stop_line=step.line_map[at])


def _steps(*blocks: str) -> list[Step]:
    md = "\n".join(f"```console\n{b}```\n" if b.startswith("$") else f"```sh\n{b}```\n" for b in blocks)
    return [_cut(s) for s in prepare_all(parse(md), md)]


def _rows(steps: list[Step], results: dict[int, BlockResult], **kw) -> list[tuple[str, str]]:
    return [(b.status, b.detail) for b in _strict("README.md", steps, results, **kw).blocks]


def test_cut_block_that_passes_is_unverified_at_its_stop_line() -> None:
    r = _strict("README.md", _steps("pip install x\nSTOP\n", "echo b\n"), {0: OK, 1: OK})
    first, second = r.blocks
    assert (first.status, first.reason, first.line, first.detail) == (
        "couldn't-verify", "placeholder", 3, "placeholder at line 3")
    assert (first.exit_code, second.status) == (0, "pass")
    assert (r.verdict, r.exit_code) == ("works-so-far", 0)


def test_cut_block_that_fails_before_the_stop_is_a_failure() -> None:
    r = _strict("README.md", _steps("pip install x\nSTOP\n", "echo b\n"), {0: BAD})
    assert [b.status for b in r.blocks] == ["fail", "not reached"]
    assert (r.blocks[0].detail, r.exit_code) == ("exit 1 at line 2", 1)


@pytest.mark.parametrize(("result", "kw", "detail"), [
    (BlockResult(None, "", None, 9, timed_out=True), {}, "timed out after 9s"),
    (BlockResult(3, "", None, 0.1, shell_exited=True), {}, "shell exited with 3"),
    (None, {"out_of_time": 1, "total_timeout": 5},
     "README timeout: --total-timeout 5s used up before this block"),
])
def test_what_ends_the_run_later_may_depend_on_it(result, kw, detail) -> None:
    results = {} if result is None else {1: result}
    r = _strict("README.md", _steps("STOP\n", "echo b\n", "echo c\n", "STOP\n"), results, **kw)
    assert [b.status for b in r.blocks] == ["couldn't-verify"] * 2 + ["not reached"] * 2
    assert r.blocks[1].detail == f"may depend on line 2 ({detail})"
    assert r.blocks[1].reason == "may depend on an earlier step"
    assert r.blocks[2].detail == "an earlier block couldn't be verified"
    assert (r.verdict, r.exit_code) == ("couldn't-verify", 0)


@pytest.mark.parametrize(("result", "kw", "detail"), [
    (BAD, {}, "exit 1 at line 6"),
    (OK, {"mismatches": {1: Mismatch(6, "x", ("fine",))}}, "output differs at line 6"),
])
def test_run_goes_on_after_what_may_depend_on_it(result, kw, detail) -> None:
    steps = _steps("STOP\n", "echo b\n", "echo c\n", "echo d\n", "STOP\n")
    r = _strict("README.md", steps, {1: result, 2: OK, 3: BAD}, **kw)
    assert [b.status for b in r.blocks] == ["couldn't-verify"] * 2 + ["pass"] + ["couldn't-verify"] * 2
    assert r.blocks[1].detail == f"may depend on line 2 ({detail})"
    assert r.blocks[3].detail == "may depend on line 2 (exit 1 at line 14)"
    assert (r.verdict, r.exit_code) == ("couldn't-verify", 0)


NO_PACKAGE = BlockResult(1, "ERROR: No matching distribution found for no-such-package\n", 1, 0.1)


def test_a_clear_error_that_nothing_undone_explains_is_a_failure() -> None:
    steps = _steps("docker run STOP\n", "pip install no-such-package\n", "echo c\n")
    r = _strict("README.md", steps, {1: NO_PACKAGE})
    assert [b.status for b in r.blocks] == ["couldn't-verify", "fail", "not reached"]
    assert (r.blocks[1].evidence, r.blocks[1].evidence_reason) == ("clear", "package not found")


@pytest.mark.parametrize("undone", [
    "conda create -n x python=3.10 STOP\n", "sudo add-apt-repository STOP\n", "./setup.sh STOP\n"])
def test_a_clear_error_that_the_undone_step_may_explain_is_not(undone) -> None:
    r = _strict("README.md", _steps(undone, "pip install no-such-package\n"), {1: NO_PACKAGE})
    assert r.blocks[1].reason == "may depend on an earlier step" and r.blocks[1].evidence is None


def test_what_failed_and_may_depend_counts_as_undone_too() -> None:
    steps = _steps("docker run STOP\n", "conda create -n x python=3.10\n", "pip install no-such-package\n")
    r = _strict("README.md", steps, {1: BAD, 2: NO_PACKAGE})
    assert r.blocks[2].detail.startswith("may depend on line 2 ")


def test_names_the_last_unverified_line() -> None:
    steps = _steps("STOP\n", "echo b\nSTOP\n", "git clone git@github.com:o/r.git\n", "echo d\n")
    rows = _rows(steps, {1: OK, 2: NO_KEY, 3: BAD})
    assert rows[2] == ("couldn't-verify", "SSH key (exit 128 at line 11)")
    assert rows[3] == ("couldn't-verify", "may depend on line 11 (exit 1 at line 15)")


def test_names_the_line_the_block_stopped_at() -> None:
    rows = _rows(_steps("echo a\nSTOP\n", "echo b\n"), {0: OK, 1: BAD})
    assert rows[1] == ("couldn't-verify", "may depend on line 3 (exit 1 at line 7)")


def test_failure_before_the_unverified_block_is_a_failure() -> None:
    assert [s for s, _ in _rows(_steps("echo a\n", "STOP\n"), {0: BAD})] == ["fail", "not reached"]


def test_table_shows_the_output_of_the_block_that_went_wrong(capsys) -> None:
    steps = _steps("echo a\nSTOP\n", "echo b\n")
    report.print_table(_strict("README.md", steps, {0: OK, 1: BAD}))
    out = capsys.readouterr().out
    assert "Output from README.md:7" in out and "  | boom" in out and "fine" not in out
    report.print_table(_strict("README.md", steps, {0: OK, 1: OK}))
    assert "Output from" not in capsys.readouterr().out


def test_no_annotation_for_what_could_not_be_verified() -> None:
    r = report.build("README.md", _steps("STOP\n", "echo b\n"), {1: BAD}, None, 60, strict=True)
    assert cli._github_annotations("README.md", r) == []


@pytest.fixture
def cut_planner(monkeypatch) -> None:
    monkeypatch.setattr(cli, "prepare_all", lambda *args: [_cut(s) for s in prepare_all(*args)])


def test_no_container_if_nothing_can_run(tmp_path, monkeypatch, capsys, cut_planner) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: pytest.fail("used Docker"))
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```sh\nSTOP\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "README.md:2  sh    couldn't-verify  has a blank for the reader to fill in (line 2)" in out
    assert "README: couldn't-verify" in out


@pytest.mark.docker
def test_run_goes_on_and_keeps_the_good_lines(tmp_path, base_image, capsys, cut_planner) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text(
        "```console\n$ export X=kept; echo one\none\n$ STOP\nnever printed\n```\n\n"  # 2, stops at 4
        "```sh\ntest \"$X\" = kept\n```\n\n"        # 9
        "```sh\nls no-such-file\n```\n\n"           # 13
        "```sh\necho never\n```\n")                  # 17
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "README.md:2   console  couldn't-verify  has a blank for the reader to fill in (line 4)" in out
    assert "README.md:9   sh       pass" in out
    assert ("README.md:13  sh       couldn't-verify  ls: cannot access 'no-such-file': No such file or "
            "directory (exit 2 at line 13), may depend on line 4") in out
    assert "README.md:17  sh       pass" in out  # it goes on after that, too


@pytest.mark.docker
def test_wrong_output_before_the_stop_is_a_failure(tmp_path, base_image, capsys, cut_planner) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```console\n$ echo one\ntwo\n$ STOP\nthree\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    assert "output differs at line 3" in capsys.readouterr().out
