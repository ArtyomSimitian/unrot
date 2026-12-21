"""report.py without Docker: the JSON shape, from fake results."""

import json
from pathlib import Path

import pytest

from unrot import report
from unrot.cli import EXIT_ERROR, main
from unrot.parser import parse
from unrot.runner import BlockResult
from unrot.select import prepare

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
    r = report.build(Path("README.md"), steps, results)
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
    assert ok == {"index": 0, "start_line": 2, "end_line": 2, "lang": "sh", "info": "sh",
                  "status": "pass", "detail": "0.5s", "skip_reason": None, "line": None,
                  "exit_code": 0, "timed_out": False, "shell_exited": False, "duration": 0.5,
                  "port": None, "output_diff": None, "output_tail": "hi"}
    assert bad["line"] == 6 and bad["exit_code"] == 1
    assert bad["output_tail"] == "boom\n::error::x"  # control characters gone
    assert skipped["skip_reason"] == "not shell (python)" and skipped["output_tail"] is None
    assert later["detail"] == "an earlier block failed" and later["exit_code"] is None
    json.dumps(obj)  # serializable as is


def test_json_text_has_no_line_starting_with_a_workflow_command() -> None:
    # In GitHub Actions stdout is scanned for "::" lines; JSON escapes
    # newlines inside strings, so README text can't start one.
    import io
    from contextlib import redirect_stdout
    buf = io.StringIO()
    with redirect_stdout(buf):
        report.print_json(report.to_json(_report()))
    assert not any(line.lstrip().startswith("::") for line in buf.getvalue().splitlines())
    assert buf.getvalue().isascii()


def test_verdicts() -> None:
    steps = [prepare(b) for b in parse("```python\nx\n```\n")]
    assert report.build("README.md", steps, {}).verdict == "none"
    steps = [prepare(b) for b in parse("```sh\ntrue\n```\n")]
    r = report.build("README.md", steps, {0: BlockResult(0, "", None, 0.1)})
    assert (r.verdict, r.exit_code) == ("pass", 0)


def test_output_tail_is_bounded() -> None:
    steps = [prepare(b) for b in parse("```sh\nyes\n```\n")]
    out = "".join(f"line {i} " + "x" * 300 + "\n" for i in range(1000))
    r = report.build("README.md", steps, {0: BlockResult(1, out, 1, 0.1)})
    tail = report.to_json(r)["blocks"][0]["output_tail"]
    assert len(tail) <= report.JSON_TAIL_CHARS and tail.endswith("x")
    assert "line 999 " in tail and "line 900 " not in tail


def test_error_is_json_too(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["run", "not a repo!", "--json"]) == EXIT_ERROR
    captured = capsys.readouterr()
    obj = json.loads(captured.out)
    assert obj["schema"] == 1 and obj["exit_code"] == EXIT_ERROR
    assert "not a folder" in obj["error"]
    assert "not a folder" in captured.err  # still said on stderr for a human


def test_no_runnable_blocks_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from tests.test_checkout import _make_repo
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```python\nx\n```\n")
    assert main(["run", str(repo), "--json"]) == 0
    obj = json.loads(capsys.readouterr().out)
    assert obj["verdict"] == "none" and obj["target"]["kind"] == "local"
    assert obj["target"]["path"] == str(repo) and len(obj["target"]["sha"]) == 40
    assert [b["status"] for b in obj["blocks"]] == ["skipped"]
