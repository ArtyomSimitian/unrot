"""GitHub Actions annotations: escaping, and which README lines get one."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.test_checkout import _make_repo
from unrot import cli, report
from unrot.annotate import command, escape_data, escape_property
from unrot.check import Mismatch
from unrot.checkout import Checkout
from unrot.cli import EXIT_ERROR, EXIT_FAIL, EXIT_PASS, main
from unrot.parser import parse
from unrot.runner import BlockResult
from unrot.planner import Step, prepare


def _annotations(file: str, steps: list[Step], results: dict[int, BlockResult],
                 out_of_time: int | None = None, total_timeout: float = 0,
                 mismatches: dict[int, Mismatch] | None = None, strict: bool = True) -> list[str]:
    return cli._github_annotations(file, report.build(file, steps, results, out_of_time, total_timeout,
                                                      mismatches, strict=strict))


def test_escaping_follows_githubs_rules() -> None:
    assert escape_data("100% done\r\nnext") == "100%25 done%0D%0Anext"
    assert escape_property("a:b,c%\n") == "a%3Ab%2Cc%25%0A"
    assert escape_data("\x1b[31mred\x1b[0m\ttab") == "[31mred[0m\ttab"  # no ESC, tab kept


def test_command_shape() -> None:
    assert command("error", "boom", file="README.md", line=3, title="unrot") == (
        "::error file=README.md,line=3,title=unrot::boom")
    assert command("notice", "hi") == "::notice::hi"
    with pytest.raises(ValueError):
        command("set-env", "x")


def test_long_messages_keep_their_start_and_end() -> None:
    from unrot.annotate import MAX_MESSAGE, shorten
    long = "building failed:\n" + "x" * 10000 + "\nERROR: the real reason"
    short = shorten(long)
    assert len(short) <= MAX_MESSAGE
    assert short.startswith("building failed:") and short.endswith("ERROR: the real reason")
    assert shorten("short") == "short"
    for limit in range(12):
        assert len(shorten("x" * 50, limit)) <= limit


def test_readme_text_cannot_start_a_second_command() -> None:
    evil = "x\n::error file=other.py,line=1::pwned\n::add-mask::secret"
    line = command("error", evil, file="docs/a,b::c.md", line=1)
    assert "\n" not in line and "\r" not in line
    # "::" in the data is harmless: only a line *starting* with it is a command
    assert line.startswith("::error file=docs/a%2Cb%3A%3Ac.md,line=1::x%0A")


HINT = 'If the README is right, put <!-- unrot: skip "why" --> above this code block.'


def _steps(md: str):
    return [prepare(b) for b in parse(md)]


def test_one_error_per_failed_block_on_the_blamed_line() -> None:
    md = "```bash\ntrue\n```\n\n```bash\necho hi\nls nope\necho after\n```\n\n```bash\necho never\n```\n"
    steps = _steps(md)
    results = {0: BlockResult(0, "", None, 0.1),
               1: BlockResult(2, "hi\nls: cannot access 'nope'\n", 2, 0.1)}
    [line] = _annotations("README.md", steps, results, None, 60)
    assert line.startswith("::error file=README.md,line=7,title=README step fails (unrot)::"
                           "`ls nope` probably fails for a new user: ")
    assert "exit 2 at line 7" in line
    # The output's end, escaped, and what to do if unrot is wrong.
    assert line.endswith(f"%0Ahi%0Als: cannot access 'nope'%0A{HINT}")


def test_malicious_output_stays_inside_the_annotation() -> None:
    steps = _steps("```bash\nfalse\n```\n")
    output = "::error file=x,line=1::pwned\r\n::add-mask::a\n\x1b]0;title\x07done\n"
    [line] = _annotations("README.md", steps, {0: BlockResult(1, output, 1, 0.1)}, None, 60)
    assert "\n" not in line and "\r" not in line and "\x1b" not in line and "\x07" not in line
    assert line.split("::", 2)[2].startswith("`false` probably fails")  # the message is still ours


def test_timeouts_and_end_of_block_failures_point_at_a_line() -> None:
    steps = _steps("```console\n$ false\nshown output\n```\n\n```sh\nsleep 9\n```\n\n```sh\ntrue\n```\n")
    end = _annotations("R.md", steps, {0: BlockResult(1, "", None, 0.1)}, None, 60)
    assert ",line=2," in end[0] and "at the end of the block" in end[0]
    timed = _annotations("R.md", steps, {0: BlockResult(0, "", None, 0.1),
                                             1: BlockResult(None, "", None, 9.0, timed_out=True)}, None, 60)
    assert len(timed) == 1 and ",line=7," in timed[0] and "timed out" in timed[0]
    budget = _annotations("R.md", steps, {0: BlockResult(0, "", None, 0.1)}, 1, 60)
    assert len(budget) == 1 and ",line=7," in budget[0] and "README timeout" in budget[0]


def test_passing_and_skipped_blocks_get_none() -> None:
    steps = _steps("```python\nx\n```\n\n```sh\ntrue\n```\n")
    assert _annotations("README.md", steps, {1: BlockResult(0, "", None, 0.1)}, None, 60) == []


def test_couldnt_verify_gets_none() -> None:
    steps = _steps("```sh\ngit clone git@github.com:example/x.git\n```\n")
    output = "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.\n"
    results = {0: BlockResult(128, output, 1, 0.1)}
    assert report.build("README.md", steps, results).blocks[0].status == "couldn't-verify"
    assert _annotations("README.md", steps, results, None, 60) == []


def test_an_unclear_failure_is_a_warning_without_strict() -> None:
    steps = _steps("```sh\nls \\\n  nope\n```\n\n```sh\npip install gone\n```\n")
    results = {0: BlockResult(2, "ls: cannot access 'nope'\n", 1, 0.1),
               1: BlockResult(1, "ERROR: No matching distribution found for gone\n", 1, 0.1)}
    unclear, clear = _annotations("README.md", steps, results, strict=False)
    assert unclear == (
        "::warning file=README.md,line=2,title=README step may fail (unrot)::"
        "`ls nope` failed, but the cause isn't clear (exit 2 at line 2)%0Als: cannot access 'nope'%0A"
        f"This can be the README's mistake or unrot's, so it doesn't fail the job.%0A{HINT}")
    assert clear.startswith("::error file=README.md,line=7,title=README step fails (unrot)::"
                            "`pip install gone` fails for a new user")
    # The command is in the JSON too.
    built = report.to_json(report.build("README.md", steps, results))
    assert [b["command"] for b in built["blocks"]] == ["ls nope", "pip install gone"]


@pytest.mark.parametrize(("md", "result", "said"), [
    ("sleep 9", BlockResult(None, "", None, 9.0, timed_out=True), "This step timed out after 9s"),
    ("frobnicate x", BlockResult(127, "bash: line 1: frobnicate: command not found\n", 1, 0.1),
     "`frobnicate x` assumes a tool the README doesn't install: frobnicate"),
    ("pip install 'x[dev]'", BlockResult(0, "WARNING: x 1.0 does not provide the extra 'dev'\n", None, 0.1),
     "This step printed an error: WARNING: x 1.0 does not provide the extra 'dev'"),
])
def test_other_steps_that_went_wrong_are_warnings_too(md: str, result: BlockResult, said: str) -> None:
    [line] = _annotations("README.md", _steps(f"```sh\n{md}\n```\n"), {0: result}, strict=False)
    assert line.startswith(f"::warning file=README.md,line=2,title=README step may fail (unrot)::{said}")


def test_a_contributors_step_says_so() -> None:
    steps = _steps("```sh\npip install demo\n```\n\n## Contributing\n\n```sh\nnpm run nosuch\n```\n")
    results = {0: BlockResult(0, "", None, 0.1),
               1: BlockResult(1, 'npm error Missing script: "nosuch"\n', 1, 0.1)}
    r = report.build("README.md", steps, results)
    assert (r.verdict, r.blocks[1].reason) == ("pass", "exit code")
    [line] = cli._github_annotations("README.md", r)
    assert line.startswith("::warning file=README.md,line=8,title=README step may fail (unrot)::"
                           "`npm run nosuch` failed: exit 1 at line 8")
    assert " (a step for contributors)%0A" in line


def test_a_tool_that_a_step_for_your_own_file_lacks_is_a_warning() -> None:
    block = report.BlockReport(index=0, start_line=2, end_line=2, lang="sh", info="sh", headings=(),
                               in_prose=False, status="couldn't-verify", reason="needs your file",
                               detail="needs a file", line=2)
    r = report.RunReport("README.md", [block])
    assert cli._github_annotations("README.md", r) == []
    report.without_tools(r, {0: "frob"}, {"frob"})
    [line] = cli._github_annotations("README.md", r)
    assert line.startswith("::warning ") and "doesn't install: frob" in line


def test_what_may_come_from_an_earlier_step_gets_no_warning() -> None:
    steps = _steps("```sh\n./setup.sh\n```\n\n```sh\ncat made/x\n```\n")
    results = {0: BlockResult(2, "no luck\n", 1, 0.1),
               1: BlockResult(1, "cat: made/x: No such file or directory\n", 1, 0.1)}
    r = report.build("README.md", steps, results)
    assert r.blocks[1].reason == "may depend on an earlier step"
    [line] = cli._github_annotations("README.md", r)
    assert ",line=2," in line


def test_output_differs_shows_the_diff_not_the_tail() -> None:
    steps = _steps("```console\n$ demo\nhello world\n```\n")
    mismatch = Mismatch(3, "hello \x1b[1mworld", ("goodbye",))
    noise = "goodbye\n" + "noise\n" * 20  # pushes the difference out of the tail
    [line] = _annotations("README.md", steps, {0: BlockResult(0, noise, None, 0.1)}, None, 60,
                              {0: mismatch})
    assert line == ("::error file=README.md,line=3,title=README step fails (unrot)::"
                    "This step probably fails for a new user: output differs at line 3"
                    f"%0A- hello world    (README line 3)%0A+ goodbye%0A{HINT}")


def test_escape_sequences_in_the_reason_leave_nothing_behind() -> None:
    block = report.BlockReport(index=0, start_line=2, end_line=2, lang="sh", info="sh",
                               headings=(), in_prose=False, status="fail",
                               detail="assumes a tool: \x1b[31muv\x1b[0m")
    [line] = cli._github_annotations("README.md", report.RunReport("README.md", [block]))
    assert line.endswith("new user: assumes a tool: uv")


def test_annotation_path_is_relative_to_the_workspace(tmp_path, monkeypatch) -> None:
    site = tmp_path / "ws" / "docs-site"
    site.mkdir(parents=True)
    checkout = Checkout(path=site, name="docs-site", slug=None, sha=None)
    monkeypatch.delenv("GITHUB_WORKSPACE", raising=False)
    assert cli._annotation_path(checkout, Path("README.md")) == "README.md"
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path / "ws"))
    assert cli._annotation_path(checkout, Path("guide/README.md")) == "docs-site/guide/README.md"
    elsewhere = Checkout(path=tmp_path, name="x", slug="o/x", sha="abc")  # a clone outside it
    assert cli._annotation_path(elsewhere, Path("README.md")) == "README.md"


def test_unrot_errors_become_an_annotation_without_a_line(capsys) -> None:
    assert main(["run", "not a repo!", "--annotations"]) == EXIT_ERROR
    out = capsys.readouterr().out
    assert out.startswith("::error title=unrot::unrot couldn't run: ")
    assert "there is no folder" in out


def test_no_annotations_without_the_flag(tmp_path, capsys) -> None:
    assert main(["run", "not a repo!"]) == EXIT_ERROR
    assert capsys.readouterr().out == ""
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```python\nx\n```\n")
    assert main(["run", str(repo)]) == EXIT_PASS  # nothing ran, nothing failed
    assert "::" not in capsys.readouterr().out


@pytest.mark.docker
def test_cli_prints_annotations_after_the_table(tmp_path, base_image, capsys, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_WORKSPACE", str(tmp_path))
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("# Demo\n\n```bash\necho '::error::from the readme'\nfalse\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image, "--annotations"]) == EXIT_FAIL
    out = capsys.readouterr().out.splitlines()
    commands = [line for line in out if line.startswith("::")]
    assert commands == [
        f"::error file={repo.name}/README.md,line=5,title=README step fails (unrot)::"
        f"`false` probably fails for a new user: exit 1 at line 5%0A::error::from the readme%0A{HINT}"
    ]
    assert out[-1] == commands[0]  # after the table and the output tail
    assert "  | ::error::from the readme" in out  # the tail itself can't run as a command


def test_json_keeps_stdout_pure_when_unrot_fails(capsys) -> None:
    assert main(["run", "not a repo!", "--json", "--annotations"]) == EXIT_ERROR
    captured = capsys.readouterr()
    assert json.loads(captured.out)["exit_code"] == EXIT_ERROR
    assert "\n::error title=unrot::unrot couldn't run: " in captured.err


@pytest.mark.docker
def test_json_sends_annotations_to_stderr(tmp_path, base_image, capsys, monkeypatch) -> None:
    monkeypatch.delenv("GITHUB_WORKSPACE", raising=False)
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```bash\nfalse\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image, "--json", "--annotations"]) == EXIT_FAIL
    captured = capsys.readouterr()
    assert json.loads(captured.out)["verdict"] == "fail"
    assert [line for line in captured.err.splitlines() if line.startswith("::")] == [
        "::error file=README.md,line=2,title=README step fails (unrot)::"
        f"`false` probably fails for a new user: exit 1 at line 2%0A{HINT}"]


def test_a_file_name_that_is_not_utf8_can_be_printed() -> None:
    line = command("error", "x", file=os.fsdecode(b"READ\xffME.md"), line=1)
    assert line.encode().decode() == "::error file=READ\ufffdME.md,line=1::x"


def test_text_cannot_be_reordered_in_the_log() -> None:
    evil = "".join(map(chr, [*range(0x202a, 0x202f), *range(0x2066, 0x206a)]))
    assert escape_data(f"a{evil}b") == escape_property(f"a{evil}b") == "ab"
    assert escape_data("\u200f\U0001f468\u200d\U0001f4bb") == "\u200f\U0001f468\u200d\U0001f4bb"
