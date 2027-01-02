"""report.py without Docker: the JSON shape, from fake results."""

import dataclasses
import html
import io
import json
import os
from collections.abc import Collection
from contextlib import redirect_stdout
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tests.timing import cpu_limit
from unrot import report, summary
from unrot.check import Mismatch
from unrot.cli import EXIT_ERROR, _github_annotations, main
from unrot.parser import parse
from unrot.runner import BlockResult
from unrot.planner import prepare, prepare_all
from unrot.second_look import NO_ANSWER, PROBLEM, Look
from unrot.shown import ShownFile
from unrot.usage import Start

# These are about the other rules: every failure counts here.
_strict = partial(report.build, strict=True)

MD = (
    "```sh\necho hi\n```\n\n"                 # 2: pass
    "```console\n$ false\nshown\n```\n\n"     # 6: fail, end of block
    "```python\nprint(1)\n```\n\n"            # 11: skipped
    "```bash\necho later\n```\n"              # 15: not reached
)


def _report() -> report.RunReport:
    steps = [prepare(b) for b in parse(MD)]
    results = {0: BlockResult(0, "hi\n", None, 0.5),
               1: BlockResult(1, "boom\x1b[31m\n::error::x\n", None, 0.25)}
    r = _strict(Path("README.md"), steps, results)
    r.target = report.Target("local", None, "/src/demo", None, "a" * 40)
    r.duration = 1.23456
    return r


def test_json_shape() -> None:
    obj = report.to_json(_report())
    assert obj["schema"] == 1 and isinstance(obj["unrot"], str)
    assert obj["target"] == {"kind": "local", "slug": None, "path": "/src/demo", "ref": None,
                             "sha": "a" * 40}
    assert obj["readme"] == "README.md"
    assert (obj["verdict"], obj["exit_code"], obj["duration"]) == ("fail", 1, 1.235)
    assert [b["status"] for b in obj["blocks"]] == ["pass", "fail", "skipped", "not reached"]
    ok, bad, skipped, later = obj["blocks"]
    assert ok == {"index": 0, "start_line": 2, "end_line": 2, "lang": "sh", "info": "sh", "headings": [],
                  "in_prose": False, "left_out": [], "files": [],
                  "status": "pass", "detail": "0.5s", "skip_reason": None,
                  "reason": None, "missing_tool": None, "server_error": None, "line": None,
                  "exit_code": 0, "timed_out": False, "shell_exited": False, "duration": 0.5,
                  "port": None, "answered": False, "evidence": None, "evidence_reason": None, "sure": False,
                  "command": None, "bad_line": None, "raised_in": None,
                  "for_contributors": False, "supplied": None, "output_diff": None, "output_tail": "hi"}
    assert bad["line"] == 6 and bad["exit_code"] == 1
    assert (bad["evidence"], bad["evidence_reason"]) == ("unclear", None)
    assert bad["output_tail"] == "boom\n::error::x"  # control characters gone
    assert skipped["skip_reason"] == "not shell (python)" and skipped["output_tail"] is None
    assert later["detail"] == "an earlier block failed" and later["exit_code"] is None
    json.dumps(obj)  # serializable as is


def test_json_text_has_no_line_starting_with_a_workflow_command() -> None:
    # In GitHub Actions stdout is scanned for "::" lines; JSON escapes
    # newlines inside strings, so README text can't start one.
    buf = io.StringIO()
    with redirect_stdout(buf):
        report.print_json(report.to_json(_report()))
    assert not any(line.lstrip().startswith("::") for line in buf.getvalue().splitlines())
    assert buf.getvalue().isascii()


def test_verdicts() -> None:
    steps = [prepare(b) for b in parse("```python\nx\n```\n")]
    assert _strict("README.md", steps, {}).verdict == "none"
    steps = [prepare(b) for b in parse("```sh\ntrue\n```\n")]
    r = _strict("README.md", steps, {0: BlockResult(0, "", None, 0.1)})
    assert (r.verdict, r.exit_code) == ("pass", 0)


def test_output_tail_is_bounded() -> None:
    steps = [prepare(b) for b in parse("```sh\nyes\n```\n")]
    out = "".join(f"line {i} " + "x" * 300 + "\n" for i in range(1000))
    r = _strict("README.md", steps, {0: BlockResult(1, out, 1, 0.1)})
    tail = report.to_json(r)["blocks"][0]["output_tail"]
    assert len(tail) <= report.JSON_TAIL_CHARS and tail.endswith("x")
    assert "line 999 " in tail and "line 900 " not in tail


def test_error_is_json_too(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "not a repo!", "--json"]) == EXIT_ERROR
    captured = capsys.readouterr()
    obj = json.loads(captured.out)
    assert obj["schema"] == 1 and obj["exit_code"] == EXIT_ERROR
    assert "there is no folder" in obj["error"]
    assert "there is no folder" in captured.err  # still said on stderr for a human


def test_no_runnable_blocks_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from tests.test_checkout import _make_repo
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```python\nx\n```\n")
    assert main(["run", str(repo), "--json"]) == 0
    obj = json.loads(capsys.readouterr().out)
    assert obj["verdict"] == "none" and obj["target"]["kind"] == "local"
    assert obj["target"]["path"] == str(repo) and len(obj["target"]["sha"]) == 40
    assert [b["status"] for b in obj["blocks"]] == ["skipped"]


# -- reasons for a failure, from the README and the output ----------------------


def _failed(md: str, output: str, line: int | None, code: int = 127, block: int = 0,
            markdown: bool = True) -> report.BlockReport:
    steps = [prepare(b) for b in parse(md)]
    results = {i: BlockResult(0, "", None, 0.1) for i in range(block)}
    results[block] = BlockResult(code, output, line, 0.1)
    return _strict("README.md", steps, results, markdown=md if markdown else "").blocks[block]


def _not_found(tool: str, line: int) -> str:
    return f"/tmp/unrot/block_1_ab.sh: line {line}: {tool}: command not found\n"


@pytest.mark.parametrize(("command", "output", "code"), [
    ("cd missing && git clone git@github.com:org/repo.git", "cd: missing: No such file or directory\n", 1),
    ("git clone --bad-flag git@github.com:org/repo.git", "error: unknown option `bad-flag'\n", 129),
])
def test_a_failure_before_ssh_stays_a_failure(command: str, output: str, code: int) -> None:
    b = _failed(f"```sh\n{command}\n```\n", output, 1, code)
    assert (b.status, b.detail) == ("fail", f"exit {code} at line 2")


@pytest.mark.parametrize("script", [
    "git clone git@github.com:org/repo.git",
    "git clone \\\n  git@github.com:org/repo.git",
    "git submodule update --init",
])
def test_no_ssh_key_is_couldnt_verify(script: str) -> None:
    out = "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.\n"
    b = _failed(f"```sh\n{script}\n```\n", out, 1, 128)
    assert (b.status, b.detail) == ("couldn't-verify", "SSH key (exit 128 at line 2)")


def test_an_installer_that_needs_an_ssh_key() -> None:
    out = "  git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.\n"
    for command in ("pip install git+ssh://git@github.com/org/x.git", "pip install -r requirements.txt",
                    "uv pip install git+ssh://git@github.com/org/x.git"):
        b = _failed(f"```sh\n{command}\n```\n", out, 1, 1)
        assert (b.status, b.reason) == ("couldn't-verify", "SSH key"), command
    assert _failed("```sh\nmake build\n```\n", out, 1, 2).status == "fail"


def test_an_error_after_a_progress_bar() -> None:
    b = _failed("```sh\nuv sync\n```\n", "10%\r20%\r" + _not_found("uv", 1), 1)
    assert b.missing_tool == "uv"
    b = _failed("```sh\nsudo uv sync\n```\n", "10%\rsudo: uv: command not found\n", 1, 1)
    assert b.missing_tool == "uv"


def test_out_of_memory_is_not_the_readmes_fault() -> None:
    [step] = [prepare(b) for b in parse("```sh\nmake\n```\n")]
    result = BlockResult(137, "Killed\n", 1, 0.1, out_of_memory=True)
    b = report.block_report(step, result)
    assert (b.status, b.reason, b.detail) == (
        "couldn't-verify", "out of memory", "out of memory (exit 137 at line 2)")
    result = BlockResult(1, "Killed\n", None, 0.1, shell_exited=True, out_of_memory=True)
    assert report.block_report(step, result).reason == "out of memory"
    assert report.block_report(step, BlockResult(0, "", None, 0.1, out_of_memory=True)).status == "pass"


def test_json_keeps_the_text_as_it_is(capsys: pytest.CaptureFixture[str]) -> None:
    text = "echo\n::error::x\necho '##[error]y'\x07"
    want = "echo\n::error::x\necho '##[error]y'"
    [step] = [prepare(b) for b in parse(f"```sh\n{text}\n```\n")]
    built = _strict("README.md", [step], {0: BlockResult(0, text, None, 0.1)})
    assert report.to_json(built)["blocks"][0]["output_tail"] == want
    planned = report.plan_json("README.md", [step], report.Target("local", None, "/x", None, None), True)
    assert planned["blocks"][0]["script"] == want + "\n"
    assert report.error_json(text)["error"] == want
    report.print_json(planned)
    out = capsys.readouterr().out
    assert "##[" not in out and not any(ln.startswith("::") for ln in out.split("\n"))
    assert json.loads(out) == planned


def test_sudo_does_not_find_the_servers_command() -> None:
    [step] = prepare_all(parse("```sh\nsudo caddy run --port 8000\n```\n"), "")
    result = BlockResult(1, "sudo: caddy: command not found\n", None, 0.1, server_error="exited with 1")
    assert report.block_report(step, result).missing_tool == "caddy"


def test_a_handled_missing_tool_is_not_the_reason() -> None:
    md = "```sh\nif ! uv --version; then echo no; fi\npytest\n```\n"
    assert _failed(md, _not_found("uv", 1) + "1 failed\n", 2, 1).detail == "exit 1 at line 3"


INSTALL = "Install uv with `pip install uv`."


@pytest.mark.parametrize("between", [
    "\n\n## Quickstart\n\n",
    "\n\n- a list\n\n",
    "\n\n| a |\n|---|\n| b |\n\n",
    "\r\n\r\n## Quickstart\r\n\r\n",
])
def test_an_install_anywhere_above_the_block_counts(between: str) -> None:
    md = f"# Demo\n\n{INSTALL}{between}```bash\nuv sync\n```\n"
    assert "assumes a tool" not in _failed(md, _not_found("uv", 1), 1).detail


def test_an_install_after_the_failing_command_does_not_count() -> None:
    late = "uses a tool that the README installs only further down: uv, at line"
    for md, said in (
            ("```sh\nuv sync\n```\n\n```sh\ncd x\npip install -q \\\n  uv\n```\n", f"{late} 7"),
            ("```sh\nuv sync\npip install uv\n```\n", f"{late} 3"),
            ("```sh\nuv sync || pip install uv\n```\n", "assumes a tool the README doesn't install: uv")):
        b = _failed(md, _not_found("uv", 1), 1)
        assert (b.status, b.reason) == ("fail", "assumes a tool")
        assert b.detail == f"{said} (exit 127 at line 2)"


@pytest.mark.parametrize(("tool", "reason"), [
    ("claude", "another product"), ("ollama", "another product"), ("vim", "another product"),
    ("docker", "needs Docker"), ("python3.10", "another Python version")])
def test_what_the_reader_has_already_is_no_failure(tool: str, reason: str) -> None:
    b = _failed(f"```sh\n{tool} x\n```\n", _not_found(tool, 1), 1)
    assert (b.status, b.reason, b.missing_tool) == ("couldn't-verify", reason, tool)
    assert b.detail == f"{reason}: {tool} (exit 127 at line 2)"
    # The README did install it, and it still isn't there.
    b = _failed(f"```sh\npip install {tool}\n{tool} x\n```\n", _not_found(tool, 2), 2)
    assert (b.status, b.reason) == ("fail", "exit code")


@pytest.mark.parametrize(("command", "status"), [
    ("module load gcc/12", "couldn't-verify"), ("module use /opt/modules", "couldn't-verify"),
    ("module start", "fail"), ("modules load x", "fail")])
def test_only_a_cluster_has_modules_to_load(command: str, status: str) -> None:
    lacks = BlockResult(127, f"bash: {command.split()[0]}: command not found\n", 1, 0.1)
    b = _judged(f"# Demo\n\n```sh\n{command}\n```\n", lacks, strict=True).blocks[0]
    assert (b.status, b.reason) == (status, "another product" if status != "fail" else "assumes a tool")


@pytest.mark.parametrize(("tool", "install", "own", "status"), [
    ("you-get", "pip install you-get", {"you-get"}, "couldn't-verify"),
    ("you_get", "pip install you-get", {"you-get"}, "couldn't-verify"),
    ("vibe", "pip install vibe-ai", {"vibe", "vibe-ai"}, "couldn't-verify"),
    ("you-get", "make", {"you-get"}, "fail"),  # it never is
    ("uv", "pip install uv", {"you-get"}, "fail"),  # a tool that comes too late
    ("uv", "pip install you-get", {"you-get"}, "fail"),
])
def test_a_project_shown_before_it_is_installed(tool: str, install: str, own: set[str], status: str) -> None:
    md = f"```sh\n{tool} x\n```\n\n## Installation\n\n```sh\n{install}\n```\n"
    steps = prepare_all(parse(md), md)
    result = BlockResult(127, _not_found(tool, 1), 1, 0.1)
    b = _strict("README.md", steps, {0: result}, markdown=md, own=own).blocks[0]
    assert (b.status, b.reason) == (
        status, "installed further down" if status != "fail" else "assumes a tool")


def test_an_install_on_the_failing_line_counts_if_it_comes_first() -> None:
    b = _failed("```sh\npip install uv && uv sync\n```\n", _not_found("uv", 1), 1)
    assert b.detail == "exit 127 at line 2"


def test_without_the_markdown_the_blocks_are_used() -> None:
    uv = _not_found("uv", 1)
    md = f"{INSTALL}\n\n```sh\ntrue\n```\n\n```sh\nuv sync\n```\n"
    assert _failed(md, uv, 1, block=1, markdown=False).detail == "exit 127 at line 8"
    b = _failed(f"```sh\nuv sync\n```\n\n{INSTALL}\n\n```sh\nls\n```\n", uv, 1, markdown=False)
    assert b.detail.startswith("assumes a tool")


def test_many_blocks_take_linear_time() -> None:
    md = "text " * 20 + "\n\n" + "```sh\ntrue\n```\n\nsome prose\n\n" * 5000 + "```sh\nuv sync\n```\n"
    steps = [prepare(b) for b in parse(md)]
    results = {i: BlockResult(0, "", None, 0.1) for i in range(5000)}
    results[5000] = BlockResult(127, _not_found("uv", 1), 1, 0.1)
    with cpu_limit(3):
        r = _strict("README.md", steps, results, markdown=md)
        assert r.blocks[-1].detail.startswith("assumes a tool")


# -- week 2 audit: structured reasons, and text that is safe to print -------------


def _one(md: str, result: BlockResult | None, **kwargs: Any) -> dict[str, Any]:
    steps = prepare_all(parse(md), md)
    r = _strict("README.md", steps, {} if result is None else {0: result}, **kwargs)
    block: dict[str, Any] = report.to_json(r)["blocks"][0]
    return block


def test_every_failure_has_a_reason() -> None:
    sh = "```sh\nuv sync\n```\n"
    assert _one(sh, BlockResult(0, "", None, 0.1))["reason"] is None
    assert _one(sh, BlockResult(1, "", 1, 0.1))["reason"] == "exit code"
    assert _one(sh, BlockResult(1, "", None, 0.1))["reason"] == "exit code"
    assert _one(sh, BlockResult(None, "", None, 9, timed_out=True))["reason"] == "timed out"
    assert _one(sh, BlockResult(3, "", None, 0.1, shell_exited=True))["reason"] == "shell exited"
    differs = _one(sh, BlockResult(0, "a\n", None, 0.1), mismatches={0: Mismatch(3, "b", ("a",))})
    assert differs["reason"] == "output differs"
    assert _one("```python\nx\n```\n", None)["reason"] is None  # skipped


def test_missing_tool_is_its_own_field() -> None:
    b = _one("```sh\nuv sync\n```\n",
             BlockResult(127, "/tmp/b.sh: line 1: uv: command not found\n", 1, 0.1))
    assert (b["reason"], b["missing_tool"]) == ("assumes a tool", "uv")


@pytest.mark.parametrize("before, downloaded", [
    ("[Linux](https://github.com/o/tool/releases/latest/download/tool)", True),
    ("[Linux](https://github.com/o/tool/releases/download/v1.2/tool_1.2_amd64.deb)", True),
    ("Get [the binary][b].\n\n[b]: https://github.com/o/tool/releases/latest/download/tool-linux", True),
    ('<a href="https://github.com/o/tool/releases/latest/download/tool.AppImage">Download</a>', True),
    ("[![Release](https://img.shields.io/x)](https://github.com/o/tool/releases)", False),  # a badge
    ("[other](https://github.com/o/tool/releases/latest/download/toolbox)", False),
    ("Install it: `pip install tool`, or\n[get it](https://github.com/o/tool/releases/latest/download/tool)",
     False),  # there is a command too, and it didn't work
    ("```sh\ncurl -LO https://github.com/o/tool/releases/latest/download/tool\n```", False),
])
def test_a_tool_the_readme_links_to_as_a_download(before: str, downloaded: bool) -> None:
    text = f"{before}\n\n```sh\ntool --update\n```\n"
    step = [s for s in prepare_all(parse(text), text) if "--update" in s.block.text][0]
    result = BlockResult(127, "/opt/unrot/b.sh: line 1: tool: command not found\n", 1, 0.1)
    b = report.block_report(step, result, before=before)
    assert (b.status == "couldn't-verify") == downloaded
    if downloaded:
        assert (b.reason, b.missing_tool, b.detail) == (
            "install by download", "tool", "install by download: tool (exit 127 at line 4)".replace(
                "line 4", f"line {step.block.start_line}"))


def test_ssh_key_reason() -> None:
    out = "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.\n"
    b = _one("```sh\ngit clone git@github.com:o/r.git\n```\n", BlockResult(128, out, 1, 0.1))
    assert (b["status"], b["reason"]) == ("couldn't-verify", "SSH key")


def test_server_error_is_its_own_field() -> None:
    b = _one("```sh\npython3 -m http.server\n```\n",
             BlockResult(1, "", None, 0.1, server_error="exited with 1 before listening"))
    assert (b["reason"], b["server_error"]) == ("server error", "exited with 1 before listening")
    assert b["detail"] == "server exited with 1 before listening (line 2)"
    # Only its name looked like a server's.
    b = _one("```sh\npython3 scripts/demo.py\n```\n",
             BlockResult(2, "", None, 0.1, server_error="exited with 2 before listening"))
    assert (b["reason"], b["detail"]) == ("server error", "exit 2 at line 2")


def test_running_out_of_the_readme_budget_is_not_a_block_timeout() -> None:
    b = _one("```sh\ntrue\n```\n", None, out_of_time=0, total_timeout=60)
    assert (b["status"], b["reason"], b["timed_out"]) == ("fail", "README timeout", False)


def test_the_reason_of_a_step_that_never_had_its_time() -> None:
    steps = "```sh\ntrue\n```\n\n```sh\ndemo\n```\n"
    for strict, status in ((True, "fail"), (False, "couldn't-verify")):
        b = _judged(steps, GOOD, strict=strict, out_of_time=1, total_timeout=60).blocks[1]
        assert (b.status, b.reason, b.timed_out) == (status, "README timeout", False)


@pytest.mark.parametrize("strict", [True, False])
def test_a_step_that_the_readme_budget_cut_off_is_not_to_blame(
        strict: bool, capsys: pytest.CaptureFixture[str]) -> None:
    md = "```sh\ndemo x\n```\n\n```sh\ndemo y\n```\n"
    cut = BlockResult(None, "half\n", None, 2.0, timed_out=True, went_on=True, at_line=1)
    r = _judged(md, cut, strict=strict, out_of_time=0, total_timeout=8)
    b, after = r.blocks
    status = "fail" if strict else "couldn't-verify"
    assert (b.status, b.reason, after.status) == (status, "README timeout", "not reached")
    assert b.detail == "cut off after 2s at line 2: --total-timeout 8s was used up"
    report.print_table(r)
    out = capsys.readouterr().out
    assert "--total-timeout gives all steps together more time" in out and "If the README is right" not in out
    assert "can be the README's mistake" not in out
    [line] = _github_annotations("README.md", r)
    assert "title=README step wasn't finished" in line and "`demo x` was cut off" in line.replace(
        "This step", "`demo x`") and "new user" not in line
    # A watcher never ends, however much time it has.
    watch = replace(cut, output="Watching for file changes\n")
    if not strict:
        assert _judged(md.replace("demo x", "demo --watch"), watch, out_of_time=0,
                       total_timeout=8).blocks[0].reason == "runs until stopped"


def test_a_step_that_had_its_own_time_is_told_how_to_get_more(capsys: pytest.CaptureFixture[str]) -> None:
    slow = BlockResult(None, "", None, 600.0, timed_out=True, went_on=True, at_line=1)
    for result, told in ((slow, True), (replace(slow, full_screen=True), False), (BAD, False)):
        r = _judged("```sh\ndemo x\n```\n", result, strict=True)
        report.print_table(r)
        assert r.failed and ("--block-timeout gives each step more time" in capsys.readouterr().out) == told


def test_a_block_that_closes_its_shell_shows_its_output(capsys: pytest.CaptureFixture[str]) -> None:
    report.print_table(_judged("```sh\nsudo su -\nwhoami\nexit\n```\n\n```sh\nls\n```\n",
                               BlockResult(0, "ubuntu\n", None, 0.1, shell_exited=True)))
    out = capsys.readouterr().out
    assert "  | ubuntu\n" in out and "The block's shell ended there" in out


def test_json_target_is_cleaned_and_valid_unicode(capsys: pytest.CaptureFixture[str]) -> None:
    r = _report()
    # A folder name with a byte that isn't UTF-8, and one with an escape.
    r.target = report.Target("local", None, os.fsdecode(b"/src/caf\xe9\x1b[31m"), "v1\x1b[0m", None)
    report.print_json(report.to_json(r))
    target = json.loads(capsys.readouterr().out)["target"]
    assert (target["path"], target["ref"]) == ("/src/caf\ufffd", "v1")


def test_json_refuses_nan() -> None:
    with pytest.raises(ValueError):
        report.print_json({"duration": float("nan")})


def test_non_utf8_names_do_not_crash_the_table() -> None:
    name = os.fsdecode(b"READ\xffME.md")
    for md in (MD, "no blocks"):
        steps = [prepare(b) for b in parse(md)]
        r = _strict(name, steps, {0: BlockResult(1, "boom\n", 1, 0.1)})
        out = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")  # strict, like a real stdout
        with redirect_stdout(out):
            report.print_table(r)
        out.flush()
        assert "READ\ufffdME.md" in out.buffer.getvalue().decode()


def test_no_table_line_is_a_workflow_command(capsys: pytest.CaptureFixture[str]) -> None:
    evil = "::error::pwned"
    md = f"```sh\necho hi\n```\n\n```\n{evil}\n```\n\n```{evil}\nx\n```\n"
    steps = prepare_all(parse(md), md)
    r = _strict(f"{evil}.md", steps, {0: BlockResult(0, f"{evil}\n  {evil}\n", None, 0.1)},
                     mismatches={0: Mismatch(6, evil, (evil,))})
    report.print_table(r)
    report.print_table(_strict(f" {evil}.md", steps, {}))
    report.print_table(_strict(f"{evil}.md", [], {}))
    lines = capsys.readouterr().out.splitlines()
    assert any(evil in line for line in lines)
    assert [line for line in lines if line.lstrip().startswith("::")] == []
    assert any(line.startswith(f"> {evil}.md:2  ") for line in lines)


@pytest.mark.parametrize(("output", "lines"), [
    ("Done!\r\r\nNext\n", ["Done!", "Next"]),  # a tty adds its own CR to a CRLF
    ("a\r\r\r\n", ["a"]),
    ("10%\r100%\r\nok\r", ["100%", "ok"]),
    ("done\r\x1b[0m\nnext\n", ["done", "next"]),  # a color reset after the CR
    ("\x1b(B\x1b[mplain\x1b)0 text\n", ["plain text"]),  # charsets, as `tput sgr0` prints
])
def test_screen_lines_as_a_terminal_shows_them(output: str, lines: list[str]) -> None:
    assert report.screen_lines(output) == lines


def test_missing_server_command_is_a_missing_tool() -> None:
    # week 2 audit: server failures skipped the missing-tool check
    md = "```sh\nmkdir site\nuvicorn app:app\n```\n"
    result = BlockResult(127, "--- server log (x) ---\nb.sh: line 2: uvicorn: command not found\n", None, 0.1,
                         server_error="exited with 127 before listening")
    [b] = _strict("README.md", [prepare(b) for b in parse(md)], {0: result}).blocks
    assert (b.status, b.line, b.exit_code) == ("fail", 3, 127)
    assert b.detail == ("assumes a tool the README doesn't install: uvicorn "
                        "(server exited with 127 before listening (line 3))")
    assert (b.reason, b.missing_tool, b.server_error) == (
        "assumes a tool", "uvicorn", "exited with 127 before listening")
    # installed on an earlier line of the block, or a crash for another reason
    md = "```sh\npip install uvicorn\nuvicorn app:app\n```\n"
    [b] = _strict("README.md", [prepare(b) for b in parse(md)], {0: result}).blocks
    assert b.detail == "server exited with 127 before listening (line 3)"


# -- week 3 audit ---------------------------------------------------------------


KEY_ERROR = "Traceback (most recent call last):\n  File \"a.py\", line 1\nKeyError: 'OPENAI_API_KEY'\n"


def _after_an_error(command: str, output: str, code: int) -> report.BlockReport:
    """A block whose line 1 printed a bash error, and whose line 2 failed."""
    md = f"```sh\ncd samples && ls\n{command}\n```\n"
    result = BlockResult(code, "b.sh: line 1: cd: samples: No such file or directory\n" + output, 2, 0.1,
                         earlier_error=1)
    return _strict("README.md", prepare_all(parse(md), md), {0: result}, markdown=md).blocks[0]


@pytest.mark.parametrize(("command", "output", "code"), [
    ("python3 ask.py", KEY_ERROR, 1),
    ("git clone git@github.com:o/r.git", "git@github.com: Permission denied (publickey).\n", 128),
    ("make", "make: *** No targets.\n", 2),
])
def test_an_earlier_error_is_the_one_to_report(command: str, output: str, code: int) -> None:
    b = _after_an_error(command, output, code)
    assert (b.status, b.reason, b.line, b.detail) == ("fail", "exit code", 2, f"exit {code} at line 2")


def test_a_missing_tool_is_named_despite_an_earlier_error() -> None:
    b = _after_an_error("uv sync", _not_found("uv", 2), 127)
    assert (b.reason, b.missing_tool, b.line) == ("assumes a tool", "uv", 3)
    # The earlier error may itself be one.
    md = "```sh\nuv sync && ls\npython3 ask.py\n```\n"
    result = BlockResult(1, _not_found("uv", 1) + KEY_ERROR, 2, 0.1, earlier_error=1)
    b = _strict("README.md", prepare_all(parse(md), md), {0: result}, markdown=md).blocks[0]
    assert (b.status, b.missing_tool, b.line) == ("fail", "uv", 2)


def test_a_server_that_exits_0_shows_its_log(capsys: pytest.CaptureFixture[str]) -> None:
    md = "```sh\nuvicorn app:app\n```\n"
    result = BlockResult(0, "config broken\n", None, 0.1, server_error="exited with 0 before listening")
    report.print_table(_strict("README.md", prepare_all(parse(md), md), {0: result}))
    assert "  | config broken" in capsys.readouterr().out


def test_lines_left_out_are_in_the_table_and_the_json(capsys: pytest.CaptureFixture[str]) -> None:
    md = "## Install\n\n```sh\npip install six\n# or\nconda install six\n```\n"
    steps = prepare_all(parse(md), md)
    r = _strict("README.md", steps, {0: BlockResult(0, "", None, 0.5)})
    [block] = report.to_json(r)["blocks"]
    assert block["left_out"] == [{"line": 6, "reason": "alternative to line 4"}]
    assert block["left_out"] == report.plan_json("README.md", steps, _TARGET, True)["blocks"][0]["left_out"]
    assert (block["detail"], block["headings"]) == ("0.5s", ["Install"])
    report.print_table(r)
    assert "pass    0.5s, line 6 left out (alternative to line 4)\n" in capsys.readouterr().out


_TARGET = report.Target("local", None, "/src/demo", None, None)


def test_an_install_in_prose_is_marked_and_noted(capsys: pytest.CaptureFixture[str]) -> None:
    md = "# demo\n\nInstall it with `pip install demo`.\n"
    r = _strict("README.md", prepare_all(parse(md), md), {0: BlockResult(0, "", None, 0.5)})
    obj = report.to_json(r)
    assert obj["blocks"][0]["in_prose"] is True and obj["notes"][0] == r.notes[0]
    report.print_table(r)
    out = capsys.readouterr().out
    assert "0.5s (install command in prose)" in out and f"Note: {r.notes[0]}" in out


def test_plan_json_has_clean_text() -> None:
    md = "```sh\necho \x1b[31mred\n```\n"
    [block] = report.plan_json("README.md", prepare_all(parse(md), md), _TARGET, True)["blocks"]
    assert block["script"] == "echo red\n"


def test_text_cannot_be_reordered_on_screen() -> None:
    evil = "".join(map(chr, [*range(0x202a, 0x202f), *range(0x2066, 0x206a)]))
    assert report.clean(f"a{evil}b") == "ab" == report.clean(f"a{evil}b", one_line=False)
    assert report.screen_lines(f"a{evil}b") == ["ab"]
    for ok in ("\u05e9\u05dc\u05d5\u05dd\u200f!", "\u200ehi", "\U0001f468\u200d\U0001f4bb"):
        assert report.clean(ok) == ok


@pytest.mark.parametrize("line", ["a ##[stop-commands]x", "##\u200b[error]x", "#\x1b[0m#[error]x"])
def test_the_older_command_form_is_broken_up_anywhere_in_a_line(line: str) -> None:
    # The runner looks for "##[" with a search that skips zero-width characters.
    for text in (report.clean(line), report.clean(line, one_line=False)):
        assert "##[" not in text.replace("\u200b", "")


def test_a_hidden_character_does_not_hide_a_command() -> None:
    assert report.clean("\u200b::error::x", one_line=False).startswith("> ")
    assert report.clean("a::b", one_line=False) == "a::b"


def test_json_holds_no_workflow_command(capsys: pytest.CaptureFixture[str]) -> None:
    report.print_json({"output": "a ##[error]x"})
    out = capsys.readouterr().out
    assert "##[" not in out
    assert json.loads(out) == {"output": "a ##[error]x"}


def test_json_keeps_a_bash_pattern_as_it_is(capsys: pytest.CaptureFixture[str]) -> None:
    [step] = [prepare(b) for b in parse("```sh\nv=${path##[a-z]*/}\n```\n")]
    target = report.Target("local", None, "x", None, None)
    report.print_json(report.plan_json("README.md", [step], target, True))
    assert json.loads(capsys.readouterr().out)["blocks"][0]["script"] == "v=${path##[a-z]*/}\n"


def _build(md: str, *results: BlockResult, own: Collection[str] = (), strict: bool = True,
           **more: Any) -> list[report.BlockReport]:
    steps = prepare_all(parse(md), md)
    return report.build("README.md", steps, dict(enumerate(results)), markdown=md, own=own, strict=strict,
                        **more).blocks


@pytest.mark.parametrize("output", [
    "OSError: [Errno 98] Address already in use\n",
    "Error: listen EADDRINUSE: address already in use :::3000\n",
    "ERROR: [Errno 98] error while attempting to bind on address ('0.0.0.0', 8000): address already in use\n",
    "Watching for file changes with StatReloader\nError: That port is already in use.\n",
    "demo: cannot listen on port 8080: the port is already in use by another program; choose another port\n",
    "Port 8000 is already in use\n" + "x\n" * 30, "Error: port 8501 is taken\n",
])
def test_a_port_that_an_earlier_server_of_the_readme_has(output: str) -> None:
    md = "```sh\nuvicorn a:app\n```\n\n```sh\npython3 -m demo\n```\n"
    failed = BlockResult(1, output, 1, 0.1)
    [_, b] = _build(md, BlockResult(0, "", None, 0.1, port=8000), failed)
    assert (b.status, b.reason, b.detail) == (
        "couldn't-verify", "port taken", "port taken by line 2's server (exit 1 at line 6)")
    # A program that goes on with another port failed for something else.
    other = BlockResult(1, "Port 8000 is in use, trying another one...\nError: no module 'react'\n", 1, 0.1)
    assert _build(md, BlockResult(0, "", None, 0.1, port=8000), other)[1].status == "fail"
    # Not one of the README's own servers.
    [_, b] = _build(md, BlockResult(0, "", None, 0.1), failed)
    assert (b.status, b.reason) == ("fail", "exit code")


def test_a_command_shown_before_its_install_leaves_the_rest_as_it_is() -> None:
    md = "```sh\n{}demo x\n```\n\n```sh\npip install demo\n```\n"
    failed = BlockResult(1, "ERROR: no matching distribution\n", 1, 0.1)
    first = BlockResult(127, _not_found("demo", 1), 1, 0.1)
    [a, b] = _build(md.format(""), first, failed, own={"demo"})
    assert (a.reason, b.status) == ("installed further down", "fail")
    # Only an install can't have needed it: this may be a folder that `demo x` makes.
    cd = BlockResult(1, "cd: out: No such file or directory\n", 1, 0.1)
    [a, b] = _build("```sh\ndemo x\n```\n\n```sh\ncd out\n```\n\n```sh\npip install demo\n```\n",
                    first, cd, own={"demo"})[:2]
    assert (a.reason, b.reason) == ("installed further down", "may depend on an earlier step")
    # What the block did before may matter.
    second = BlockResult(127, _not_found("demo", 2), 2, 0.1)
    [a, b] = _build(md.format("cd x\n"), second, failed, own={"demo"})
    assert (a.reason, b.reason) == ("installed further down", "may depend on an earlier step")


SHOWN = "```console\n$ demo status\n```\n\n"


def _no_systemd(line: int) -> BlockResult:
    return BlockResult(1, "System has not been booted with systemd as init system (PID 1). Can't operate.\n"
                          "make: *** [Makefile:9: install] Error 1\n", line, 0.1)


def _with_builds(md: str, *results: BlockResult, tools: Collection[str] = ("demo",), other: int = 1000,
                 **more: Any) -> list[report.BlockReport]:
    return _build(md, *results, strict=False,
                  builds=lambda tool, line: tool in tools and line < other, **more)


NOT_THERE = BlockResult(127, _not_found("demo", 1), 1, 0.1)


@pytest.mark.parametrize("install", [
    "make\nsudo make install", "make\nsudo install -m755 build/demo /usr/local/bin/",
    "make\nsudo ./install.sh", "make\nbash -e install.sh", "make\nsudo cp demo /usr/local/sbin/demo",
    "make deb\nsudo apt-get install -y ./demo_1.0_all.deb", "make deb\nsudo dpkg -i ../*.deb",
    "make\ncmake --install build", "cd demo\ncargo install --path crates/demo",
    "cd demo\ngo install ./cmd/demo", "ninja -C build\nsudo ninja -C build install"])
def test_a_command_of_the_projects_own_names_the_step_that_should_install_it(install: str) -> None:
    md = f"{SHOWN}```sh\n{install}\n```\n"
    first, second = _with_builds(md, NOT_THERE, _no_systemd(2))
    assert (first.status, first.reason, first.missing_tool, first.evidence) == (
        "couldn't-verify", "installed further down", "demo", None)
    assert (first.line, first.waits_for) == (2, 7)
    assert first.detail == "installed further down: demo, by line 7, which needs systemd (exit 127 at line 2)"
    assert second.reason == "systemd"
    # Where the install works, or was never tried, no step went wrong, but it is there.
    line = 6 + install.count("\n")
    for later in ([BlockResult(0, "", None, 0.1)], []):
        for strict in (True, False):
            b = _build(md, NOT_THERE, *later, strict=strict, builds=lambda *_: True)[0]
            assert (b.status, b.reason) == (("fail", "assumes a tool") if strict else (
                "couldn't-verify", "unclear error"))
            assert b.waits_for is None
            assert b.detail.startswith(
                f"uses a tool that the README installs only further down: demo, at line {line}")


@pytest.mark.parametrize(("below", "more"), [
    ("make build", {}), ("make -C other install", {}),
    # cli.py says from where on it may be another clone's.
    ("git clone https://x.dev/other\ncd other\nmake install", {"other": 6}),
    ("make install", {"tools": ()}), ("# macOS\n./install.sh", {})])
def test_an_install_below_that_is_of_something_else(below: str, more: dict[str, Any]) -> None:
    b = _with_builds(f"{SHOWN}```sh\n{below}\n```\n", NOT_THERE, **more)[0]
    assert b.detail.startswith("assumes a tool the README doesn't install: demo (")


def test_a_command_of_the_python_package_names_the_step_that_should_install_it() -> None:
    b = _build(f"{SHOWN}```sh\npip install demo && demo setup\n```\n", NOT_THERE, _no_systemd(1),
               own={"demo"}, builds=lambda *_: False)[0]
    assert b.detail == "installed further down: demo, by line 6, which needs systemd (exit 127 at line 2)"
    assert (b.reason, b.waits_for) == ("installed further down", 6)


def test_a_command_that_pipenv_installs_is_not_said_to_have_no_install() -> None:
    md = f"```sh\npipenv install -e .\n```\n\n```sh\npipenv install -r dev.txt\n```\n\n{SHOWN}"
    failed = BlockResult(1, "OSError: Requirements file not found: dev.txt\n", 1, 0.1)
    b = _with_builds(md, BlockResult(0, "", None, 0.1), failed, NOT_THERE)[2]
    assert b.detail == "may depend on line 6 (exit 127 at line 10)"


def test_only_the_words_change_so_a_missing_install_still_fails_with_strict() -> None:
    md = f"{SHOWN}```sh\nsudo make install\n```\n"
    b = _build(md, NOT_THERE, _no_systemd(1), builds=lambda *_: True)[0]
    assert (b.status, b.reason) == ("fail", "assumes a tool")


def test_the_install_that_waits_for_another_step_is_named_with_it() -> None:
    md = f"{SHOWN}```sh\nmake deps\n```\n\n```sh\nsudo make install\n```\n\n```sh\ndemo status\n```\n"
    bad = BlockResult(1, "demo.c:1: it went wrong\n", 1, 0.1)
    first, _, _, last = _with_builds(md, NOT_THERE, bad, bad, NOT_THERE)
    assert first.waits_for == last.waits_for == 6
    assert first.detail == (
        "installed further down: demo, by line 10, which may depend on line 6 (exit 127 at line 2)")
    # Not "a tool the README doesn't install".
    assert last.detail == "may depend on line 6 (exit 127 at line 14)"
    *_, last = _with_builds(md.replace("sudo make install", "make x"), NOT_THERE, bad, bad, NOT_THERE)
    assert last.detail == ("may depend on line 6 (assumes a tool the README doesn't install: demo "
                           "(exit 127 at line 14))")


def test_the_line_that_installs_is_named_with_the_one_above_it_that_failed() -> None:
    md = f"{SHOWN}```console\n$ make deps\n$ make\n$ sudo make install\n```\n"
    b = _with_builds(md, NOT_THERE, BlockResult(1, "it went wrong\n", 1, 0.1))[0]
    assert b.waits_for == 6 and b.detail == (
        "installed further down: demo, by line 8, which needs line 6 to work first (exit 127 at line 2)")


def test_a_run_that_goes_on_does_not_go_by_these_words() -> None:
    md = f"{SHOWN}```sh\nsudo make install\n```\n"
    assert _build(md, NOT_THERE, _no_systemd(1), strict=False)[0].reason == "unclear error"


def test_a_step_never_waits_for_one_that_waits_for_it() -> None:
    md = "```sh\ncd x\ndemo build\n```\n\n```sh\nsudo make install\n```\n"
    missing = BlockResult(127, _not_found("demo", 2), 2, 0.1)
    first, second = _with_builds(md, missing, BlockResult(1, "it went wrong\n", 1, 0.1))
    assert (first.reason, first.waits_for, second.waits_for) == ("unclear error", None, 3)


@pytest.mark.parametrize("other", [
    "make", "make install-deps", "make uninstall", "make -n install", "cp demo.toml ~/bin/", "~/.fzf/install",
    "cp demo ~/.config/", "cp build/bin/demo ~/backup/demo", "mv /usr/local/bin/demo /tmp/",
    "pip install widget", "sudo apt install widget", "sudo install -d /usr/local/bin",
    "sudo dpkg -i widget_1.0.deb", "sudo dpkg -i demo-common_1.0.deb", "sudo make -C deps/libfoo install",
    "sudo make -C libfoo install", "cmake --install build/libfoo", "cargo install --path crates/demo-server",
    "go install ./cmd/mockgen", "bash install.sh --uninstall", "./install.sh --help"])
def test_a_step_that_installs_something_else_is_not_named(other: str) -> None:
    assert _with_builds(f"{SHOWN}```sh\n{other}\n```\n", NOT_THERE, _no_systemd(1))[0].waits_for is None


def test_a_tool_of_somebody_else_is_still_missing_whatever_make_installs() -> None:
    make = "```sh\nsudo make install\n```\n"

    def names(md: str, tool: str = "demo", **more: Any) -> bool:
        missing = BlockResult(127, _not_found(tool, 1), 1, 0.1)
        return _with_builds(md, missing, _no_systemd(1), **more)[0].reason == "installed further down"
    assert names(f"{SHOWN}{make}")
    assert not names(f"{SHOWN}{make}", other=5)  # after a `git clone` of another project
    assert not names(f"```sh\nwidget x\n```\n\n{make}", "widget")
    # Common ones never are the project's, also if a file of it is called that.
    assert not names(f"```sh\nuv sync\n```\n\n{make}", "uv", tools={"uv"})
    assert not names(f"You need [widget](https://widget.dev) installed.\n\n```sh\nwidget x\n```\n\n{make}",
                     "widget", tools={"widget"})
    # Not if it was to be there already.
    good = BlockResult(0, "", None, 0.1)
    assert _with_builds(f"{make}\n{SHOWN}{make}", good, NOT_THERE, _no_systemd(1))[1].waits_for is None
    third = BlockResult(127, _not_found("demo", 2), 2, 0.1)
    assert _with_builds(f"```sh\nsudo make install\ndemo x\n```\n\n{make}", third,
                        _no_systemd(1))[0].waits_for is None


def test_the_repos_own_command_and_an_install_from_its_folder() -> None:
    md = "```sh\n{}\n```\n\n```sh\n{}\n```\n"
    missing, ok = BlockResult(127, _not_found("demo", 1), 1, 0.1), BlockResult(0, "", None, 0.1)
    b = _build(md.format("demo --help", "pip install -e ."), missing, ok, own={"demo"})[0]
    assert (b.status, b.reason) == ("couldn't-verify", "installed further down")
    b = _build(md.format("pip install -e .", "demo --help"), ok, missing, own={"demo"})[1]
    assert (b.status, b.reason, b.missing_tool) == ("fail", "exit code", "demo")
    # Another tool doesn't come from there.
    assert _build(md.format("pip install -e .", "demo --help"), ok, missing)[1].reason == "assumes a tool"


def test_a_command_shown_before_its_install_excuses_only_a_missing_file() -> None:
    md = "```sh\ndemo x\n```\n\n```sh\npip install demo\n```\n\n```sh\npython -m other\n```\n"
    first, ok = BlockResult(127, _not_found("demo", 1), 1, 0.1), BlockResult(0, "", None, 0.1)
    assert _build(md, first, ok, BlockResult(1, "boom\n", 1, 0.1), own={"demo"})[2].status == "fail"
    gone = BlockResult(1, "open out/a: no such file or directory\n", 1, 0.1)
    assert _build(md, first, ok, gone, own={"demo"})[2].reason == "may depend on an earlier step"


def test_a_server_that_the_readme_stopped_has_no_port() -> None:
    md = "```sh\nuvicorn a:app\n```\n\n```sh\npkill uvicorn\n```\n\n```sh\npython3 -m demo\n```\n"
    taken = BlockResult(1, "OSError: [Errno 98] Address already in use\n", 1, 0.1)
    b = _build(md, BlockResult(0, "", None, 0.1, port=8000), BlockResult(0, "", None, 0.1), taken)[2]
    assert (b.status, b.reason) == ("fail", "exit code")


def test_steps_for_contributors_do_not_keep_a_readme_from_passing() -> None:
    md = "# Demo\n\n## Usage\n\n```sh\ndemo\n```\n\n## Development\n\n```sh\nuv sync\n```\n"
    steps = prepare_all(parse(md), md)
    missing = BlockResult(127, "/tmp/unrot/block_2.sh: line 1: uv: command not found\n", 1, 0.1)
    ok = BlockResult(0, "", None, 0.1)
    r = report.build("README.md", steps, {0: ok, 1: missing}, markdown=md)
    assert [b.status for b in r.blocks] == ["pass", "couldn't-verify"] and r.verdict == "pass"
    assert report.to_json(r)["notes"][0] == "not verified, but only for contributors: line 12"
    # Nothing for users passed, or something for them couldn't be verified.
    only = md.replace("## Usage", "## Contributing")
    assert report.build("README.md", prepare_all(parse(only), only), {0: ok, 1: missing},
                        markdown=only).verdict == "couldn't-verify"
    asks = md.replace("```sh\ndemo\n", "```sh\npip install demo\n```\n\n```sh\ndemo <file>\n")
    r = report.build("README.md", prepare_all(parse(asks), asks), {0: ok, 2: missing}, markdown=asks)
    assert r.verdict == "works-so-far" and report.to_json(r)["notes"][:2] == [
        "left for the reader to check: line 10 (has a blank for the reader to fill in)",
        "not verified, but only for contributors: line 16"]


def test_a_module_of_the_project_is_its_own_command() -> None:
    md = "# Demo\n\n```sh\npip install my-demo\n```\n\n## Development\n\n```sh\nuv run -m my_demo.x\n```\n"
    steps = prepare_all(parse(md), md)
    ok, bad = BlockResult(0, "", None, 0.1), BlockResult(1, "boom\n", 1, 0.1)
    for text, verdict in ((md, "couldn't-verify"), (md.replace("my_demo.x", "tools.x"), "pass")):
        steps = prepare_all(parse(text), text)
        r = report.build("README.md", steps, {0: ok, 1: bad}, markdown=text, own={"my-demo"})
        assert (r.verdict, r.blocks[1].for_contributors) == (verdict, True)


_NONE = "ERROR: No matching distribution found for acme\n"


@pytest.mark.parametrize(("above", "code", "output", "status"), [
    ("If you get an error that it can't find `x.h`, try:", "pip install acme", _NONE, "couldn't-verify"),
    ("If you see problems, run:", "pip install acme\ndemo fix", _NONE, "fail"),
    ("If you like it, run:", "pip install acme", _NONE, "fail"),
    ("If you see no errors, add the plugin:", "pip install acme", _NONE, "fail"),
    ("The SDK is not on public PyPI. Get it from its vendor:", "pip install acme", _NONE, "couldn't-verify"),
])
def test_a_step_for_some_readers_fails_for_none(above: str, code: str, output: str, status: str) -> None:
    md = f"# Demo\n\n{above}\n\n```sh\n{code}\n```\n"
    r = report.build("README.md", prepare_all(parse(md), md), {0: BlockResult(2, output, 1, 0.1)},
                     markdown=md, own={"demo"})
    assert r.blocks[0].status == status, r.blocks[0].detail


@pytest.mark.parametrize(("above", "code"), [
    ("## Creating a release", "demo run"), ("## Release process", "uvx demo run"),
    ("## Usage\n\nRun this before opening a pull request:", "demo run"),
])
def test_a_tool_for_releases_or_reviews_shows_its_users_how(above: str, code: str) -> None:
    md = f"# Shipping Helper\n\n{above}\n\n```sh\n{code}\n```\n"
    output = ("usage: demo [-h] {check}\n"
              "demo: error: argument cmd: invalid choice: 'run' (choose from check)\n")
    r = report.build("README.md", prepare_all(parse(md), md), {0: BlockResult(2, output, 1, 0.1)},
                     markdown=md, own={"demo"})
    assert r.blocks[0].status == "fail" and not r.blocks[0].for_contributors


def _judged(md: str, *results: BlockResult, **more: Any) -> report.RunReport:
    """The report when the blocks that run end like this."""
    steps = prepare_all(parse(md), md)
    runs = [s.block.index for s in steps if (s.script or "").strip()]
    done = dict(zip(runs, results, strict=False))
    return report.build("README.md", steps, done, markdown=md, own={"demo"}, **more)


def test_a_blank_in_the_address_of_the_project_is_for_the_reader() -> None:
    md = ("# Demo\n\n```sh\ngit clone https://github.com/yourusername/demo.git\ncd demo\npip install .\n"
          "```\n\n```sh\ndemo x\n```\n")
    steps = prepare_all(parse(md), md, own={"demo"})
    works, fails = BlockResult(0, "", None, 0.1), BlockResult(2, "Error: No such command 'x'.\n", 1, 0.1)
    r = report.build("README.md", steps, {0: works, 1: works}, markdown=md, own={"demo"})
    assert [(b.status, b.reason, b.line) for b in r.blocks] == [
        ("couldn't-verify", "placeholder", 4), ("pass", None, None)]
    assert r.verdict == "works-so-far"
    # The later steps had the project: nothing to excuse them with.
    assert report.build("README.md", steps, {0: works, 1: fails}, markdown=md, own={"demo"}).verdict == "fail"


@pytest.mark.parametrize(("command", "output", "excused"), [
    ("pip install -r back/requirements.txt", "ERROR: Could not open requirements file: [Errno 2] No such "
     "file or directory: 'back/requirements.txt'", True),
    ("python tools/x.py", "python: can't open file '/home/ubuntu/demo/tools/x.py': [Errno 2] No such file or "
     "directory", True),
    ("cd tools", "bash: cd: tools: No such file or directory", True),
    ("pytest tests", "ERROR: file or directory not found: tests", True),
    # Not in the project.
    ("python /srv/x.py", "python: can't open file '/srv/x.py': [Errno 2] No such file or directory", False),
    ("cat ~/x.conf", "cat: /home/ubuntu/x.conf: No such file or directory", False),
    # Another program, a header or a library, and one in passing.
    ("python x.py", "FileNotFoundError: [Errno 2] No such file or directory: 'sox'", False),
    ("gcc x.c", "x.c:1:10: fatal error: portaudio.h: No such file or directory\n"
     "compilation terminated.", False),
    ("python x.py", "ImportError: libGL.so.1: cannot open shared object file: No such file or "
     "directory", False),
    ("demo --x", "cat: x.toml: No such file or directory\ndemo: error: unrecognized arguments: --x", False),
    ("python -m demo", "cat: x.toml: No such file or directory\nTraceback (most recent call last):\n"
     "ModuleNotFoundError: No module named 'zz_missing'", False),
    ("pip install nosuch", "cat: x.conf: No such file or directory\nERROR: No matching distribution found "
     "for nosuch", False),
])
def test_what_unrots_copy_of_the_project_may_lack(command: str, output: str, excused: bool) -> None:
    md = ("# Demo\n\n```sh\ngit clone https://github.com/yourusername/demo.git\ncd demo\n```\n\n"
          f"```sh\n{command}\n```\n")
    steps = prepare_all(parse(md), md, own={"demo"})
    ends = {0: BlockResult(0, "", None, 0.1), 1: BlockResult(1, f"{output}\n", 1, 0.1)}
    b = report.build("README.md", steps, ends, markdown=md, own={"demo"}).blocks[1]
    assert ("`yourusername` in line 4" in b.detail) == excused
    assert not excused or b.status == "couldn't-verify"
    real = md.replace("yourusername", "org")
    if not excused:  # as after any other clone
        steps = prepare_all(parse(real), real, own={"demo"})
        other = report.build("README.md", steps, ends, markdown=real, own={"demo"}).blocks[1]
        assert b.status == other.status




GOOD, BAD = BlockResult(0, "", None, 0.1), BlockResult(1, "odd\n", 1, 0.1)
FIRST = "# Demo\n\n## Install\n\n```sh\npip install demo\n```\n\n"


@pytest.mark.parametrize(("code", "verdict"), [
    ("export DEMO_KEY=your-key", "pass"),
    ("export DEMO_KEY=your-key\nexport DEMO_URL=http://localhost", "pass"),
    ("echo 'export DEMO_KEY=\"your-key\"' >> ~/.zshrc && source ~/.zshrc", "pass"),
    ("export DEMO_KEY=your-key\ndemo run", "works-so-far"),
    ("DEMO_KEY=your-key demo run", "works-so-far"),
    ("demo login --key your-key", "works-so-far"),
    ("echo Hello your-name", "works-so-far"),
    (". /path/to/venv/bin/activate", "works-so-far"),
])
def test_a_step_that_only_sets_a_key(code: str, verdict: str) -> None:
    r = _judged(f"{FIRST}## Key\n\n```sh\n{code}\n```\n", GOOD)
    assert r.verdict == verdict and r.blocks[1].status == "couldn't-verify"
    noted = "not verified, but only sets a value of the reader's own: line 12" in report.to_json(r)["notes"]
    assert noted is (verdict == "pass")


@pytest.mark.parametrize(("about", "output", "verdict"), [
    ("Checks your Django project.", "ModuleNotFoundError: No module named 'django'", "couldn't-verify"),
    ("Checks projects.", "ModuleNotFoundError: No module named 'django'", "fail"),
    ("Checks projects.", "UnboundLocalError: cannot access local variable 'x'", "couldn't-verify"),
    ("Checks projects.", "NameError: name 'x' is not defined", "fail"),
])
def test_a_program_in_an_empty_folder_of_the_readers(about: str, output: str, verdict: str) -> None:
    trace = ('Traceback (most recent call last):\n  File "/usr/local/lib/python3.12/site-packages/demo/a.py"'
             f", line 1, in <module>\n    x\n{output}\n")
    md = f"{FIRST}{about}\n\n```sh\ncd your-project\ndemo init\n```\n"
    assert _judged(md, GOOD, BlockResult(1, trace, 2, 0.1)).verdict == verdict


def test_a_long_line_of_dots_takes_no_time() -> None:
    long = "\n".join(c * 1000 for c in ".-/\u2501" * 16)
    with cpu_limit(1):
        report.print_table(_judged(FIRST, BlockResult(1, long, 1, 0.1)))


def test_an_endless_line_does_not_push_the_rest_away(capsys: pytest.CaptureFixture[str]) -> None:
    said = BlockResult(1, "x" * 60_000 + " the end\n", 1, 0.1)
    report.print_table(_judged("```sh\ndemo x\n```\n", said))
    out = capsys.readouterr().out
    assert len(out) < 2000 and "xxx ... xxx" in out and "xxx the end\n" in out


@pytest.mark.parametrize(("md", "says"), [
    ("1. Get it:\n\n    ```sh\n    demo x\n    ```\n\n    Then:\n\n    ```sh\n    demo y\n    ```\n2. Use\n",
     "Indent it by 4 spaces,"),
    ("- Get it:\n\n      demo x\n\n  Then:\n\n  ```sh\n  demo y\n  ```\n", "Indent it by 2 spaces,"),
    ("-\tGet it:\n\n\t```sh\n\tdemo x\n\t```\n\n\t```sh\n\tdemo y\n\t```\n",
     "Indent it as far as the block,"),
    ("> [!TIP]\n> ```sh\n> demo x\n> ```\n>\n> ```sh\n> demo y\n> ```\n", "with the `>`"),
    ("```sh\ndemo x\n```\n\n```sh\ndemo y\n```\n", ""),
    ("Get it:\n\n    demo x\n\nThen:\n\n```sh\ndemo y\n```\n", ""),
])
def test_a_comment_put_where_the_report_says_leaves_out_that_block_alone(md: str, says: str) -> None:
    b = _judged(md, BAD).blocks[0]
    advice = report.in_front(b)
    assert says in advice and bool(says) == bool(advice)
    lines = md.split("\n")
    lines.insert(b.opens - 1, b.beside + report.SKIP_COMMENT)
    before, after = parse(md), parse("\n".join(lines))
    assert [(a.text, a.directive) for a in after] == [
        (a.text, 'skip "why"' if a.index == 0 else None) for a in before]


def test_a_step_that_says_it_waits_for_one_that_only_the_reader_can_do() -> None:
    md = f"{FIRST}```sh\ndemo init <key>\n```\n\n```sh\ndemo send\n```\n\n```sh\ndemo send --all\n```\n"
    says = BlockResult(1, "demo is not set up. Run `demo init` first.\n", 1, 0.1)
    r = _judged(md, GOOD, says, says)
    assert r.verdict == "works-so-far"
    assert [b.reason for b in r.blocks[1:]] == ["placeholder"] * 3
    assert r.blocks[2].detail == "placeholder, as line 10 does (exit 1 at line 14)"
    assert report.in_words(r.blocks[2].detail) == (
        "needs line 10 to work first, which has a blank for the reader to fill in (exit 1 at line 14)")
    # Any other error may be the README's mistake.
    r = _judged(md, GOOD, says, BAD)
    assert (r.verdict, r.blocks[3].reason) == ("couldn't-verify", "may depend on an earlier step")
    # What failed for a reason of its own that isn't clear excuses nothing.
    unclear = md.replace("demo init <key>", "demo init")
    assert _judged(unclear, GOOD, BAD, says, says).verdict == "couldn't-verify"


@pytest.mark.parametrize(("undone", "command", "says", "reason"), [
    ("demo scan /path/to/app/a.abc", "python draw.py a.abc", "a.abc does not exist", "placeholder"),
    ("$ demo init <key>", "$ demo send", "no token: run `demo init` first", "placeholder"),
    ("demo init <key> --output app", "demo send app/x.json", "app/x.json does not exist", "placeholder"),
    ("demo scan <key>", "demo lint jobs.yaml", "file jobs.yaml not found", "needs your file"),
    # The README may have the wrong name, or leave out a step.
    ("demo scan <key> a.kt", "demo draw a.kt", "a.kt does not exist", None),
    ("demo init <key>", "demo send app/x.json", "app/x.json does not exist", None),
])
def test_an_error_that_shows_what_a_step_that_only_the_reader_can_do_would_have_made(
        undone: str, command: str, says: str, reason: str | None) -> None:
    r = _judged(f"{FIRST}```sh\n{undone}\n```\n\n```sh\n{command}\n```\n", GOOD,
                BlockResult(1, f"Error: {says}\n", 1, 0.1))
    assert (r.verdict, r.blocks[-1].reason) == (("works-so-far", reason) if reason else (
        "couldn't-verify", "may depend on an earlier step"))


@pytest.mark.parametrize(("earlier", "command", "path", "verdict"), [
    ("demo lint --all", "demo lint jobs.yaml", "jobs.yaml", "works-so-far"),
    ("demo lint --all", "demo check $HOME/notes", "~/notes", "works-so-far"),
    # An earlier step may have left it, by another name.
    ("demo init --db replacements.json", "demo show --db replacement.json", "replacement.json", None),
    ("demo init", "demo validate flow.yaml", "flow.yaml", None),
    ("demo init shop\ncd shop", "demo check shop.yaml", "shop.yaml", None),
    ("demo export -o jobs.yml", "demo lint jobs.yaml", "jobs.yaml", None),
    ("cat > jobs.yml <<'X'\na: 1\nX", "demo lint jobs.yaml", "jobs.yaml", None),
    ("demo export --out ./sites", "demo check ./site", "./site", None),
    ("git clone https://x.dev/demo\ncd demo", "demo lint openapi.yaml", "openapi.yaml", None),
    ("git clone https://x.dev/demo\ncd demo", "demo load seed.sql", "seed.sql", None),
    ("demo init", 'DEMO_HOME="$HOME/notes" demo doctor', "~/notes", None),
    ("git clone https://x.dev/demo $HOME/demo-src", "demo check $HOME/demo_src", "~/demo_src", None),
    ("git clone https://x.dev/demo ~/demo-src", "demo check ~/demo_src", "~/demo_src", None),
])
def test_a_file_that_an_earlier_step_may_have_made_by_another_name(
        earlier: str, command: str, path: str, verdict: str | None) -> None:
    gone = f"Error: not a directory: {path.replace('~', '/home/ubuntu')}: No such file or directory\n"
    r = _judged(f"{FIRST}```sh\n{earlier}\n```\n\n```sh\n{command}\n```\n", GOOD, GOOD,
                BlockResult(1, gone, 1, 0.1))
    assert r.verdict == (verdict or "couldn't-verify")
    assert (r.blocks[-1].reason == "needs your file") is (verdict is not None)


@pytest.mark.parametrize(("earlier", "undone", "verdict"), [
    ("demo x", "demo scan my-data.csv a.abc", "works-so-far"),
    ("mkdir out", "demo scan my-data.csv a.abc", "couldn't-verify"),
    ("mkdir out", "demo scan /path/to/app/a.abc", "works-so-far"),  # the README says where that one is
])
def test_a_file_that_a_step_with_the_readers_own_was_given_too(
        earlier: str, undone: str, verdict: str) -> None:
    md = f"{FIRST}```sh\n{earlier}\n```\n\n```sh\n{undone}\n```\n\n```sh\npython draw.py a.abc\n```\n"
    gone = BlockResult(1, "Error: a.abc does not exist\n", 1, 0.1)
    assert _judged(md, GOOD, GOOD, gone).verdict == verdict


@pytest.mark.parametrize(("name", "yours"), [
    ("pipelnie.yaml", False), ("pipelines.yaml", False), ("pipeline.yml", False), ("flow.yaml", True)])
def test_a_file_whose_name_is_a_typo_away_from_one_of_the_repo(name: str, yours: bool) -> None:
    md = f"{FIRST}```sh\ndemo validate {name}\n```\n"
    steps = prepare_all(parse(md), md, {"pipeline.yaml"}.__contains__)
    assert (steps[-1].unverified == "needs your file") is yours
    gone = BlockResult(1, f"Error: {name}: No such file or directory\n", 1, 0.1)
    r = report.build("README.md", steps, {0: GOOD, 1: gone}, markdown=md, own={"demo"})
    assert r.verdict == ("works-so-far" if yours else "couldn't-verify")


def test_a_program_that_is_not_set_up_after_a_step_that_only_the_reader_can_do() -> None:
    md = f"{FIRST}```sh\ndemo login <key>\n```\n\n```sh\ndemo status\n```\n\n```sh\ndemo send\n```\n"
    says = BlockResult(1, "Error: No saved connection.\n", 1, 0.1)
    r = _judged(md, GOOD, GOOD, says)
    assert (r.verdict, r.blocks[3].detail) == ("works-so-far", "secret, as line 10 does (exit 1 at line 18)")
    # What went wrong in between may be why.
    r = _judged(md, GOOD, BAD, says)
    assert (r.verdict, r.blocks[3].reason) == ("couldn't-verify", "may depend on an earlier step")


@pytest.mark.parametrize(("code", "verdict"), [
    ("```sh\nexport DEMO_URL=<url>\n```\n\n```sh\ndemo run\n```", "works-so-far"),
    # A README that only speaks of it may have it wrong, or leave out the step.
    ("`DEMO_URL` is optional.\n\n```sh\ndemo run\n```", "couldn't-verify"),
    ("`demo init` writes `DEMO_URL`.\n\n```sh\ndemo run\n```", "couldn't-verify"),
    ("```sh\ndemo run\n```\n\n```sh\nexport DEMO_URL=<url>\n```", "couldn't-verify"),
])
def test_a_setting_that_only_the_reader_knows(code: str, verdict: str) -> None:
    r = _judged(f"{FIRST}{code}\n", GOOD, BlockResult(1, "Error: DEMO_URL is not set\n", 1, 0.1))
    assert r.verdict == verdict
    if verdict == "works-so-far":
        assert r.blocks[2].detail == "placeholder, as line 10 does (exit 1 at line 14)"
        assert "DEMO_URL is not set" in (r.blocks[2].output or "")


def test_a_setting_that_a_table_lists() -> None:
    md = f"{FIRST}```sh\ndemo run\n```\n\n| Name | |\n|---|---|\n| `DEMO_URL` | Your server |\n"
    r = _judged(md, GOOD, BlockResult(1, "Error: DEMO_URL is not set\n", 1, 0.1))
    assert (r.verdict, r.blocks[1].detail) == (
        "works-so-far", "placeholder: DEMO_URL, which the README names (exit 1 at line 10)")


@pytest.mark.parametrize(("says", "verdict"), [
    ("It needs [Redis](https://redis.io).", "works-so-far"), ("It is fast.", "couldn't-verify")])
def test_a_server_that_is_not_there(says: str, verdict: str) -> None:
    refused = BlockResult(1, "Error: connect ECONNREFUSED 127.0.0.1:6379\n", 1, 0.1)
    r = _judged(f"{FIRST}{says}\n\n```sh\ndemo run\n```\n", GOOD, refused)
    assert r.verdict == verdict


def test_no_parser_is_asked_about_what_the_readme_shows_refused() -> None:
    md = (f"{FIRST}```console\n$ demo up\n$ demo list --al\ndemo: error: unrecognized arguments: --al\n"
          "$ demo show --al\n```\n")
    steps = prepare_all(parse(md), md)
    r = _judged(md, GOOD, BlockResult(1, "Error: DEMO_API_KEY is not set\n", 1, 0.1))
    assert [c.line for c in report.lines_not_tried(r, steps, ["demo"], {"demo"})] == [10, 13]


@pytest.mark.parametrize(("says", "name", "verdict"), [
    ("## Requirements\n\n- [Blender](https://blender.org)", "Blender", "works-so-far"),
    # It may be the project's own.
    ("The Engine listens on port 80.", "Engine", "couldn't-verify"),
    ("It talks to its Hub.", "Hub", "couldn't-verify"),
    ("The Network needs care.", "Network", "couldn't-verify"),
    ("- [Blender](https://blender.org)\n\n```sh\ndemo serve\n```", "Blender", "couldn't-verify"),
])
def test_a_program_that_must_run_first(says: str, name: str, verdict: str) -> None:
    fails = BlockResult(1, f"Error: Failed to connect to {name}: Connection refused\n", 1, 0.1)
    r = _judged(f"{FIRST}{says}\n\n```sh\ndemo run\n```\n", GOOD, *[GOOD] * ("serve" in says), fails)
    assert r.verdict == verdict


def test_a_release_file_that_the_reader_downloads() -> None:
    md = (f"{FIRST}Or download `demo-linux-x64` from the [releases](https://x.org/releases):\n\n"
          "```sh\nchmod +x demo-linux-x64\n```\n")
    gone = BlockResult(1, "chmod: cannot access 'demo-linux-x64': No such file or directory\n", 1, 0.1)
    r = _judged(md, GOOD, gone)
    assert (r.verdict, r.blocks[1].reason) == ("works-so-far", "needs your file")
    fetched = md.replace("chmod", "curl -LO https://x.org/releases/download/v1/demo_linux_x64\nchmod")
    assert _judged(fetched, GOOD, BlockResult(1, gone.output, 2, 0.1)).verdict == "couldn't-verify"
    built = md.replace("chmod", "demo build demo-linux-x64\nchmod")
    assert _judged(built, GOOD, BlockResult(1, gone.output, 2, 0.1)).verdict == "couldn't-verify"


@pytest.mark.parametrize(("above", "code", "result", "verdict"), [
    ("### From source", "maturin develop", BAD, "works-so-far"),
    ("Or from a local checkout:", "maturin develop", BAD, "works-so-far"),
    ("Then:", "maturin develop", BAD, "couldn't-verify"),
    ("Copy the files from source to target:", "maturin develop", BAD, "couldn't-verify"),
    ("Install it from source, or not: `uv tool install ./demo`.", "maturin develop", BAD, "couldn't-verify"),
    ("### From source", "demo run", BAD, "couldn't-verify"),
    ("### From source", "git clone https://x.org/a/other", BAD, "couldn't-verify"),
    ("### From source", "pip install 'other @ https://x.org/a/other/archive/1.zip'", BAD, "couldn't-verify"),
    ("### From source", "pip install git+https://x.org/a/other", BAD, "couldn't-verify"),
    ("### From source", "pip install other", BAD, "couldn't-verify"),
    ("### From source", "pip install maturin && maturin develop", BAD, "works-so-far"),
])
def test_building_it_from_source_is_left_to_the_reader(
        above: str, code: str, result: BlockResult, verdict: str) -> None:
    r = _judged(f"{FIRST}{above}\n\n```sh\n{code}\n```\n", GOOD, result)
    assert (r.blocks[1].status, r.verdict) == ("couldn't-verify", verdict)
    noted = any(n.startswith("left for the reader to check: line 12") for n in report.to_json(r)["notes"])
    assert noted is (verdict == "works-so-far")
    # Only where the published package was installed.
    r = _judged(f"{FIRST}{above}\n\n```sh\n{code}\n```\n".replace("install demo", "install acme"),
                GOOD, result)
    assert r.verdict == "couldn't-verify"


def test_a_key_does_not_hide_that_the_install_went_wrong() -> None:
    md = "# Demo\n\n```sh\npip install 'demo[gui]'\nexport DEMO_KEY=your-key\n```\n"
    warns = dataclasses.replace(GOOD, output="WARNING: demo 1.0 does not provide the extra 'gui'\n")
    assert (_judged(md, GOOD).verdict, _judged(md, warns).verdict) == ("pass", "couldn't-verify")
    # An extra that the newest release doesn't have: the README's mistake, probably.
    md = md.replace("export DEMO_KEY=your-key", "demo --version")
    r = _judged(md, dataclasses.replace(warns, lacks_extra=True))
    assert (r.verdict, r.sure, r.blocks[0].line) == ("fail", False, 4)
    assert _judged(f"# Demo\n\n## Development\n{md[7:]}", dataclasses.replace(warns, lacks_extra=True)
                   ).verdict != "fail"
    md = md.replace("pip install", "# For development\npip install")
    assert _judged(md, dataclasses.replace(warns, lacks_extra=True)).verdict != "fail"
    # But a maintainer wants to know of those too.
    for lacks, verdict in (True, "fail"), (False, "couldn't-verify"):
        r = _judged(md, dataclasses.replace(warns, lacks_extra=lacks), strict=True)
        assert (r.verdict, r.sure) == (verdict, False)
    # Nor that a command which did run wants one.
    asks = BlockResult(1, "KeyError: 'DEMO_API_KEY'\n", 1, 0.1)
    md = f"{FIRST}Needs an API key.\n\n```sh\nsource ~/.bashrc\n```\n"
    assert _judged(md, GOOD, asks).verdict == "works-so-far"


@pytest.mark.parametrize(("asks", "lacks", "verdict"), [
    ("demo[cli,gui]", ["gui"], "pass"),
    ("demo[cli,gui,web]", ["gui", "web"], "pass"),
    ("demo[cli,gui]", ["cli", "gui"], "fail"),
    ("demo[gui]", ["gui"], "fail"),
    ("demo[cli,gui]' 'demo[gui]", ["gui"], "fail"),
])
def test_one_extra_of_several_that_is_not_there(asks: str, lacks: list[str], verdict: str) -> None:
    md = f"# Demo\n\n```sh\npip install '{asks}'\n```\n"
    output = "".join(f"WARNING: demo 1.0 does not provide the extra '{e}'\n" for e in lacks)
    warns = dataclasses.replace(GOOD, output=output, lacks_extra=True)
    r = _judged(md, warns)
    assert r.verdict == verdict
    assert any("the installer only warns" in n for n in r.notes) == (verdict == "pass")
    assert _judged(md, warns, strict=True).verdict == "fail"
    # Something else went wrong, too.
    also = dataclasses.replace(warns, output=f"{output}cat: x: No such file or directory\n")
    assert _judged(md.replace("\n```\n", "\ncat x; true\n```\n"), also).verdict == "fail"


def test_an_environment_that_the_readme_makes_excuses_no_other_need() -> None:
    md = "# Demo\n\n```sh\nconda create -n demo python=3.12\npip install demo\n```\n\n```sh\ndemo\n```\n"
    r = _judged(md, GOOD, BlockResult(1, "KeyError: 'DEMO_API_KEY'\n", 1, 0.1))
    assert (r.blocks[1].status, r.blocks[1].reason) == ("couldn't-verify", "secret")


def test_the_projects_own_copy_lacks_an_extra() -> None:
    warns = dataclasses.replace(GOOD, lacks_extra=True,
                                output="WARNING: demo 1.0 does not provide the extra 'gui'\n")
    md = "# Demo\n\n{}```sh\npip install '.[gui]'\ndemo --version\n```\n"
    for strict in (False, True):
        r = _judged(md.format(""), warns, strict=strict)
        assert (r.verdict, r.sure, r.blocks[0].line) == ("fail", False, 4)
        # unrot may not be where the reader is.
        for text in "In the `app` folder:\n\n", "```sh\ncd <your folder>\n```\n\n":
            r = _judged(md.format(text), warns, strict=strict)
            assert r.verdict == "couldn't-verify", text
        own = "```sh\ngit clone https://github.com/<you>/demo.git\ncd demo\n```\n\n"
        assert _judged(md.format(own), warns, strict=strict).verdict == "fail"
    # For contributors.
    dev = md.format("## Development\n\n")
    assert _judged(dev, warns).verdict == "couldn't-verify"
    assert _judged(dev, warns, strict=True).verdict == "fail"
    # pipx doesn't show it.
    line = "demo 1.0 does not provide the extra 'gui' (pipx doesn't say so)"
    [b] = _judged(md.format("").replace("pip ", "pipx "), dataclasses.replace(
        GOOD, lacks_extra=True, extra_line=line)).blocks
    assert (b.status, b.line, b.bad_line) == ("fail", 4, line)


@pytest.mark.parametrize(("above", "install", "below", "status"), [
    ("", "pip install demo[gui]", "", "fail"),
    # It shows what pip says, or knows that there is no such extra.
    ("", "pip install demo[gui]", "```\nWARNING: demo 1.0 does not provide the extra 'gui'\n```", ""),
    ("", "pip install demo[gui]", "```\nWARNING: demo 1.0 does not provide the extra 'cli'\n```", "fail"),
    ("The extra comes with the next release:", "pip install demo[gui]", "", ""),
    ("", "pip install demo[gui]  # not released yet", "", ""),
    ("", "# coming soon\npip install demo[gui]", "", ""),
    ("Unreleased notes are in `news`.", "pip install demo[gui]", "", "fail"),
    ("Replace `gui` with one of these:", "pip install demo[gui]", "", ""),
    ("", "pip install demo[gui]", "`gui` is a placeholder.", ""),
    ("", "pip install demo[gui]", "## Colors\n\nReplace `gui` with `cli` in the settings.", "fail"),
    ("Integrations: `gui`", "pip install demo[gui]", "", "fail"),
])
def test_an_extra_that_the_readme_knows_is_missing(above: str, install: str, below: str, status: str) -> None:
    warns = dataclasses.replace(GOOD, lacks_extra=True,
                                output="WARNING: demo 1.0 does not provide the extra 'gui'\n")
    for strict in (False, True):
        r = _judged(f"# Demo\n\n{above}\n\n```sh\n{install}\n```\n\n{below}\n", warns, strict=strict)
        assert r.blocks[0].status == (status or "couldn't-verify")


def test_works_as_far_as_unrot_can_check(capsys) -> None:
    md = f"{FIRST}```sh\ndemo run <file>\n```\n\nThen:\n\n```sh\ndemo login\ndemo list\n```\n"
    r = _judged(md, GOOD)
    assert (r.verdict, r.exit_code) == ("works-so-far", 0)
    report.print_table(r)
    out = capsys.readouterr().out
    assert "README: works as far as unrot can check\n" in out
    assert ("Note: left for the reader to check: line 10 (has a blank for the reader to fill in), "
            "lines 16-17 (needs an API key or password)\n") in out
    # Not if nothing worked, or something went wrong that may be the README's mistake.
    more = f"{md}\n## More\n\n```sh\ndemo list\n```\n"
    alone = "# Demo\n\n```sh\ndemo run <file>\n```\n"
    for text, results in ((more, (GOOD, BAD)), (alone, ())):
        r = _judged(text, *results)
        assert r.verdict == "couldn't-verify" and not any("left for" in n for n in report.to_json(r)["notes"])


def test_a_file_that_only_the_reader_has() -> None:
    def ends(code: str, output: str, first: str = "") -> str | None:
        r = _judged(f"{FIRST}{first}```sh\n{code}\n```\n", *([GOOD] * (1 + bool(first))),
                    BlockResult(1, output, code.count("\n") + 1, 0.1))
        return r.blocks[-1].reason
    gone = "FileNotFoundError: [Errno 2] No such file or directory: 'scan.vcf'\n"
    assert ends("demo run -i scan.vcf", gone) == "needs your file"
    assert ends("demo run --input=./scan.vcf", gone) == "needs your file"
    assert ends("cd ~/work/app", "bash: line 1: cd: /home/ubuntu/work/app: No such file or directory\n"
                ) == "needs your file"
    for name in ("input.maf", "demo.tech"):  # any other file that the project's program is given
        assert ends(f"demo open {name}", f"Error: File not found: {name}\n") == "needs your file"
    # A backslash is missing below, too.
    cut = "demo open talk.maf \\\n  --fast\n  --all"
    r = _judged(f"{FIRST}```sh\n{cut}\n```\n", GOOD,
                BlockResult(1, "Error: File not found: talk.maf\n", 1, 0.1))
    assert r.blocks[-1].reason == "unclear error"
    # The README's own commands should have made it, the project should have it, or it's something else.
    for code, output in (("demo make scan.vcf\ndemo run scan.vcf", gone),
                         ("demo make scan.vcf\ndemo run ./scan.vcf", gone),
                         ("cp config.yaml.template config.yaml",
                          "cp: cannot stat 'config.yaml.template': No such file or directory\n"),
                         ("mkdir -p ~/demo\ncd ~/demo/server",
                          "bash: line 1: cd: /home/ubuntu/demo/server: No such file or directory\n"),
                         ("demo run examples/scan.vcf", gone.replace("scan", "examples/scan")),
                         ("demo run scan.vcf", "ValueError: scan.vcf has no header\n"),
                         ("demo init input.maf\ndemo open input.maf", "Error: File not found: input.maf\n"),
                         ("cat input.maf", "cat: input.maf: No such file or directory\n"),
                         ("demo run app.main", "Error: app.main not found\n")):
        assert ends(code, output) == "unclear error", code
    assert ends("demo run scan.vcf", gone, "Writes `scan.vcf`:\n\n```sh\ndemo x\n```\n\nThen:\n\n"
                ) == "unclear error"
    made = "```sh\ndemo make scan.vcf\n```\n\nThen:\n\n"
    assert ends("demo run scan.vcf", gone, made) == "unclear error"


@pytest.mark.parametrize(("shown", "reason"), [
    ("package main", "needs your file"), ("package demo", "exit code")])
def test_a_go_program_that_only_the_reader_has(shown: str, reason: str) -> None:
    md = f"{FIRST}Your `cmd/app/main.go`:\n\n```go\n{shown}\n```\n\n```sh\ngo run ./cmd/app\n```\n"
    gone = BlockResult(1, "stat /home/ubuntu/demo/cmd/app: directory not found\n", 1, 0.1)
    assert _judged(md, GOOD, gone, strict=True).blocks[2].reason == reason
def test_what_only_the_reader_has_is_no_failure_with_strict() -> None:
    def ends(code: str, output: str, above: str = "") -> tuple[str, str | None]:
        note = "\nThe `y` extra needs `pywin32` and only works on Windows.\n"
        r = _judged(f"{FIRST}{above}```sh\n{code}\n```\n{note}", GOOD,
                    BlockResult(1, output, code.count("\n") + 1, 0.1), strict=True)
        return r.blocks[-1].status, r.blocks[-1].reason
    for code, output, above, reason in (
            ("demo --add ~/plugins", "demo: error: /home/ubuntu/plugins\n", "", "needs your file"),
            ("demo -w script.sh", "lstat script.sh: no such file or directory\n", "", "needs your file"),
            ("demo dump", "Could not find configuration file. Bye\n",
             "`demo-login` will generate a `demo.ini`.\n\n", "needs your file"),
            ("demo list DISK", "Invalid disk: DISK does not exist\n", "", "placeholder"),
            ("uv init", "error: pyproject.toml already exists\n", "", "needs your project"),
            ("pip install x[y]", "no matching distributions available for your environment:\n  pywin32\n", "",
             "other OS")):
        assert ends(code, output, above) == ("couldn't-verify", reason), code
    # The project's or the README's own
    for code, output in (("demo dump", "Could not find configuration file. Bye\n"),
                         ("demo init", "error: demo.yaml already exists\n"),
                         ("demo add intent\ndemo parse intent.go", "intent.go: no such file\n"),
                         ("demo check conf/a.yaml", "conf/a.yaml: no such file or directory\n"),
                         ("demo show NIGHT", "Unknown theme: NIGHT\n")):
        assert ends(code, output)[0] == "fail", code


def test_a_key_that_the_readme_never_mentions() -> None:
    md = f"{FIRST}Set your Zork account up.\n\n```sh\ndemo run\n```\n"
    for key, verdict in (("ZORK_API_KEY", "works-so-far"), ("OTHER_API_KEY", "couldn't-verify")):
        r = _judged(md, GOOD, BlockResult(1, f"KeyError: '{key}'\n", 1, 0.1))
        assert (r.blocks[1].reason, r.verdict) == ("secret", verdict)


@pytest.mark.parametrize(("says", "key", "verdict"), [
    ("Ask Demo what to do.", "DEMO_API_KEY", "couldn't-verify"),
    ("Ask Demo what to do. It needs an API key.", "DEMO_API_KEY", "works-so-far"),
    ("Ask Demo what to do. Log in first.", "DEMO_API_KEY", "works-so-far"),
    ("Put `DEMO_API_KEY` where it finds it.", "DEMO_API_KEY", "works-so-far"),
    ("Get a free key at https://example.org.", "DEMO_API_KEY", "works-so-far"),
    ("First `demo auth YOUR_API_KEY`, or another MY_TOKEN.", "DEMO_API_KEY", "works-so-far"),
    ("Paste the key into the settings.", "DEMO_API_KEY", "works-so-far"),
    ("A key feature is speed, and a key-value store.", "DEMO_API_KEY", "couldn't-verify"),
    ("See [the issues](https://github.com/a/demo/issues).", "GITHUB_TOKEN", "couldn't-verify"),
    ("[Make one](https://github.com/settings/tokens).", "GITHUB_TOKEN", "works-so-far"),
    ("Lists what is open on GitHub.", "GITHUB_TOKEN", "works-so-far"),
])
def test_a_projects_own_name_says_nothing_about_its_key(says: str, key: str, verdict: str) -> None:
    asks = BlockResult(1, f"KeyError: '{key}'\n", 1, 0.1)
    r = _judged(f"{FIRST}{says}\n\n```sh\ndemo run\n```\n", GOOD, asks)
    assert (r.verdict, r.exit_code) == (verdict, 0)
    assert ("which the README doesn't mention" in r.blocks[1].detail) is (verdict == "couldn't-verify")


@pytest.mark.parametrize(("step", "command", "output", "excused"), [
    ("export DEMO_KEY=your-key", "python x/a.py",
     "python: can't open file '/w/x/a.py': [Errno 2] No such file", False),
    ("export DEMO_KEY=your-key", "./go.sh",
     "/tmp/unrot/block_3_a.sh: line 1: ./go.sh: No such file or directory", False),
    ("export DEMO_KEY=your-key", "make demo", "make: *** No rule to make target 'demo'.  Stop.", False),
    ("export DEMO_KEY=your-key", "make demo",  # which the text may have the reader write
     "make: *** No rule to make target '.env', needed by 'demo'.  Stop.", True),
    ("export DEMO_KEY=your-key", "demo run", "odd", True),  # the key may do that
    ("export DEMO_KEY=your-key", "cat out.txt", "cat: out.txt: No such file or directory", True),
    # What didn't run may have made it, or the value says where it is.
    ("export DEMO_KEY=your-key\ndemo init", "./go.sh",
     "bash: line 1: ./go.sh: No such file or directory", True),
    ("export DEMO_DIR=/path/to/demo", "python $DEMO_DIR/a.py",
     "python: can't open file '/a.py': [Errno 2] No such file", True),
])
def test_a_key_does_not_bring_what_a_command_should_run(
        step: str, command: str, output: str, excused: bool) -> None:
    md = f"{FIRST}```sh\n{step}\n```\n\n```sh\n{command}\n```\n"
    failed = BlockResult(2, f"{output}\n", 1, 0.1)
    b = _judged(md, GOOD, failed, strict=True).blocks[2]
    assert (b.status, b.reason) == (("couldn't-verify", "may depend on an earlier step") if excused
                                    else ("fail", "exit code"))
    assert _judged(md, GOOD, failed).exit_code == 0


@pytest.mark.parametrize(("steps", "excused"), [
    (["demo new app", "cd app"], True),  # it may only have warned that it has no key
    (["demo new app\ncd app"], True), (["demo new app && cd app"], True),
    (["pip install more", "cd app"], False), (["pip install more\ncd app"], False),
    (["pip install more && cd app"], False), (["cd app"], False),
])
def test_a_command_without_its_key_may_have_made_nothing(steps: list[str], excused: bool) -> None:
    md = f"{FIRST}```sh\nexport DEMO_KEY=your-key\n```\n\n" + "\n".join(f"```sh\n{s}\n```\n" for s in steps)
    failed = BlockResult(1, "bash: line 1: cd: app: No such file or directory\n",
                         steps[-1].count("\n") + 1, 0.1)
    b = _judged(md, GOOD, *[GOOD] * (len(steps) - 1), failed, strict=True).blocks[-1]
    assert (b.status, b.reason) == (("couldn't-verify", "may depend on an earlier step") if excused
                                    else ("fail", "exit code"))


def test_the_readers_own_folder_excuses_more_than_a_key() -> None:
    gone = BlockResult(127, "bash: line 1: ./go.sh: No such file or directory\n", 1, 0.1)
    for folder, status in ("cd your-project\ndemo init", "couldn't-verify"), ("demo --version", "fail"):
        md = f"{FIRST}```sh\n{folder}\n```\n\n```sh\nexport DEMO_KEY=your-key\n```\n\n```sh\n./go.sh\n```\n"
        assert _judged(md, GOOD, GOOD, gone, strict=True).blocks[3].status == status


def test_a_step_that_failed_excuses_more_than_a_key() -> None:
    md = f"{FIRST}```sh\nmake\n```\n\n```sh\n./go.sh\n```\n"
    gone = BlockResult(127, "bash: line 1: ./go.sh: No such file or directory\n", 1, 0.1)
    assert _judged(md, GOOD, BAD, gone).blocks[2].reason == "may depend on an earlier step"


def test_usage_and_cut_lines() -> None:
    def ends(code: str, line: int, output: str) -> str:
        r = _judged(f"{FIRST}```sh\n{code}\n```\n", GOOD, BlockResult(127, output, line, 0.1))
        return r.blocks[1].status
    gone = "/tmp/unrot/block_1.sh: line 2: --port: command not found\n"
    assert ends("demo serve\n  --port 80", 2, gone) == "fail"
    assert ends("demo serve `\n  --port 80", 2, gone) == "couldn't-verify"
    assert ends("PY=python\n$PX --port", 2, gone) == "couldn't-verify"
    boxed = "\u2502 Got unexpected extra argument ([--all]) \u2502\n"
    assert ends("demo tidy -p 1 -x [--all]", 1, boxed) == "couldn't-verify"
    assert ends("demo tidy 80", 1, boxed.replace("[--all]", "80")) == "fail"
    # What is in brackets may be left out, but it doesn't say what else there must be.
    assert ends("demo tidy [--all]", 1, "Error: No such command 'tidy'.\n") == "fail"
    needs = "Error: Missing option '--size'.\n"
    assert ends("demo tidy [--all]", 1, needs) == "couldn't-verify"
    assert ends("demo tidy --all", 1, needs) == "fail"


def test_a_command_that_the_package_calls_something_else() -> None:
    def gone(name: str, *has: str) -> BlockResult:
        return BlockResult(127, f"/tmp/unrot/block_9.sh: line 1: {name}: command not found\n", 1, 0.1,
                           own_commands=has)
    md = f"{FIRST}```sh\nclaude mcp add demo\n```\n\nThen:\n\n```sh\nmy_demo run\n```\n"
    b = _judged(md, GOOD, gone("claude"), gone("my_demo", "my-demo")).blocks[2]
    assert (b.status, b.evidence, b.detail) == (
        "fail", "clear", "the package has no command my_demo, but my-demo (exit 127 at line 16)")
    for has in ((), ("other",), ("my_demo",)):
        assert _judged(md, GOOD, gone("claude"), gone("my_demo", *has)).blocks[2].status == "couldn't-verify"
    b = _judged(md, GOOD, gone("claude"), gone("my_demo", "mydemo", "other")).blocks[2]
    assert (b.status, b.sure, b.evidence_reason) == (
        "fail", False, "the installed package spells its command another way")
    needs = f"{md}\nIt needs [my_demo](https://x.org/my_demo), so install it first.\n"
    b = _judged(needs, GOOD, gone("claude"), gone("my_demo", "mydemo")).blocks[2]
    assert b.status == "couldn't-verify"


def test_the_program_that_the_projects_files_name_is_its_own() -> None:
    crash = ('Traceback (most recent call last):\n  File "/opt/lib/python3.12/site-packages/demo/a.py", '
             "line 3, in <module>\n    import gone\nModuleNotFoundError: No module named 'gone'\n")
    md = (f"{FIRST}## Development\n\n```sh\ngit clone <url>\ncd demo\npip install -e .[dev]\n```\n\n"
          "## Usage\n\n```sh\nx-run serve\n```\n")
    steps = prepare_all(parse(md), md)
    results = {0: GOOD, 2: BlockResult(1, crash, 1, 0.1)}
    one, two = (report.build("README.md", steps, results, markdown=md, own={"demo"}, programs=names).blocks[2]
                for names in ((), ("x-run",)))
    assert (one.reason, one.status) == ("may depend on an earlier step", "couldn't-verify")
    assert (two.status, two.sure) == ("fail", False)  # the kind is sure, this isn't


def test_a_program_that_does_not_start_does_not_depend_on_its_own_earlier_steps() -> None:
    crash = ('Traceback (most recent call last):\n  File "/opt/lib/python3.12/site-packages/demo/a.py", '
             "line 3, in <module>\n    import gone\nModuleNotFoundError: No module named 'gone'\n")
    md = f"{FIRST}```sh\nls <folder> && demo build\n```\n\nThen:\n\n```sh\ndemo serve-it\n```\n"
    assert _judged(md, GOOD, BlockResult(1, crash, 1, 0.1)).blocks[2].status == "fail"
    for code in ("pip install demo-extras", "demo install extras", "python3.11 -m pip install demo-extras"):
        b = _judged(md.replace("demo build", code), GOOD, BlockResult(1, crash, 1, 0.1)).blocks[2]
        assert b.reason == "may depend on an earlier step", code


def test_the_environment_of_a_way_that_was_left_out() -> None:
    md = ("# Demo\n\n## Install\n\nWith pip:\n\n```sh\npip install demo\n```\n\nWith Poetry:\n\n"
          "```sh\npoetry add demo\n```\n\n## Usage\n\n```sh\npoetry run demo\n```\n")
    crash = BlockResult(1, "ModuleNotFoundError: No module named 'demo_dep'\n", 1, 0.1)
    assert _judged(md, GOOD, crash).blocks[2].reason == "unclear error"
    assert _judged(md.replace("poetry run ", ""), GOOD, crash).blocks[2].status == "fail"


def test_shown_above_its_own_install() -> None:
    crash = BlockResult(1, "ModuleNotFoundError: No module named 'demo_dep'\n", 1, 0.1)
    md = "# Demo\n\n```sh\npython -m demo\n```\n\n## Install\n\n```sh\npip install demo\n```\n"
    assert _judged(md, crash, GOOD).blocks[0].reason == "installed further down"


def test_a_tool_run_as_a_module() -> None:
    no = BlockResult(1, "/usr/bin/python3: No module named pipx\n", 1, 0.1)
    for first, status in ((FIRST, "couldn't-verify"), ("# Demo\n\n", "fail")):
        code = "Or:\n\n```sh\npython3 -m pipx upgrade demo\n```\n"
        r = _judged(first + code, *([GOOD] * (first == FIRST)), no)
        assert r.blocks[-1].status == status


def test_a_tool_that_the_readme_should_name() -> None:
    lacks = BlockResult(127, "bash: line 3: uv: command not found\n", 3, 0.1)
    code = "```sh\nls\nls\nuv sync\n```\n"
    said = "the README doesn't say how to get uv, which line 14 needs"
    for md, expected in ((f"{FIRST}Then:\n\n{code}", [said]),
                         (f"{FIRST}Then `pip install uv`:\n\n{code}", []),
                         (f"{FIRST}Then:\n\n{code.replace('sync', 'add x  # or: pip install x')}", [])):
        r = _judged(md, GOOD, GOOD, lacking={1: [lacks]})
        assert [n for n in r.notes if "how to get" in n] == expected, md


def test_strict_blames_a_missing_tool_whatever_came_before() -> None:
    md = f"{FIRST}```sh\nexport DEMO_KEY=your-key\n```\n\nThen:\n\n```sh\ngh release download\n```\n"
    lacks = BlockResult(127, "bash: line 1: gh: command not found\n", 1, 0.1)
    assert _judged(md, GOOD, lacks, strict=True).verdict == "fail"
    assert _judged(md, GOOD, lacks).verdict == "couldn't-verify"


@pytest.mark.parametrize(("stuck", "code", "status"), [
    ("demo spin", "pip install demo-extras", "fail"),
    ("export V=2\ndemo spin", "pip install demo-extras==$V", "fail"),  # the new shell has it, too
    ("V=2\ndemo spin", "pip install demo-extras==$V", "couldn't-verify"),
    ("V=2\ndemo spin", "pip install demo-extras", "fail"),
    ("alias pip=uv\ndemo spin", "pip install demo-extras", "couldn't-verify"),
    (". ./settings.sh\ndemo spin", "pip install demo-extras", "couldn't-verify"),  # sets who knows what
    ("bash setup-index.sh", "pip install demo-extras", "couldn't-verify"),  # it wasn't done
])
def test_what_fails_after_a_lost_shell(stuck: str, code: str, status: str) -> None:
    md = f"{FIRST}```sh\n{stuck}\n```\n\nThen:\n\n```sh\n{code}\n```\n"
    dead = BlockResult(1, "ERROR: No matching distribution found for demo-extras\n", 1, 0.1)
    forever = BlockResult(None, "", None, 600.0, timed_out=True, went_on=True)
    b = _judged(md, GOOD, forever, dead).blocks[2]
    assert b.status == status and (b.status == "fail" or b.reason == "may depend on an earlier step")


def test_the_folder_after_a_lost_shell() -> None:
    clone = "git clone https://github.com/demo/demo\ncd demo\npip install -r requirements.txt"
    md = f"{FIRST}```sh\ndemo spin\n```\n\nThen:\n\n```sh\n{clone}\n```\n"
    gone = BlockResult(1, "ERROR: Could not open requirements file: [Errno 2] No such file or directory: "
                          "'requirements.txt'\n", 3, 0.1)
    forever = BlockResult(None, "", None, 600.0, timed_out=True, went_on=True)
    assert _judged(md, GOOD, GOOD, gone).blocks[2].status == "fail"
    assert _judged(md, GOOD, forever, gone).blocks[2].reason == "may depend on an earlier step"


@pytest.mark.parametrize(("to", "status"), [
    ("cd web\n", "couldn't-verify"), ("", "fail"), ("cd demo\n", "fail"), ("(cd web && ls)\n", "fail")])
def test_a_second_terminal_in_the_folder_of_the_first(to: str, status: str) -> None:
    md = f"{FIRST}```sh\n{to}demo spin\n```\n\nIn a new terminal, from the root:\n\n```sh\n%s\n```\n"
    at = 1 + bool(to)
    forever = BlockResult(None, "", None, 600.0, timed_out=True, went_on=True, at_line=at)
    serves = BlockResult(None, "ready", None, 9.0, port=3000, kept_terminal=True, at_line=at)
    for code, says in (("npm run client", 'npm error Missing script: "client"\n'),
                       ("uv sync --extra x", "error: Extra `x` is not defined in the project's "
                                             "`optional-dependencies` table\n")):
        for first in (forever, serves):
            assert _judged(md % code, GOOD, first, BlockResult(1, says, 1, 0.1)).blocks[2].status == status


def test_a_server_of_its_own_that_does_not_answer() -> None:
    md = f"{FIRST}```sh\ndocker compose up -d\n```\n\n```sh\n%scurl localhost:80\n```\n"
    refused = "curl: (7) Failed to connect to localhost port 80 after 0 ms: Couldn't connect to server\n"
    for above, reason in (("", "needs Docker"), ("demo serve &\n", "may depend on an earlier step")):
        r = _judged(md % above, GOOD, BlockResult(7, refused, 1 + bool(above), 0.1))
        assert r.blocks[2].reason == reason


@pytest.mark.parametrize("strict", [False, True])
def test_a_timeout_of_the_readmes_own(strict: bool) -> None:
    md = f"{FIRST}```sh\ntimeout 5 demo\n```\n\n```sh\ndemo list\n```\n"
    r = _judged(md, GOOD, BlockResult(124, "tick\n", 1, 5.0), GOOD, strict=strict)
    assert (r.verdict, r.blocks[1].reason) == ("works-so-far", "runs until stopped")
    assert r.blocks[1].detail == "runs until stopped: the README's own `timeout` ended it at line 10"
    r = _judged(md, GOOD, BlockResult(124, "Error: no config\n", 1, 5.0), GOOD, strict=strict)
    assert r.blocks[1].reason == ("exit code" if strict else "unclear error")


@pytest.mark.parametrize(("commands", "module", "ours"), [
    ("sudo apt install -y python3-bs4\npython3 tool.py", "bs4", True),
    ("sudo apt-get install \\\n  git \\\n  python3-opencv\n./tool.py", "cv2", True),
    ("apt install python3-gi-cairo python3-venv\n./tool.py", "gi", True),
    ("sudo apt install python3-setuptools\n./tool.py", "pkg_resources", True),
    ("sudo apt install python3-bs4\npython3 -m venv --system-site-packages v\n. v/bin/activate\n./tool.py",
     "bs4", True),
    # A reader doesn't have these either.
    ("sudo apt install python3-bs4\npython3 tool.py", "yaml", False),
    ("sudo apt install python3-yamllint\npython3 tool.py", "yaml", False),
    ("# apt install python3-bs4\npython3 tool.py", "bs4", False),
    ("sudo apt install python3-bs4\npython3 -m venv v\n. v/bin/activate\npython tool.py", "bs4", False),
    ("sudo apt install python3-bs4\nuv run tool.py", "bs4", False),
])
def test_a_module_that_apt_installed_for_ubuntus_python(commands: str, module: str, ours: bool) -> None:
    error = (f'Traceback (most recent call last):\n  File "/home/ubuntu/demo/tool.py", line 2, in <module>\n'
             f"    import {module}\nModuleNotFoundError: No module named '{module}'\n")
    md = f"# Demo\n\n```sh\n{commands}\n```\n"
    for strict in (False, True):
        [b] = _judged(md, BlockResult(1, error, commands.count("\n") + 1, 0.1), strict=strict).blocks
        assert (b.status, "Ubuntu's own Python" in b.detail) == ("couldn't-verify" if ours else "fail", ours)


def test_a_module_that_came_with_what_apt_installed() -> None:
    error = "Traceback (most recent call last):\nModuleNotFoundError: No module named 'numpy'\n"
    md = "# Demo\n\n```sh\nsudo apt install python3-pandas\npython3 tool.py\n```\n"
    for said, status in (("Setting up python3-numpy (1:1.26.4+ds) ...\n", "couldn't-verify"), ("", "fail")):
        [b] = _judged(md, BlockResult(1, said + error, 2, 0.1), strict=True).blocks
        assert b.status == status


def test_what_runs_until_it_is_stopped_is_left_to_the_reader() -> None:
    md = (f"{FIRST}```sh\ndemo sync\ncd web && demo watch\n```\n\nThen:\n\n"
          "```sh\npip install demo-extras\n```\n")
    dead = BlockResult(1, "ERROR: No matching distribution found for demo-extras\n", 1, 0.1)
    watches = BlockResult(None, "watching 8 files\n", None, 600.0, timed_out=True, went_on=True, at_line=2)
    r = _judged(md, GOOD, watches, GOOD)
    b = r.blocks[1]
    assert (b.reason, b.line, r.verdict) == ("runs until stopped", b.start_line + 1, "works-so-far")
    assert b.detail == f"runs until stopped at line {b.line} (unrot stopped it after 600s)"
    # The next shell isn't the one that ran `VERSION=2`, but this needs nothing from that.
    assert _judged(md, GOOD, watches, dead).blocks[2].status == "fail"
    # With --strict it takes too long, like anything else.
    strict = _judged(md, GOOD, watches, GOOD, strict=True)
    assert (strict.verdict, strict.blocks[1].reason) == ("fail", "timed out")
    screen = dataclasses.replace(watches, full_screen=True)
    assert _judged(md.replace("demo watch", "demo"), GOOD, screen, GOOD).verdict == "works-so-far"
    # Nobody has tried what comes after it in the block.
    for result in (watches, screen):
        r = _judged(md.replace("demo watch", "demo watch\ndemo lst"), GOOD, result, GOOD)
        assert (r.verdict, r.blocks[1].reason) == ("couldn't-verify", "unclear error")
    for change in ({"output": "Error: retrying\n"}, {"at_line": 1}, {"at_line": None}):
        other = dataclasses.replace(watches, **change)
        assert _judged(md, GOOD, other, GOOD).blocks[1].reason == "unclear error"
    assert _judged(md, GOOD, dataclasses.replace(watches, at_line=1), GOOD).blocks[1].detail == (
        f"timed out after 600s at line {b.start_line}")


def test_what_only_the_terminal_of_a_server_has() -> None:
    dead = BlockResult(1, "ERROR: No matching distribution found for demo-extras\n", 1, 0.1)
    up = BlockResult(0, "up\n", None, 30.0, port=8000, kept_terminal=True, at_line=2)
    md = f"{FIRST}```sh\nNAME=x\npython3 run.py\n```\n\nThen:\n\n```sh\npip install demo-extras{{}}\n```\n"
    b = _judged(md.format("$NAME"), GOOD, up, dead).blocks[2]
    assert (b.reason, b.detail[:25]) == ("may depend on an earlier step", "may depend on line 11 (ex")
    assert _judged(md.format(""), GOOD, up, dead).blocks[2].status == "fail"


def test_what_fails_next_to_a_command_that_still_runs() -> None:
    md = f"{FIRST}```sh\npython3 run.py\n{{}}\n```\n"
    nothing = BlockResult(1, "", 2, 30.0, port=8000, kept_terminal=True, at_line=1)
    for strict in (False, True):  # it may be a job with a dashboard, that isn't done
        r = _judged(md.format("cat model.txt"), GOOD, dataclasses.replace(
            nothing, output="cat: model.txt: No such file or directory\n"), strict=strict)
        assert r.blocks[1].reason == "may depend on an earlier step"
    dead = dataclasses.replace(nothing, output="ERROR: No matching distribution found for demo-extras\n")
    b = _judged(md.format("pip install demo-extras"), GOOD, dead).blocks[1]
    assert (b.status, b.detail) == ("fail", "exit 1 at line 11")


def test_an_install_and_a_key_in_one_block() -> None:
    md = "# Demo\n\n```sh\npip install demo\nexport DEMO_KEY=your-key\n```\n"
    r = _judged(md, GOOD)
    assert r.verdict == "pass" and r.only_installs
    # What needs the key is still a step that couldn't be verified.
    assert _judged(f"{md}\n```sh\ndemo run\n```\n", GOOD, BAD).verdict == "couldn't-verify"
    assert _judged("# Demo\n\n```sh\nexport DEMO_KEY=your-key\n```\n").verdict == "couldn't-verify"


def test_an_install_and_a_step_for_the_reader_in_one_block() -> None:
    install = "# Demo\n\nNeeds an API key.\n\n```sh\npip install demo\n"
    asks = BlockResult(1, "KeyError: 'DEMO_API_KEY'\n", 2, 0.1)
    one = _judged(f"{install}demo run\n```\n", asks)
    two = _judged(f"{install}```\n\n```sh\ndemo run\n```\n", GOOD, dataclasses.replace(asks, failed_line=1))
    assert one.verdict == two.verdict == "works-so-far" and one.only_installs and two.only_installs
    for r in (one, two):
        assert "no command that unrot could check does more" in report.to_json(r)["notes"][-1]
    trace = 'Traceback (most recent call last):\n  File "ask.py", line 2, in <module>\n' + asks.output
    traced = dataclasses.replace(asks, output=trace)
    assert _judged(f"{install}demo run\n```\n", traced).verdict == one.verdict
    # Also where unrot stopped before it, or in the background.
    assert _judged(f"{install}demo run <file>\n```\n", GOOD).verdict == "works-so-far"
    serve = dataclasses.replace(asks, server_error="exited with 1 before listening", failed_line=None)
    assert _judged(f"{install}demo serve --port 8000\n```\n", serve).verdict == "works-so-far"
    # Not if nothing worked before it, something went wrong there, or it's something else that failed.
    for md, result in ((f"{install}demo run\n```\n", dataclasses.replace(asks, failed_line=1)),
                       (f"{install}demo run\n```\n", dataclasses.replace(asks, earlier_error=1)),
                       (f"{install}demo run\n```\n", dataclasses.replace(BAD, failed_line=2)),
                       ("# Demo\n\n```sh\ncd /tmp\ndemo run\n```\n", asks),
                       (f"## Contributing\n\n{install[8:]}demo run\n```\n", asks)):
        assert _judged(md, result).verdict == "couldn't-verify"
    # `python -m build` in a section for contributors is no use of what users install.
    more = "\n## Development\n\n```sh\npython -m build\ntwine upload dist/*\n```\n"
    assert _judged(f"{install}```\n{more}", GOOD, GOOD).only_installs


def test_a_script_that_package_json_does_not_have(capsys) -> None:
    md = "# Demo\n\n```sh\nnpm install\nnpm start\n```\n\n## {}\n\n```sh\nnpm run test:unit\n```\n"
    none = BlockResult(1, 'npm error Missing script: "test:unit"\n', 1, 0.1)
    dev = md.format("Development")
    r = _judged(dev, GOOD, none)
    assert (r.verdict, r.blocks[1].status, r.blocks[1].reason) == ("pass", "couldn't-verify", "exit code")
    report.print_table(r)
    out = capsys.readouterr().out
    assert "exit 1 at line 11: the project has no such script" in out and "unrot's" not in out
    strict = _judged(dev, GOOD, none, strict=True)
    assert (strict.verdict, strict.sure, strict.blocks[1].evidence) == ("fail", False, "clear")
    assert _judged(md.format("Use"), GOOD, none).verdict == "fail"
    assert _judged(md.format("Use").replace("run test:unit", "test"), GOOD,
                   dataclasses.replace(none, output='npm error Missing script: "test"\n')).verdict == "fail"
    # Any other error of such a step stays as open as it was.
    assert _judged(dev, GOOD, dataclasses.replace(none, output="npm error code E404\n")
                   ).blocks[1].reason == "unclear error"


@pytest.mark.parametrize(("command", "users", "publishes", "verdict"), [
    ("npm start", "npm run build", False, "couldn't-verify"),
    ("npm run dev", "npm run build && npm run preview", False, "couldn't-verify"),
    ("npm start", "npm run build", True, "pass"),  # a library, whose users never start it
    ("npm start", "docker compose up -d", False, "pass"), ("npm start", "node server.js", False, "pass"),
    ("npm run lint", "npm run build", False, "pass"),
])
def test_an_app_that_only_its_developers_start(
        command: str, users: str, publishes: bool, verdict: str) -> None:
    md = f"# Demo\n\n## Development\n\n```sh\n{command}\n```\n\n## Use\n\n```sh\n{users}\n```\n"
    none = BlockResult(1, 'npm error Missing script: "x"\n', 1, 0.1)
    steps = prepare_all(parse(md), md)
    steps[1] = dataclasses.replace(steps[1], script=users, unverified=None, line_map=(12,))
    r = report.build("README.md", steps, {0: none, 1: GOOD}, markdown=md, publishes=publishes)
    assert (r.verdict, r.blocks[0].status, r.exit_code) == (verdict, "couldn't-verify", 0)


def test_an_install_script_that_got_no_network() -> None:
    md = "# Demo\n\n```sh\ncurl -LsSf https://astral.sh/uv/install.sh | sh\nuv --version\n```\n"
    for said, status, reason in (("Could not resolve host: astral.sh", "couldn't-verify", "no network"),
                                 ("Could not resolve host: astrl.sh", "fail", "exit code")):
        lost = BlockResult(127, f"curl: (6) {said}\nbash: line 2: uv: command not found\n", 2, 0.1)
        b = _judged(md, lost, strict=True).blocks[0]
        assert (b.status, b.reason) == (status, reason)
    # A tool that the README never installs is missing with a network, too.
    said = "curl: (6) Could not resolve host: astral.sh\nbash: line 2: jq: command not found\n"
    b = _judged(md.replace("uv --version", "jq ."), BlockResult(127, said, 2, 0.1), strict=True).blocks[0]
    assert (b.status, b.reason) == ("fail", "assumes a tool")


def test_no_network_is_never_the_readmes_fault() -> None:
    lost = BlockResult(6, "curl: (6) Could not resolve host: {}\n", 1, 0.1)
    for host, status in (("pypi.org", "couldn't-verify"), ("pipy.org", "fail")):
        r = _judged("```sh\ncurl -fsS https://x\n```\n",
                    dataclasses.replace(lost, output=lost.output.format(host)), strict=True)
        assert r.blocks[0].status == status


def test_a_step_for_users_that_was_not_reached_keeps_a_readme_from_passing() -> None:
    md = f"{FIRST}### Development install\n\n```sh\nmake dev\n```\n"
    slow = BlockResult(None, "", None, 600.0, timed_out=True)
    assert _judged(md, GOOD, slow).verdict == "pass"
    assert _judged(f"{md}\n## Usage\n\n```sh\ndemo run\n```\n", GOOD, slow).verdict == "couldn't-verify"


@pytest.mark.parametrize("lead_in", ["## Running tests", "For developers using the REST API:"])
def test_the_projects_own_command_is_never_only_for_contributors(lead_in: str) -> None:
    md = f"{FIRST}{lead_in}\n\n```sh\ndemo test --all\n```\n"
    assert _judged(md, GOOD, BAD).verdict == "couldn't-verify"


@pytest.mark.parametrize(("command", "verdict"), [
    ('pip install -e "demo/[dev]"', "pass"), ("pip install ./demo", "pass"), ("pip install demo", "fail")])
def test_a_contributors_install_from_a_folder(command: str, verdict: str) -> None:
    md = f"{FIRST}## Development\n\n### The development version\n\n```sh\n{command}\n```\n"
    gone = BlockResult(1, "ERROR: No matching distribution found for x", 1, 0.1)
    assert _judged(md, GOOD, gone).verdict == verdict


def test_getting_the_code_proves_nothing_for_users() -> None:
    md = "# Demo\n\n```sh\ncd /tmp\n```\n\n## Development\n\n```sh\nnpm install\n```\n"
    assert _judged(md, GOOD, BAD).verdict == "couldn't-verify"


def test_a_step_for_contributors_does_not_excuse_a_tool_that_users_need() -> None:
    dev = "## Development\n\n```sh\n./setup.sh\n```\n\n"
    use = "## Usage\n\n```sh\npoetry run demo\n```\n"
    lacks = BlockResult(127, "bash: line 1: poetry: command not found\n", 1, 0.1)
    r = _judged(FIRST.replace("pip", "npm") + dev + use, GOOD, BAD, GOOD, lacking={2: [lacks]}, strict=True)
    assert r.verdict == "fail" and r.blocks[2].reason == "assumes a tool"


@pytest.mark.parametrize(("above", "reason"), [
    ("cd .", "installed further down"), ("pip install numpy", "exit code")])
def test_a_package_missing_after_an_install(above: str, reason: str) -> None:
    md = (f"# D\n\n```sh\n{above}\n```\n\n```sh\npython t.py\n```\n\n"
          "```sh\npip install -r r.txt\n```\n")
    missing = BlockResult(1, "ModuleNotFoundError: No module named 'tqdm'\n", 1, 0.1)
    assert _judged(md, GOOD, missing).blocks[1].reason == reason


@pytest.mark.parametrize(("comment", "status"), [
    ("# or, from a development checkout", "couldn't-verify"), ("# or, from another folder", "fail")])
def test_a_line_for_contributors(comment: str, status: str) -> None:
    gone = BlockResult(1, "ERROR: No matching distribution found for old", 3, 0.1)
    assert _judged(f"# D\n\n```sh\npwd\n{comment}\npip install old\n```\n", gone).blocks[0].status == status


@pytest.mark.parametrize(("gap", "after", "broken"), [
    (" # the settings", "--library=b", True), (" ", "--library=b", True), ("", "--library=b", False),
    (" # the settings", "other command", False),
])
def test_a_backslash_that_does_not_end_its_line(gap: str, after: str, broken: bool) -> None:
    """What the reader has to fill in doesn't matter for it."""
    md = f'```sh\ndemo run \\\n    --config="<path_to_config>/a.xml" \\{gap}\n    {after}\n```\n'
    steps = prepare_all(parse(md), md)
    [b] = report.build("README.md", steps, {}, markdown=md).blocks
    assert (b.status, b.line) == (("fail", 3) if broken else ("couldn't-verify", b.line))
    [b] = report.build("README.md", steps := prepare_all(parse(f"## Development\n\n{md}"), md), {},
                       markdown=md).blocks
    assert b.status == "couldn't-verify"


@pytest.mark.parametrize(("above", "code"), [
    ("", 'demo --key YOUR_API_KEY -m "one \\ \n  --lib=b two"'),
    ("", "demo --config <path_to_config> \\ # required\n  --lib=b \\ # optional\n  [--all]"),
    ("", "demo --key YOUR_API_KEY\n# For development\ndemo a \\ \n  --lib=b"),
    ("", 'demo --key YOUR_API_KEY -m "don\'t \\ \n  --lib=b"'),
    ("Wrong, with a space after the backslash:", "demo --key YOUR_API_KEY \\ \n  --lib=b"),
])
def test_a_backslash_that_is_no_mistake(above: str, code: str) -> None:
    md = f"{above}\n\n```sh\n{code}\n```\n"
    [b] = report.build("README.md", prepare_all(parse(md), md), {}, markdown=md).blocks
    assert b.status == "couldn't-verify"


def test_the_table_says_reasons_in_words() -> None:
    assert report.in_words("secret (exit 1 at line 9)") == "needs an API key or password (exit 1 at line 9)"
    assert report.in_words("placeholder at line 4") == "has a blank for the reader to fill in (line 4)"
    assert report.in_words("another product: helm (exit 127 at line 2)") == (
        "needs another program: helm (exit 127 at line 2)")
    assert report.in_words("prompts are fine") == "prompts are fine"


def test_the_first_unclear_error_is_shown_not_what_may_come_from_it(capsys) -> None:
    md = "```sh\ngit clone https://x.test/a\n```\n\n```sh\ndemo\n```\n"
    first = BlockResult(128, "fatal: no answer", 1, 0.1)
    then = BlockResult(127, "/tmp/unrot/block_2_dae8f331.sh: line 1: demo: command not found", 1, 0.1)
    steps = prepare_all(parse(md), md)
    report.print_table(report.build("README.md", steps, {0: first, 1: then}, markdown=md))
    out = capsys.readouterr().out
    assert "Output from README.md:2 " in out and "| fatal: no answer" in out
    assert "| bash: demo" not in out and "line 6: bash: demo: command not found" in out
    assert 'put <!-- unrot: skip "why" --> on a line of its own above line 1, where' in out
    assert report.shown_output(then.output) == ["bash: demo: command not found"]


def test_no_advice_on_a_readme_that_is_not_yours(capsys) -> None:
    steps = prepare_all(parse(MD_FAILS := "```sh\nfalse\n```\n"), MD_FAILS)
    r = report.build("README.md", steps, {0: BlockResult(1, "boom", 1, 0.1)}, strict=True)
    r.target = report.Target(kind="github", slug="a/b", path=None, ref=None, sha=None)
    report.print_table(r)
    assert "unrot: skip" not in capsys.readouterr().out


@pytest.mark.parametrize(("script", "line", "shown"), [
    ("pip install \\\n  demo\n", 2, "pip install demo"),
    ("curl -d '{\n  \"a\": 1\n}' x.org\n", 3, "curl -d '{ ..."),
    ("for x in a b; do\n  ls $x\ndone\n", 2, "for x in a b; do ..."),
    ("echo a\n(\n  ls\n)\n", 4, "( ..."),
    ("echo a\nls b\n", 2, "ls b"),
])
def test_the_command_that_failed(script: str, line: int, shown: str) -> None:
    md = f"```sh\n{script}```\n"
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, {0: BlockResult(1, "", line, 0.1)}, markdown=md, strict=True)
    assert r.blocks[0].command == shown


@pytest.mark.parametrize(("md", "said"), [
    ("```python\nx\n```\n", True), ("```sh\nbrew install x\n```\n", False)])
def test_what_can_run_is_said_only_where_it_helps(md: str, said: bool, capsys) -> None:
    steps = prepare_all(parse(md), md)
    report.print_plan("README.md", steps, True)
    report.print_table(report.build("README.md", steps, {}, markdown=md))
    assert capsys.readouterr().out.count("unrot runs shell commands") == 2 * said


def test_an_unknown_comment_is_said_out_loud(capsys) -> None:
    md = "<!-- unrot: skp -->\n```sh\nls\n```\n\n<!-- unrot: skip \"no\" -->\n```sh\nls\n```\n"
    report.print_plan("README.md", prepare_all(parse(md), md), True)
    out = capsys.readouterr().out
    assert "skipped by an unrot comment (no)" in out and "unknown unrot comment: skp" in out
    assert "Note: unrot doesn't know the comment above line 3" in out


def test_other_blocks_that_went_wrong_are_counted(capsys) -> None:
    md = "```sh\nls a\n```\n\n```sh\nls b\n```\n\n```sh\nls c\n```\n"
    steps = prepare_all(parse(md), md)
    no = BlockResult(2, "ls: cannot access", 1, 0.1)
    results = {0: no, 1: BlockResult(0, "", None, 0.1), 2: no}
    report.print_table(report.build("README.md", steps, results, markdown=md))
    out = capsys.readouterr().out
    assert f"{report.ALSO_WRONG}\n  line 10: ls: cannot access\n" in out
    assert "An error like this" in out


def test_a_cut_text_stays_on_its_line(capsys) -> None:
    quote = "echo " + "x" * 200 + "::error::pwned " + "y" * 205
    ai = Look(PROBLEM, line=2, reason="r" * 2000, source="README", quote=quote)
    assert all("\n" not in line for line in report.ai_lines(ai, "README.md"))
    assert "\n" not in report.ai_lines(Look(NO_ANSWER, note="z" * 900), "README.md")[0]


@pytest.mark.parametrize(("md", "above"), [
    ("x\n\n```sh\nfalse\n```\n", 3), ("- x\n\n  ~~~sh\n  false\n  ~~~\n", 3), ("x:\n\n    $ false\n", 3),
    ("<pre lang=sh>\nfalse\n</pre>\n", 1), ("<pre lang=sh>false\n</pre>\n", 1),
])
def test_where_the_skip_comment_goes(md: str, above: int, capsys) -> None:
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, {0: BlockResult(1, "", 1, 0.1)}, markdown=md, strict=True)
    report.print_table(r)
    assert f"on a line of its own above line {above}, " in capsys.readouterr().out
    lines = md.split("\n")
    fixed = "\n".join([*lines[:above - 1], report.SKIP_COMMENT, *lines[above - 1:]])
    assert [s.script for s in prepare_all(parse(fixed), fixed)] == [None]


def test_an_unrot_comment_inside_a_block_is_noted(capsys) -> None:
    md = "```sh\n<!-- unrot: skip -->\nls\n```\n"
    report.print_plan("README.md", prepare_all(parse(md), md), True)
    assert "the unrot comment on line 2 is inside the code block" in capsys.readouterr().out


def test_one_reason_is_said_once() -> None:
    md = "```sh\necho\n```\n\n```sh\ndocker ps\n```\n\n```sh\ndocker run x\n```\n"
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, {0: BlockResult(0, "", None, 0.1)}, markdown=md)
    assert report._with_reasons([b for b in r.blocks if b.index]) == (
        "lines 6, 10 (needs Docker, which unrot's container doesn't have)")


@pytest.mark.parametrize(("output", "line"), [
    ("x\nERROR: No match\n[notice] A new release of pip\n\n", "ERROR: No match"),
    ("one\ntwo\n", "two"), ("", "(no output)"),
    ('demo: error: malformed key "a"\ndemo: report unexpected errors at https://x.org/report\n',
     'demo: error: malformed key "a"'),
    ("   Compiling thiserror-impl v2.0.21\n   Compiling demo v1.0.0\n", "Compiling demo v1.0.0"),
    ("Error: no such key\nThe demo can't go on\n", "Error: no such key"),
])
def test_the_line_thatsays_most(output: str, line: str) -> None:
    md = "```sh\nls\n```\n"
    [step] = prepare_all(parse(md), md)
    r = report.build("README.md", [step], {0: BlockResult(1, output, 1, 0.1)}, markdown=md)
    assert report.says_most(r.blocks[0]) == line


LONG = "".join(f"  line {n}\n" for n in range(30))


@pytest.mark.parametrize(("output", "says"), [
    (f"tee: /usr/x/_demo: No such file or directory\n{LONG}",
     "Its last error is further up: tee: /usr/x/_demo: No such file or directory"),
    (LONG, "unrot sees no error message in these lines."),
    (f"cat: x: No such file or directory\n{LONG}Error: no key\n", None), (f"{LONG}It failed.\n", None),
    ("one\n", None),
])
def test_an_error_above_the_lines_that_are_shown(output: str, says: str | None, capsys) -> None:
    md = "```sh\nls\n```\n"
    r = _judged(md, BlockResult(1, output, 1, 0.1))
    assert report.error_above(r.blocks[0]) == says
    report.print_table(r)
    assert says is None or says in capsys.readouterr().out
    assert report.error_above(_judged(md, BlockResult(0, output, None, 0.1)).blocks[0]) is None


@pytest.mark.parametrize(("command", "output", "detail"), [
    ("demo get http://site.com/a", "Failed to resolve 'site.com' ([Errno -2] Name or service not known)",
     "unclear error: site.com can't be resolved (exit 1 at line 6)"),
    ("curl http://site.com", "curl: (6) Could not resolve host: site.com",
     "unclear error: site.com can't be resolved (exit 1 at line 6)"),
    # From a setting, a service that an earlier step starts, or an address that one sets up.
    ("demo get a", "curl: (6) Could not resolve host: site.com", "may depend on line 2 (exit 1 at line 6)"),
    ("curl http://web", "curl: (6) Could not resolve host: web", "may depend on line 2 (exit 1 at line 6)"),
    ("curl http://up.dev", "curl: (6) Could not resolve host: up.dev",
     "may depend on line 2 (exit 1 at line 6)"),
    ("demo flask run", "No such file as flask",
     "No such file as flask (exit 1 at line 6), may depend on line 2"),
    ("cat up.dev", "cat: up.dev: No such file or directory", "may depend on line 2 (exit 1 at line 6)"),
    ("demo run", "No such file: x.toml", "may depend on line 2 (exit 1 at line 6)"),
])
def test_what_a_step_says_itself_comes_before_an_earlier_one(command: str, output: str, detail: str) -> None:
    md = f"```sh\ndemo up up.dev\n```\n\n```sh\n{command}\n```\n\n```sh\n{command}\n```\n"
    fails = BlockResult(1, f"{output}\n", 1, 0.1)
    _, b, again = _judged(md, BAD, fails, fails).blocks
    assert (b.status, b.detail) == ("couldn't-verify", detail)
    assert again.detail == detail.replace("6)", "10)")


def test_an_error_that_the_readme_shows_differently() -> None:
    md = "```console\n$ demo a\nError: cannot do a\n$ demo b\nok\n```\n"
    [b] = _judged(md, BlockResult(1, "Error: a is a list\n", 1, 0.1)).blocks
    assert b.status == "couldn't-verify" and b.detail.endswith(
        "(exit 1 at line 2), and the README shows another error in line 3")
    # Also where an earlier step may be why.
    fails = BlockResult(1, "Error: a is a list\n", 1, 0.1)
    b = _judged(f"```sh\ndemo init\n```\n\n{md}", BAD, fails).blocks[1]
    assert b.detail == "may depend on line 2 (exit 1 at line 6), and the README shows another error in line 7"
    # The same one, another command's, or no error at all.
    for output, line in (("Error: cannot do a\n", 1), ("Error: b\n", 2), ("Killed\n", 1)):
        [b] = _judged(md, BlockResult(1, output, line, 0.1)).blocks
        assert "another error" not in b.detail


def test_another_error_shown_below_a_command_over_several_lines() -> None:
    md = "```console\n$ demo a \\\n    --b\nError: cannot do a\n$ demo b\nError: b\n```\n"
    for line in (1, 2):
        [b] = _judged(md, BlockResult(1, "Error: a is a list\n", line, 0.1)).blocks
        assert b.detail.endswith("and the README shows another error in line 4")
    # One that never ends.
    [b] = _judged("```sh\ndemo a \\\n```\n", BlockResult(1, "Error: a is a list\n", 1, 0.1)).blocks
    assert "another error" not in b.detail


# Line 11 runs in the first block, too, in place of `brew install demo`.
BROUGHT = "# Demo\n\nRun it:\n\n```sh\nbrew install demo\n{}\n```\n\n```sh\n{}\n```\n\n```sh\n{}\n```\n"


def test_a_line_of_a_later_block_that_failed_further_up() -> None:
    needs = BlockResult(2, "demo: error: the following arguments are required: x\n", 1, 0.1)
    md = BROUGHT.format("demo --version", "demo serve", "pip install demo")
    b, later, _ = _judged(md, BAD, needs, GOOD).blocks
    assert (b.line, b.command) == (15, "pip install demo")
    # The install didn't happen, so what comes next is no mistake of the README.
    assert (later.status, later.detail) == ("couldn't-verify", "may depend on line 15 (exit 2 at line 11)")


def test_what_a_block_left_undone_below_a_line_of_a_later_one() -> None:
    md = BROUGHT.format("demo run", "ls", "pip install demo")
    steps = prepare_all(parse(md), md)
    r = _judged(md, BAD, GOOD, GOOD)
    assert [c.line for c in report.lines_not_tried(r, steps, ["demo"], {"demo"})] == [7]
    # `demo run` is the second command there, though its line comes first.
    assert report.did_nothing(steps[0], r.blocks[0])
    r = _judged(md, replace(BAD, failed_line=2), GOOD, GOOD)
    assert r.blocks[0].line == 7 and not report.did_nothing(steps[0], r.blocks[0])


def test_a_line_of_a_later_block_above_the_readers_folder() -> None:
    md = "```sh\nbrew install demo\ncd your-project\ndemo init\n```\n\n```sh\npip install demo\n```\n"
    b = _judged(md, BAD, BAD).blocks[0]
    assert b.detail == "unclear error (exit 1 at line 8)"


def test_a_line_of_a_later_block_comes_before_what_is_below_it() -> None:
    needs = BlockResult(2, "demo: error: the following arguments are required: x\n", 2, 0.1)
    # Line 11 enters the reader's folder, and `demo init` in line 7 runs there.
    md = "# X\n\nRun it:\n\n```sh\nbrew install demo\ndemo init\n```\n\n```sh\n{} demo\n```\n"
    b = _judged(md.format("cd your-project && pip install"), needs, GOOD).blocks[0]
    assert (b.line, b.status) == (7, "couldn't-verify") and "new folder that unrot made" in b.detail
    # Or it starts something that still runs.
    still = replace(needs, kept_terminal=True, at_line=1)
    b = _judged(md.format("pip install demo && start"), still, GOOD).blocks[0]
    assert b.detail == "may depend on line 11 (exit 2 at line 7)"
    # What is shown below it isn't for the command above it.
    md = ("```console\n$ demo x\n$ brew install demo\n$ demo y\nError: no y\n```\n\n"
          "```sh\npip install demo\n```\n")
    b = _judged(md, BlockResult(1, "Error: no x\n", 1, 0.1), GOOD).blocks[0]
    assert b.line == 2 and b.detail == "unclear error (exit 1 at line 2)"


def test_an_empty_line_between_prompts_hides_nothing_that_was_left_undone() -> None:
    needs = BlockResult(2, "demo: error: the following arguments are required: x\n", 1, 0.1)
    for gap in ("", "\n"):
        md = f"```console\n$ ls\n{gap}$ pip install demo\n$ export A=1\n```\n\n```sh\ndemo serve\n```\n"
        later = _judged(md, replace(BAD, failed_line=2), needs).blocks[1]
        assert later.detail.startswith("may depend on line "), gap


@pytest.mark.parametrize(("prose", "says"), [("Start it:", True), ("With it on your PATH:", False)])
def test_a_program_that_was_built_but_is_not_on_the_path(prose: str, says: bool, capsys) -> None:
    md = f"# demo\n\n```sh\ngo build\n```\n\n{prose}\n\n```sh\ndemo\n```\n"
    alone = BlockResult(127, "bash: line 1: demo: command not found\n", 1, 0.1)
    r = _judged(md, GOOD, GOOD, lacking={1: [alone]})
    report.print_table(r)
    told = "the README builds demo and never says how to put it on the PATH, and not every step"
    assert r.verdict == "couldn't-verify" and (told in capsys.readouterr().out) is says


def test_many_others_are_cut() -> None:
    md = "```sh\nls\n```\n\n" * 14
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, {
        i: BlockResult(1, f"no {i}", 1, 0.1) for i in range(14)}, markdown=md)
    assert len(others := report.also_wrong(r)) == 11 and others[-1] == "and 3 more"
    # Those that say the same are one line.
    says = ["a", "b", "a", "c", "a", *"defghijbbk"]
    r = report.build("README.md", steps, {
        i: BlockResult(1, f"no {says[i]}", 1, 0.1) for i in range(14)}, markdown=md)
    assert report.also_wrong(r)[:3] == ["lines 6, 50, 54: no b", "lines 10, 18: no a", "line 14: no c"]
    assert report.also_wrong(r)[-1] == "line 46: no j"


def test_steps_that_wait_for_the_same_one_share_a_row(capsys: pytest.CaptureFixture[str]) -> None:
    run = "```sh\ndemo {}\n```\n\n"
    md = FIRST + "".join(map(run.format, ["build", *"abc"])) + "```sh\nls\n```\n\n" + run.format("d")
    r = _judged(md, GOOD, BAD, BAD, BAD, BlockResult(1, "bad\n", 1, 0.1), GOOD, BAD)
    first, second, third, last = (b for b in r.blocks if b.waits_for is not None)
    line = first.waits_for
    report.print_table(r)
    out = capsys.readouterr().out
    assert (f"  may depend on line {line} (exit 1 at line {first.line}); the same for 3 more blocks, at "
            f"lines {second.line}, {third.line}, {last.line}\n") in out
    # The counts and the JSON have each of them.
    assert "2 pass, 5 couldn't-verify" in out and out.count("\nREADME.md:") == 4
    assert [b["detail"] for b in report.to_json(r)["blocks"][2:5]] == [
        b.detail for b in (first, second, third)]
    # Also with a tool that the README may not install.
    lost = BlockResult(127, _not_found("zork", 1), 1, 0.1)
    report.print_table(_judged(md, GOOD, BAD, lost, lost, lost))
    assert "zork (exit 127 at line 14)); the same for 2 more blocks, at lines " in capsys.readouterr().out
    # Two rows are short enough.
    report.print_table(_judged(md, GOOD, BAD, BAD, BAD))
    assert "the same for" not in capsys.readouterr().out


def test_blocks_that_say_the_same_share_a_row(capsys) -> None:
    md = "```sh\nls\n```\n\n" + "```just\nx\n```\n\n" * 6 + "```sh\nls\n```\n\n" + "```just\nx\n```\n\n" * 3
    report.print_plan("README.md", prepare_all(parse(md), md), True)
    out = capsys.readouterr().out
    assert out.count("\nREADME.md:") == 6 and "9 skip" in out
    assert "not shell (just); the same for the next 5 blocks\n" in out


def test_a_step_that_has_no_row_still_stands_between_two_that_are_skipped(capsys) -> None:
    run, other = "```sh\ndemo x\n```\n\n", "```python\nx\n```\n\n"
    for skipped, row in ((3, "not shell (python)\n"),
                         (5, "not shell (python); the same for the next 4 blocks\n")):
        report.print_table(_judged(run * 4 + other * skipped + run + other * skipped, *[BAD] * 5))
        out = capsys.readouterr().out
        assert out.count(row) == (6 if skipped == 3 else 2) and out.count("the same for 3 more blocks") == 1


def test_only_so_many_lines_are_named(capsys) -> None:
    r = _judged("```sh\ndemo x\n```\n\n" * 95, *[BAD] * 95)
    report.print_table(r)
    out = capsys.readouterr().out
    assert "; the same for 93 more blocks, at lines 10, 14, " in out and ", 126 and 63 more\n" in out


def test_a_long_language_name_does_not_pad_every_row(capsys: pytest.CaptureFixture[str]) -> None:
    md = f"```{'x' * 5000}\na\n```\n" + "```sh\nls\n```\n" * 50
    report.print_plan("README.md", prepare_all(parse(md), md), True)
    assert len(capsys.readouterr().out) < 10_000


def test_a_tool_that_an_extra_was_to_bring() -> None:
    warns = "WARNING: demo 1.0 does not provide the extra 'dev'\n"
    lost = BlockResult(127, f"{warns}bash: line 2: pytest: command not found\n", 2, 0.1)
    md = "# Demo\n\n```sh\npip install -e '.[dev]'\npytest\n```\n"
    [b] = _judged(md, lost).blocks
    assert b.detail == "pytest is missing, and the package has no extra 'dev' (exit 127 at line 5)"
    assert (b.status, b.missing_tool) == ("couldn't-verify", "pytest")
    # Also from an earlier block, and with the tool installed by unrot.
    later = md.replace("pytest", "```\n\n```sh\npytest", 1)
    alone = BlockResult(127, "bash: line 1: pytest: command not found\n", 1, 0.1)
    b = _judged(later, dataclasses.replace(GOOD, output=warns), GOOD, strict=True,
                lacking={1: [alone]}).blocks[1]
    assert b.detail.startswith("pytest is missing, and") and b.supplied is not None
    # Not if the README asks for no such extra, or for a tool that no extra brings.
    assert "assumes a tool" in _judged(md.replace("[dev]", ""), lost).blocks[0].detail
    uv = dataclasses.replace(lost, output=lost.output.replace("pytest", "uv"))
    assert "assumes a tool" in _judged(md.replace("pytest", "uv sync"), uv).blocks[0].detail


def test_all_tools_that_a_block_lacks_are_named() -> None:
    lacks = [BlockResult(127, f"bash: line {n}: {tool}: command not found\n", n, 0.1)
             for n, tool in ((1, "jq"), (2, "tox"))]
    md = "# Demo\n\n```sh\njq . x.json\ntox\n```\n"
    [b] = _judged(md, GOOD, lacking={0: lacks}, strict=True).blocks
    assert b.missing_tool == "jq" and b.detail.endswith("jq (exit 127 at line 4), also without tox (line 5)")
    dev = _judged(f"# Demo\n\n## Contributing\n\n{md[8:]}", GOOD, lacking={0: lacks})
    assert dev.blocks[0].detail == "0.1s (with jq and tox installed by unrot)"
    third = BlockResult(127, "bash: line 3: uv: command not found\n", 3, 0.1)
    [b] = _judged(md.replace("tox\n", "tox\nuv sync\n"), GOOD, lacking={0: [*lacks, third]},
                  strict=True).blocks
    assert "; with jq, tox and uv installed by unrot, the rest" in report.table_detail(b)
    assert "also" not in _judged(md, GOOD, lacking={0: lacks[:1]}, strict=True).blocks[0].detail


def test_a_server_on_another_port_than_the_one_asked() -> None:
    md = "# Demo\n\n```sh\npython -m http.server\n```\n\n```sh\ncurl -s localhost:5000/x\n```\n"
    up = dataclasses.replace(GOOD, port=8000)
    said = "curl: (7) Failed to connect to localhost port {} after 0 ms\n"
    ports = "nothing is on port 5000, and line 4's server is on port 8000"
    for output, there in ((said.format(5000), True), ("", True), (said.format(8000), False)):
        b = _judged(md, up, BlockResult(7, output, 1, 0.1)).blocks[1]
        assert (ports in b.detail) == there and b.status == "couldn't-verify"
    assert "port" not in _judged(md, up, BlockResult(22, "", 1, 0.1)).blocks[1].detail
    assert "port" not in _judged(md.replace("python -m http.server", "ls"), GOOD, BlockResult(7, "", 1, 0.1)
                                 ).blocks[1].detail
    node = BlockResult(1, "Error: connect ECONNREFUSED 127.0.0.1:5000\n", 1, 0.1)
    assert ports in _judged(md.replace("curl -s localhost:5000/x", "node a.js"), up, node).blocks[1].detail


def test_a_server_that_never_listens_says_so() -> None:
    md = "# Demo\n\n```sh\npython app.py\n```\n\nOpen http://localhost:8000.\n"
    slow = BlockResult(None, "", None, 600.0, timed_out=True, went_on=True, at_line=1)
    assert _judged(md, slow).blocks[0].detail == "timed out after 600s at line 4, without opening a port"
    [b] = _judged("# Demo\n\n```sh\nmake all\n```\n", slow).blocks
    assert "port" not in b.detail


def test_a_key_that_the_readme_does_not_mention_is_named() -> None:
    no_key = BlockResult(1, "Error: ACME_API_KEY is not set\n", 1, 0.1)
    use = f"{FIRST}```sh\ndemo run\n```\n"
    r = _judged(use, GOOD, no_key)
    assert (r.verdict, r.blocks[1].detail) == (
        "couldn't-verify", "secret: ACME_API_KEY, which the README doesn't mention (exit 1 at line 10)")
    r = _judged(f"{use}\nGet a key from Acme.\n", GOOD, no_key)
    assert (r.verdict, r.blocks[1].detail) == ("works-so-far", "secret (exit 1 at line 10)")


@pytest.mark.parametrize(("shown", "named"), [
    ("```sh\nexport DEMO_TOKEN=your-token\n```", True), ("```\nDEMO_TOKEN=your-token\n```", True),
    ("```sh\nexport DEMO_API_KEY=your-key\n```", False),
    ("```sh\nexport DEMO_PORT=80\n```\n\nGet a token.", False),  # no key
    ("```sh\nexport OPENAI_API_KEY=x\n```\n\nThen log in to Demo.", False),
    ("Set your token in the settings.", False)])
def test_a_key_that_the_readme_calls_by_another_name(shown: str, named: bool) -> None:
    md = f"{FIRST}{shown}\n\n```sh\ndemo run\n```\n"
    steps = prepare_all(parse(md), md)
    results = {s.block.index: GOOD for s in steps if s.script}
    results[steps[-1].block.index] = BlockResult(1, "Error: DEMO_API_KEY is not set\n", 1, 0.1)
    b = report.build("README.md", steps, results, markdown=md, own={"demo"}).blocks[-1]
    assert b.status == "couldn't-verify" and b.unnamed_key is named


@pytest.mark.parametrize(("name", "text", "command", "of_file"), [
    ("db.json", '{"a": 1}', "demo db.json", False),
    ("app.py", "print(1)", "demo install x", False),
    ("db.json", '{"a": 1}', "npm run db", True),  # what it runs isn't there
    ("package.json", '{"bin": {"demo": "x.js"}}', "demo x", True),
    ("requirements-dev.txt", "acme-tools", "pip install -r requirements-dev.txt\ndemo x", True),
    ("requirements.txt", "acme-tools", "demo x requirements.txt", False)])
def test_a_program_that_is_not_there_whatever_file_it_gets(
        name: str, text: str, command: str, of_file: bool) -> None:
    md = f"```sh\n{command}\n```\n"
    [step] = prepare_all(parse(md), md)
    step = dataclasses.replace(step, files=(ShownFile(name, text, 1, guessed=True),))
    lacks = BlockResult(127, "bash: demo: command not found\n", command.count("\n") + 1, 0.1)
    [b] = report.build("README.md", [step], {0: lacks}, markdown=md).blocks
    assert b.status == "couldn't-verify" and ("what unrot wrote" in b.detail) is of_file


@pytest.mark.parametrize(("said", "status"), [
    ("DB_URL is not set, see config.md", "couldn't-verify"), ("Checked 3 files, no errors", "pass"),
    ("Words: 12", "pass"), ("", "pass")])
def test_a_start_script_that_ends_with_what_is_wrong(said: str, status: str) -> None:
    ended = BlockResult(0, f"> node a.js\n{said}\n", None, 0.1)
    md = "# Words\n\n```sh\n%s\n```\n"
    assert _judged(md % "npm start", ended).blocks[0].status == status
    assert _judged(md % "node a.js", ended).blocks[0].status == "pass"  # as before


def _replaced(name: str, version: str = "3.0") -> BlockResult:
    return BlockResult(0, f"    Found existing installation: {name} {version}\n    Uninstalling {name}:\n"
                          f"Successfully installed {name}-1.2\n", None, 0.1)


@pytest.mark.parametrize(("command", "output"), [
    ("tidy --new", "Usage: tidy\nError: No such option: --new\n"),
    ("python -m tidy --new", "Usage: tidy\nError: No such option: --new\n"),
    ("python a.py", "Traceback (most recent call last):\n  File \"/w/a.py\", line 1, in <module>\n"
                    "ImportError: cannot import name 'new' from 'tidy' (/x/tidy/__init__.py)\n")])
def test_an_example_of_an_older_version_leaves_later_errors_of_that_package_open(
        command: str, output: str) -> None:
    md = ("# Demo\n\n```sh\npip install tidy\n```\n\nTo install a specific version:\n\n"
          "```sh\npip install tidy==1.2\n```\n\n```sh\n%s\n```\n")
    fails = BlockResult(2, output, 1, 0.1)
    b = _judged(md % command, GOOD, _replaced("Tidy"), fails).blocks[2]
    assert (b.status, b.waits_for) == ("couldn't-verify", 10)
    assert b.detail.startswith("may depend on line 10, which installed another version of tidy (exit 2")
    b = _judged(md % command, GOOD, _replaced("Tidy"), fails, strict=True).blocks[2]
    assert (b.status, b.sure) == ("fail", False)
    one = f"```sh\npip install tidy\n# or\npip install tidy==1.2\n```\n\n```sh\n{command}\n```\n"
    assert _judged(one, _replaced("Tidy"), fails).blocks[1].waits_for == 4


@pytest.mark.parametrize(("first", "second", "result", "command"), [
    ("pip install tidy", "pip install tidy==1.2", GOOD, "tidy"),  # it was that version
    ("pip install tidy", "pip install acme==1.2", _replaced("acme"), "tidy"),
    ("pip install tidy acme", "pip install acme==1.2", _replaced("acme"), "tidy"),
    ("pip install acme", "pip install tidy==1.2", _replaced("tidy"), "tidy"),  # that needs it
    ("pip install tidy==1.1", "pip install tidy==1.2", _replaced("tidy", "1.1"), "tidy"),
    ("pip install tidy", "pip install -U tidy", _replaced("tidy", "1.1"), "tidy"),
    ("pip install python-x", "pip install python-x==1.2", _replaced("python-x"), "python tidy.py")])
def test_a_clear_error_stays_one_if_no_step_took_the_version_away(
        first: str, second: str, result: BlockResult, command: str) -> None:
    md = f"# Demo\n\n```sh\n{first}\n```\n\n```sh\n{second}\n```\n\n```sh\n{command} --new\n```\n"
    fails = BlockResult(2, "Usage: tidy\nError: No such option: --new\n", 1, 0.1)
    assert _judged(md, GOOD, result, fails).blocks[2].status == "fail"


def test_a_long_readme_takes_no_time_to_search_for_keys() -> None:
    for text in ("\n" * 30_000, "- " * 30_000, "export " * 9000, "a" * 30_000):
        with cpu_limit(2, text[:5]):
            report._unnamed_key(["DEMO_API_KEY is not set"], f"your token {text}", {"demo"})


def test_a_long_line_of_the_same_command_takes_no_time() -> None:
    for pattern, text in ((report._OTHER_BRANCH, "git clone "), (report._GIT_CLONE, "git clone "),
                          (report._PROMPT, "\n"), (report._STOPS_ONE, " \n"),
                          (report._YOURS, "EnvironmentxNotFound")):
        with cpu_limit(1, text):
            assert pattern.sub("", text * (150_000 // len(text))) is not None
    assert report._GIT_CLONE.findall("git clone a/x.git && git clone b git clone c/y") == ["x", "y"]


def test_a_route_that_the_readme_shows_is_not_there() -> None:
    gone = BlockResult(0, '{"detail":"Not Found"}\n', None, 0.1)
    md = "# Demo\n\n```sh\ncurl -s localhost:8000/users/1\n```\n"
    assert _judged(md, gone).blocks[0].reason == "printed an error"
    shown = f'{md}\nIt was deleted, so this says:\n\n```json\n{{"detail":"Not Found"}}\n```\n'
    assert _judged(shown, gone).blocks[0].status == "pass"
    for there, says, status in (("# Demo", "# Demo\n\nIt was deleted, so you get a 404:", "pass"),
                                ("/1", "/1  # 404", "pass"), ("/1", "/404", "couldn't-verify")):
        assert _judged(md.replace(there, says), gone).blocks[0].status == status


@pytest.mark.parametrize(("output", "reason"), [
    ("setup gitconfig\n - What is your name?", "prompt"), ("What is your name? ", "prompt"),
    ("What is your name?\n", "unclear error"),
    ("No --lnit. Did you mean --lint?", "unclear error"),
    ("Error: no such task\nDid you mean `lint`?", "unclear error"),
    ("Done. ", "unclear error")])
def test_a_script_that_ends_at_its_own_question(output: str, reason: str) -> None:
    r = _judged("# Demo\n\n```sh\n./go.sh\n```\n", BlockResult(1, output, 1, 0.1))
    assert r.blocks[0].reason == reason


def test_a_title_that_never_ends_is_no_question() -> None:
    r = _judged("```sh\n./go.sh\n```\n", BlockResult(1, "\x1b]0;Name?", 1, 0.1))
    assert r.blocks[0].reason == "unclear error"


def test_an_error_above_output_that_the_readme_shows() -> None:
    trace = 'Traceback (most recent call last):\n  File "a.py", line 1, in <module>\nValueError: no\n'
    [b] = _judged("```console\n$ demo a; false\nshown\n```\n",
                  BlockResult(0, f"{trace}\nshown\n", None, 0.1, shown_exit=1)).blocks
    assert (b.status, b.detail) == ("couldn't-verify", "printed an error: ValueError: no")


def test_only_a_step_that_can_leave_something_is_an_excuse() -> None:
    def later(skipped: str, *more: BlockResult) -> report.BlockReport:
        md = f"{FIRST}```sh\n{skipped}\n```\n\nThen:\n\n```sh\ndemo run\n```\n"
        return _judged(md, GOOD, *(more or (BAD,))).blocks[2]
    b = later("demo count path/to/file.txt")
    assert (b.reason, b.detail) == ("unclear error", "unclear error (exit 1 at line 16)")
    b = later("demo build path/to/file.txt")
    assert b.detail == "may depend on line 10 (exit 1 at line 16)"
    option = BlockResult(1, "error: unknown option '--limit'\n", 1, 0.1)
    assert later("demo count path/to/file.txt", option).status == "fail"


def test_the_line_that_only_tells_is_not_the_one_to_look_at() -> None:
    def last(*blocks: str, results: tuple[BlockResult, ...]) -> str:
        md = "\n\nThen:\n\n".join(f"```sh\n{b}\n```" for b in blocks)
        return _judged(f"# demo\n\n{md}\n", *results).blocks[len(blocks) - 1].detail
    tells = "demo count path/to/file.txt"
    # Its shell is gone, whatever it was that never ended.
    hangs = BlockResult(None, "still\n", 1, 180.0, timed_out=True, went_on=True)
    assert "line 4 " in last("demo status", tells, "demo run", results=(hangs, BAD))
    up = BlockResult(0, "up\n", None, 30.0, port=8000, kept_terminal=True, at_line=2)
    dead = BlockResult(1, "ERROR: No matching distribution found for demo-x\n", 1, 0.1)
    assert "line 11 " in last(tells, "NAME=x\npython3 run.py", "pip install demo-x$NAME", results=(up, dead))
    first = BlockResult(127, "/tmp/unrot/block_1.sh: line 1: demo: command not found\n", 1, 0.1)
    gone = BlockResult(1, "cd: out: No such file or directory\n", 1, 0.1)
    md = f"```sh\ndemo x\n```\n\n```sh\n{tells}\n```\n\n```sh\ncd out\n```\n\n```sh\npip install demo\n```\n"
    assert _judged(md, first, gone).blocks[2].detail == (
        "cd: out: No such file or directory (exit 1 at line 10), may depend on line 2")


def test_a_program_for_another_processor_is_the_cause_wherever_it_is_used_again() -> None:
    other = "demo is for another kind of processor (x86_64) than unrot's container (arm64)"
    trapped = BlockResult(133, "rosetta error: failed to open elf at /lib64/ld-linux-x86-64.so.2\n", 1, 0.1,
                          no_build=other, no_build_of="demo")
    nowhere = BlockResult(1, "bash: cd: web: No such file or directory\n", 1, 0.1)
    md = "# T\n\n" + "\n\n".join(f"```sh\n{c}\n```" for c in (
        "curl -LO https://x.dev/demo", "demo --version", "cd web", "demo fetch", "demo draw", "make x"))
    fetched, first, folder, *later, last = _judged(md, GOOD, trapped, nowhere, trapped, trapped, BAD).blocks
    assert (first.status, first.reason) == ("couldn't-verify", "no build for this machine")
    assert first.waits_for is folder.waits_for is None  # `demo --version` leaves nothing
    assert first.detail == f"no build for this machine: {other} (exit 133 at line 8)"
    # Not "may depend on line 12", which went wrong last.
    assert [(b.reason, b.waits_for) for b in later] == [("no build for this machine", 8)] * 2
    assert later[0].detail == f"no build for this machine: {other}, as in line 8 (exit 133 at line 16)"
    # There may well be a build for this machine: only this file isn't it.
    assert report.table_detail(later[0]) == f"{other}, as in line 8 (exit 133 at line 16)"
    # Another file of that name, or a package, isn't there because of line 8.
    for apart in replace(trapped, no_build_of="./demo"), replace(trapped, no_build="x on Linux aarch64",
                                                                 no_build_of=""):
        again = _judged(md, GOOD, trapped, GOOD, apart).blocks[3]
        assert again.waits_for is None and "as in line" not in again.detail
    assert (last.reason, last.waits_for) == ("may depend on an earlier step", 20)
    # Nor is the README to blame with --strict.
    assert _judged(md, GOOD, trapped, strict=True).verdict == "couldn't-verify"


def test_the_package_has_no_command_at_all() -> None:
    gone = BlockResult(127, "/tmp/unrot/block_9.sh: line 1: demo: command not found\n", 1, 0.1,
                       own_packages=("demo",))
    md = f"{FIRST}```sh\ndemo run\n```\n"
    b = _judged(md, GOOD, gone).blocks[1]
    assert (b.status, b.detail) == ("fail", "the package has no command demo (exit 127 at line 10)")
    other = dataclasses.replace(gone, own_commands=("x-app",))
    assert _judged(md, GOOD, other).blocks[1].detail == (
        "the package has no command demo, but x-app (exit 127 at line 10)")
    # It is there, but not on the PATH.
    there = dataclasses.replace(gone, own_commands=("demo", "x-app"))
    assert _judged(md, GOOD, there).blocks[1].status == "couldn't-verify"
    way = "\nOr `curl -fsSL https://demo.dev/install.sh | sh`.\n"
    both = f"# demo\n\n```sh\npip install demo\ndemo run\n```\n{way}"  # who follows this has only pip's
    assert _judged(both, dataclasses.replace(gone, failed_line=2, output=gone.output.replace(
        "line 1", "line 2"))).blocks[0].status == "fail"
    for text, result in ((f"{md}{way}", gone), (f"{md}\nOr `cargo install demo`.\n", gone),
                         (f"{md}\nYou need `demo`.\n", gone),
                         (md, dataclasses.replace(gone, own_packages=())),
                         (md, dataclasses.replace(gone, own_packages=("other",)))):
        assert _judged(text, GOOD, result).blocks[1].status == "couldn't-verify"


@pytest.mark.parametrize("tool", ["poetry", "conda", "cmake"])
def test_a_tool_the_readme_never_mentions_is_only_a_note(tool: str) -> None:
    missing = BlockResult(127, f"bash: line 1: {tool}: command not found\n", 1, 0.1)
    md = f"# Demo\n\n```sh\n{tool} install\n```\n"
    note = f"the README doesn't say how to get {tool}, which line 4 needs"
    for strict, verdict, notes in ((False, "pass", [note]), (True, "fail", [])):
        r = _judged(md, GOOD, lacking={0: [missing]}, strict=strict)
        assert (r.verdict, r.sure, r.notes) == (verdict, False, notes)
    r = _judged(md, BlockResult(1, "npm error code E404\n", 1, 0.1), lacking={0: [missing]})
    assert r.verdict == "fail"  # what goes wrong with the tool still counts
    r = _judged(md, missing)  # nor could unrot install it
    assert (r.verdict, r.notes) == ("couldn't-verify", [note])


def test_a_tool_that_an_earlier_line_lacked_is_named() -> None:
    said = "/tmp/unrot/block_1.sh: line 1: uv: command not found\nboom\n"
    missing = BlockResult(1, said, 2, 0.1, earlier_error=1)
    [b] = _judged("# Demo\n\n```sh\nuv venv\ndemo go\n```\n", missing).blocks
    assert (b.missing_tool, b.line, b.detail) == (
        "uv", 4, "assumes a tool the README doesn't install: uv (exit 1 at line 4)")


def test_a_step_in_the_folder_of_another_package_is_no_repeated_install() -> None:
    md = ("```sh\ngit clone https://x.io/o/demo\ncd demo && pip install .\n```\n\n"
          "```sh\ncd {}\npip install -e .\n```\n\n```sh\ndemo run\n```\n")
    crash = ('  File "/opt/lib/python3.12/site-packages/demo/a.py", line 3, in <module>\n'
             "ModuleNotFoundError: No module named 'gone.x'\n")
    for folder, status in (("../server", "couldn't-verify"), ("../demo", "fail")):
        text = md.format(folder)
        done = {0: BlockResult(0, "", None, 0.1), 1: BlockResult(1, "boom\n", 2, 0.1),
                2: BlockResult(1, crash, 1, 0.1)}
        r = report.build("README.md", prepare_all(parse(text), text), done, markdown=text, own=("demo",))
        assert r.blocks[2].status == status, folder


def test_a_step_that_only_installs_the_same_again_excuses_nothing() -> None:
    md = ("```sh\npip install demo\n```\n\nOr from source:\n\n"
          "```sh\ngit clone <repository>\ncd demo\npip install -e .\n```\n\n```sh\n{}\n```\n")
    crash = ('  File "/opt/lib/python3.12/site-packages/demo/a.py", line 3, in <module>\n'
             "ModuleNotFoundError: No module named 'gone.x'\n")
    for last, status in (("demo run", "fail"), ("demo run && x", "fail")):
        text = md.format(last)
        steps = prepare_all(parse(text), text)
        done = {0: BlockResult(0, "", None, 0.1), 2: BlockResult(1, crash, 1, 0.1)}
        r = report.build("README.md", steps, done, markdown=text, own=("demo",))
        assert [b.status for b in r.blocks] == ["pass", "couldn't-verify", status]
        done[0] = BlockResult(1, "boom\n", 1, 0.1)  # nothing has installed it
        r = report.build("README.md", steps, done, markdown=text, own=("demo",))
        assert r.blocks[2].reason == "may depend on an earlier step"


def test_a_command_that_only_a_virtual_environment_has() -> None:
    md = ("```sh\ncd docs && demo build\n```\n\n## Install\n\n"
          "```sh\npython -m venv .venv && .venv/bin/pip install demo\n```\n\n{}\n\n"
          "```sh\ndemo init\n```\n")
    lacks = "/tmp/unrot/block_1_a.sh: line 1: demo: command not found\n"
    for says, status in (("Then:", "fail"), ("Activate it, then:", "couldn't-verify")):
        text = md.format(says)
        steps = prepare_all(parse(text), text)
        gone = BlockResult(1, "/tmp/unrot/block_0_a.sh: line 1: cd: docs: No such file\n", 1, 0.1)
        done = {0: gone, 1: BlockResult(0, "", None, 0.1), 2: BlockResult(127, lacks, 1, 0.1)}
        r = report.build("README.md", steps, done, markdown=text, own=("demo",))
        assert (r.blocks[2].status, r.sure) == (status, False), says


def test_a_program_that_was_built_but_is_not_on_the_path_is_no_pass() -> None:
    md = "```sh\ngo build\n```\n\n```sh\ndemo run\n```\n\n```sh\ndemo again\n```\n"
    steps = prepare_all(parse(md), md)
    gone = BlockResult(127, "bash: line 1: demo: command not found\n", 1, 0.1)
    done = {n: BlockResult(0, "", None, 0.1) for n in range(3)}
    r = report.build("README.md", steps, done, markdown=md, own=("demo",), lacking={1: [gone]})
    assert [b.status for b in r.blocks] == ["pass", "couldn't-verify", "pass"]
    assert r.verdict == "couldn't-verify"
    shown = report.table_detail(r.blocks[1])
    assert "with demo put on the PATH by unrot, the rest of the block passes" in shown


def test_a_block_that_got_as_far_as_planned_says_so() -> None:
    steps = prepare_all(parse("```sh\ntrue\necho <your name>\n```\n"), "```sh\ntrue\necho <your name>\n```\n")
    ok = report.build("README.md", steps, {0: BlockResult(0, "", None, 0.1)}).blocks[0]
    assert report.table_detail(ok) == (
        "has a blank for the reader to fill in (line 3), the lines above it pass")
    bad = report.build("README.md", steps, {0: BlockResult(1, "", 1, 0.1)}).blocks[0]
    assert "pass" not in report.table_detail(bad)


@pytest.mark.parametrize(("tool", "command"), [
    ("uv", "uv tool install demo"), ("uvx", "uvx demo"), ("pipx", "pipx install demo")])
def test_a_readme_may_use_uv_or_pipx_without_saying_how_to_get_it(tool: str, command: str) -> None:
    missing = BlockResult(127, f"bash: line 1: {tool}: command not found\n", 1, 0.1)
    md = f"# Demo\n\n```sh\n{command}\n```\n"
    r = _judged(md, GOOD, lacking={0: [missing]})
    assert r.verdict == "pass" and f"with {tool} installed by unrot" in r.blocks[0].detail
    assert r.notes == [f"the README doesn't say how to get {tool.replace('uvx', 'uv')}, which line 4 needs"]
    assert _judged(md, BAD, lacking={0: [missing]}).verdict != "pass"
    assert _judged(md, missing).verdict == "couldn't-verify"  # unrot couldn't get it either
    steps = prepare_all(parse(md), md)
    strict = report.build("README.md", steps, {0: GOOD}, markdown=md, lacking={0: [missing]}, strict=True)
    assert strict.verdict == "fail"


@pytest.mark.parametrize("tool", ["uv", "poetry", "pnpm", "cmake", "conda"])
def test_strict_takes_a_tool_for_granted_that_the_readme_lists(tool: str) -> None:
    md = f"# Demo\n\n## Prerequisites\n\n- {tool}\n\n## Install\n\n```sh\n{tool} install\n```\n"
    lacks = {0: [BlockResult(127, f"bash: line 1: {tool}: command not found\n", 1, 0.1)]}
    assert _judged(md, GOOD, lacking=lacks, strict=True).verdict == "pass"
    assert _judged(md, BAD, lacking=lacks, strict=True).verdict == "fail"  # the step itself went wrong
    assert _judged(md.replace(f"- {tool}", "- Linux"), GOOD, lacking=lacks, strict=True).verdict == "fail"


def test_strict_blames_the_tool_that_the_readme_says_nothing_about() -> None:
    # Also in a step for contributors, which is only blamed with --strict.
    md = "# Demo\n\n## Prerequisites\n\n- uv\n\n## Development\n\n```sh\nuv sync\njust build\n```\n"
    lacks = [BlockResult(127, f"bash: line {n}: {tool}: command not found\n", n, 0.1)
             for n, tool in ((1, "uv"), (2, "just"))]
    for order in (lacks, lacks[::-1]):
        [b] = _judged(md, GOOD, lacking={0: order}, strict=True).blocks
        assert (b.status, b.missing_tool) == ("fail", "just")
    assert _judged(md, GOOD, lacking={0: lacks}).blocks[0].status == "pass"


@pytest.mark.parametrize(("says", "command", "verdict"), [
    ("Requires Python 3.13 or newer.", "pipx install demo", "couldn't-verify"),
    ("", "pipx install demo", "fail"),
    ("Requires Python 3.11 or newer.", "pipx install demo", "fail"),
])
def test_pipx_from_apt_has_ubuntus_python(says: str, command: str, verdict: str) -> None:
    said = ("ERROR: Ignored the following versions that require a different python version: "
            "1.0 Requires-Python >=3.13\n"
            "ERROR: Could not find a version that satisfies the requirement demo (from versions: none)\n"
            "ERROR: No matching distribution found for demo\n")
    md = f"# Demo\n\n{says}\n\n```sh\n{command}\n```\n"
    assert _judged(md, BlockResult(1, said, 1, 0.1), python=13 if "3.13" in says else None).verdict == verdict


def test_the_python_that_the_readme_asks_for_could_not_be_installed() -> None:
    trace = "Traceback (most recent call last):\n  File \"<stdin>\", line 1, in <module>\n"
    error = f"{trace}ImportError: cannot import name 'deprecated' from 'warnings' (/x.py)\n"
    old = BlockResult(1, error, 1, 0.1)
    use = f"{FIRST}Requires Python 3.13.\n\n```sh\npython3 app.py\n```\n"
    assert _judged(use, GOOD, old, strict=True).verdict == "fail"
    b = _judged(use, GOOD, old, strict=True, lacks_python=13).blocks[1]
    assert (b.status, b.reason) == ("couldn't-verify", "another Python version")
    assert "3.13 couldn't be installed" in b.detail
    # These are wrong with any Python.
    for command, output in (("curl -fsSL https://demo.dev/a.sh | sh",
                             "curl: (22) The requested URL returned error: 404\n"),
                            ("sudo apt install demo-x", "E: Unable to locate package demo-x\n"),
                            ("just build", "bash: line 1: just: command not found\n")):
        gone = BlockResult(127 if "just" in output else 1, output, 1, 0.1)
        md = use.replace("python3 app.py", command)
        assert _judged(md, GOOD, gone, strict=True, lacks_python=13).verdict == "fail", command


def test_a_script_that_asks_the_same_for_ever() -> None:
    loop = BlockResult(None, "Please answer yes or no.\n" * 9, None, 10.0, timed_out=True, went_on=True,
                       at_line=1, asks_again=True)
    b = _judged("# T\n\n```sh\n./install.sh\n```\n", loop).blocks[0]
    assert (b.status, b.reason, b.line) == ("couldn't-verify", "prompt", 4), b


def test_what_a_question_that_got_a_no_left_out() -> None:
    dead = BlockResult(1, "ModuleNotFoundError: No module named 'moo'\n", 1, 0.1)
    md = "# T\n\n```sh\n./setup.sh\n```\n\n```sh\npython3 app.py\n```\n"
    for no, status in (True, "couldn't-verify"), (False, "fail"):
        first, second = _judged(md, replace(GOOD, said_no=no), dead).blocks
        assert (first.status, second.status) == ("pass", status), second
        assert ("may depend on line 4" in second.detail) is no
        # In the same block.
        only = _judged("# T\n\n```sh\n./setup.sh\npython3 app.py\n```\n",
                       replace(dead, failed_line=2, said_no=no)).blocks[0]
        assert (only.status, "may depend on line 4" in only.detail) == (status, no), only


def test_a_no_leaves_out_more_than_a_key() -> None:
    gone = BlockResult(2, "python: can't open file '/w/x/a.py': [Errno 2] No such file\n", 1, 0.1)
    md = (f"{FIRST}```sh\nexport DEMO_KEY=your-key\n```\n\n```sh\nbash install.sh\n```\n\n"
          "```sh\npython x/a.py\n```\n")
    for no, status in (True, "couldn't-verify"), (False, "fail"):
        assert _judged(md, GOOD, replace(GOOD, said_no=no), gone, strict=True).blocks[3].status == status
_CLONE = "git clone https://github.com/a/demo\n"


@pytest.mark.parametrize(("other", "note"), [
    ("pip install git+git://github.com/a/demo.git#egg=demo", "GitHub no longer answers"),
    ("git clone git://github.com/a/demo.git\ncd demo\npip install .", "GitHub no longer answers"),
    (f"{_CLONE}pip install .", "a `cd` is missing"),
    (f"{_CLONE}cd demo\npip install .", None),
    ("pip install git+https://github.com/a/demo.git", None),
])
def test_another_way_to_install_that_cant_work(other: str, note: str | None, capsys) -> None:
    md = f"{FIRST}Or:\n\n```sh\n{other}\n```\n\n## Use\n\n```sh\ndemo run\n```\n"
    r = _judged(md, GOOD, GOOD)
    assert [b.status for b in r.blocks] == ["pass", "skipped", "pass"] and r.exit_code == 0
    data = report.to_json(r)
    assert (r.verdict, bool(data["broken_ways"])) == (("couldn't-verify", True) if note else ("pass", False))
    assert (note or "") in " ".join(data["notes"]) and len(data["notes"]) == (note is not None)
    report.print_table(r)
    assert ("What ran here works, but something else that the README shows can't: see the notes."
            in capsys.readouterr().out) == (note is not None)
    # What fails says more.
    assert _judged(md, GOOD, dataclasses.replace(BAD, output=_GONE)).verdict == "fail"


_GONE = "ERROR: No matching distribution found for demo-x\n"


@pytest.mark.parametrize(("way", "dev", "output", "verdict"), [
    ("cd demo\npip install .", "cd demo\npip3 install -e .", _GONE, "couldn't-verify"),
    ("cd demo\npip install .", "cd demo\npip install -e '.[dev]'", _GONE, "pass"),  # may be for the extra
    ("cd demo\npip install .", "cd demo/docs\npip install .", _GONE, "pass"),
    ("cd demo\npip install .", "cd demo\npip install .", "curl: (6) Could not resolve host: pypi.org\n",
     "pass"),
    # Any other error may be for want of something else, or the branch's.
    ("cd demo\npip install .", "cd demo\npip install .", "fatal error: x.h: No such file or directory\n",
     "pass"),
    ("cd demo\npip install .", "cd demo\ngit checkout dev\npip install .", _GONE, "pass"),
    ("cd demo\npip install .", "cd demo\npip install .",
     f"ERROR: Ignored the following versions that require a different python version: 1.0\n{_GONE}", "pass"),
])
def test_another_way_that_fails_for_contributors(way: str, dev: str, output: str, verdict: str) -> None:
    md = (f"{FIRST}Or:\n\n```sh\n{_CLONE}{way}\n```\n\n"
          f"## Contributing\n\n```sh\n{_CLONE}{dev}\n```\n")
    r = _judged(md, GOOD, BlockResult(1, output, 3, 0.1))
    assert r.verdict == verdict and r.blocks[2].status == "couldn't-verify"
    assert r.broken_ways == ([(14, "the same command fails at line 22")] if verdict != "pass" else [])


@pytest.mark.parametrize(("above", "code", "verdict"), [
    ("Or:", "git clone https://github.com/a/demo\npip install .", "couldn't-verify"),
    ("Or clone it, change into the new folder and install:",
     "git clone https://github.com/a/demo\npip install .", "pass"),
    ("Or:", "git clone https://github.com/a/demo\n# inside the demo folder:\npip install .", "pass"),
    ("Or:", "x@pc:~$ git clone https://github.com/a/demo\nx@pc:~/demo$ pip install .", "pass"),
    ("Or:", "x@pc:~$ git clone https://github.com/a/demo\nx@pc:~$ pip install .", "couldn't-verify"),
])
def test_another_way_without_a_cd(above: str, code: str, verdict: str) -> None:
    r = _judged(f"{FIRST}{above}\n\n```sh\n{code}\n```\n", GOOD)
    assert r.verdict == verdict


def test_a_way_for_contributors_only_is_none_for_users() -> None:
    md = f"{FIRST}## Contributing\n\n```sh\npip install git+git://github.com/a/demo.git\n```\n"
    assert _judged(md, GOOD, GOOD).verdict == "pass"


_NO_Y = "ModuleNotFoundError: No module named 'y'"


@pytest.mark.parametrize(("start", "code", "held_back", "at", "says"), [
    (Start("", "demo.x", _NO_Y), "python\nimport os\nimport demo.x", "", 13,
     "`demo.x` needs `y`, which nothing here installs"),
    (Start("demo", "demo", "ModuleNotFoundError: No module named 'x.y'", "x", "x", "2.1"),
     "sh\n$ demo --token your-token", "", 12,
     "`demo` needs `x.y`, which the installed x 2.1 doesn't have"),
    (Start("demo", "demo", _NO_Y), 'json\n{"command": "uvx",\n "args": ["demo"]}', "", 13,
     "`demo` needs `y`, which nothing here installs"),
    (Start("demo", "demo", _NO_Y), "text\nx", "", None, ""),
    # It may be there after a step that needs the reader.
    (Start("demo", "demo", _NO_Y), "sh\ndemo --token your-token", "pip install -r /path/to/x.txt", 12, ""),
])
def test_a_program_or_module_that_cant_start(
        start: Start, code: str, held_back: str, at: int | None, says: str) -> None:
    md = f"{FIRST}## Use\n\n```{code}\n```\n\n```sh\n{held_back}\n```\n"
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, {0: GOOD}, markdown=md, own={"demo"})
    report.wont_start(r, start, steps, at)
    b = r.blocks[1]
    if not says:
        assert r.verdict == "couldn't-verify" and r.wont_start and b.status != "fail"
        assert ("the README names the program `demo`, which no step ran, and it can't start: it needs `y`, "
                "which nothing here installs") in report.to_json(r)["notes"]
        report.wont_start(r, start, steps, at, alone=True)
        assert (r.verdict == "fail") is (at is not None)
        return
    assert (r.verdict, r.sure, b.status, b.line, b.reason) == ("fail", False, "fail", at, "can't start")
    assert report.table_detail(b) == f"line {at} can't work: {says} (only the import was tried)"
    assert start.error in (b.output or "") and report.to_json(r)["blocks"][1]["command"]
    report.print_table(r)


def test_only_the_step_that_runs_what_cant_start_is_blamed() -> None:
    md = (f"{FIRST}```sh\ndemo --key <your-key>\n```\n\n```python\nimport demo.x\n```\n")
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, {0: GOOD}, markdown=md, own={"demo"})
    report.wont_start(r, Start("", "demo.x", _NO_Y), steps, md.split("\n").index("import demo.x") + 1)
    assert [b.status for b in r.blocks] == ["pass", "couldn't-verify", "fail"]


@pytest.mark.parametrize(("dev", "output", "changed"), [
    ("", "", False),
    ("pip install -e .", "Successfully installed demo-1.0\n", False),
    ("pip install -e .", "Successfully installed demo-1.0 lib_x-0.1\n", True),
    ("uv pip install -e .", " - lib-x==2.0\n + lib-x==0.1\n", True),
    ("pip install 'lib_x<1'", "", True),
    ("pip install -q -e .", "", True),
    ("make install", "", True),
    ("pytest", "", False),
])
def test_what_a_step_for_contributors_may_have_changed(dev: str, output: str, changed: bool) -> None:
    md = f"{FIRST}## Contributing\n\n```sh\n{dev}\n```\n"
    steps = prepare_all(parse(md), md)
    ran = {0: GOOD, 1: BlockResult(0, output, None, 0.1)} if dev else {0: GOOD}
    r = report.build("README.md", steps, ran, markdown=md, own={"demo"})
    assert report.may_have_changed("lib-x", steps, r.blocks) is changed


def test_a_report_without_trouble_ends_with_what_each_step_printed(capsys) -> None:
    md = "```sh\npip install demo\n```\n\n```sh\ncd demo\n```\n\n```sh\ndemo get\n```\n\n```python\nx\n```\n"
    said = ("Successfully installed demo-1.0\n\n[notice] A new release of pip is available\n"
            "[notice] To update, run: pip install --upgrade pip\n")
    ran = {0: BlockResult(0, said, None, 9.0), 1: BlockResult(0, "", None, 0.1),
           2: BlockResult(0, "10%\r100%\n::notice::Saved 864 rows\n\n", None, 1.1)}
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, ran, markdown=md)
    report.print_table(r)
    assert capsys.readouterr().out.endswith(
        "README: pass\n\nWhat the passing steps printed last (--show-output prints more):\n"
        "  line 10: ::notice::Saved 864 rows\n")
    report.print_table(r, show_output=True)
    out = capsys.readouterr().out
    assert "printed last" not in out and "Output from README.md:10 (last 20 lines):\n  | 100%\n" in out
    assert "Output from README.md:6 (last 20 lines):\n  | (no output)\n" in out


def test_a_report_with_trouble_is_about_that(capsys: pytest.CaptureFixture[str]) -> None:
    md = "```sh\necho hi\n```\n\n```sh\nfalse\n```\n"
    ran = {0: BlockResult(0, "hi\n", None, 0.1), 1: BlockResult(1, "boom\n", 1, 0.1)}
    r = _strict("README.md", prepare_all(parse(md), md), ran)
    assert report.last_printed(r) == []
    report.print_table(r)
    assert "| hi" not in capsys.readouterr().out
    report.print_table(r, show_output=True)
    out = capsys.readouterr().out
    assert out.index("  | hi") < out.index("  | boom")  # what went wrong stays last


def test_only_the_first_of_many_passing_steps_are_listed() -> None:
    md = "```sh\necho x\n```\n\n" * 13
    ran = {i: BlockResult(0, "x\n", None, 0.1) for i in range(13)}
    r = _strict("README.md", prepare_all(parse(md), md), ran)
    lines = report.last_printed(r)
    assert lines[0] == "line 2: x" and lines[-1] == "and 3 more" and len(lines) == 11


def test_the_report_names_the_line_of_the_projects_own_code(capsys: pytest.CaptureFixture[str]) -> None:
    md = "```sh\npython -m demo.run\n```\n"
    output = ("Traceback (most recent call last):\n"
              "  File \"/home/ubuntu/demo/demo/run.py\", line 66, in main\n    run_dir.mkdir()\n"
              "FileExistsError: [Errno 17] File exists: 'runs/1'\n")
    steps = prepare_all(parse(md), md)

    def built(strict: bool) -> report.RunReport:
        r = report.build("README.md", steps, {0: BlockResult(1, output, 1, 0.1)}, markdown=md, strict=strict)
        report.name_own_code(r, lambda path: path.removeprefix("/home/ubuntu/demo/"), {"demo"})
        return r

    for strict in (True, False):
        r = built(strict)
        assert report.to_json(r)["blocks"][0]["raised_in"] == {
            "file": "demo/run.py", "line": 66, "installed": False}
        report.print_table(r)
        out = capsys.readouterr().out
        said = ("This error comes out of the project's own code, at demo/run.py line 66. It can be a bug "
                "there, something that the README leaves out or gets wrong, or unrot's container: ")
        assert said in out
        assert said in html.unescape(summary.markdown("README.md", r))
        [annotation] = _github_annotations("README.md", r)
        assert said in annotation
        assert "read the output to tell" not in out


def test_a_blank_that_later_steps_may_lack_a_file_for_is_noted_for_the_owner() -> None:
    md = ("```sh\npip install demo\n```\n\n```sh\ndemo combine --load data/load_<date>.csv\n```\n\n"
          "```sh\ndemo look\n```\n\n```sh\ndemo simulate\n```\n\n```sh\ndemo report\n```\n")
    lost = BlockResult(1, "FileNotFoundError: [Errno 2] No such file or directory: 'data/all.csv'\n", 1, 0.1)
    ok = BlockResult(0, "", None, 0.1)
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, {0: ok, 2: ok, 3: lost, 4: lost}, markdown=md, strict=True)
    note = ("lines 14, 18 may have failed only because line 6 has a blank. If an example that works for "
            "everyone fits there (never a key or a password), unrot can tell")
    assert note in report.all_notes(r)
    r.target = report.Target("github", "a/b", None, None, None)
    assert note not in report.all_notes(r)
    lost = BlockResult(1, "Error: File not found: data/all.csv\n", 1, 0.1)
    r = report.build("README.md", steps, {0: ok, 2: ok, 3: lost, 4: lost}, markdown=md, strict=True)
    assert note in report.all_notes(r)
    # Nothing waits for it, or it went wrong for something else.
    crash = BlockResult(1, "AttributeError: 'str' object has no attribute 'x'\n", 1, 0.1)
    no_tool = BlockResult(127, "/tmp/unrot/block_3.sh: line 1: tmux: command not found\n", 1, 0.1)
    no_header = BlockResult(1, "x.c:1:10: fatal error: Python.h: No such file or directory\n", 1, 0.1)
    for other in ok, crash, no_tool, no_header:
        r = report.build("README.md", steps, {0: ok, 2: ok, 3: other, 4: other}, markdown=md, strict=True)
        assert not any("only because line" in n for n in report.all_notes(r))


def test_a_path_that_only_the_program_names_is_no_blank_to_fill_in() -> None:
    md = "```sh\npython app.py train\n```\n\n```sh\ncat out.txt\n```\n"
    ran = {0: BlockResult(1, "config not found: /path/to/config.yaml\n", 1, 0.1),
           1: BlockResult(1, "cat: out.txt: No such file or directory\n", 1, 0.1)}
    r = report.build("README.md", prepare_all(parse(md), md), ran, markdown=md)
    assert r.blocks[0].status == r.blocks[1].status == "couldn't-verify"
    assert not any("only because line" in n for n in report.all_notes(r))


@pytest.mark.parametrize(("output", "last"), [
    ("Collecting demo\nSuccessfully installed demo-1.0\n\n[notice] A new release of pip\n", None),
    ("Requirement already satisfied: demo in /opt/x (1.0)\n", None),
    ("Cloning into 'demo'...\n", None),
    ("added 9 packages in 1s\nnpm warn install-scripts Run `npm install-scripts ls` to review\n", None),
    ("Tests  103 passed (103)\n\n> demo@0.0.0 typecheck\n> tsc -b\n\n", "Tests  103 passed (103)"),
    ("\u256d\u2500\u2500\u256e\n\u2502 done \u2502\n\u2570\u2500\u2500\u256f\n", "\u2502 done \u2502"),
    ('{\n  "ok": true\n}\n', '"ok": true'),
    ("Welcome to demo\n> 42\n", "> 42"),
    ("found 3 vulnerabilities\n", "found 3 vulnerabilities"),
    ("- numpy==1.2 is outdated\n", "- numpy==1.2 is outdated"),
    ("+ zipp==4.1.2\n", None),
    ("\u2705\n", "\u2705"),
    ('INFO: Started\nINFO:     127.0.0.1:51764 - "GET / HTTP/1.0" 404 Not Found\n', "INFO: Started"),
    ("Successfully built demo-1.0.tar.gz\n", "Successfully built demo-1.0.tar.gz"),
])
def test_the_last_line_is_one_that_says_something(output: str, last: str | None) -> None:
    md = "```sh\nmake x\n```\n"
    r = report.build("README.md", prepare_all(parse(md), md), {0: BlockResult(0, output, None, 0.1)},
                     markdown=md)
    assert report.last_printed(r) == ([] if last is None else [f"line 2: {last}"])


def test_what_a_row_quotes_stays_as_it_was(capsys: pytest.CaptureFixture[str]) -> None:
    md = '<!-- unrot: skip "the README shows this in full" -->\n```sh\nx\n```\n\n```sh\ndemo x\n```\n'
    said = "ERROR: no settings, see the README for how to make them"
    r = report.build("docs/GUIDE.md", prepare_all(parse(md), md), {1: BlockResult(1, f"{said}\n", 1, 0.1)},
                     markdown=md)
    report.print_table(r)
    out = capsys.readouterr().out
    assert "(the README shows this in full)" in out and "GUIDE.md shows" not in out and said in out
    assert report.about_row("GUIDE.md", "assumes a tool the README doesn't install: x") == (
        "assumes a tool GUIDE.md doesn't install: x")
    for row in ("uses a tool that {} installs only further down: x, at line 8", "exit 1, as {} shows",
                "runs until stopped: {}'s own `timeout` ended it at line 10",
                "placeholder: ABC, which {} names (exit 1 at line 2)"):
        assert report.about_row("docs/GUIDE.md", row.format("the README")) == row.format("GUIDE.md")
        assert report.about_row("README.md", row.format("the README")) == row.format("the README")


def test_a_function_that_only_fish_can_load() -> None:
    md = ("```console\n$ curl -sL https://x.dev/fisher.fish | source && fisher install me/fisher\n```\n\n"
          "Plugins for fish:\n\n```console\n$ {} install me/nvm.fish\n```\n")
    for name, status in (("fisher", "couldn't-verify"), ("fishy", "fail")):
        lacks = BlockResult(127, f"bash: {name}: command not found\n", 1, 0.1)
        steps = _build("# Fisher, for fish\n\n" + md.format(name), lacks, lacks)
        assert [b.status for b in steps] == ["skipped", status]
    assert steps[1].detail.startswith("assumes a tool")
    # Its completions aren't what brings a command, and neither is an address with its name in it.
    for loads, status in (("demo completion fish | source", "fail"),
                          ("curl https://x.dev/demo/init.fish | source", "fail"),
                          ("curl https://x.dev/demo.fish | source", "couldn't-verify")):
        lacks = BlockResult(127, "bash: demo: command not found\n", 1, 0.1)
        steps = _build(f"For fish:\n\n```sh\n{loads}\n```\n\nThen:\n\n```sh\ndemo run\n```\n", lacks, lacks)
        assert [b.status for b in steps] == ["skipped", status], loads


@pytest.mark.parametrize(("others", "pip", "status"), [
    ("pipx install tidy", "pip install tidy", "fail"),
    ("pipx install tidy\npipx inject tidy tidy-db", "pip install tidy", "couldn't-verify"),
    ("uv tool install tidy --with tidy-db", "pip install tidy", "couldn't-verify"),
    ("uv tool install tidy --with=tidy-db,tidy-x", "pip install tidy tidy-db", "couldn't-verify"),
    ("pipx install tidy\npipx inject tidy tidy-db", "pip install tidy tidy_db", "fail"),
    ("uv tool install --with 'tidy-db>=2' tidy", "pip install tidy tidy_db", "fail"),
])
def test_a_plugin_that_unrot_left_out_with_its_installer(others: str, pip: str, status: str) -> None:
    md = f"```sh\n{others}\n```\nor\n```sh\n{pip}\n```\n```sh\ntidy db\n```\n"
    steps = prepare_all(parse(md), md)
    assert steps[0].skip_reason
    results = {1: BlockResult(0, "", None, 0.1),
               2: BlockResult(2, "Usage: tidy\nError: No such command 'db'.\n", 1, 0.1)}
    last = report.build("README.md", steps, results, markdown=md, own={"tidy"}).blocks[2]
    assert (last.status, last.waits_for is not None) == (status, status != "fail"), last.detail


@pytest.mark.parametrize(("command", "error", "excused"), [
    ("tidy x", "Error: went wrong", True),
    ("python -c 'import tidy_db'", "ModuleNotFoundError: No module named 'tidy_db'", True),
    ("other x", "Error: tidy-db isn't there", True),
    ("tidy x", "ModuleNotFoundError: No module named 'requests'", False),  # tidy's own
    ("other x", "Error: went wrong", False),
    ("git clone https://github.com/x/y", "fatal: repository 'https://github.com/x/y/' not found", False),
])
def test_a_plugin_that_was_left_out_excuses_only_what_may_lack_it(command: str, error: str,
                                                                          excused: bool) -> None:
    md = ("```sh\npipx install tidy\npipx inject tidy tidy-db\n```\nor\n```sh\npip install tidy\n```\n"
          f"```sh\n{command}\n```\n")
    steps = prepare_all(parse(md), md)
    results = {1: BlockResult(0, "", None, 0.1), 2: BlockResult(1, f"{error}\n", 1, 0.1)}
    last = _strict("README.md", steps, results, markdown=md, own={"tidy"}).blocks[2]
    assert (last.status, last.waits_for) == (("couldn't-verify", 3) if excused else ("fail", None))


@pytest.mark.parametrize(("start", "asks", "status"), [
    ("docker run -p 8000:8000 x/tidy", "curl localhost:8000/health", "couldn't-verify"),
    ("docker run -d -p 9000:8000 x/tidy", "curl localhost:8000/health", "fail"),  # on another port
    ("docker run x/tidy", "curl localhost:8000/health", "fail"),
    ("docker pull x/tidy", "curl localhost:8000/health", "fail"),
])
def test_a_server_that_unrot_left_out_for_an_install(start: str, asks: str, status: str) -> None:
    md = f"# Tidy\n\n## Install\n\n```sh\n{start}\n```\n```sh\npip install tidy\n```\n```sh\n{asks}\n```\n"
    steps = prepare_all(parse(md), md)
    assert (steps[0].skip_reason or "").startswith("alternative to line ")
    refused = "curl: (7) Failed to connect to localhost port 8000 after 0 ms: Couldn't connect to server\n"
    results = {1: BlockResult(0, "", None, 0.1), 2: BlockResult(7, refused, 1, 0.1)}
    last = _strict("README.md", steps, results, markdown=md).blocks[2]
    assert (last.status, last.waits_for) == (status, 6 if status != "fail" else None), last.detail


def test_a_server_that_unrot_left_out_excuses_no_other() -> None:
    docker, pip = "```sh\ndocker run -p 8000:8000 x/tidy\n```\n", "```sh\npip install tidy\n```\n"
    refused = "curl: (7) Failed to connect to localhost port 8000 after 0 ms: Couldn't connect to server\n"
    asks = "```sh\ncurl localhost:8000/health\n```\n"
    fine, crash, no = (BlockResult(0, "", None, 0.1), BlockResult(1, "Error: went wrong\n", 1, 0.1),
                       BlockResult(7, refused, 1, 0.1))
    # The README has another start it, and that one failed.
    md = f"# Tidy\n\n## Install\n\n{docker}{pip}```sh\ntidy serve &\n```\n{asks}"
    steps = prepare_all(parse(md), md)
    last = report.build("README.md", steps, {1: fine, 2: crash, 3: no}, markdown=md).blocks[3]
    assert last.detail == "may depend on line 12 (exit 7 at line 15)"
    # Or it only comes later.
    md = f"# Tidy\n\n## Install\n\n{pip}{asks}{docker}"
    steps = prepare_all(parse(md), md)
    assert (steps[2].skip_reason or "").startswith("alternative to line ")
    assert _strict("README.md", steps, {0: fine, 1: no}, markdown=md).blocks[1].status == "fail"


def test_many_blank_lines_are_fast() -> None:
    with cpu_limit(2):
        assert report._only_sets(" \n" * 100_000 + "$ export A=1\n\n % export B=2")
        assert not report._only_sets(" \n" * 100_000 + "make")


def test_a_server_that_crashed_and_waits_is_judged_by_its_crash() -> None:
    crash = ("INFO: watching\nTraceback (most recent call last):\n"
             '  File "/opt/lib/python3.12/site-packages/demo/app.py", line 3, in <module>\n    import y.z\n'
             "ModuleNotFoundError: No module named 'y'\n")
    md = f"{FIRST}```sh\ndemo serve\n```\n"
    for output, status in ((f"Process SpawnProcess-1:\n{crash[15:]}", "fail"),
                           (crash.replace("INFO: watching", "INFO: on\nProcess SpawnProcess-1:"), "fail"),
                           (crash.replace("INFO: watching", "Process Worker-1:"), "couldn't-verify"),
                           (crash.replace("INFO: watching", "Error: No module named 'y'"), "fail"),
                           (crash.replace("INFO: watching", "It runs. Press Ctrl+C."), "couldn't-verify"),
                           (crash, "couldn't-verify"),  # it may go on without that part
                           (crash[15:], "couldn't-verify"),
                           (crash + "INFO: listening\n", "couldn't-verify"),
                           ("INFO: listening\n", "couldn't-verify")):
        stays = BlockResult(None, output, None, 90.0, timed_out=True)
        assert _judged(md, GOOD, stays).blocks[1].status == status, output


def test_a_library_that_no_longer_takes_what_it_is_given() -> None:
    def crash(names: str) -> report.BlockReport:
        md = f"{FIRST}Create `a.json`:\n\n```json\n{names}\n```\n\n```sh\ndemo go a.json\n```\n"
        out = ("Traceback (most recent call last):\n"
               '  File "/opt/lib/python3.12/site-packages/demo/a.py", line 3, in go\n    Client(proxies=x)\n'
               "TypeError: Client.__init__() got an unexpected keyword argument 'proxies'\n")
        return _judged(md, GOOD, BlockResult(1, out, 1, 0.1)).blocks[-1]
    assert crash("{}").status == "fail"
    assert crash('{"proxies": 1}').status == "couldn't-verify"  # the file may hand it on


@pytest.mark.parametrize(("above", "then", "set_aside"), [
    ("## Install", "pytest", True), ("## Install", "make test", True), ("## Install", "demo x", False),
    ("## Check that it works", "pytest", False), ("## Install", "pytest\ndemo x", False),
])
def test_an_install_that_ends_with_the_projects_tests(above: str, then: str, set_aside: bool) -> None:
    md = (f"# Demo\n\n{above}\n\n```sh\ngit clone https://github.com/x/demo\npip install -e demo\n{then}\n"
          "```\n")
    slow = BlockResult(None, "", None, 600.0, timed_out=True, at_line=3)
    for result in (BlockResult(1, "E  odd\n", 3, 0.1), slow):
        r = _judged(f"{md}\n## Usage\n\n```sh\ndemo run\n```\n", result, GOOD)
        assert r.blocks[0].for_contributors is set_aside
        assert r.verdict == ("pass" if set_aside else "couldn't-verify")
    # It never got to the tests: the install is for users.
    stopped = BlockResult(1, "odd\n", 2, 0.1)
    assert not _judged(md, stopped).blocks[0].for_contributors


def test_a_program_that_stays_behind_an_install() -> None:
    screen = BlockResult(None, "up\n", None, 20.0, timed_out=True, went_on=True, full_screen=True, at_line=2)
    r = _judged("# Demo\n\n```sh\npip install demo\ndemo\n```\n", screen)
    assert (r.verdict, r.blocks[0].reason) == ("works-so-far", "runs until stopped")
    assert not any("only the install" in n for n in report.to_json(r)["notes"])
    first = dataclasses.replace(screen, at_line=1)
    assert _judged("# Demo\n\n```sh\ndemo\n```\n", first).verdict == "couldn't-verify"


def test_what_opens_a_file_keeps_no_other_step_waiting() -> None:
    lacks = BlockResult(127, "bash: line 1: open: command not found\n", 1, 0.1)
    fails = BlockResult(2, "odd\n", 1, 0.1)
    md = "# Demo\n\n```sh\ndemo make && open out/a.html\n```\n\n```sh\ndemo lint --all\n```\n"
    assert _judged(md, lacks, fails).blocks[1].reason == "unclear error"
    other = md.replace("demo make && open out/a.html", "open . && demo make")
    assert _judged(other, lacks, fails).blocks[1].reason == "may depend on an earlier step"


def test_the_help_of_a_program_is_told_as_such() -> None:
    helped = BlockResult(0, "Usage: demo\n", None, 0.1, shown_exit=2, only_helped=True)
    b = _judged("# Demo\n\n```sh\ndemo\n```\n", helped).blocks[0]
    assert (b.status, b.detail) == ("pass", "exit 2, but it only printed its help, as it got no command")


@pytest.mark.parametrize(("md", "verdict"), [
    ("## Demo\n\n```sh\npython tests/demo.py\n```\n", "couldn't-verify"),
    ("## Setup\n\n```sh\nmake sync\n```\n", "couldn't-verify"),
    ("## System check\n\n```sh\nmake check\n```\n", "couldn't-verify"),
    ("## Install\n\n```sh\ngit clone https://github.com/x/demo\ncd demo\npip install build\n"
     "python -m build\n```\n", "couldn't-verify"),
    ("## Install\n\n```sh\n# Installs the latest release from PyPI\nmake install\n```\n", "couldn't-verify"),
    ("## Use\n\nDevelopment, staging and production use the same command:\n\n```sh\nmake up\n```\n",
     "couldn't-verify"),
    ("## Use\n\n```sh\neval \"$(demo init zsh)\" && demo rnu\n```\n", "couldn't-verify"),
])
def test_a_step_for_users_is_not_set_aside(md: str, verdict: str) -> None:
    md = f"# Demo\n\n## Get it\n\n```sh\npip install demo\n```\n\n{md}\n## Usage\n\n```sh\ndemo run\n```\n"
    at = next(s for s in prepare_all(parse(md), md) if s.block.index == 1).script or ""
    odd = BlockResult(1, "odd\n", len(at.strip().split("\n")), 0.1)
    assert _judged(md, GOOD, odd, GOOD).verdict == verdict


def test_the_projects_program_in_a_step_for_contributors() -> None:
    md = ("# Demo\n\n```sh\npip install demo\n{}\n```\n\n## Development\n\n```sh\ncd server\ndemo run\n"
          "```\n")
    odd = BlockResult(1, "odd\n", 1, 0.1)
    for use, verdict in (("demo serve", "pass"), ("echo hi", "couldn't-verify")):
        assert _judged(md.format(use), GOOD, odd).verdict == verdict, use


def test_the_projects_own_name_is_no_placeholder() -> None:
    md = "# My app\n\n```sh\npip install my-app\npython -m my_app\n```\n"
    lacks = BlockResult(1, "/usr/bin/python: No module named my_app\n", 2, 0.1)
    for own in ({"my-app"}, {"demo"}):
        r = report.build("README.md", prepare_all(parse(md), md, own=own), {0: lacks}, markdown=md, own=own)
        assert (r.blocks[0].reason == "placeholder") is (own == {"demo"})


@pytest.mark.parametrize(("script", "ran"), [
    ("git clone https://x.dev/me/demo\ncd demo", "`git clone` and `cd`"), ("export A=1", "`export`"),
    ("mkdir x && cd x\nexport A=1", "`mkdir`, `cd` and `export`"),
    ("git clone https://x.dev/me/demo\n./demo/run.sh", None), ("source x.sh", None), ("make", None)])
def test_a_pass_in_which_nothing_of_the_project_ran(script: str, ran: str | None) -> None:
    md = f"# T\n\n```sh\n{script}\n```\n"
    steps = prepare_all(parse(md), md)
    worked = report.build("README.md", steps, {0: BlockResult(0, "", None, 0.1)}, markdown=md)
    assert report.only_prepared(worked, steps) == (
        [] if ran is None else [f"all that ran is {ran}: whether the project itself works wasn't tried"])
    failed = report.build("README.md", steps, {0: BlockResult(1, "no", 1, 0.1)}, markdown=md)
    assert report.only_prepared(failed, steps) == []
