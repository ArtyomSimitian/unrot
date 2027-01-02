"""End-to-end: `unrot run` on a small local repo, in Docker."""

import dataclasses
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from collections.abc import Collection
from dataclasses import replace
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests.test_checkout import _make_repo
from tests.timing import cpu_limit
from unrot import cli, report, runner
from unrot.apps import AppStart
from unrot.checkout import Checkout, CheckoutError, Copy, from_local, top_folder
from unrot.cli import EXIT_ERROR, EXIT_FAIL, EXIT_PASS, _why_late, main
from unrot.image import ImageError
from unrot.node import Repairs
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.refused import Call, Refusal
from unrot.usage import Example, Import, OldRelease, Release, Start, read_starts, start_command
from unrot.retry import UV_PIP
from unrot.runner import BlockResult, SessionError, ShellSession
from unrot.second_look import DEFAULT_LIMIT, AiError
from unrot.shown import ShownFile



def _write(repo, text):
    (repo / "README.md").write_text(text)


@pytest.mark.docker
def test_all_pass(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "# Demo\n\n```console\n$ cat hello.txt\nhello\n```\n\n```python\nprint(1)\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "README.md:4  console  pass" in out
    assert "README.md:9  python   skipped  not shell (python)" in out
    assert "1 pass, 1 skipped" in out


@pytest.mark.docker
def test_stops_at_first_failure_and_points_at_line(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, (
        "```bash\n"            # 1
        "git clone https://github.com/example/demo\n"  # 2  (intercepted)
        "cd demo\n"            # 3
        "export X=1\n"         # 4
        "```\n"                # 5
        "\n"                   # 6
        "```bash\n"            # 7
        "echo $X\n"            # 8
        "ls missing-file\n"    # 9
        "```\n"                # 10
        "\n"
        "```bash\n"            # 12
        "echo never\n"
        "```\n"
    ))
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "README.md:2   bash  pass" in out
    assert "README.md:8   bash  fail         exit 2 at line 9" in out
    assert "README.md:13  bash  not reached  an earlier block failed" in out
    assert "  | 1" in out and "missing-file" in out


def test_bad_target(capsys) -> None:
    assert main(["run", "not a repo!"]) == EXIT_ERROR
    assert "there is no folder 'not a repo!' here" in capsys.readouterr().err


# -- errors are exit 2, never exit 1 (exit 1 means "the README is broken") --

@pytest.mark.parametrize("target", ["./missing-dir", "../typo", "nope/.."])
def test_dot_paths_are_not_github_repos(target, capsys, tmp_path, monkeypatch) -> None:
    # Missing local paths must never be sent to GitHub as owner/repo.
    monkeypatch.chdir(tmp_path)
    assert main(["run", target]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "cloning" not in err


def test_unreadable_target_is_a_user_error(tmp_path, capsys, monkeypatch) -> None:
    # Root ignores file modes, so fake what a chmod 000 folder does.
    def denied(path):
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(cli, "from_local", denied)
    assert main(["run", "--strict", str(tmp_path)]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "can't read" in err and "Permission denied" in err
    assert "internal error" not in err


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root ignores file modes")
def test_chmod_000_parent_is_a_user_error(tmp_path, capsys) -> None:
    locked = tmp_path / "locked"
    (locked / "repo").mkdir(parents=True)
    locked.chmod(0)
    try:
        assert main(["run", "--strict", str(locked / "repo")]) == EXIT_ERROR
    finally:
        locked.chmod(0o755)
    err = capsys.readouterr().err
    assert "can't read" in err and "internal error" not in err


def test_non_utf8_names_reach_the_terminal_safely(tmp_path) -> None:
    # Real streams (strict stdout), and both renderings.
    import json
    import subprocess
    import sys
    from pathlib import Path

    repo = Path(os.fsdecode(os.fsencode(tmp_path) + b"/caf\xe9"))
    try:
        repo.mkdir()
    except OSError:
        pytest.skip("this file system only takes UTF-8 names")
    (repo / os.fsdecode(b"d\xe9mo.md")).write_text("```python\nx\n```\n")
    for flags in ([], ["--json"]):
        r = subprocess.run([sys.executable, "-m", "unrot.cli", "run", repo, "--file",
                            os.fsdecode(b"d\xe9mo.md"), *flags], capture_output=True, check=False)
        assert r.returncode == EXIT_PASS, r.stderr
        assert "d\ufffdmo.md" in (json.loads(r.stdout)["readme"] if flags else r.stdout.decode())
        assert "caf\ufffd" in r.stderr.decode()


def test_where_is_cleaned_before_printing(tmp_path, capsys) -> None:
    # A folder name with a newline and an escape: printed raw, it could
    # start a GitHub Actions "::error::" line or recolor the terminal.
    repo = tmp_path / "x\n::error::pwned\x1b[31m"
    repo.mkdir()
    _write(repo, "# nothing to run\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    err = capsys.readouterr().err
    assert "\x1b" not in err
    assert not any(line.startswith("::") for line in err.splitlines())


def test_file_target(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "# x\n")
    assert main(["run", "--strict", str(repo / "README.md")]) == EXIT_PASS  # what is meant is clear
    (repo / "docs").mkdir()
    (repo / "docs" / "setup.md").write_text("# x\n")
    (repo / "setup.py").write_text("x\n")
    assert main(["run", str(repo / "docs" / "setup.md")]) == EXIT_PASS
    assert "docs/setup.md: 0 of 0 blocks" in capsys.readouterr().err
    for target in ([str(repo / "setup.py")], [str(repo / "README.md"), "--file", "docs/setup.md"]):
        assert main(["run", *target]) == EXIT_ERROR
        assert "is a file; give the project's folder" in capsys.readouterr().err


def test_a_file_of_a_repo_starts_in_its_top_folder(tmp_path, capsys) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "my docs").mkdir()
    _write(tmp_path / "my docs", "```sh\nls setup.py\n```\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    assert main(["plan", str(tmp_path / "my docs" / "README.md")]) == EXIT_PASS
    out, err = capsys.readouterr()
    assert "my docs/README.md:2" in out
    assert "starting in the project's top folder" in err and f"unrot plan '{tmp_path / 'my docs'}'\n" in err
    (tmp_path / "my docs" / "x.md").write_text("x\n")
    assert main(["plan", str(tmp_path / "my docs" / "x.md")]) == EXIT_PASS
    assert f"unrot plan '{tmp_path / 'my docs'}' --file x.md\n" in capsys.readouterr().err


def test_a_readme_in_another_language_only(tmp_path, capsys) -> None:
    (tmp_path / "README.zh.md").write_text("x\n")
    assert main(["plan", str(tmp_path)]) == EXIT_ERROR
    assert "for README.zh.md, add --file README.zh.md" in capsys.readouterr().err


def test_a_linked_readme_as_target_is_not_followed(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (tmp_path / "secret").write_text("x")
    (repo / "README.md").symlink_to(tmp_path / "secret")
    assert main(["run", str(repo / "README.md")]) == EXIT_ERROR
    assert "it links to a file outside it" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["../outside.md", "/etc/hostname"])
def test_file_outside_repo(tmp_path, capsys, name) -> None:
    repo = _make_repo(tmp_path)
    (tmp_path / "outside.md").write_text("# x\n")
    assert main(["run", "--strict", str(repo), "--file", name]) == EXIT_ERROR
    assert "inside the folder you give" in capsys.readouterr().err


def test_non_utf8_readme(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_bytes(b"# caf\xe9\n```sh\necho hi\n```\n")
    assert main(["plan", str(repo)]) == EXIT_PASS
    said = capsys.readouterr()
    assert "not valid UTF-8" in said.err and "README.md:3" in said.out
    (repo / "README.md").write_bytes("# caf\xe9\n".encode("utf-16"))  # nothing would run, and pass
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "not valid UTF-8" in capsys.readouterr().err


def test_a_reader_that_stops_reading_is_no_internal_error(tmp_path) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\necho hi\n```\n" * 3000)
    p = subprocess.Popen([sys.executable, "-m", "unrot.cli", "plan", str(repo)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p.stdout is not None and p.stderr is not None
    p.stdout.readline()
    p.stdout.close()
    err = p.stderr.read().decode()
    p.stderr.close()
    assert p.wait() == EXIT_ERROR and "rror" not in err, err


@pytest.mark.parametrize(("args", "code"), [
    (["run", "nothing-here", "--annotations"], EXIT_ERROR),
    (["run", "--annotations", "--nope"], EXIT_ERROR),
    (["run", "--json", "--nope"], EXIT_ERROR),
    (["run", ".", "--annotations"], EXIT_ERROR),  # a pass, but nobody can read the report
])
@pytest.mark.parametrize("stdout", ["closed", "full", "shut"])
def test_exit_1_is_never_about_stdout(args, code, stdout, tmp_path) -> None:
    (tmp_path / "README.md").write_text("```python\nx\n```\n")
    if stdout == "shut":
        r = subprocess.run(["sh", "-c", '"$@" >&-', "sh", sys.executable, "-m", "unrot.cli", *args],
                           cwd=tmp_path, stderr=subprocess.PIPE, check=False)
        assert r.returncode == (EXIT_PASS if args[1] == "." else code), r.stderr
        return
    if stdout == "full":
        out = os.open("/dev/full", os.O_WRONLY)
    else:
        nobody, out = os.pipe()
        os.close(nobody)
    try:
        r = subprocess.run([sys.executable, "-m", "unrot.cli", *args], cwd=tmp_path, stdout=out,
                           stderr=subprocess.PIPE, check=False)
    finally:
        os.close(out)
    assert r.returncode == code, r.stderr


@pytest.mark.parametrize("target", [".", "nothing-here"])
def test_exit_1_is_never_about_stderr(target, tmp_path) -> None:
    (tmp_path / "README.md").write_text("```python\nx\n```\n")
    with open("/dev/full", "w") as full:
        r = subprocess.run([sys.executable, "-m", "unrot.cli", "run", target], cwd=tmp_path, stderr=full,
                           stdout=subprocess.DEVNULL, check=False)
    assert r.returncode == EXIT_ERROR


@pytest.mark.parametrize("stderr", ["full", "a closed pipe"])
@pytest.mark.parametrize("target", [".", "nothing-here"])
def test_json_comes_also_if_stderr_cannot_be_written(target: str, stderr: str, tmp_path) -> None:
    (tmp_path / "README.md").write_text("```python\nx\n```\n")
    if stderr == "full":
        to = os.open("/dev/full", os.O_WRONLY)
    else:
        read, to = os.pipe()
        os.close(read)
    try:
        r = subprocess.run([sys.executable, "-m", "unrot.cli", "run", "--json", target], cwd=tmp_path,
                           stderr=to, stdout=subprocess.PIPE, check=False)
    finally:
        os.close(to)
    assert r.returncode == EXIT_ERROR and json.loads(r.stdout)["exit_code"] == EXIT_ERROR


def test_an_interrupt_during_the_cleanup_gives_one_json_object(tmp_path, monkeypatch, capsys) -> None:
    class Slow(FakeShell):
        def __exit__(self, *exc) -> None:
            assert capsys.readouterr().out == ""
            raise KeyboardInterrupt
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", Slow)
    FakeShell.results, FakeShell.calls = [OK], []
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\nls\n```\n")
    assert main(["run", "--json", str(repo)]) == EXIT_ERROR
    assert json.loads(capsys.readouterr().out)["error"] == "interrupted"


@pytest.mark.parametrize("error", [
    SessionError("x"), ImageError("x"), CheckoutError("x"), AiError("x"), KeyboardInterrupt()])
def test_what_stops_unrot_is_no_broken_readme(error: BaseException, monkeypatch, tmp_path) -> None:
    def stops(args: object) -> int:
        raise error
    monkeypatch.setattr(cli, "_run", stops)
    assert main(["run", str(tmp_path)]) == EXIT_ERROR


def test_a_clone_is_told_from_a_folder_behind_a_link(tmp_path, monkeypatch, capsys) -> None:
    # A Mac's folder for temporary files is /var/folders/..., and /var is a link.
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to("real")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "link"))

    def clone(url: str, dest: Path, ref: str | None = None) -> Checkout:
        repo = _make_repo(Path(dest).parent, Path(dest).name)
        _write(repo, "```sh\nls\n```\n")
        return Checkout(path=repo.resolve(), name="demo", slug="o/demo", sha="a" * 40)
    monkeypatch.setattr(cli, "clone", clone)
    assert main(["plan", "--json", "o/demo"]) == EXIT_PASS
    target = json.loads(capsys.readouterr().out)["target"]
    assert target["kind"] == "github" and target["path"] is None


def test_a_usage_error_in_a_locale_without_the_character(tmp_path) -> None:
    r = subprocess.run([sys.executable, "-m", "unrot.cli", "run", "caf\xe9", "--annotations"], cwd=tmp_path,
                       capture_output=True, check=False, env={**os.environ, "PYTHONIOENCODING": "ascii"})
    assert r.returncode == EXIT_ERROR and rb"caf\xe9" in r.stdout, r.stderr


@pytest.mark.parametrize(("name", "near"), [
    ("install.md", "INSTALL.md"), ("SETUP.md", "'docs/set up.md'"), ("docs/USAGE.md", "docs/usage.md"),
    ("INSTAL.md", "INSTALL.md"), ("other.md", None),
])
def test_a_wrong_file_gets_the_nearest_one(name, near, tmp_path, capsys) -> None:
    (tmp_path / "docs").mkdir()
    for file in ("INSTALL.md", "docs/usage.md", "docs/set up.md"):
        (tmp_path / file).write_text("x\n")
    name = "set up.md" if name == "SETUP.md" else name
    assert main(["plan", str(tmp_path), "--file", name]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert (f"did you mean --file {near}?" in err) if near else ("did you mean" not in err)


def test_a_locale_without_the_character(tmp_path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "caf\xe9.md").write_text("```sh\necho hi\n```\n")
    r = subprocess.run([sys.executable, "-m", "unrot.cli", "plan", str(repo), "--file", "caf\xe9.md"],
                       capture_output=True, check=False, env={**os.environ, "PYTHONIOENCODING": "ascii"})
    assert r.returncode == EXIT_PASS and rb"caf\xe9.md:2" in r.stdout, r.stderr


def test_a_folder_of_a_repo_is_told_what_its_clone_gets(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "pkg").mkdir()
    for url, noted in ("https://github.com/example/demo", True), ("https://x.org/y", False):
        _write(repo / "pkg", f"```sh\ngit clone {url}\n```\n")
        assert main(["plan", str(repo / "pkg")]) == EXIT_PASS
        assert ("a folder of example/demo" in capsys.readouterr().out) == noted
        assert main(["plan", str(repo / "pkg"), "--json"]) == EXIT_PASS
        assert bool(json.loads(capsys.readouterr().out)["notes"]) == noted


@pytest.mark.parametrize("value", ["0", "-5", "nan", "inf", "soon"])
def test_bad_timeouts(tmp_path, value, capsys) -> None:
    assert main(["run", "--strict", str(tmp_path), "--block-timeout", value]) == EXIT_ERROR
    assert "--block-timeout: give a number of seconds" in capsys.readouterr().err


def test_docker_missing_is_exit_2(tmp_path, capsys, monkeypatch) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```bash\necho hi\n```\n")
    def no_docker(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "docker")
    monkeypatch.setattr(cli, "ensure_image", no_docker)
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "needs Docker" in capsys.readouterr().err


def test_unexpected_error_is_exit_2(tmp_path, capsys, monkeypatch) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```bash\necho hi\n```\n")
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(cli, "ensure_image", boom)
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "internal error: RuntimeError: boom" in capsys.readouterr().err


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="only Linux has it")
def test_a_full_disk_is_no_error_of_unrots(tmp_path, capfd, monkeypatch) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\nls\n```\n")
    with open("/dev/full", "w") as full:
        monkeypatch.setattr("sys.stdout", full)
        assert main(["plan", str(repo)]) == EXIT_ERROR
        monkeypatch.undo()
    said = capfd.readouterr().err
    assert "can't write the output or a temporary file: No space left on device" in said
    assert "internal error" not in said


def test_bom_readme_still_parses(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_bytes("\ufeff```python\nx\n```\n".encode())
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    assert "not shell (python)" in capsys.readouterr().out


def test_empty_and_all_skipped_readmes(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "# Nothing here\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    assert "README.md has no code blocks, so there is nothing to check. " in capsys.readouterr().out
    _write(repo, "```python\nx\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    assert "Nothing was checked" in capsys.readouterr().out


def test_readme_timeout_is_a_failure(capsys) -> None:
    from pathlib import Path
    from unrot.runner import BlockResult
    from unrot.planner import prepare
    steps = [prepare(b) for b in parse("```sh\ntrue\n```\n\n```sh\ntrue\n```\n\n```sh\ntrue\n```\n")]
    results = {0: BlockResult(0, "", None, 1.0)}
    r = report.build(Path("README.md"), steps, results, 1, 60, strict=True)
    report.print_table(r)
    assert r.failed
    out = capsys.readouterr().out
    assert "fail         README timeout: --total-timeout 60s" in out
    assert "not reached" in out


def test_screen_lines_collapse_progress_bars() -> None:
    assert report.screen_lines("10%\r50%\r100%\nerror: boom\n") == ["100%", "error: boom"]
    assert report.screen_lines("") == []
    assert report.screen_lines("a\r\nb\n") == ["a", "b"]


def _steps(md: str):
    from unrot.planner import prepare

    return [prepare(b) for b in parse(md)]


CLONE = "```bash\ngit clone https://github.com/example/demo\ncd demo\n```\n"


@pytest.mark.parametrize(
    ("md", "in_repo"),
    [
        ("# Demo\n## Install\n" + CLONE + "## Usage\n```bash\ndemo\n```\n", False),
        ("# Demo\n## Install\n```bash\npip install demo\n```\n### From source\n" + CLONE, False),
        # audit M15c: a clone only in Contributing keeps the quickstart in the repo
        ("# Demo\n## Usage\n```bash\n./run.sh\n```\n## Contributing\n" + CLONE, True),
        ("## Usage\n```bash\n./run.sh\n```\n## Contributing\n" + CLONE, True),
        ("# Demo\n```bash\nmake\n```\n", True),
        (CLONE, False),
        # audit-2 PR 3: the title is a real "#" heading, never a "##" one
        ('<h1 align="center">Demo</h1>\n\n## Install\n' + CLONE + "## Usage\n```bash\ndemo\n```\n", False),
        ('<h1 align="center">Demo</h1>\n\n## Usage\n```bash\n./run.sh\n```\n## Contributing\n' + CLONE,
         True),
        # several "#" headings are the sections themselves
        ("# Install\n" + CLONE + "# Usage\n```bash\ndemo\n```\n", False),
        ("# Usage\n```bash\n./run.sh\n```\n# Contributing\n" + CLONE, True),
    ],
)
def test_start_dir_rule(md: str, in_repo: bool) -> None:
    assert cli._start_in_repo(_steps(md), "example/demo") is in_repo


# -- pure Python: result parsing and output tails ---------------------------


def test_result_parsing() -> None:
    from unrot.runner import _bash_errors, _result

    path = "/tmp/unrot/block_1_ab.sh"
    script = "a\nb\nx\n"

    def result(rc: str, raw: bytes, text: str = script):
        return _result(rc, text, _bash_errors(path, raw), "", 0)

    assert result("0 ", b"").ok
    assert result("1 ", b"").exit_code == 1  # ends non-zero
    r = result("0 ", f"{path}: line 3: x: command not found\n".encode())
    assert (r.ok, r.failed_line) == (False, 3)
    assert result("0 ", f"{path}: line 3: warning: something\n".encode()).ok
    assert result("0 ", b"/tmp/unrot/block_0_zz.sh: line 9: old noise\n").ok  # another block's
    assert result("0 ", f"+ {path}: line 3: traced\n".encode()).ok  # not at a line start: PS4
    assert result("x y", b"").exit_code == 1  # forged: no crash
    r = result("2 syntax", f"noise: line 99: x\n{path}: line 4: syntax error\n".encode())
    assert (r.exit_code, r.failed_line) == (2, 4)


@pytest.mark.parametrize(("script", "rc", "ok"), [
    ("kill $PID\nwait $PID\n", "143 ", True),
    ('kill -INT "$PID"; wait "$PID" 2>/dev/null\n# Done.\n', "130 ", True),
    ("kill $PID\nwait $PID >/dev/null 2>&1\n", "143 ", True), ("wait $!; demo &>x\n", "143 ", False),
    ("demo &\nwait $!\n", "139 ", False), ("demo &\nwait $!\n", "137 ", False),  # a crash, or out of memory
    ("demo &\nwait $!\n", "1 ", False), ("wait $!; demo\n", "143 ", False),
    ("kill $PID\nwait $PID\n", "143 1", False),  # with `set -e` a reader's shell ends there
])
def test_waiting_for_what_the_readme_ended(script: str, rc: str, ok: bool) -> None:
    assert runner._result(rc, script, [], "", 0).ok is ok


@pytest.mark.parametrize(("script", "line", "ok"), [
    # third audit, item 1 (Artyom's call): errors on lines that handle
    # failure themselves don't fail the block; others do.
    ("cd missing || mkdir missing\n", 1, True),
    ("type x || echo no x\n", 1, True),
    ("if cd missing; then :; fi\n", 1, True),
    ("while read x; do :; done < nope\n", 1, True),
    ("! cd missing\n", 1, True),
    ("cd missing \\\n  || mkdir missing\n", 1, True),  # continued onto the next line
    ("cd missing ||\n  mkdir missing\n", 1, True),
    ("cd missing && make\necho next\n", 1, False),
    ("echo a\nnope\necho b\n", 2, False),
    ("echo a || true\nnope\n", 2, False),  # the || is on another command
    ('echo "a || b"; cd missing\necho c\n', 1, False),  # a || that is text
    ("cd missing  # a || b\necho c\n", 1, False),
    ('x="$(cd missing || echo y)"\necho c\n', 1, True),
    ('x="$(cd missing)" || echo "none"\necho c\n', 1, True),
    ('x="`cd missing`" || x="y"\necho c\n', 1, True),
    ('eval "cd missing || true"\necho c\n', 1, True),
])
def test_handled_errors(script: str, line: int, ok: bool) -> None:
    from unrot.runner import _result
    r = _result("0 ", script, [(line, b"x: No such file or directory")], "", 0)
    assert r.ok is ok


def test_comments_above_the_first_command_are_read_fast() -> None:
    comments = "# Do this by hand\n\n  # or\n\n" * 30
    md = "```sh\nmkdir a\ncd a\n../configure\n```\n"
    step = prepare_all(parse(md), md)[0]
    shell: Any = SimpleNamespace(back_to=lambda began, needs: True)
    with cpu_limit(1):
        assert cli._begins_where(f"{comments}demo x") == []
        assert cli._begins_where(f"{comments}cd web || mkdir web") == []
        assert cli._begins_where(f"{comments}(cd web; make)") == ["web/"]
        for made, script in (("mkdir a", "mkdir -p a"), ("mkdir -p a", "mkdir -p a")):
            step = dataclasses.replace(step, script=f"{comments}{made}\ncd a\n../configure")
            back = cli._back(shell, step, ["/x"], None)
            assert back and back.script == f"{comments}{script}\ncd a\n../configure"


def test_a_long_line_of_settings_is_read_fast() -> None:
    for text in ("; a=xx", ";\ta=x", ";a=" + "x" * 50, " \n"):
        for pattern in (cli._BY_FOLDER, cli._RUNS_ADDED, cli._BUILDS_ALL, cli._AT_ROOT):
            with cpu_limit(1, text):
                assert pattern.search(text * (100_000 // len(text))) is None


def test_a_long_line_of_quotes_is_fast() -> None:
    from unrot.runner import _handled
    for line in ("x " + '"\\' * 100_000, "x '" * 100_000, "x " + '\\"' * 100_000, "# " * 100_000):
        with cpu_limit(3, line[:9]):
            _handled([line], 1)


def test_tail_cuts_on_character_boundaries() -> None:
    from unrot.runner import MAX_OUTPUT, _decode, _tail

    data = b"x" + "é".encode() * MAX_OUTPUT
    out = _tail(data)
    assert out.startswith("[... output truncated ...]\n")
    assert "\ufffd" not in out
    assert _decode(b"\xff") == "\ufffd"
    assert _tail(b"short") == "short"


def test_screen_lines_crlf_only_output_is_no_output() -> None:
    assert report.screen_lines("\r\n\r\n") == []
    assert report.screen_lines("\n\n  \n") == []


def test_escapes_are_stripped_from_output_and_cells(capsys) -> None:
    raw = "\x1b[31mred\x1b[0m \x1b]0;title\x07\x1b]8;;http://x\x1b\\link\x1b]8;;\x1b\\ \x9b2J\x07end"
    assert report.screen_lines(raw) == ["red link end"]
    assert cli._clean("a\nb\r\nc") == "a b c"
    from pathlib import Path
    from unrot.runner import BlockResult
    from unrot.planner import prepare
    md = "<!-- unrot: skip \x1b[2J -->\n```sh\ntrue\n```\n\n```sh\nfalse\n```\n"
    steps = [prepare(b) for b in parse(md)]
    results = {1: BlockResult(1, "boom\x1b]52;c;ZXZpbA==\x07\n", 1, 0.1)}
    report.print_table(report.build(Path("README.md"), steps, results, strict=True))
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "  | boom" in out


# -- finding the README (audit-2 PR 3) ----------------------------------------

def test_readme_link_outside_repo_is_refused(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    secret = tmp_path / "secret.txt"
    secret.write_text("```bash\ntoken\n```\n")
    (repo / "README.md").symlink_to(secret)
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "inside the folder you give" in err and "token" not in err


def test_readme_link_inside_repo_is_fine(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "docs").mkdir()
    (repo / "docs" / "intro.md").write_text("```python\nx\n```\n")
    (repo / "README.md").symlink_to("docs/intro.md")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    assert "not shell (python)" in capsys.readouterr().out


def test_readme_md_wins_over_readme_markdown(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.markdown").write_text("```python\nfrom markdown\n```\n")
    (repo / "readme.md").write_text("```ruby\nfrom md\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    assert "not shell (ruby)" in capsys.readouterr().out


def test_readme_symlink_loop(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").symlink_to("README.md")
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "internal error" not in err


def test_huge_readme_is_refused(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_bytes(b"x" * (cli.MAX_README_BYTES + 1))
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "larger than 5 MiB" in capsys.readouterr().err


def test_unreadable_readme(tmp_path, capsys) -> None:
    import os
    if os.geteuid() == 0:
        pytest.skip("root can read anything")
    repo = _make_repo(tmp_path)
    _write(repo, "# x\n")
    (repo / "README.md").chmod(0)
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "can't read README.md" in capsys.readouterr().err


@pytest.mark.parametrize(("name", "message"), [
    ("", "--file is empty"),
    ("docs", "is a directory"),
    ("nope.md", "--file nope.md: not found"),
])
def test_bad_file_option(tmp_path, capsys, name, message) -> None:
    repo = _make_repo(tmp_path)
    (repo / "docs").mkdir()
    assert main(["run", "--strict", str(repo), "--file", name]) == EXIT_ERROR
    assert message in capsys.readouterr().err


def test_missing_readme_names_the_repo_not_a_temp_path(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "no README.md in example/demo" in capsys.readouterr().err
    (repo / "Readme.rst").write_text("x")
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "no README.md in example/demo (only Readme.rst, which isn't Markdown" in capsys.readouterr().err
    assert main(["run", "--strict", str(repo), "--file", "Readme.rst"]) == EXIT_ERROR
    assert "can only read Markdown" in capsys.readouterr().err
    (repo / "Readme.rst").rename(repo / "README")
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "if README is Markdown, add --file README" in capsys.readouterr().err
    (repo / "README").unlink()
    (repo / "docs").mkdir()
    _write(repo / "docs", "# x\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR
    assert "add --file docs/README.md" in capsys.readouterr().err


def test_the_name_of_a_linked_readme_cannot_either(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "MAX_README_BYTES", 3)
    name = "x\n1 pass\nREADME: pass\n.md"
    (tmp_path / name).write_bytes(b"\xff" * 9)
    (tmp_path / "README.md").symlink_to(name)
    assert main(["plan", str(tmp_path)]) == EXIT_ERROR
    assert main(["plan", str(tmp_path), "--file", "x1 passREADME: pass.md"]) == EXIT_ERROR
    assert "\nREADME: pass" not in capsys.readouterr().err


def test_a_file_name_cannot_fake_a_report(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "README.rst\n\n12 pass\nREADME: pass\n").touch()
    assert main(["plan", str(tmp_path)]) == EXIT_ERROR
    assert "README: pass" not in capsys.readouterr().err


# -- targets (audit-2 PR 3) ---------------------------------------------------

def test_empty_target(capsys) -> None:
    assert main(["run", ""]) == EXIT_ERROR
    assert "no target given" in capsys.readouterr().err


def test_broken_link_target(tmp_path, capsys) -> None:
    (tmp_path / "gone").symlink_to(tmp_path / "nowhere")
    assert main(["run", "--strict", str(tmp_path / "gone")]) == EXIT_ERROR
    assert "broken link" in capsys.readouterr().err


def test_empty_ref_on_local_target(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    assert main(["run", "--strict", str(repo), "--ref", ""]) == EXIT_ERROR
    assert "--ref only works with owner/repo" in capsys.readouterr().err


@pytest.mark.parametrize(("target", "slug"), [
    ("psf/requests", "psf/requests"),
    ("Psf/Requests.git", "Psf/Requests"),  # not requests.git.git; the case is kept
    ("https://github.com/psf/requests?tab=readme-ov-file", "psf/requests"),
    ("psf/requests/", "psf/requests"),
])
def test_owner_repo_targets(target, slug, tmp_path, capsys, monkeypatch) -> None:
    seen = []

    def fake_clone(url, dest, ref):
        seen.append(url)
        raise cli.UnrotError("stop here")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "clone", fake_clone)
    assert main(["run", target]) == EXIT_ERROR
    assert seen == [f"https://github.com/{slug}.git"]


@pytest.mark.parametrize(("args", "ref", "file"), [
    (["https://github.com/Psf/Requests/tree/main"], "main", None),
    (["https://github.com/Psf/Requests/tree/main/?tab=readme-ov-file#install"], "main", None),
    (["github.com/Psf/Requests/blob/v2.0/docs/my%20page.md"], "v2.0", "docs/my page.md"),
    (["https://github.com/Psf/Requests/tree/main", "--ref", "dev"], "dev", None),
    (["https://github.com/Psf/Requests/blob/a/b/docs/x.md", "--ref", "a/b"], "a/b", "docs/x.md"),
    (["www.github.com/Psf/Requests"], None, None),
])
def test_links_from_the_browser(args, ref, file, tmp_path, monkeypatch) -> None:
    seen = []

    def fake_clone(url, dest, ref):
        seen.append((url, ref))
        dest.mkdir()
        return Checkout(path=dest, name="Requests", slug="psf/requests", sha=None)

    def find_readme(root, name, where):
        seen.append(name)
        raise cli.UnrotError("stop here")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "clone", fake_clone)
    monkeypatch.setattr(cli, "_find_readme", find_readme)
    assert main(["plan", *args]) == EXIT_ERROR
    assert seen == [("https://github.com/Psf/Requests.git", ref), file]


@pytest.mark.parametrize(("target", "said"), [
    ("https://github.com/psf/requests/issues/12", "For the repo itself: unrot plan psf/requests\n"),
    ("https://github.com/psf/requests/tree/main/docs", "unrot plan psf/requests --ref main\n"),
    ("psf/requests@v2.0", "unrot plan psf/requests --ref v2.0\n"),
    ("https://github.com/psf", "is an account, not a repo"),
    ("https://gitlab.com/a/b", "can only download from GitHub"),
    ("C:\\proj", "no folder 'C:\\proj' here"),
    ("docs/README.md", "no file or folder 'docs/README.md' here"),
    ("README.md", "no file 'README.md' here"),
    ("a/b/c", "no folder 'a/b/c' here"),
    ("a/b/tree", "no folder 'a/b/tree' here"),
    ("a/b/blob/main/x.md", "For the page on GitHub: unrot plan github.com/a/b/blob/main/x.md\n"),
    ("https://github.com/a/b/tree", "For the repo itself: unrot plan a/b\n"),
    ("~nobody-here/x", "no folder '~nobody-here/x' here"),
    ("demo", "did you mean Demo?"),
])
def test_what_to_type_instead(target, said, tmp_path, capsys, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Demo").mkdir()
    assert main(["plan", target]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert said in err and "cloning" not in err


@pytest.mark.parametrize(("command", "stderr", "said"), [
    ("clone", "fatal: could not read Username for 'https://github.com': terminal prompts disabled",
     "there is no folder 'psf/requestz' here, and no public repo github.com/psf/requestz."),
    ("clone", "fatal: unable to access 'x': Could not resolve host: github.com", "can't reach github.com"),
    ("clone", "fatal: early EOF", "could not clone psf/requestz: fatal: early EOF"),
    ("checkout", "fatal: invalid reference: nope", "psf/requestz has no branch, tag or commit 'nope'\n"),
])
def test_why_a_clone_failed(command, stderr, said, tmp_path, capsys, monkeypatch) -> None:
    def fake_clone(url, dest, ref):
        raise subprocess.CalledProcessError(128, ["git", command], stderr=stderr)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "clone", fake_clone)
    assert main(["plan", "psf/requestz", "--ref", "nope"]) == EXIT_ERROR
    assert said in capsys.readouterr().err


@pytest.mark.parametrize("target", ["psf/requests\n", "psf/req uests", "a/b/c"])
def test_bad_owner_repo_targets(target, tmp_path, capsys, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["run", target]) == EXIT_ERROR
    assert "cloning" not in capsys.readouterr().err


def test_a_worktree_is_a_target_unless_its_repo_does_not_know_it(tmp_path, capsys) -> None:
    repo, tree = _make_repo(tmp_path), tmp_path / "wt"
    _write(repo, "```python\nx\n```\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@x.invalid", "commit",
                    "-qm", "x"], check=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(tree)], check=True,
                   capture_output=True)
    assert main(["plan", str(tree)]) == main(["run", str(tree)]) == EXIT_PASS
    # A stranger's zip can have a .git file that names any repo on this machine.
    zipped = tmp_path / "zip"
    zipped.mkdir()
    _write(zipped, "```sh\nls\n```\n")
    for names in (repo / ".git", repo / ".git" / "worktrees" / "wt"):
        (zipped / ".git").write_text(f"gitdir: {names}\n")
        capsys.readouterr()
        assert main(["plan", str(zipped)]) == EXIT_PASS
        assert main(["run", str(zipped)]) == EXIT_ERROR
        err = capsys.readouterr().err
        assert "it may be another project's" in err and "git worktree repair" in err


def test_a_file_of_a_project_that_was_unpacked_in_a_repo(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    for folder in ("zip", "zip/docs", "docs"):
        (repo / folder).mkdir()
    _write(repo / "zip", "```sh\ncat ../hello.txt\n```\n")
    for file in ("zip/docs/setup.md", "docs/setup.md"):
        (repo / file).write_text("```sh\nls\n```\n")
    for file, starts in (("zip/README.md", "zip"), ("zip/docs/setup.md", "zip"), ("docs/setup.md", "")):
        assert main(["plan", str(repo / file), "--json"]) == EXIT_PASS
        out, err = capsys.readouterr()
        assert json.loads(out)["target"]["path"] == str(repo / starts)
        assert ("so the repo around it is left out" in err) is bool(starts)
    (repo / "zip" / "README.md").rename(repo / "zip" / "README.rst")  # one that unrot can't test
    assert main(["plan", str(repo / "zip/docs/setup.md"), "--json"]) == EXIT_PASS
    assert json.loads(capsys.readouterr().out)["target"]["path"] == str(repo / "zip")
    (repo / "zip" / "README.rst").rename(repo / "zip" / "README.md")
    # Laid out as a bare repo, it can say that its files are those of the repo around it.
    subprocess.run(["git", "init", "-q", "--bare", str(repo / "zip")], check=True)
    for name, value in (("core.bare", "false"), ("core.worktree", "../")):
        subprocess.run(["git", "config", "-f", str(repo / "zip" / "config"), name, value], check=True)
    assert top_folder(repo / "zip") == repo
    assert main(["plan", str(repo / "zip" / "README.md"), "--json"]) == EXIT_PASS
    assert json.loads(capsys.readouterr().out)["target"]["path"] == str(repo / "zip")


def test_the_top_of_a_home_in_git_is_no_place_to_start(tmp_path, monkeypatch, capsys) -> None:
    home = _make_repo(tmp_path, "home")
    (home / "proj").mkdir()
    _write(home / "proj", "```python\nx\n```\n")
    subprocess.run(["git", "-C", str(home), "add", "."], check=True)
    assert main(["run", str(home / "proj" / "README.md")]) == EXIT_PASS
    assert "starting in the project's top folder" in capsys.readouterr().err
    monkeypatch.setenv("HOME", str(home))
    assert main(["run", str(home / "proj" / "README.md")]) == EXIT_PASS
    err = capsys.readouterr().err
    assert "top folder" not in err and f"{home / 'proj'}, README.md: 0 of 1" in err
    (home / "proj" / "README.md").rename(home / "proj" / "setup.md")
    assert main(["plan", str(home / "proj" / "setup.md")]) == EXIT_PASS
    assert f"{home / 'proj'}, setup.md: 0 of 1" in capsys.readouterr().err


def test_missing_git_is_not_blamed_on_docker(tmp_path, capsys, monkeypatch) -> None:
    def no_git(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "git")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "clone", no_git)
    assert main(["run", "psf/requests"]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "needs git, which isn't installed" in err and "Docker" not in err


def test_missing_git_is_not_blamed_on_the_folder(tmp_path, capsys, monkeypatch) -> None:
    _write(tmp_path, "# x\n")
    monkeypatch.setenv("PATH", str(tmp_path))
    assert main(["plan", str(tmp_path)]) == EXIT_ERROR
    assert "needs git, which isn't installed" in capsys.readouterr().err


def test_signal_handlers_are_restored(monkeypatch) -> None:
    # Started in the background by a shell, pytest itself has SIGINT ignored.
    mine = [signal.signal(s, signal.SIG_DFL) for s in cli._STOP_SIGNALS]
    before = [signal.getsignal(s) for s in cli._STOP_SIGNALS]
    during: list[object] = []

    def run(args) -> int:
        during.extend(signal.getsignal(s) for s in cli._STOP_SIGNALS)
        return 0
    monkeypatch.setattr(cli, "_run", run)
    try:
        main(["run", "x"])
        after = [signal.getsignal(s) for s in cli._STOP_SIGNALS]
    finally:
        for s, handler in zip(cli._STOP_SIGNALS, mine, strict=True):
            signal.signal(s, handler)
    assert during == [cli._interrupt] * 3
    assert after == before


def test_nohup_is_left_alone(monkeypatch) -> None:
    before = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        monkeypatch.setattr(cli, "_run", lambda args: int(signal.getsignal(signal.SIGHUP) != signal.SIG_IGN))
        assert main(["run", "x"]) == 0
    finally:
        signal.signal(signal.SIGHUP, before)


@pytest.mark.parametrize("first", ["SIGINT", "SIGTERM", "SIGHUP"])
def test_a_second_signal_is_ignored_during_cleanup(first: str) -> None:
    before = {s: signal.getsignal(s) for s in cli._STOP_SIGNALS}
    try:
        with pytest.raises(KeyboardInterrupt):
            cli._interrupt(getattr(signal, first), None)
        assert {signal.getsignal(s) for s in cli._STOP_SIGNALS} == {signal.SIG_IGN}
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


# -- third audit: PR 3 ---------------------------------------------------------


def test_workflow_commands_in_error_output_are_quoted() -> None:
    assert cli._clean("fatal: x\n::error::pwned\n  ::set-env name=A::b", one_line=False) == (
        "fatal: x\n> ::error::pwned\n>   ::set-env name=A::b")


def test_end_of_block_points_at_the_last_command_not_shown_output(capsys) -> None:
    from pathlib import Path

    from unrot.runner import BlockResult
    from unrot.planner import prepare
    steps = [prepare(b) for b in parse("```console\n$ false\nshown output\nmore\n```\n")]
    results = {0: BlockResult(1, "", None, 0.1)}
    report.print_table(report.build(Path("README.md"), steps, results, strict=True))
    assert "at the end of the block (line 2)" in capsys.readouterr().out


@pytest.mark.parametrize(("info", "shown"), [("{.bash}", "bash"), ("{#setup .sh}", "sh"),
                                              ("rust,no_run", "rust"), ("bash{1,3}", "bash")])
def test_lang_column_shows_the_language(info, shown, capsys) -> None:
    from pathlib import Path

    from unrot.planner import prepare
    steps = [prepare(b) for b in parse(f"```{info}\nx\n```\n")]
    report.print_table(report.build(Path("README.md"), steps, {}, strict=True))
    row = capsys.readouterr().out.splitlines()[1]
    assert row.split()[1] == shown


def test_skipped_blocks_under_other_h1s_do_not_change_the_title() -> None:
    md = ("# Demo\n## Usage\n```bash\n./run.sh\n```\n## Contributing\n" + CLONE
          + "# License\n```text\nMIT\n```\n")
    assert cli._start_in_repo(_steps(md), "example/demo") is True


@pytest.mark.docker
def test_tiny_budget_is_a_block_timeout_not_an_error(base_image) -> None:
    # third audit, item 10: a few milliseconds of README time left used to
    # end the run with exit 2 and no table.
    from unrot.runner import ShellSession
    with ShellSession(base_image) as s:
        r = s.run("sleep 5\n", timeout=0.001)
    assert r.timed_out and not r.ok


# -- week 2: --json --------------------------------------------------------------


@pytest.mark.docker
def test_json_matches_the_table(tmp_path, base_image, capsys) -> None:
    import json

    repo = _make_repo(tmp_path)
    _write(repo, "```bash\necho hi\n```\n\n```bash\nls missing-file\n```\n\n```python\nx\n```\n\n"
                 "```bash\necho never\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    table = capsys.readouterr().out
    assert main(["run", "--strict", str(repo), "--image", base_image, "--json"]) == EXIT_FAIL
    captured = capsys.readouterr()
    obj = json.loads(captured.out)  # stdout is the JSON object and nothing else
    assert "unrot: running" in captured.err  # progress stays on stderr
    rows = [line.split("  ") for line in table.splitlines()[1:5]]
    statuses = [b["status"] for b in obj["blocks"]]
    assert statuses == ["pass", "fail", "skipped", "not reached"]
    for row, status in zip(rows, statuses, strict=True):
        assert status in row
    assert (obj["verdict"], obj["exit_code"]) == ("fail", EXIT_FAIL)
    fail = obj["blocks"][1]
    assert fail["line"] == 6 and fail["exit_code"] == 2 and "missing-file" in fail["output_tail"]
    assert obj["blocks"][0]["output_tail"] == "hi"


@pytest.mark.docker
def test_dev_server_runs_in_the_background(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, (
        "Start the server:\n\n"
        "```console\n$ python3 -m http.server 8130\nServing HTTP on 0.0.0.0 port 8130 ...\n```\n\n"  # 3
        "Then, in another terminal:\n\n"
        "```bash\ncurl -s localhost:8130/hello.txt\n```\n"  # 10
    ))
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "README.md:4   console  pass    server listening on port 8130" in out
    assert "README.md:11  bash     pass" in out


@pytest.mark.docker
def test_missing_dev_server_is_a_missing_tool(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```bash\necho setup\nuvicorn app:app \\\n  --port 8132  # http://localhost:8132/?a=1&b=2\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    out = capsys.readouterr().out
    assert ("assumes a tool the README doesn't install: uvicorn "
            "(server exited with 127 before listening (line 3))") in out, out


@pytest.mark.docker
def test_dev_server_that_crashes_fails(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```bash\necho setup\npython3 -m http.server not-a-port\n```\n\n```bash\necho never\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "server exited with 2 before listening (line 3)" in out  # argparse usage error
    assert "not reached" in out
    assert "server log (/tmp/unrot-bg/1.log)" in out


# -- week 2: verdict reasons -------------------------------------------------


@pytest.mark.docker
def test_ssh_clone_is_couldnt_verify(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, (
        "```bash\n"                                   # 1
        "echo start\n"                                # 2
        "git clone git@github.com:example/x.git\n"   # 3
        "```\n"                                       # 4
        "\n"
        "```bash\n"                                   # 6
        "echo works without it\n"
        "```\n"
        "\n"
        "```bash\n"                                   # 10
        "cd x\n"
        "```\n"
        "\n"
        "```bash\n"                                   # 14
        "echo goes on\n"
        "```\n"
    ))
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "README.md:2   bash  couldn't-verify  needs an SSH key (exit 128 at line 3)" in out
    assert "README.md:7   bash  pass" in out
    assert "README.md:11  bash  couldn't-verify  may depend on line 3 (exit 1 at line 11)" in out
    assert "README.md:15  bash  pass" in out
    assert "2 pass, 2 couldn't-verify" in out
    assert "README: couldn't-verify" in out
    assert "Nothing was checked" not in out


@pytest.mark.docker
def test_missing_tool_is_named(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "# Demo\n\n```bash\necho hi\nuv sync\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    out = capsys.readouterr().out
    assert ("README.md:4  bash  fail    assumes a tool the README doesn't install: uv "
            "(exit 127 at line 5)") in out
    assert "README: probably broken" in out


@pytest.mark.docker
def test_the_run_goes_on_after_a_tool_that_is_a_download(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "[Get it](https://github.com/o/nope-t/releases/latest/download/nope-t)\n\n"
                 "```bash\nnope-t -U\n```\n\n```bash\necho hi\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "install by download: nope-t (exit 127 at line 4)" in out
    assert "1 pass" in out and "README: couldn't-verify" in out


@pytest.mark.docker
def test_the_commands_of_an_ordinary_ubuntu_are_there(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    tools = "add-apt-repository wget gpg lsb_release file rsync less nano vi ps killall lsof bc zip ping nc"
    _write(repo, f"```bash\nfor t in {tools}; do command -v $t || exit 1; done\n"
                 "sudo add-apt-repository --help\n"
                 "[ $(command -v python3) = /usr/local/bin/python3 ] || "
                 "[ $(command -v python3) = /opt/python/current/bin/python3 ]\n"
                 "sudo python3 -m pip --version\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_PASS, capsys.readouterr().out


@pytest.mark.docker
@pytest.mark.network
def test_opencv_finds_the_libraries_of_a_desktop(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```bash\npip install opencv-python==4.12.0.88\npython -c 'import cv2'\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_PASS, capsys.readouterr().out


@pytest.mark.docker
def test_installed_but_missing_tool_is_a_plain_failure(tmp_path, base_image, capsys) -> None:
    # The README does install uv (here a stand-in that installs nothing);
    # the failure is then the README's install step, not an assumption.
    repo = _make_repo(tmp_path)
    _write(repo, "Install uv with `pip install uv`.\n\n## Run\n\n```bash\nuv sync\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "README.md:6  bash  fail    exit 127 at line 6" in out
    assert "assumes a tool" not in out


@pytest.mark.docker
def test_ssh_clone_that_fails_before_ssh_is_a_failure(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```bash\ncd missing && git clone git@github.com:example/x.git\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    assert "couldn't-verify" not in capsys.readouterr().out


@pytest.mark.docker
def test_missing_tool_under_sudo_and_in_a_script(tmp_path, base_image, capsys) -> None:
    for script, tool in (("sudo nope-a x", "nope-a"), ("sh -c nope-b", "nope-b"),
                         ("printf '#!/usr/bin/env nope-c\\n' > t; chmod +x t; ./t", "nope-c")):
        (tmp_path / tool).mkdir()
        repo = _make_repo(tmp_path / tool)
        _write(repo, f"```bash\n{script}\n```\n")
        assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
        assert f"assumes a tool the README doesn't install: {tool} (exit" in capsys.readouterr().out


@pytest.mark.docker
@pytest.mark.network
def test_apt_install_without_an_update_works(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```sh\nsudo apt install hello\n```\n\n```sh\nhello\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_PASS
    captured = capsys.readouterr()
    assert "2 pass" in captured.out
    assert "Note: no `apt update` before the `apt install` on line 2" in captured.out
    assert "running apt update first" in captured.err


def test_a_failed_apt_update_is_not_the_readmes_fault(tmp_path, monkeypatch, capsys) -> None:
    class Shell:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> None:
            pass

        def update_apt(self) -> None:
            raise SessionError("docker exec failed (exit 100)")

    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", Shell)
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```sh\nsudo apt install hello\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_ERROR


# -- week 3 audit ---------------------------------------------------------------


class FakeShell:
    """A session that gives each block the next of `results`."""

    results: list[BlockResult] = []
    calls: list[tuple[object, ...]] = []
    limits: list[tuple[float, float | None]] = []
    imported: Import | None = None
    metadata_open: str | None = None
    newest = False
    starts: list[Start] = []
    registries = ""  # what they say
    container_id: str | None = "x"
    old: OldRelease | None = None
    asked: list[str] = []
    misfits = ""
    misfit_limits: list[float] = []
    answers: list[BlockResult] = []
    absent: set[str] = set()
    stops = False
    commands: tuple[str, ...] = ()
    copy = Copy()
    at = "/home/ubuntu/demo"
    startup: set[str] = set()  # the tools that a new terminal has
    around: set[str] = set()  # what is where an earlier step began, and not where the shell is

    def __init__(self, *args, **kwargs) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        pass

    def close(self) -> None:
        self.calls.append(("close",))

    def update_apt(self) -> None:
        self.calls.append(("update_apt",))

    def script_of(self, text: str, at: int | None) -> str:
        return ""

    def look(self, command: str, timeout: float = 30) -> str:
        return ""

    def answer(self, text: str, failed_line: int, timeout: float,
               asked: Collection[str] = ()) -> BlockResult | None:
        self.calls.append(("answer", failed_line))
        return self.answers.pop(0) if self.answers else None

    def leave_repo(self, name: str) -> None:
        self.calls.append(("leave_repo", name))

    def enter_clone(self, name: str, needs: list[str], within: str = "") -> None:
        self.calls.append(("enter_clone", name, *needs))

    def leave_for(self, name: str, needs: list[str], up: int = 1) -> None:
        self.calls.append(("leave_for", name, *needs, *["up"] * (up - 1)))

    def folder(self) -> str:
        return self.at

    def back_to(self, folders: list[str], needs: list[str], anyway: bool = False) -> bool:
        if not folders or not (anyway or self.around & set(needs)):
            return False
        self.calls.append(("back_to", *folders, *needs))
        return True

    def begin_step(self) -> None: ...

    def open_terminal_for(self, tool: str) -> str | None:
        return ".bashrc" if tool in self.startup else None

    def open_terminal(self) -> None:
        self.calls.append(("open_terminal",))

    in_venv: set[str] = set()  # the programs in uv's `.venv`

    def enter_venv_with(self, program: str = "", module: str = "") -> bool:
        return (program or module) in self.in_venv

    def make_venv(self) -> bool:
        return True

    def leave_venv(self) -> None: ...

    def enter_project(self) -> None:
        self.calls.append(("enter_project",))

    def enter_project_of(self, tool: str) -> None:
        self.calls.append(("enter_project_of", tool))

    def step_aside(self, back: bool = False) -> None:
        self.calls.append(("step_aside",))

    def leave_project(self) -> None:
        self.calls.append(("leave_project",))

    def make_project(self, for_python: bool) -> None:
        self.calls.append(("make_project", for_python))

    def leave_project_for(self, needs: list[str], anyway: bool) -> None:
        self.calls.append(("leave_project_for", tuple(needs), anyway))

    def pick_project(self, uses: list[str], needs: list[str]) -> None:
        self.calls.append(("pick_project", tuple(uses), tuple(needs)))

    def reach(self, tool: str) -> bool:
        return False

    def write_files(self, files: tuple[ShownFile, ...], outside: bool, needs: list[str]) -> None:
        self.calls.append(("write_files", {f.name: f.text for f in files}, outside))

    def leave_files(self, needs: list[str], anyway: bool) -> None:
        self.calls.append(("leave_files", *needs))

    def stop_server_on(self, told: str) -> bool:
        self.calls.append(("stop_server_on",))
        return self.stops

    def run(self, text: str, timeout: float, install_timeout: float | None) -> BlockResult:
        self.calls.append(("run", text))
        self.limits.append((timeout, install_timeout))
        return self.results.pop(0)

    def try_import(self, names: set[str]) -> Import | None:
        return self.imported

    def ask_registries(self, questions: list[str]) -> str:
        self.calls.append(("ask_registries", *questions))
        return self.registries

    def try_start(self, names: set[str], programs: list[str], modules: dict[str, int], timeout: float,
                  package: str = "", app: AppStart | None = None) -> list[Start]:
        name = (app.program or app.module,) if app else ()
        self.calls.append(("try_start", *programs, *modules, *[package] * (package != ""), *name))
        return self.starts

    def old_release(self, name: str) -> OldRelease | None:
        self.asked.append(name)
        return self.old

    def is_newest(self, name: str) -> bool:
        return self.newest

    def check_examples(self, names: set[str], examples: list[Example], timeout: float) -> str:
        self.misfit_limits.append(timeout)
        self.calls.append(("check_examples", sorted(names), [x.line for x in examples]))
        return self.misfits

    def lacks(self, names: Collection[str]) -> set[str]:
        return self.absent & set(names)

    def refusals(self, asked: list[Call], timeout: float) -> list[Refusal]:
        self.calls.append(("refusals", *(c.line for c in asked)))
        return [Refusal(c, "command", c.args[0], "go") for c in asked if c.args[:1] == ("gone",)]

    def commands_of(self, names: set[str], in_folder: bool = False) -> tuple[str, ...]:
        return self.commands

    def copy_branch(self) -> str:
        return "main"

    def copy_state(self) -> Copy:
        self.calls.append(("copy_state",))
        return self.copy

    def packages_of(self, names: set[str]) -> tuple[str, ...]:
        return ()

    def conda_python(self) -> int | None:
        return None

    def run_server(self, text: str, server_line: int, timeout: float, guessed: bool,
                   install_timeout: float | None, detached: bool, may_end: bool) -> BlockResult:
        self.calls.append(("run_server", text, server_line, guessed, *(["detached"] * detached),
                           *(["may end"] * may_end)))
        self.limits.append((timeout, install_timeout))
        return self.results.pop(0)


@pytest.fixture
def fake_run(tmp_path, monkeypatch, capsys):
    """Run a README on a FakeShell: (exit code, the JSON's blocks, the calls)."""
    def run(readme: str, *results: BlockResult, change=lambda step: step, strict=True):
        monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
        monkeypatch.setattr(cli, "ShellSession", FakeShell)
        monkeypatch.setattr(cli, "prepare_all", lambda *args: [change(s) for s in prepare_all(*args)])
        FakeShell.results, FakeShell.calls = list(results), []
        repo = tmp_path / "demo"
        if not repo.exists():
            repo = _make_repo(tmp_path)
        _write(repo, readme)
        code = main(["run", *(["--strict"] if strict else []), str(repo), "--json"])
        return code, json.loads(capsys.readouterr().out)["blocks"], FakeShell.calls
    return run


OK = BlockResult(0, "fine\n", None, 0.1)


@pytest.mark.parametrize(("lang", "before", "counts"), [
    ("bash", "", True), ("", "", True), ("sh", "", False), ("bash", "set +H\n", False)])
@pytest.mark.parametrize("strict", [False, True])
def test_a_command_that_only_a_script_can_run(tmp_path, monkeypatch, capsys, lang: str, before: str,
                                              counts: bool, strict: bool) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    FakeShell.results, FakeShell.calls = [OK, OK], []
    repo = _make_repo(tmp_path)
    _write(repo, f"```{lang}\n{before}echo \"#!/bin/bash\" > run.sh\n```\n\n```bash\nbash run.sh\n```\n")
    assert main(["run", str(repo), "--json", *["--strict"] * strict]) == int(counts and strict)
    told = json.loads(capsys.readouterr().out)
    assert any("line 2 has `!/bin/bash` in double quotes" in note for note in told["notes"]) is counts
    # The next step runs all the same.
    assert [b["status"] for b in told["blocks"]] == ["fail" if counts and strict else "pass", "pass"]
    if counts and strict:
        assert told["blocks"][0]["line"] == 2
        assert told["blocks"][0]["output_tail"].endswith("bash: !/bin/bash: event not found")


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("shown", [False, True])
def test_a_manual_page_that_the_container_lacks(tmp_path, monkeypatch, capsys, shown: bool,
                                                strict: bool) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    said = "This system has been minimized by removing packages and content that are"
    FakeShell.results, FakeShell.calls = [BlockResult(0, f"{said}\nnot required on x.\n", None, 0.1), OK], []
    repo = _make_repo(tmp_path)
    _write(repo, "```console\n$ man demo\n" + "DEMO(1)\n" * shown + "```\n\n```bash\nls\n```\n")
    assert main(["run", str(repo), "--json", *["--strict"] * strict]) == EXIT_PASS
    told = json.loads(capsys.readouterr().out)
    assert [b["status"] for b in told["blocks"]] == ["couldn't-verify", "pass"]
    assert told["blocks"][0]["bad_line"] == said
    assert "has no manual pages" in told["blocks"][0]["detail"]
    assert any("has no manual pages" in note for note in told["notes"])


@pytest.mark.parametrize(("command", "above", "status"), [
    ("man demo", "3", "couldn't-verify"), ("man demo", "4", "fail"), ("git help demo", "4", "fail"),
    ("./docs.sh", "4", "couldn't-verify")])
def test_what_is_shown_above_a_manual_page_is_compared(tmp_path, monkeypatch, capsys, command: str,
                                                       above: str, status: str) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    said = "3\nThis system has been minimized by removing packages and content that are\n"
    FakeShell.results, FakeShell.calls = [BlockResult(0, said, None, 0.1)], []
    repo = _make_repo(tmp_path)
    _write(repo, f"```console\n$ demo 1 2\n{above}\n$ {command}\nDEMO(1)\n$ ls\nx\n```\n")
    assert main(["run", str(repo), "--json", "--strict"]) == int(status == "fail")
    [block] = json.loads(capsys.readouterr().out)["blocks"]
    assert block["status"] == status and (status != "fail" or block["line"] == 3)


@pytest.mark.parametrize("strict", [False, True])
def test_words_of_an_earlier_command(tmp_path, monkeypatch, capsys, strict: bool) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    FakeShell.results, FakeShell.calls = [OK], []
    repo = _make_repo(tmp_path)
    _write(repo, '```bash\necho "!*.md" >>.gitignore\n```\n')
    assert main(["run", str(repo), "--json", *["--strict"] * strict]) == int(strict)
    out = capsys.readouterr().out
    assert "puts in words of it" in out and "event not found" not in out


@pytest.mark.parametrize("flags, block, install", [
    ((), 600, 1800),
    (("--total-timeout", "900"), 600, 900),
    (("--total-timeout", "60"), 60, 60),
    (("--block-timeout", "600"), 600, None),  # whoever sets it means it, also if it's the default
    (("--block-timeout", "5", "--total-timeout", "60"), 5, None),
])
def test_only_the_default_limit_of_a_block_waits_for_installs(
        tmp_path, monkeypatch, flags, block, install) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    FakeShell.results, FakeShell.calls, FakeShell.limits = [OK, dataclasses.replace(OK, port=8000)], [], []
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\npip install demo\n```\n\n```sh\npython -m http.server\n```\n")
    assert main(["run", str(repo), *flags]) == EXIT_PASS
    assert [c[0] for c in FakeShell.calls if c[0] in ("run", "run_server")] == ["run", "run_server"]
    for timeout, install_timeout in FakeShell.limits:
        assert timeout == pytest.approx(block, abs=5)
        assert install_timeout == (install if install is None else pytest.approx(install, abs=5))


def test_run_goes_on_after_a_block_that_needs_a_key(fake_run) -> None:
    md = "```sh\ndemo ask\n```\n\n```sh\ndemo version\n```\n"
    no_key = BlockResult(1, "Error: OPENAI_API_KEY is not set\n", 1, 0.1)
    code, blocks, _ = fake_run(md, no_key, OK)
    assert (code, [b["status"] for b in blocks]) == (EXIT_PASS, ["couldn't-verify", "pass"])
    # Not if an earlier line of the block went wrong too.
    code, blocks, _ = fake_run(md.replace("demo ask", "cd x && ls\ndemo ask"),
                               dataclasses.replace(no_key, failed_line=2, earlier_error=1), OK)
    assert (code, [b["status"] for b in blocks]) == (EXIT_FAIL, ["fail", "not reached"])


def test_run_goes_on_after_a_failure_that_the_readme_shows(fake_run) -> None:
    md = ("```console\n$ demo a\ncurl: (22) The requested URL returned error: 404\n$ demo b\nfine\n```\n\n"
          "```sh\ndemo c\n```\n")
    fails = BlockResult(22, "curl: (22) The requested URL returned error: 404\n", 1, 0.1)
    for strict in (True, False):
        code, blocks, _ = fake_run(md.replace("demo a", "curl -f x.dev"), fails, OK, OK, strict=strict)
        assert (code, [b["status"] for b in blocks]) == (EXIT_PASS, ["pass", "pass"])
        assert (blocks[0]["detail"], blocks[0]["exit_code"]) == ("exit 22, as the README shows", 22)
        assert [blocks[0][k] for k in ("reason", "line", "evidence", "bad_line")] == [None] * 4
        assert blocks[0]["output_tail"] == fails.output + "fine"
    # What it shows for the next command still counts, and so does an error that it doesn't show.
    code, blocks, _ = fake_run(md, fails, BlockResult(0, "other\n", None, 0.1), OK)
    assert (code, blocks[0]["detail"]) == (EXIT_FAIL, "output differs at line 5")
    other = BlockResult(0, "curl: (22) The requested URL returned error: 500\nfine\n", None, 0.1)
    code, blocks, _ = fake_run(md.replace("demo b", "curl -f x.dev/b; demo b"), fails, other, OK)
    assert (blocks[0]["reason"], blocks[0]["bad_line"][-3:]) == ("printed an error", "500")


def test_output_shown_past_the_stop_is_not_compared(fake_run) -> None:
    md = "```console\n$ demo a\nfine\n$ demo b <your-file>\nnever printed\n```\n"
    code, [block], calls = fake_run(md, OK, change=lambda s: dataclasses.replace(
        s, expected=((3, "fine"), (5, "never printed"))))
    assert calls == [("run", "demo a\n")]
    assert (code, block["status"], block["line"]) == (EXIT_PASS, "couldn't-verify", 4)


@pytest.mark.parametrize(("flags", "code", "statuses"), [
    ([], EXIT_PASS, ["couldn't-verify", "pass"]), (["--strict"], EXIT_FAIL, ["fail", "not reached"])])
def test_strict(tmp_path, monkeypatch, capsys, flags: list[str], code: int, statuses: list[str]) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    FakeShell.results = [BlockResult(1, "boom\n", 1, 0.1), OK]
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\ndemo ask\n```\n\n```sh\ndemo version\n```\n")
    assert main(["run", str(repo), "--json", *flags]) == code
    assert [b["status"] for b in json.loads(capsys.readouterr().out)["blocks"]] == statuses


def test_a_server_found_when_time_is_up_ends_the_run_without_a_failure(fake_run) -> None:
    code, [block, after], calls = fake_run(
        "```sh\npython3 -m demo\n```\n\n```sh\necho hi\n```\n",
        BlockResult(None, "Running on http://127.0.0.1:7860", None, 600.0, timed_out=True, port=7860), OK)
    assert (code, block["status"], block["reason"], block["port"]) == (
        EXIT_PASS, "couldn't-verify", "still serving", 7860)
    assert block["detail"] == "still serving on port 7860 after 600s" and block["timed_out"]
    assert after["status"] == "not reached" and len(calls) == 1
    # With a new shell for them, the next blocks run.
    _, [block, after], _ = fake_run(
        "```sh\npython3 -m demo\n```\n\n```sh\necho hi\n```\n",
        BlockResult(None, "Running", None, 600.0, timed_out=True, port=7860, went_on=True), OK)
    assert (block["reason"], after["status"]) == ("still serving", "pass")


def test_a_step_that_the_total_time_cuts_off_ends_the_run(fake_run, monkeypatch) -> None:
    md = "```sh\ndemo a\n```\n\n```sh\ndemo b\n```\n"
    slow = BlockResult(None, "", None, 2.0, timed_out=True, went_on=True)
    monkeypatch.setattr("unrot.retry.Budget.left", lambda self: 1.0 if not FakeShell.calls else -0.1)
    code, [cut, after], calls = fake_run(md, slow, OK)
    assert (code, cut["status"], cut["reason"]) == (EXIT_FAIL, "fail", "README timeout")
    assert after["status"] == "not reached" and len(calls) == 1
    # Its own limit, with time left for the others.
    monkeypatch.setattr("unrot.retry.Budget.left", lambda self: 100.0)
    code, [own, _], _ = fake_run(md, slow, OK)
    assert (code, own["status"], own["reason"]) == (EXIT_FAIL, "fail", "timed out")


def test_a_block_that_never_ends_does_not_end_the_run(fake_run) -> None:
    md = "```sh\n# all of them\npython3 -m demo.spinner\n```\n\nThen:\n\n```sh\npython3 -m demo.tree\n```\n"
    forever = BlockResult(None, "", None, 600.0, timed_out=True, went_on=True)
    code, [spinner, tree], _ = fake_run(md, forever, OK, strict=False)
    assert (code, spinner["status"], tree["status"]) == (EXIT_PASS, "couldn't-verify", "pass")
    assert spinner["detail"] == "timed out after 600s"
    _, [_, tree], _ = fake_run(md, dataclasses.replace(forever, went_on=False), OK, strict=False)
    assert tree["status"] == "not reached"


def test_the_command_that_runs_is_shown() -> None:
    md = f"```sh\n\n# Try\ndemo run\nls\n```\n\nThen:\n\n```sh\necho {'a' * 99}\n```\n"
    [short, long] = prepare_all(parse(md), md)
    assert cli._first_command(short) == "demo run"
    assert cli._first_command(long) == f"echo {'a' * 62}..."


def test_a_server_in_its_own_terminal_does_not_end_the_run(fake_run) -> None:
    md = "```sh\npython3 -m demo\necho more\n```\n\n```sh\necho hi\n```\n"
    server = BlockResult(0, "", None, 40.0, port=7860, kept_terminal=True)
    code, blocks, _ = fake_run(md, server, OK)
    assert (code, [b["status"] for b in blocks], blocks[0]["port"]) == (EXIT_PASS, ["pass", "pass"], 7860)
    code, blocks, _ = fake_run(md, dataclasses.replace(server, exit_code=None, lines_left=True), OK)
    assert (code, [b["status"] for b in blocks]) == (EXIT_PASS, ["couldn't-verify", "pass"])
    assert blocks[0]["reason"] == "still serving"
    # What comes after it runs in a second terminal.
    left = dataclasses.replace(server, exit_code=None, lines_left=True, at_line=1)
    code, blocks, _ = fake_run(md, left, OK, OK)
    assert (code, blocks[0]["detail"][:29]) == (EXIT_PASS, "server listening on port 7860")
    # With the output that the README shows, which the server's own isn't.
    shown = "```console\n$ python3 -m demo\nRunning\n$ demo list\none\n```\n"
    for output, status in (("one\n", "pass"), ("two\n", "couldn't-verify")):
        code, blocks, _ = fake_run(shown, left, BlockResult(0, output, None, 0.1))
        assert (blocks[0]["status"], blocks[0]["line"]) == (status, None if status == "pass" else 5), output
    # The next one that wants the port isn't to blame.
    taken = BlockResult(1, "OSError: [Errno 98] Address already in use\n", 1, 0.1)
    code, blocks, _ = fake_run(md, server, taken)
    assert (blocks[1]["status"], blocks[1]["reason"]) == ("couldn't-verify", "port taken")
    assert "line 3's server" in blocks[1]["detail"]


TAKEN = "[Errno 98] error while attempting to bind on address ('127.0.0.1', 8000): address already in use\n"


def test_an_earlier_server_gives_its_port_to_the_next(fake_run, monkeypatch) -> None:
    md = "```sh\npython -m http.server\n```\n\n```sh\nexport X=1\npython -m http.server\n```\n"
    first = BlockResult(0, "", None, 1.0, port=8000)
    taken = BlockResult(1, TAKEN, None, 1.0, server_error="exited with 1 before listening")
    monkeypatch.setattr(FakeShell, "stops", True)
    code, blocks, calls = fake_run(md, first, taken, first)
    assert (code, [b["status"] for b in blocks], blocks[1]["duration"]) == (EXIT_PASS, ["pass", "pass"], 2.0)
    assert calls[-1] == ("run_server", "\npython -m http.server\n", 1, False)  # not the lines that did run
    # Not again if it is the first one's, or fails for another reason.
    monkeypatch.setattr(FakeShell, "stops", False)
    _, blocks, calls = fake_run(md, first, taken)
    assert blocks[1]["reason"] == "port taken" and len(calls) == 3
    _, blocks, calls = fake_run(md, first, dataclasses.replace(taken, output="KeyError: 'X'\n"))
    assert blocks[1]["status"] == "fail" and len(calls) == 2
    # A command that isn't taken for a server.
    md = "```sh\npython -m http.server\n```\n\n```sh\necho one\nfoo go\necho two\n```\n"
    monkeypatch.setattr(FakeShell, "stops", True)
    _, _, calls = fake_run(md, first, BlockResult(1, TAKEN, 2, 1.0), OK)
    assert calls[-1] == ("run", "\nfoo go\necho two\n")


def test_a_server_in_the_background_whose_port_something_else_has(fake_run) -> None:
    md = "```sh\nmake up\n```\n\n```sh\nflask run{}\n```\n"
    log = f"--- server log (/tmp/unrot-bg/2.log) ---\n{TAKEN}"
    taken = BlockResult(1, log, None, 1.0, server_error="exited with 1 before listening")
    code, blocks, _ = fake_run(md.format(" &"), OK, taken)
    assert (code, [b["status"] for b in blocks]) == (EXIT_PASS, ["pass", "pass"])
    _, blocks, _ = fake_run(md.format(" &"), OK, dataclasses.replace(taken, output="KeyError: 'X'\n"))
    assert blocks[1]["reason"] == "server error"
    _, blocks, _ = fake_run(md.format(""), OK, taken)  # where the reader sees the error, and waits
    assert blocks[1]["reason"] == "server error"


CREATE = "Create `main.py` with:\n\n```python\nprint('hi')\n```\n\n```sh\npython main.py\n```\n"


def test_a_file_that_the_readme_shows_is_written_first(fake_run) -> None:
    code, blocks, calls = fake_run(f"{CREATE}\n```sh\ncat a/b.txt\n```\n", OK, OK)
    assert code == EXIT_PASS and blocks[1]["files"] == [{"name": "main.py", "line": 4}]
    assert calls == [("write_files", {"main.py": "print('hi')\n"}, True), ("run", "python main.py\n"),
                     ("leave_files", "a/b.txt"), ("run", "cat a/b.txt\n")]
    _, _, calls = fake_run(f"```sh\npip install -e .\n```\n\n{CREATE}", OK, OK)
    assert calls[1] == ("write_files", {"main.py": "print('hi')\n"}, False)  # in the repo


def test_a_folder_for_the_readers_project(fake_run) -> None:
    code, blocks, calls = fake_run("```sh\ncd your-project\nuv add demo\n```\n\n```sh\ncat a/b.txt\n```\n\n"
                                   "## Development\n\n```sh\npytest\n```\n", OK, OK, OK)
    assert code == EXIT_PASS and [b["status"] for b in blocks] == ["pass"] * 3
    assert calls == [("make_project", True), ("run", "cd ~/my-project\nuv add demo\n"),
                     ("leave_project_for", ("a/b.txt",), False), ("run", "cat a/b.txt\n"),
                     ("leave_project_for", (), True), ("run", "pytest\n")]


@pytest.mark.parametrize(("error", "line", "status"), [
    ("no source files here", 3, "couldn't-verify"),
    ("Error: No such option: --all", 3, "fail"),
    ("Error: No such option: --other", 3, "couldn't-verify"),
    ("ERROR: No matching distribution found for demo-x", 1, "fail"),
])
def test_what_fails_in_a_folder_for_the_readers_project(fake_run, error: str, line: int, status: str) -> None:
    script = "pip install demo-x\ncd your-project && demo init\ndemo check --all"
    lost = BlockResult(2, f"{error}\n", line, 0.1)
    _, [b, _], _ = fake_run(f"```sh\n{script}\n```\n\n```sh\nls\n```\n", lost, OK)
    assert b["status"] == status
    if status != "fail":
        assert (b["reason"], b["detail"]) == (
            "unclear error", "unclear error: may come from the new folder that unrot made for your-project "
                             "(exit 2 at line 4)")


@pytest.mark.parametrize(("error", "sure"), [
    ("ModuleNotFoundError: No module named 'tool_x'", True),
    ("NameError: name 'x' is not defined", True),
    ("ValueError: x", False),
    # The reader's own module, which it looks for by a name in their settings.
    ("    return _bootstrap._gcd_import(name)  # import_module\n"
     "ModuleNotFoundError: No module named 'tool_x'", False)])
def test_a_crash_of_the_installed_program_is_its_own(fake_run, error: str, sure: bool) -> None:
    at = 'File "/usr/lib/python3/site-packages/demo/a.py", line 1, in x'
    trace = f"Traceback (most recent call last):\n  {at}\n    import x\n{error}\n"
    md = "# Demo\n\n```sh\npip install demo\n```\n\n```sh\ncd your-project\ndemo init\n```\n"
    code, [_, b], _ = fake_run(md, OK, BlockResult(1, trace, 2, 0.1))
    assert b["status"] == ("fail" if sure else "couldn't-verify") and b["reason"] != "placeholder"
    assert code == (EXIT_FAIL if sure else EXIT_PASS)


def test_what_fails_after_an_empty_folder_may_depend_on_it(fake_run) -> None:
    md = "```sh\ncd your-project && demo init\n```\n\n```sh\ndemo check\n```\n"
    _, [a, b], _ = fake_run(md, OK, BlockResult(1, "nothing to check\n", 1, 0.1))
    assert (a["status"], b["status"]) == ("pass", "couldn't-verify")
    assert b["detail"].startswith("may depend on line 2")


def test_what_fails_with_a_guessed_file_is_not_the_readmes_fault(fake_run) -> None:
    code = "import os\nimport sys\nprint(1)\n"
    lost = BlockResult(1, "ModuleNotFoundError: No module named 'x'\n", 1, 0.1)
    for lead_in, status in (("An example:", "couldn't-verify"), ("Create `go.py`:", "fail")):
        _, blocks, _ = fake_run(f"{lead_in}\n\n```python\n{code}```\n\n```sh\npython go.py\n```\n", lost)
        assert blocks[1]["status"] == status
        assert blocks[1]["reason"] == ("needs your file" if status != "fail" else "exit code")
        assert blocks[1]["detail"] == ("exit 1 at line 10" if status == "fail" else
                                       "may come from what unrot wrote: go.py from line 4 "
                                       "(exit 1 at line 10)")


@pytest.mark.parametrize(("name", "command", "error", "status"), [
    ("tasks.toml", "pip install acme", "ERROR: No matching distribution found for acme", "fail"),
    ("tasks.toml", "pip install acme", "ERROR: No matching distribution found for other", "couldn't-verify"),
    ("tasks.toml", "demo --texxt hi", "demo: error: unrecognized arguments: --texxt hi", "fail"),
    ("tasks.toml", "demo up", "demo: error: unrecognized arguments: --texxt hi", "couldn't-verify"),
    ("tasks.toml", "demo -x", "demo: error: the following arguments are required: -t/--text", "fail"),
    ("tasks.toml", "demo -x", "demo: error: the following arguments are required: --task-name",
     "couldn't-verify"),
    ("tasks.py", "demo --texxt hi", "demo: error: unrecognized arguments: --texxt hi", "couldn't-verify"),
    ("tasks.toml", "wget https://x.org/a.zip", "2026-01-01 10:00:00 ERROR 404: Not Found.", "fail"),
    ("tasks.toml", "demo up", "2026-01-01 10:00:00 ERROR 404: Not Found.", "couldn't-verify"),
    ("tasks.toml", "demo upp", "Error: No such command 'upp'.", "couldn't-verify"),
])
def test_what_a_file_that_unrot_wrote_cannot_cause(
        fake_run, name: str, command: str, error: str, status: str) -> None:
    lang, text = ("python", "a = 1") if name.endswith(".py") else ("toml", "task_name = 1")
    md = f"Create a `{name}`:\n\n```{lang}\n{text}\n```\n\n```sh\n{command}\ndemo go\n```\n"
    _, blocks, _ = fake_run(md, BlockResult(1, f"{error}\n", 1, 0.1), strict=False)
    assert blocks[1]["files"] and blocks[1]["status"] == status
    assert (blocks[1]["reason"] == "needs your file") is (status != "fail")


def test_what_fails_after_a_dotenv_file_may_come_from_it(fake_run) -> None:
    md = ("Create a `.env` file:\n\n```\nA=1\n```\n\n```sh\ndemo setup\n```\n\n"
          "```sh\n{}\n```\n")
    lost = BlockResult(1, "ModuleNotFoundError: No module named 'x'\n", 1, 0.1)
    _, blocks, _ = fake_run(md.format("demo run"), OK, lost)
    assert (blocks[2]["status"], blocks[2]["detail"]) == (
        "couldn't-verify", "may come from what unrot wrote: .env from line 4 (exit 1 at line 12)")
    gone = BlockResult(22, "curl: (22) The requested URL returned error: 404\n", 1, 0.1)
    for host, status in (("x.dev", "fail"), ("localhost:8000", "couldn't-verify")):
        assert fake_run(md.format(f"curl -f http://{host}/a"), OK, gone)[1][2]["status"] == status


def test_a_question_of_the_shell_gets_enter(fake_run) -> None:
    md = "```sh\nls\nread -p 'Name: ' NAME  # yours\nread X\necho $NAME\n```\n"
    first, second = (BlockResult(1, "", line, 0.1) for line in (2, 3))
    code, [block], calls = fake_run(md, first, second, OK)
    assert (code, block["status"], block["answered"]) == (EXIT_PASS, "pass", True)
    assert [c[1] for c in calls] == [
        "ls\nread -p 'Name: ' NAME  # yours\nread X\necho $NAME\n",
        "\n<<< \"\" read -p 'Name: ' NAME  # yours\nread X\necho $NAME\n",
        "\n\n<<< \"\" read X\necho $NAME\n"]
    # It may need an answer: nothing is known about the README then.
    code, [block], _ = fake_run(md, first, dataclasses.replace(second, output="no name\n", failed_line=4))
    assert (code, block["reason"], block["line"]) == (EXIT_PASS, "prompt", 3)
    # A file that ends, or another command, asks nobody.
    for line in ("read X < hello.txt", "grep x hello.txt"):
        code, [block], calls = fake_run(f"```sh\n{line}\n```\n", dataclasses.replace(first, failed_line=1))
        assert (code, len(calls)) == (EXIT_FAIL, 1)


def test_a_step_that_needs_a_file_and_a_tool_that_is_not_there(fake_run, monkeypatch) -> None:
    md = "# X\n\n```sh\nls\n```\n\n```console\n$ tool scan.csv\n```\n"
    code, blocks, _ = fake_run(md, OK, strict=False)
    assert (code, blocks[1]["reason"]) == (EXIT_PASS, "needs your file")
    monkeypatch.setattr(FakeShell, "absent", {"tool", "uvx", "cat"})
    code, blocks, _ = fake_run(md, OK, strict=False)
    assert (code, blocks[1]["status"], blocks[1]["reason"], blocks[1]["missing_tool"]) == (
        EXIT_PASS, "couldn't-verify", "assumes a tool", "tool")
    assert blocks[1]["detail"] == (
        "assumes a tool the README doesn't install: tool (line 8, which needs your file, too)")
    # The README says how, perhaps for another system, or brings it with the project.
    for other in ("Install it with `pip install tool`.", "```sh\nbrew install x/tool-cli\n```",
                  "```sh\npip install .\n```"):
        _, blocks, _ = fake_run(f"{md}\n{other}\n", OK, OK, strict=False)
        assert blocks[1]["reason"] == "needs your file", other
    _, blocks, _ = fake_run(md.replace("tool scan", "uvx tool scan"), OK, strict=False)
    assert blocks[1]["reason"] == "needs your file"
    # An earlier step went wrong, so it could have come from there.
    _, blocks, _ = fake_run(md, dataclasses.replace(OK, exit_code=1, failed_line=1), strict=False)
    assert blocks[1]["reason"] == "needs your file"


def test_output_below_a_line_of_a_later_block_that_ran_again_is_compared(fake_run) -> None:
    md = ("```console\n$ brew install demo\n$ demo x\nas shown\n```\n\n"
          "```sh\napt-get install demo\n```\n")
    denied = BlockResult(100, "E: Could not open lock file /var/lib/dpkg/lock-frontend - open "
                              "(13: Permission denied)\nE: Unable to acquire the dpkg frontend lock, are you "
                              "root?\n", 1, 0.1)
    _, blocks, calls = fake_run(md, denied, BlockResult(0, "other\n", None, 0.1), OK)
    assert ("run", "sudo apt-get install demo\ndemo x\n") in calls
    assert blocks[0]["detail"] == "output differs at line 4"


def test_a_line_that_unrot_runs_further_up_is_told_of_as_it_is(fake_run, monkeypatch) -> None:
    # Line 11 also runs in the first block, for `brew install demo`.
    md = "# X\n\nRun it:\n\n```sh\nbrew install demo\ndemo run\n```\n\n```sh\n{}\n```\n"
    monkeypatch.setattr(FakeShell, "supply", lambda self, tool: True, raising=False)
    lacks = BlockResult(127, "bash: line 1: uv: command not found\n", 1, 0.1)
    _, blocks, calls = fake_run(md.format("pip install demo && uv --version"), lacks, OK, OK, strict=False)
    assert calls[0] == ("run", "pip install demo && uv --version\ndemo run\n")
    assert [(b["status"], b["missing_tool"]) for b in blocks] == [("pass", "uv"), ("pass", None)]
    monkeypatch.setattr(FakeShell, "absent", {"tool"})
    md = md.format("pip install demo && tool input.pdf") + "\n```sh\nls\n```\n"
    _, blocks, _ = fake_run(md, OK, strict=False)
    assert blocks[0]["detail"] == (
        "assumes a tool the README doesn't install: tool (line 11, which needs your file, too)")
    # It fails here and there: that isn't because of itself.
    md = "# X\n\nRun it:\n\n```sh\nbrew install demo\ndemo run\n```\n\n```sh\npip install demo\n```\n"
    fails = BlockResult(1, "went wrong\n", 1, 0.1)
    _, blocks, _ = fake_run(md, fails, fails, strict=False)
    assert [b["detail"] for b in blocks] == ["unclear error (exit 1 at line 11)"] * 2


def test_questions_are_answered(fake_run, monkeypatch) -> None:
    md = "```console\n$ demo init\nName? me\nHello me\n$ demo go\n```\n"
    asks = BlockResult(1, "Name? \nEOFError: EOF when reading a line\n", 1, 0.1)
    done = BlockResult(0, "Name? \nHello\n", None, 3.0, answered=True)
    # The next command asks too.
    monkeypatch.setattr(FakeShell, "answers", [dataclasses.replace(asks, failed_line=2), done])
    code, [block], calls = fake_run(md, asks)
    assert (code, block["status"], block["answered"]) == (EXIT_PASS, "pass", True)
    assert block["detail"] == "3.0s, after Enter at each question"
    assert calls[1:] == [("answer", 1), ("answer", 2)]
    code, [block], calls = fake_run(md, asks)
    assert (code, block["status"], block["reason"], block["answered"]) == (
        EXIT_PASS, "couldn't-verify", "prompt", False)
    assert len(calls) == 2
    code, _, calls = fake_run(md, BlockResult(1, "boom\n", 1, 0.1))
    assert len(calls) == 1


def test_run_knows_which_files_the_repo_has(fake_run) -> None:
    code, [block], calls = fake_run("```sh\npython missing.py\n```\n")
    assert (code, block["reason"], calls) == (EXIT_PASS, "needs your file", [])


def test_apt_is_updated_only_if_the_readme_does_not(fake_run) -> None:
    assert fake_run("```sh\nsudo apt install jq\n```\n", OK)[2][0] == ("update_apt",)
    assert ("update_apt",) not in fake_run("```sh\nsudo apt update\nsudo apt install jq\n```\n", OK)[2]


@pytest.mark.parametrize(("guessed", "result", "status"), [
    (True, BlockResult(0, "seeded\n", None, 0.1), "pass"),
    (True, BlockResult(0, "nothing\n", None, 0.1), "fail"),
    (True, BlockResult(0, "", None, 0.1, port=5432), "pass"),  # a server after all: its output is in a log
    (False, BlockResult(0, "", None, 0.1, port=5432), "pass"),
])
def test_what_was_only_taken_for_a_server(fake_run, guessed: bool, result: BlockResult, status: str) -> None:
    code, [block], calls = fake_run(
        "```console\n$ python3 -m demo\nseeded\n```\n", result,
        change=lambda s: dataclasses.replace(s, server_line=0, server_guessed=guessed))
    assert calls == [("run_server", "python3 -m demo\n", 0, guessed)]
    assert (code, block["status"]) == (EXIT_PASS if status == "pass" else EXIT_FAIL, status)
    assert block["reason"] == (None if status == "pass" else "output differs")


@pytest.mark.parametrize(("output", "status"), [
    ("Report written to report.txt\n", "pass"),
    # Caught, and then it had nothing left to do.
    ("Error: connect ECONNREFUSED 127.0.0.1:27017\n", "couldn't-verify"),
])
def test_a_start_script_that_ends_well(fake_run, output: str, status: str) -> None:
    _, [block], calls = fake_run("```sh\nnpm start\n```\n", BlockResult(0, output, None, 0.1))
    assert (block["status"], calls) == (status, [("run_server", "npm start\n", 0, False, "may end")])


@pytest.mark.parametrize(("printed", "status"), [("Words: 12\n", "pass"), ("Lines: 3\n", "fail")])
def test_what_a_start_script_that_ends_prints(fake_run, printed: str, status: str) -> None:
    for md in ("```sh\nnpm start\n```\n\nPrints:\n\n```\nWords: 12\n```\n",
               "```console\n$ npm start\nWords: 12\n```\n"):
        _, [block, *_], _ = fake_run(md, BlockResult(0, printed, None, 0.1))
        assert (block["status"], block["reason"]) == (status, "output differs" * (status == "fail") or None)


def test_a_server_in_the_background_that_crashes_is_no_pass(fake_run) -> None:
    crash = BlockResult(1, "Error: no such address\n", None, 0.1,
                        server_error="exited with 1 before listening")
    code, blocks, calls = fake_run("```sh\nflask run &\n```\n", crash)
    assert (code, blocks[0]["status"], blocks[0]["line"]) == (1, "fail", 2)
    assert calls == [("run_server", "flask run &\n", 0, False, "detached")]


def _fake_docker(tmp_path, run: str) -> tuple[str, Path]:
    """A `docker` whose `run` is the given shell script, and its log."""
    docker, log = tmp_path / "docker", tmp_path / "log"
    docker.write_text(f'#!/bin/sh\necho "$*" >> {log}\n[ "$1" != run ] || {{ {run}; }}\n')
    docker.chmod(0o755)
    return str(docker), log


def _interrupted_start(docker: str, after: float) -> float:
    """Start a session, press Ctrl-C after a while, and say how long it took."""
    import signal

    def interrupt(signum, frame) -> None:
        raise KeyboardInterrupt
    before = signal.signal(signal.SIGALRM, interrupt)
    start = time.monotonic()
    try:
        signal.setitimer(signal.ITIMER_REAL, after)
        with pytest.raises((KeyboardInterrupt, SessionError)):
            ShellSession("img", docker=docker).start()
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)
    return time.monotonic() - start


def test_interrupted_while_the_container_starts_still_removes_it(tmp_path) -> None:
    group = tmp_path / "group"
    docker, log = _fake_docker(tmp_path, f"ps -o pgid= -p $$ > {group}; sleep 1; echo c0ffee")
    _interrupted_start(docker, 0.4)
    assert log.read_text().splitlines()[-1] == "rm -f -v c0ffee"  # with the volumes of an --image
    assert int(group.read_text()) != os.getpgrp()  # where a real Ctrl-C goes


def test_interrupted_while_docker_hangs_does_not_hang(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(runner, "_RUN_GRACE", 0.3)
    docker, _ = _fake_docker(tmp_path, "exec sleep 60")
    assert _interrupted_start(docker, 0.4) < 10


def test_interrupted_while_it_cleans_up_still_removes_the_container(monkeypatch) -> None:
    removed: list[list[str]] = []

    def run(command: list[str], **options: object) -> None:
        removed.append(command)
        if len(removed) == 1:
            raise KeyboardInterrupt
    monkeypatch.setattr("unrot.runner.subprocess.run", run)
    monkeypatch.setattr(ShellSession, "start", lambda self: None)
    shell = ShellSession("img", docker="docker")
    with pytest.raises(KeyboardInterrupt), shell:
        shell.container_id = "c0ffee"
    assert removed == [["docker", "rm", "-f", "-v", "c0ffee"]] * 2 and shell.container_id is None


def test_a_container_that_cannot_start_is_a_setup_error(tmp_path) -> None:
    docker, _ = _fake_docker(tmp_path, "echo no such image >&2; exit 125")
    with pytest.raises(SessionError, match=r"docker run failed \(exit 125\): no such image"):
        ShellSession("img", docker=docker).start()


def _session(docker: Path, script: str) -> ShellSession:
    """A session with a container, on a `docker` that is the given script."""
    docker.write_text(f"#!/bin/sh\n{script}\n")
    docker.chmod(0o755)
    shell = ShellSession("img", docker=str(docker))
    shell.container_id = "c0ffee"
    return shell


@pytest.mark.parametrize("script", [
    "exit 125",  # no right to change the network
    '[ "$1" = run ] || echo "default via 172.17.0.1 dev eth0"',  # a runtime with routes of its own
])
def test_a_metadata_address_that_stays_open_is_only_a_note(tmp_path, script: str) -> None:
    shell = _session(tmp_path / "docker", script)
    assert cli._metadata_open(shell) is None and cli._metadata_open(None) is None
    shell.metadata_open = shell._close_metadata("c0ffee")
    assert (cli._metadata_open(shell) or "").endswith("(169.254.169.254): unrot couldn't block that address")


def _second_container(tmp_path, does: str, network: str = "bridge", **more) -> tuple[ShellSession, Path]:
    """A session on a `docker` whose second `run` does this, and its log."""
    log = tmp_path / "log"
    shell = _session(tmp_path / "docker", f"""echo "$*" >> {log}
case "$1 $*" in
  run*container:*) {does} ;;
  run*) echo c0ffee ;;
  inspect*) echo {network} ;;
  exec*HOME*) printf '1:1 /home/me' ;;
  exec*) exit 1 ;;
esac""")
    shell.container_id = None
    shell.limits = runner.Limits(**more)
    return shell, log


@pytest.mark.parametrize("then", ["sleep 0.5; echo created >> $0.done", "exec sleep 60"])
def test_interrupted_while_the_second_container_starts_removes_both(tmp_path, monkeypatch, then: str) -> None:
    import signal

    def interrupt(signum, frame) -> None:
        raise KeyboardInterrupt
    monkeypatch.setattr(runner, "_RUN_GRACE", 5.0 if "done" in then else 0.3)
    shell, log = _second_container(tmp_path, f"kill -ALRM $PPID; {then}")
    before = signal.signal(signal.SIGALRM, interrupt)
    try:
        with pytest.raises(KeyboardInterrupt):
            shell.start()
    finally:
        signal.signal(signal.SIGALRM, before)
    assert (tmp_path / "docker.done").exists() == ("done" in then)  # docker was left to finish
    removed = log.read_text().splitlines()[-1]
    assert removed == f"rm -f -v c0ffee unrot-network-{shell.session_id}"


def test_interrupted_while_docker_is_being_started_removes_the_container(tmp_path, monkeypatch) -> None:
    import signal

    def interrupt(signum, frame) -> None:
        raise KeyboardInterrupt

    class Slow(subprocess.Popen[bytes]):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            os.kill(os.getpid(), signal.SIGALRM)
            time.sleep(0.2)  # the interruption comes before anyone has this object

    shell = _session(tmp_path / "docker", f"""echo "$*" >> {tmp_path / "log"}
case "$*" in run*) sleep 0.5; echo c0ffee ;; esac""")
    shell.container_id = None
    before = signal.signal(signal.SIGALRM, interrupt)
    try:
        with monkeypatch.context() as patched, pytest.raises(KeyboardInterrupt):
            patched.setattr(subprocess, "Popen", Slow)
            shell._docker_run("run", "-d", "image")
    finally:
        signal.signal(signal.SIGALRM, before)
    assert shell.container_id == "c0ffee"  # so close() removes it


def test_the_second_container_has_the_limits_of_the_first(tmp_path) -> None:
    shell, log = _second_container(tmp_path, ":", memory="1g", runtime="runsc")
    with pytest.raises(SessionError):  # at what comes next
        shell.start()
    first, second = (line for line in log.read_text().splitlines() if line.startswith("run "))
    for run in (first, second):
        assert " --memory 1g --memory-swap 1g " in run and " --runtime runsc " in run
    assert log.read_text().splitlines()[-1] == "rm -f -v c0ffee"  # that one ended by itself


def test_the_machines_own_network_is_left_alone(tmp_path) -> None:
    shell, log = _second_container(tmp_path, ":", network="host")
    assert "shares this machine's network" in (shell._close_metadata("c0ffee") or "")
    assert "run " not in log.read_text()


def test_a_copy_that_fails_in_the_container_says_why(tmp_path) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "big").write_bytes(bytes(5 << 20))  # more than a pipe holds
    shell = _session(tmp_path / "docker", "echo 'tar: big: No space left on device' >&2; exit 2")
    with pytest.raises(SessionError, match=r"\(exit 2\): tar: big: No space left on device"):
        shell._copy_in(tmp_path / "repo", "/x")
    shell = _session(tmp_path / "docker", "exec sleep 60")
    with pytest.raises(SessionError, match="did not finish within 0s"):
        shell._copy_in(tmp_path / "repo", "/x", timeout=0.3)


def test_a_hard_link_to_a_file_that_is_not_copied(tmp_path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    for name in ("0.txt", "a.txt", "b.txt"):  # one file, whose first name git ignores
        (repo / name).hardlink_to(repo / "0.txt") if name != "0.txt" else (repo / name).write_text("one\n")
    (repo / "c.txt").symlink_to("a.txt")
    shell = _session(tmp_path / "docker", f"cat >'{tmp_path}/copy.tar'")
    shell._copy_in(repo, "/x", wanted=lambda name: name != "0.txt")
    (tmp_path / "there").mkdir()
    subprocess.run(["tar", "-xf", tmp_path / "copy.tar", "-C", tmp_path / "there"], check=True)
    assert {p.name: p.read_text() for p in (tmp_path / "there").iterdir()} == {
        "a.txt": "one\n", "b.txt": "one\n", "c.txt": "one\n"}
    assert (tmp_path / "there" / "c.txt").is_symlink()


def test_a_copy_that_cannot_be_read_says_why(tmp_path, monkeypatch) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "secret").write_text("x")
    real = open

    def no_secrets(name, *args, **kwargs):  # chmod wouldn't stop root
        if str(name).endswith("secret"):
            raise PermissionError(13, "Permission denied", str(name))
        return real(name, *args, **kwargs)
    monkeypatch.setattr("tarfile.bltn_open", no_secrets)
    with pytest.raises(SessionError, match=r"can't read \S*/repo/secret \(permission denied\)"):
        _session(tmp_path / "docker", "cat >/dev/null; exit 2")._copy_in(tmp_path / "repo", "/x")


@pytest.mark.parametrize(("events", "of_memory"), [
    ("oom die", True), ("die", False), ("oom", False), ("", False)])
def test_a_container_killed_for_its_memory(tmp_path, events: str, of_memory: bool) -> None:
    # gVisor: `docker exec` finds no container, and only the events know why.
    shell = _session(tmp_path / "docker", f"[ $1 = events ] || exit 1; printf '%s\\n' {events}")
    exited = BlockResult(128, "", None, 1, shell_exited=True)
    if of_memory:
        assert shell._with_memory(exited).out_of_memory
    else:  # Docker or gVisor went down: not the README's failure
        with pytest.raises(SessionError, match="docker inspect failed"):
            shell._with_memory(exited)
    # Killed since the block before, by its server.
    shell = _session(tmp_path / "docker", f"[ $1 = events ] || exit 1; printf '%s\\n' {events}")
    if of_memory:
        r = shell.run("echo hi\n")
        assert r.out_of_memory and r.shell_exited
    else:
        with pytest.raises(SessionError, match="docker exec failed"):
            shell.run("echo hi\n")


def test_a_shell_that_exits_in_a_running_container_is_the_blocks_doing(tmp_path) -> None:
    exited = BlockResult(3, "", None, 1, shell_exited=True)
    shell = _session(tmp_path / "docker", "[ $1 != inspect ] || echo true")
    assert shell._with_memory(exited) == exited
    shell = _session(tmp_path / "docker", "[ $1 != inspect ] || echo false")
    with pytest.raises(SessionError, match="the container stopped"):
        shell._with_memory(exited)


def test_nothing_runs_once_the_container_is_out_of_memory(tmp_path, monkeypatch, capsys) -> None:
    ran = []

    class Shell:
        metadata_open = None
        def __init__(self, *args, **kwargs) -> None: ...
        def __enter__(self):
            return self
        def __exit__(self, *exc) -> None: ...
        def begin_step(self) -> None: ...
        def leave_venv(self) -> None: ...
        def folder(self) -> str:
            return ""
        def run(self, script: str, timeout: float, install_timeout: float | None) -> BlockResult:
            ran.append(script)
            return BlockResult(128, "", None, 0.1, shell_exited=True, out_of_memory=True)
        def commands_of(self, names: set[str], in_folder: bool = False) -> tuple[str, ...]:
            return ()
    monkeypatch.setattr(cli, "ShellSession", Shell)
    monkeypatch.setattr(cli, "ensure_image", lambda image: "img")
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```sh\nmake\n```\n\n```sh\nmake test\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    out = capsys.readouterr().out
    assert ran == ["make\n"]
    assert "couldn't-verify  out of memory (shell exited with 128)" in out
    assert "not reached      an earlier block couldn't be verified" in out


@pytest.mark.parametrize(("script", "rc", "errors", "earlier"), [
    ("cd x && ls\npython3 a.py\n", "1 2", [1], 1),
    ("cd x && ls\npython3 a.py && echo ok\n", "1 ", [1], 1),  # no line from the trap
    ("cd x || true\npython3 a.py\n", "1 2", [1], None),  # handled
    ("echo\npython3 a.py $(cd x)\n", "1 2", [2], None),  # the failing line itself
    ("echo\npython3 $(cd x) \\\n  a.py\n", "1 3", [2], None),  # and its first half
    ("python3 a.py\n", "1 1", [], None),
    ("cd x && ls\npython3 a.py\n", "1 \u00b2", [1], 1),  # forged
])
def test_an_error_above_the_failing_command(script: str, rc: str, errors: list[int],
                                            earlier: int | None) -> None:
    found = [(n, b"cd: x: No such file or directory") for n in errors]
    assert runner._result(rc, script, found, "", 0).earlier_error == earlier


def test_the_limits_reach_the_container(tmp_path, monkeypatch, capsys) -> None:
    seen: list[tuple[object, float]] = []

    class Shell(FakeShell):
        def __init__(self, *args, **kwargs) -> None:
            seen.append((kwargs["limits"], kwargs["lifetime"]))
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", Shell)
    _write(repo := _make_repo(tmp_path), "```sh\nls\n```\n")

    def run(*flags: str) -> list[str]:
        FakeShell.results = [OK]
        assert main(["run", "--strict", str(repo), *flags]) == EXIT_PASS, capsys.readouterr().err
        limits = seen[-1][0]
        assert isinstance(limits, runner.Limits)
        return limits.options()
    assert run() == ["--memory", "8g", "--memory-swap", "8g", "--pids-limit", "4096"]
    assert run("--memory", "512M", "--pids-limit=none", "--cpus", "1.5", "--runtime", "runsc") == [
        "--memory", "512m", "--memory-swap", "512m", "--cpus", "1.5", "--runtime", "runsc"]
    assert run("--memory=none", "--total-timeout", "90000")[0] == "--pids-limit"
    assert seen[-1][1] >= 90000 + 3600


@pytest.mark.parametrize("flag", [
    "--memory=0", "--memory=8 g", "--memory=-1", "--memory=8gb", "--memory=\u0668", "--pids-limit=0",
    "--pids-limit=-1", "--pids-limit=x", "--cpus=0", "--cpus=nan", "--cpus=inf", "--cpus=x",
    "--runtime=--privileged", "--runtime=", "--runtime=a b",
])
def test_bad_limits_are_refused(flag: str, capsys) -> None:
    assert main(["run", ".", flag]) == EXIT_ERROR
    assert flag.split("=")[0] in capsys.readouterr().err


@pytest.mark.parametrize(("argv", "said"), [
    (["run"], "For the project in this folder: unrot run .\n"),
    (["plan"], "For one on GitHub: unrot plan owner/repo\n"),
    (["rn", "."], "no command 'rn'; did you mean `unrot run`?"),
    (["pallets/flask"], "`unrot run pallets/flask` runs it"),
    (["README.md"], "`unrot plan README.md` shows what would run"),
    (["run", "--stirct", "."], "no option --stirct; did you mean --strict?"),
    (["run", "--js", "."], "no option --js"),
    (["plan", "--strict", "."], "--strict is for `unrot run`, not `unrot plan`\n"),
    (["plan", "--jsn", "."], "no option --jsn; did you mean --json?"),
    (["--strict", "run", "a b"], "options go after the command: unrot run --strict 'a b'\n"),
    (["run", "--timeout", "5", "."], "no option --timeout"),
    (["plan", "a", "b"], "what is 'b' for?"),
])
def test_usage_errors_say_what_to_type(argv, said, capsys) -> None:
    assert main(argv) == EXIT_ERROR
    out, err = capsys.readouterr()
    assert out == "" and said in err and "usage:" not in err


def test_usage_errors_reach_scripts_and_the_action(capsys) -> None:
    assert main(["run", "--json", "--memory=x", "."]) == EXIT_ERROR
    assert json.loads(capsys.readouterr().out)["exit_code"] == EXIT_ERROR
    assert main(["run", "--annotations", "--strict", "--block-timeout=10m", "--", "."]) == EXIT_ERROR
    assert capsys.readouterr().out.startswith(
        "::error title=unrot::unrot couldn't run: argument --block-timeout: give a number of seconds")


@pytest.mark.parametrize(("argv", "code", "said"), [
    ([], EXIT_ERROR, "examples:"), (["help"], 0, "examples:"), (["help", "run"], 0, "--strict"),
])
def test_help(argv, code, said, capsys) -> None:
    with pytest.raises(SystemExit) as e:
        main(argv)
    out, err = capsys.readouterr()
    assert e.value.code == code and said in (out if code == 0 else err)


def test_the_blocks_after_a_clone_may_need_its_folder(fake_run) -> None:
    md = ("# D\n\n## Get it\n\n```sh\ngit clone https://github.com/example/demo\n```\n\n"
          "## Set up\n\n```sh\nbash install.sh\n```\n")
    code, _, calls = fake_run(md, OK, OK)
    assert code == EXIT_PASS and [c[:3] for c in calls if c[0] != "leave_repo"] == [
        ("run", "git clone https://github.com/example/demo\n"), ("enter_clone", "demo", "install.sh"),
        ("run", "bash install.sh\n")]


def test_the_shell_leaves_the_repo_before_a_second_clone(fake_run) -> None:
    md = "# D\n\n## Use\n\n```sh\nls\n```\n\n## Contributing\n\n```sh\ngit clone https://github.com/example/demo\n```\n"
    code, blocks, calls = fake_run(md, OK, OK)
    assert code == EXIT_PASS and [c[0] for c in calls] == ["run", "leave_repo", "run"]


def test_cd_into_the_repo_that_the_shell_is_in(fake_run) -> None:
    code, _, calls = fake_run("```sh\ncd demo\nls\n```\n\n```sh\ncd other\n```\n", OK, OK)
    assert code == EXIT_PASS and calls == [
        ("leave_for", "demo"), ("run", "cd demo\nls\n"), ("run", "cd other\n")]
    for folder in ("", "api/"):
        code, _, calls = fake_run(f"```sh\ncd demo/{folder}\npython app.py\ncd x\nmake\n```\n", OK)
        assert calls[0] == ("leave_for", "demo", f"{folder}app.py", f"{folder}x")


def test_cd_into_the_repo_after_a_block_that_worked_in_it(fake_run) -> None:
    then = "```sh\ncd demo\npython app.py\n```\n"
    for before, needs in (("cat hello.txt", ()), ("go build", ()), ("pip install .", ()), ("./run", ()),
                          ("pip install demo", ("app.py",)), ("cat gone.txt", ("app.py",)),
                          ("cd demo\ncat hello.txt", ("app.py",))):
        _, _, calls = fake_run(f"```sh\n{before}\n```\n\n{then}", OK, OK)
        assert [c for c in calls if c[0] == "leave_for"][-1] == ("leave_for", "demo", *needs), before


@pytest.mark.parametrize(("script", "needs"), [
    ("# The web app\ncd web && npm start", ["web/"]), ("cd ./web/", ["./web/"]), ("(cd web; make)", ["web/"]),
    ("mkdir build\ncd build\n../configure --prefix=/usr\nmake", ["configure"]),
    ("mkdir -p build && cd build && cmake -DX=../y .. && make", ["CMakeLists.txt"]),
    ("rm -rf out/a; mkdir out/a; cd out/a; cmake ../..; ../../run.sh", ["CMakeLists.txt", "run.sh"]),
    # It may mean a folder in the one where the shell is.
    ("mkdir demo\ncd demo\ntouch __init__.py", []), ("mkdir a && cd a && cd .. && cat ../b.txt", []),
    ("mkdir a b\ncd a\ncat ../c.txt", []), ("mkdir a\ncat ../c.txt", []), ("mkdir a\ncd a\nls ..", []),
    ("cd build || mkdir build", []), ("cd out 2>/dev/null || (mkdir out && cd out)", []),
    ("mkdir a\ncd a\ncp x ../data.csv", []), ("mkdir a; cd a; ./x -o ../y.txt; cat ../z.txt", ["z.txt"]),
    # What it makes or takes away needn't be there.
    ("mkdir a && cd a\nrm -f ../out.log\n./x", []), ("mkdir a; cd a; rm -rf ../b; cat ../c.txt", ["c.txt"]),
    ("mkdir a && cd a\npython3 -m venv ../venv\nsource ../venv/bin/activate", []),
    ("cat a.txt\ncd web", []), ("cd", []), ("mkdir\ncd", []), ("cd ..", []), ("cd ~/web", []),
    ("cd $WEB", []), ("cd /srv", []), ("cd -", []), ("", []),
])
def test_where_a_step_begins_that_goes_to_another_folder(script: str, needs: list[str]) -> None:
    assert cli._begins_where(script) == needs


@pytest.mark.parametrize(("script", "back"), [
    ("cd web\n./x\ncd ..", True), ("cd a/b; ./x; cd ../..", True), ("cd a; cd ../b; ./x; cd ../", True),
    ("cd web\n./x", False), ("cd ..\n./x\ncd web", False), ("cd /web\n./x\ncd ..", False), ("./x", False),
    ("cd $WEB\n./x\ncd ..", False), ("cd web\n./x\ncd -", False), ("(cd web; ./x)\ncd ..", False),
])
def test_a_step_that_ends_where_it_began(script: str, back: bool) -> None:
    assert cli._comes_back(script) is back


def test_the_steps_of_a_second_section_begin_where_the_first_did(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    repo, top = _make_repo(tmp_path), FakeShell.at
    build = "```sh\nmkdir build\ncd build\n../configure\n```\n"

    def run(readme: str, *results: BlockResult, around: set[str],
            strict: bool = False) -> tuple[list[tuple[object, ...]], list[str]]:
        FakeShell.results, FakeShell.calls = list(results), []
        monkeypatch.setattr(FakeShell, "around", around)
        _write(repo, readme)
        assert main(["run", str(repo), "--json", *["--strict"] * strict]) == EXIT_PASS
        notes = [n for n in json.loads(capsys.readouterr().out)["notes"] if "went back" in n]
        return FakeShell.calls, notes

    calls, notes = run(f"{build}\nOr:\n\n{build}", OK, OK, around={"configure"})
    again = "mkdir build\ncd build\n../configure\n"
    assert calls == [("run", again), ("back_to", top, "configure"),
                     ("run", again.replace("mkdir", "mkdir -p"))]
    assert len(notes) == 1 and notes[0].startswith("line 10: ") and "a `cd` back is missing" in notes[0]
    assert "line 10 may need `mkdir -p`" in notes[0]  # or the `cd` back would make it worse
    # Whoever tests their own README strictly hears of it, unless a new section starts there.
    calls, notes = run(f"{build}\nOr:\n\n{build}", OK, OK, around={"configure"}, strict=True)
    assert calls == [("run", again), ("run", again)] and not notes
    calls, notes = run(f"{build}\n```python\n# no heading\n```\n\n{build}", OK, OK, around={"configure"},
                       strict=True)
    assert calls == [("run", again), ("run", again)] and not notes
    calls, notes = run(f"{build}\n## Debug\n\n{build}", OK, OK, around={"configure"}, strict=True)
    assert ("back_to", top, "configure") in calls and len(notes) == 1
    calls, notes = run(f"{build}\nIn another terminal:\n\n{build}", OK, OK, around={"configure"}, strict=True)
    assert ("back_to", top, "configure") in calls and len(notes) == 1
    calls, notes = run(f"```sh\nmkdir out\ncd out\n```\n\n{build}", OK, OK, around={"configure"})
    assert notes[0].endswith("a `cd` back is missing")  # nothing made that folder before
    # Django's `mysite/mysite`, in the one with a manage.py: what the step needs there comes first.
    calls, notes = run("```sh\ncd mysite\nls\n```\n\n```sh\ncd mysite\npython manage.py test\n```\n", OK, OK,
                       around={"mysite/manage.py"})
    assert calls[1] == ("back_to", top, "mysite/manage.py") and notes[0].endswith("a `cd` back is missing")
    # What another step needs may be there by mistake: the README forgot a `cd ..`.
    calls, notes = run("```sh\ncd web\n```\n\n```sh\npython a.py\n```\n", OK, OK, around={"a.py"})
    assert [c[0] for c in calls] == ["run", "run"] and not notes
    # One that failed before its own `cd ..` ends there all the same.
    failed = BlockResult(1, "Error: OPENAI_API_KEY is not set\n", 2, 0.1)
    calls, notes = run("```sh\ncd web\n./x\ncd ..\n```\n\n```sh\nls\n```\n", failed, OK, around=set())
    assert [c[0] for c in calls] == ["run", "back_to", "run"] and not notes


def test_what_only_the_top_has_after_a_step_that_failed_below_it(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    folders = iter(["/demo", "/demo/web", "/demo/web", "/demo"])
    monkeypatch.setattr(FakeShell, "folder", lambda self: next(folders))
    monkeypatch.setattr(FakeShell, "around", {"a.py"})
    failed = BlockResult(1, "Error: OPENAI_API_KEY is not set\n", 2, 0.1)
    FakeShell.results, FakeShell.calls = [failed, OK], []
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\ncd web\n./x\n```\n\n```sh\npython a.py\n```\n")
    assert main(["run", str(repo), "--json"]) == EXIT_PASS
    assert [c for c in FakeShell.calls if c[0] == "back_to"] == [("back_to", "/demo", "a.py")]
    assert any(n.startswith("line 7: ") for n in json.loads(capsys.readouterr().out)["notes"])


def test_a_long_line_doesnt_hold_up_the_look_for_a_new_terminal() -> None:
    start = time.monotonic()
    assert cli._NEW_TERMINAL.search("source" + " " * 50_000) is None
    assert time.monotonic() - start < 2


@pytest.mark.parametrize("strict", [False, True])
def test_a_step_whose_own_install_was_left_out_runs_once_the_other_has_run(
        tmp_path, monkeypatch, capsys, strict: bool) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    missing = BlockResult(127, "bash: minisign: command not found\n", 1, 0.1)
    # It is there once the second block has run.
    monkeypatch.setattr(FakeShell, "lacks", lambda self, names: {*names} if len(self.results) > 2 else {*()})
    FakeShell.results, FakeShell.calls = [missing, OK, OK, OK], []
    repo = _make_repo(tmp_path)
    _write(repo, "## Install\n\n```sh\nbrew install minisign\nminisign -G -s a.key\n```\n\nor\n\n```sh\n"
           "echo 'deb https://x.dev noble main' | sudo tee /etc/apt/sources.list.d/x.list\n"
           "sudo apt update\nsudo apt install -y minisign\n```\n\n## Use\n\n"
           "```sh\nminisign -V\n```\n")
    assert main(["run", str(repo), "--json", *["--strict"] * strict]) == EXIT_PASS
    ran = [str(c[1]).strip().split("\n")[0].split()[:2] for c in FakeShell.calls if c[0] == "run"]
    assert ran == [["minisign", "-G"], ["echo", "'deb"], ["minisign", "-G"], ["minisign", "-V"]]
    notes = json.loads(capsys.readouterr().out)["notes"]
    assert any("line 4 uses minisign, which unrot installed another way, further down" in n for n in notes)


@pytest.mark.parametrize(("says", "note"), [
    ("It adds a line to your shell configuration, for a new shell-like tool.", True),
    ("Then open a new terminal.", False), ("Restart your shell:", False),
    ("Close and reopen the terminal.", False), ("Run `source ~/.bashrc`.", False),
    ("Log out and back in.", False), ("An open source terminal game.", True),
    ("Open another terminal.", False), ("Source your `.bashrc`.", False), ("Log in again.", False),
    ("The [demo](https://x.dev) opens in a new tab.", True), ("Restart the session.", True),
    ("Start a new bash session.", False), ("Run it from a separate terminal.", False), ("Re-login.", False),
    ("Reload your shell's config.", False), ("安装后重启终端。", False), ("Reload your config.", True),
    ("If you use a different shell, see below.", True), ("It builds from source (~5 minutes).", True),
    ("**Terminal 2:**", False), ("In your other terminal:", False),
    ("Then `source $HOME/.bashrc`:", False),
])
@pytest.mark.parametrize("strict", [False, True])
def test_a_tool_that_only_a_new_terminal_has(tmp_path, monkeypatch, capsys, says: str, note: bool,
                                              strict: bool) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "startup", {"thing"})
    missing = BlockResult(127, "bash: thing: command not found\n", 1, 0.1)
    install, use = "```sh\n./install.sh\n```\n", "```sh\nthing run\n```\n"
    repo = _make_repo(tmp_path)

    def run(readme: str, fails: bool = note and strict) -> dict[str, Any]:
        FakeShell.results, FakeShell.calls = [OK, missing, OK], []
        _write(repo, readme)
        assert main(["run", str(repo), "--json", *["--strict"] * strict]) == int(fails)
        told = json.loads(capsys.readouterr().out)
        assert isinstance(told, dict)
        return told

    told = run(f"{install}\n{says}\n\n{use}")
    # Such a text has unrot open one before the step, so that nothing runs twice.
    assert (("open_terminal",) in FakeShell.calls) is not note
    noted = any("line 8 uses thing, which is only there in a new terminal" in n for n in told["notes"])
    assert noted is (note and not strict)
    assert [b["status"] for b in told["blocks"]] == ["pass", "fail" if note and strict else "pass"]
    if note and strict:
        assert told["blocks"][1]["detail"] == (
            "thing needs a new terminal, which the README doesn't mention (exit 127 at line 8)")
        assert told["blocks"][1]["supplied"]["status"] == "pass"
    # It may also say so right below the step, but not further on.
    told = run(f"{install}\n{use}\n{says}\n")
    assert told["blocks"][1]["status"] == ("fail" if note and strict else "pass")
    run(f"{install}\n{use}\n## More\n\n{says}\n", fails=strict)


@pytest.mark.parametrize(("says", "note"), [
    ("Use it:", True), ("With `uv run` it works, too.", True), ("Once the environment is active:", False),
    ("The `X` environment variable activates logging.", True),
    ("Activate the environment:", False), ("Inside your virtualenv:", False),
    ("Then `source .venv/bin/activate`.", False),
])
@pytest.mark.parametrize("strict", [False, True])
def test_what_only_works_in_a_virtual_environment(tmp_path, monkeypatch, capsys, says: str, note: bool,
                                                  strict: bool) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "in_venv", {"thing"})
    missing = BlockResult(127, "bash: thing: command not found\n", 1, 0.1)
    no_venv = BlockResult(2, "error: No virtual environment found; run `uv venv`\n", 1, 0.1)
    repo = _make_repo(tmp_path)
    for install, use, results, said in (
            ("git --version", "thing run", [OK, missing, OK, missing, OK],
             "lines 8, 12: thing is only in the project's virtual environment"),
            ("git --version", "uv pip install x", [OK, no_venv, OK, OK],
             "line 8: `uv pip` needs a virtual environment")):
        FakeShell.results, FakeShell.calls = [*results], []
        _write(repo, f"```sh\n{install}\n```\n\n{says}\n\n```sh\n{use}\n```\n\n```sh\n{use} -v\n```\n")
        assert main(["run", str(repo), "--json", *["--strict"] * strict]) == int(note and strict)
        told = json.loads(capsys.readouterr().out)
        assert any(n.startswith(said) for n in told["notes"]) is (note and not strict), told["notes"]
        if note and strict:
            b = told["blocks"][1]
            assert "needs an active virtual environment, which the README doesn't mention" in b["detail"]
            assert (b["status"], b["reason"], b["supplied"]["status"]) == (
                "fail", "needs an active virtual environment", "pass")


@pytest.mark.parametrize(("text", "says"), [
    ("Add this to your `~/.bashrc`:", True),
    ("Add the following line to your shell configuration file.\n\n* bash", True),
    ("Put it in your shell profile", True), ("It adds a few words to your terminal:", False),
    ("Add a theme to your config:", False), ("The installer changed your `~/.bashrc`.", False),
    ("Add this to your `~/.bashrc`.\n\n## Use", False)])
def test_what_goes_into_a_startup_file_needs_a_new_terminal(text: str, says: bool) -> None:
    md = f"```sh\n./install.sh\n```\n\n{text}\n\n```sh\neval \"$(thing init bash)\"\n```\n"
    step = prepare_all(parse(md), md)[-1]
    assert cli._says_new_terminal(step, md) is says


@pytest.mark.parametrize(("origin", "cloned", "package", "shares", "slug", "also", "said"), [
    ("me/demo", "org/demo", "demo", True, "me/demo", "org/demo", "is the same project"),  # a fork
    ("me/demo", "org/demo", "", True, "me/demo", "org/demo", "is the same project"),
    ("me/demo", "org/demo", "other", True, "me/demo", None, "not in your copy"),
    # Another project of that name, or none that a reader could clone.
    ("me/demo", "org/demo", "demo", False, "me/demo", None, "not in your copy"),
    ("me/demo", "org/demo", "demo", None, "me/demo", None, "not in your copy"),
    ("org/demo", "org/demo", "demo", True, "org/demo", None, ""),
    ("me/demo", "org/tools", "demo", True, "me/demo", None, ""),
    # No remote yet.
    (None, "org/demo", "", None, "org/demo", None, "is the same project"),
    (None, "org/demo", "", True, "org/demo", None, "is the same project"),
    (None, "org/demo", "", False, None, None, "not in your copy"),
    (None, "org/tool_x", "tool-x", None, "org/tool_x", None, "is the same project"),
    (None, "org/demo", "tool-x", None, None, None, "not in your copy"),
    (None, "org/tools", "", None, None, None, ""),
    # One, but not at GitHub.
    ("https://gitlab.com/me/demo", "org/demo", "demo", None, None, None, "not in your copy"),
    ("https://gitlab.com/me/demo", "org/demo", "demo", True, "org/demo", None, "is the same project"),
])
def test_a_readme_that_clones_the_project_under_another_name(
        tmp_path, monkeypatch, capsys, origin, cloned, package, shares, slug, also, said) -> None:
    seen = []

    class Shell(FakeShell):
        def __init__(self, image, checkout, start_in_repo, **more) -> None:
            seen.append((checkout.slug, checkout.also, start_in_repo))

    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", Shell)
    repo = _make_repo(tmp_path)
    monkeypatch.setattr(cli, "shares_history", lambda path, slug: shares if slug == cloned else 1 / 0)
    url = origin if origin and ":" in origin else f"https://github.com/{origin}"
    remote = ["set-url", "origin", url] if origin else ["remove", "origin"]
    subprocess.run(["git", "-C", str(repo), "remote", *remote], check=True)
    (repo / "package.json").write_text(json.dumps({"name": f"@org/{package}"}))
    _write(repo, f"```sh\ngit clone https://github.com/{cloned}.git\n```\n")
    for output, note in (("Cloning into 'demo'...\n", said), ("fatal: could not read Username\n", "")):
        Shell.results, Shell.calls = [BlockResult(0, output, None, 0.1)], []
        assert main(["run", str(repo), "--json"]) == EXIT_PASS
        printed = capsys.readouterr()
        assert ("(it gets your copy" in printed.err) == (cloned in (slug, also))
        r = json.loads(printed.out)
        assert r["target"]["slug"] == (None if url == origin else origin)  # not the README's
        notes = [n for n in r["notes"] if "clones" in n]
        assert note in notes[0] if note else not notes
        behind = any(f"git pull https://github.com/{cloned}" in n for n in notes)
        assert behind == bool(note and shares is False)
    assert seen[0] == (slug, also, slug is None or cloned == "org/tools")
    assert main(["plan", str(repo)]) == EXIT_PASS
    assert said in " ".join(capsys.readouterr().out.split())
    if origin is None:
        shutil.rmtree(repo / ".git")  # a package's source, say, which may lack a part of the repo
        assert main(["plan", str(repo)]) == EXIT_PASS
        assert ("not in your copy" in " ".join(capsys.readouterr().out.split())) == bool(said)


@pytest.mark.parametrize(("script", "note"), [
    ("git clone -b dev https://github.com/example/demo", "at line 2 gets this project from GitHub"),
    ("sudo git clone https://github.com/example/demo", "at line 2 gets this project from GitHub"),
    ("git clone -b main https://github.com/example/demo", ""),
    ("git clone -b dev https://github.com/example/other", ""),
    ("curl -fsSL https://raw.githubusercontent.com/Example/demo/main/x.sh | sh", ""),
    ("curl https://raw.githubusercontent.com/example/demo/main/x.sh -fo x", "if example/demo isn't public"),
    ("curl -fL https://github.com/example/demo/archive/main.tar.gz -o x", "if example/demo isn't public"),
    ("curl https://raw.githubusercontent.com/example/demo2/main/x.sh -fo x", ""),
])
def test_what_comes_from_github_and_not_from_your_copy(tmp_path, monkeypatch, capsys, script, note) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    gone = BlockResult(22, "curl: (22) The requested URL returned error: 404\n", 1, 0.1)
    FakeShell.results = [gone if " x" in script and "curl" in script else OK]
    repo = _make_repo(tmp_path)
    _write(repo, f"```sh\n{script}\n```\n")
    main(["run", str(repo), "--json"])
    notes = [n for n in json.loads(capsys.readouterr().out)["notes"]
             if "GitHub, not" in n or "public yet" in n]
    assert note in notes[0] if note else not notes, notes


@pytest.mark.parametrize(("folder", "script", "name"), [
    ("workspace", "cd Demo\ncat hello.txt", "Demo"), ("demo-fix", "cd ./Demo/docs && ls", "Demo"),
    ("workspace", "cat hello.txt", "workspace"), ("workspace", "cd docs", "workspace"),
    ("workspace", "cd demo", "workspace"),  # a clone's folder is Demo
    ("workspace", "cd workspace\ncd Demo", "workspace"), ("workspace", "mkdir Demo\ncd Demo", "workspace"),
    ("Demo", "cd Demo", "Demo"),
])
def test_a_folder_with_another_name_than_the_repo(tmp_path, folder: str, script: str, name: str) -> None:
    repo = _make_repo(tmp_path, folder)  # its origin is Example/Demo
    _write(repo, f"```sh\n{script}\n```\n")
    loaded = cli._load(cli._parser().parse_args(["plan", str(repo)]), str(tmp_path / "tmp"))
    assert loaded.checkout.name == name


@pytest.mark.docker
@pytest.mark.parametrize("origin", [None, "https://github.com/me/demo-python.git"])
def test_a_clone_with_a_blank_for_the_owner_gets_the_project(tmp_path, base_image, capsys, origin) -> None:
    repo = _make_repo(tmp_path)
    remote = ["set-url", "origin", origin] if origin else ["remove", "origin"]
    subprocess.run(["git", "-C", str(repo), "remote", *remote], check=True)
    (repo / "demo").mkdir()
    (repo / "demo" / "in.txt").write_text("x\n")
    _write(repo, "```sh\ngit clone https://github.com/yourusername/demo.git\ncd demo\ncat hello.txt\n```\n")
    assert main(["run", str(repo), "--json"]) == EXIT_PASS
    r = json.loads(capsys.readouterr().out)
    assert (r["blocks"][0]["reason"], r["blocks"][0]["exit_code"]) == ("placeholder", 0)
    assert r["target"]["slug"] == (origin and "me/demo-python") and "`yourusername`" in " ".join(r["notes"])


@pytest.mark.docker
def test_cd_into_the_repo_works_unless_it_has_such_a_folder(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\ncd demo\ncat hello.txt\n```\n\n```sh\ncd demo\ncat hello.txt\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS, capsys.readouterr().out
    (repo / "demo").mkdir()
    (repo / "demo" / "in.txt").write_text("x\n")
    _write(repo, "```sh\ncd demo\ncat in.txt\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS, capsys.readouterr().out
    # Its package, often: what the block needs there is only in the repo itself.
    _write(repo, "```sh\ncd demo\ncat hello.txt demo/in.txt\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS, capsys.readouterr().out
    _write(repo, "```sh\ncd demo\ncat hello.txt in.txt || pwd\n```\n")
    capsys.readouterr()
    assert main(["run", "--json", str(repo)]) == EXIT_PASS
    assert "/demo/demo\n" in json.loads(capsys.readouterr().out)["blocks"][0]["output_tail"] + "\n"


@pytest.mark.parametrize(("command", "output", "status"), [
    ("git pull", "You are not currently on a branch.", "couldn't-verify"),
    ("git checkout main", "error: pathspec 'main' did not match any file(s) known to git", "couldn't-verify"),
    ("git pull origin main", "Need to specify how to reconcile divergent branches.", "couldn't-verify"),
    ("git pull origin gone", "fatal: couldn't find remote ref gone", "fail"),
    ("cat x", "error: pathspec 'x' did not match any file(s) known to git", "fail"),
])
def test_a_branch_that_only_cis_checkout_lacks(
        tmp_path, fake_run, command: str, output: str, status: str) -> None:
    failed = BlockResult(1, output + "\n", 1, 0.1)
    md = f"```sh\n{command}\n```\n"
    assert fake_run(md, failed)[1][0]["status"] == "fail"
    subprocess.run(["git", "-C", str(tmp_path / "demo"), "checkout", "-q", "--detach"], check=True)
    assert fake_run(md, failed)[1][0]["status"] == status
    other = "```sh\ngit clone https://github.com/a/b && cd b\n```\n\n"
    assert fake_run(other + md, OK, failed)[1][1]["status"] == "fail"


def test_the_projects_own_clone_is_still_cis_checkout(tmp_path, fake_run) -> None:
    fake_run("```sh\nls\n```\n", OK)
    git = ["git", "-C", str(tmp_path / "demo")]
    subprocess.run([*git, "remote", "set-url", "origin", "https://github.com/o/demo.git"], check=True)
    subprocess.run([*git, "checkout", "-q", "--detach"], check=True)
    failed = BlockResult(1, "error: pathspec 'main' did not match any file(s) known to git\n", 1, 0.1)
    for slug, status in (("o/demo", "couldn't-verify"), ("a/b", "fail")):
        md = f"```sh\ngit clone https://github.com/{slug}\n```\n\n```sh\ngit checkout main\n```\n"
        assert [b["status"] for b in fake_run(md, OK, failed)[1]] == ["pass", status]


IN_THE_WAY = ("error: Your local changes to the following files would be overwritten by merge:\n"
              "\ta b.md\n\tdocs/x.md\nPlease commit your changes or stash them before you merge.\nAborting")


@pytest.mark.parametrize(("command", "output", "why"), [
    ("git pull upstream main", IN_THE_WAY, "changes that aren't committed, in docs/x.md"),
    ("cd . && git merge origin/main", IN_THE_WAY, "changes that aren't committed, in docs/x.md"),
    ("git merge origin/main", IN_THE_WAY.replace("docs/x.md", "made.md"), None),  # by the README itself
    ("git switch old", "error: The following untracked working tree files would be overwritten by checkout:\n"
     "\tnotes.txt\n\tdocs/x.md\nPlease move or remove them before you switch branches.",
     "changes that aren't committed, in docs/x.md and 1 more"),
    ("git rebase main",
     "error: cannot rebase: You have unstaged changes.\nerror: Please commit or stash them.",
     "changes that aren't committed"),
    ("git rebase origin/main", "CONFLICT (content): Merge conflict in x\nerror: could not apply 1a2b3c4... y",
     "it may not have the project's newest commits, or has others"),
    ("git merge mine", "CONFLICT (content): Merge conflict in x",
     "it may not have the project's newest commits, or has others"),
    *((command, "CONFLICT (content): Merge conflict in x",
       "it may not have the project's newest commits, or has others")
      for command in ("git rebase", "git merge main", "git merge template/main", "git merge made main")),
    # Of a branch of the README's own.
    ("git switch -qc made; git merge made", "CONFLICT (content): Merge conflict in x", None),
    ("sudo -u git -H git switch old", IN_THE_WAY, "changes that aren't committed, in docs/x.md"),
    ("git worktree add ../x -b mine", "fatal: a branch named 'mine' already exists",
     "it has that branch already"),
    ("git merge --ff-only origin/main", "fatal: Not possible to fast-forward, aborting.",
     "it may not have the project's newest commits, or has others"),
    ("git checkout -b mine", "fatal: a branch named 'mine' already exists", "it has that branch already"),
    ("git checkout -b other", "fatal: a branch named 'other' already exists", None),
    ("git switch gone", "fatal: invalid reference: gone", None),
    ("cat x", IN_THE_WAY, None),
])
def test_git_stops_at_what_only_the_users_copy_has(
        fake_run, monkeypatch, command: str, output: str, why: str | None) -> None:
    monkeypatch.setattr(FakeShell, "copy", Copy(
        changed=frozenset({"docs/x.md"}), new=frozenset({"notes.txt"}), branches=frozenset({"mine"})))
    failed = BlockResult(1, output + "\n", 1, 0.1)
    block = fake_run(f"```sh\n{command}\n```\n", failed)[1][0]
    if why is None:
        assert block["status"] == "fail"
    else:
        assert (block["status"], block["reason"]) == ("couldn't-verify", "your copy")
        assert block["detail"] == f"your copy: {why} (exit 1 at line 2)"
    # In another repo it isn't the user's copy.
    for other in "git clone https://github.com/a/b && cd b", "mkdir b && cd b && git init":
        md = f"```sh\n{other}\n```\n\n```sh\n{command}\n```\n"
        assert fake_run(md, OK, failed)[1][1]["status"] == "fail"


@pytest.mark.parametrize("command", ["git submodule init", "git commit --allow-empty -m init"])
def test_only_git_init_makes_another_repo(fake_run, monkeypatch, command: str) -> None:
    monkeypatch.setattr(FakeShell, "copy", Copy(branches=frozenset({"mine"})))
    failed = BlockResult(128, "fatal: a branch named 'mine' already exists\n", 1, 0.1)
    md = f"```sh\n{command}\n```\n\n```sh\ngit switch -c mine\n```\n"
    assert fake_run(md, OK, failed)[1][1]["reason"] == "your copy"


def test_a_new_file_is_no_change_that_a_rebase_refuses(fake_run, monkeypatch) -> None:
    monkeypatch.setattr(FakeShell, "copy", Copy(new=frozenset({"notes.txt"})))
    failed = BlockResult(128, "error: cannot pull with rebase: You have unstaged changes.\n", 1, 0.1)
    assert fake_run("```sh\ngit pull --rebase origin dev\n```\n", failed)[1][0]["status"] == "fail"


@pytest.mark.docker
def test_your_changes_are_not_in_the_way_of_git(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        *args], check=True, capture_output=True)
    git("checkout", "-qb", "old")
    (repo / "hello.txt").write_text("old\n")
    git("commit", "-qam", "old")
    git("checkout", "-q", "main")
    git("update-ref", "refs/remotes/origin/main", "old")  # GitHub's is ahead
    git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    git("checkout", "-qb", "feature")
    git("commit", "-q", "--allow-empty", "-m", "mine")
    (repo / "hello.txt").write_text("edited\n")
    (repo / "docs").mkdir()
    # example/demo isn't on GitHub, so no real `git pull` works.
    (repo / "docs" / "team.md").write_text(
        "```sh\ngit switch main\ngit pull\ngit switch -c feature\ngit switch -c mine\ncat hello.txt\n```\n\n"
        "```sh\ngit merge origin/main\n```\n")
    assert main(["run", "--strict", str(repo / "docs" / "team.md"), "--json"]) == EXIT_PASS
    r = json.loads(capsys.readouterr().out)
    assert [b["detail"] for b in r["blocks"]] == [
        "your copy: it has that branch already (exit 128 at line 4)",
        "your copy: changes that aren't committed, in hello.txt (exit 2 at line 10)"]
    assert "Already on 'main'" in r["blocks"][0]["output_tail"]
    assert "Already up to date." in r["blocks"][0]["output_tail"]


def test_the_report_names_the_file_that_was_run(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    page = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(page))
    repo = _make_repo(tmp_path)
    (repo / "docs").mkdir()
    md = "```sh\ngit clone https://github.com/example/demo.git\n```\n\n```sh\nmake x\n```\n"
    for name in "README.md", "docs/SETUP.md":
        (repo / name).write_text(md)
        FakeShell.results = [OK, BlockResult(2, "make: *** [x] Error 1\n", 1, 0.1)]
        assert main(["run", "--strict", "--annotations", str(repo), "--file", name]) == EXIT_FAIL
        out = capsys.readouterr().out
        assert main(["plan", str(repo), "--file", name]) == EXIT_PASS
        text = "\n".join([out, capsys.readouterr().out, page.read_text()])
        page.unlink()
        if name == "README.md":
            assert "\nREADME: probably broken" in out and text.count("the README") >= 6
            assert "title=README step fails" in out
        else:
            assert "\ndocs/SETUP.md: probably broken" in out and "README" not in text
            assert "can be SETUP.md's mistake" in out and "If SETUP.md is right, put" in out
            assert "because SETUP.md clones the project itself" in text and "title=Step fails" in out


@pytest.mark.parametrize(("file", "said"), [
    ("README.md", "The README's own, .github/README.md: this README, the READMEs"),
    ("docs/readme.markdown", "The README's own, .github/README.md: this README, the READMEs"),
    ("docs/a\\1.md", "a\\1.md's own, .github/README.md: a\\1.md, the READMEs"),
])
def test_about(file: str, said: str) -> None:
    assert report.about(file, "The README's own, .github/README.md: this README, the READMEs") == said
    assert report.about(file, "the README.md at the top") == "the README.md at the top"


@pytest.mark.parametrize(("error", "said"), [
    (None, "`import demo` works"),
    ("ImportError: no y", "`import demo` fails: ImportError: no y"),
    ("RuntimeError: No CUDA GPUs are available", ""),  # not here, but that isn't the package's fault
])
def test_a_readme_that_only_installs_gets_an_import(
        tmp_path, monkeypatch, capsys, error: str | None, said: str) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "imported", Import("demo", error))
    repo = _make_repo(tmp_path)
    for command, notes in ("pip install demo", 1), ("pip install demo && demo run", 0):
        _write(repo, f"```sh\n{command}\n```\n")
        FakeShell.results = [OK]
        assert main(["run", "--strict", str(repo), "--json"]) == 0
        data = json.loads(capsys.readouterr().out)
        assert (len(data["notes"]), data["import"] is not None) == (notes, bool(notes and said))
        assert not notes or said in data["notes"][0]


def test_a_note_if_the_installed_package_lacks_what_an_example_uses(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "misfits", "unrot-example\t7\t7\tdemo.x\ta\tdemo 1.2 has no `demo.x.a`\n")
    repo = _make_repo(tmp_path)
    example = "```python\nimport demo.x\n```\n"
    readme = (f"```sh\npip install demo\ndemo run\n```\n\n{example}\n"
              f"## Contributing\n\n{example.replace('x', 'y')}")

    def run(result: BlockResult, requires: str) -> tuple[str, list[str], bool]:
        (repo / "pyproject.toml").write_text(f'[project]\nname = "demo"\nrequires-python = "{requires}"\n')
        _write(repo, readme)
        FakeShell.results, FakeShell.calls = [result], []
        main(["run", str(repo), "--json"])
        data = json.loads(capsys.readouterr().out)
        return data["verdict"], data["notes"], ("check_examples", ["demo"], [7]) in FakeShell.calls

    note = "line 7: demo 1.2 has no `demo.x.a`"
    assert run(OK, ">=3.9") == ("pass", [note], True)
    assert run(OK, ">=3.99") == ("pass", [], False)  # pip may have brought an old release
    with monkeypatch.context() as m:  # a README built to be slow: the run is done all the same
        m.setattr(cli, "python_examples", lambda blocks: time.sleep(5))
        m.setattr(cli, "PLAN_TIMEOUT", 1)
        assert run(OK, ">=3.9") == ("pass", [], False)
    verdict, notes, asked = run(BlockResult(1, "no", 1, 0.1), ">=3.9")
    assert verdict != "pass" and note in notes and asked  # what was installed is the same
    plain, readme = readme, readme.replace("install demo\n", "install demo\npip install demo==0.9\n")
    assert run(OK, ">=3.9") == ("pass", [], False)  # another way to install, with an older release
    with monkeypatch.context() as m:
        m.setattr(FakeShell, "newest", True)
        assert run(OK, ">=3.9")[:2] == ("pass", [note])
    wrong = "```python\nimport demo\ndemo.run(true)\n```\n"  # with any release
    readme = readme.replace("## Contributing", f"{wrong}\n## Contributing")
    verdict, notes, asked = run(OK, ">=3.9")
    assert (verdict, asked) == ("pass", False) and ["uses `true`" in n for n in notes] == [True]
    readme = plain
    (repo / "pyproject.toml").write_text('[tool.poetry]\nname = "demo"\ndependencies.python = "^3.99"\n')
    FakeShell.results, FakeShell.calls = [OK], []
    assert main(["run", str(repo)]) == EXIT_PASS and not FakeShell.calls[1:]
    # In what is left of the README's time, and after the import of the package itself.
    readme = readme.replace("demo run\n", "")
    monkeypatch.setattr(FakeShell, "misfit_limits", [])
    monkeypatch.setattr(FakeShell, "try_import", lambda self, names: self.calls.append(("try_import",)))
    capsys.readouterr()
    run(OK, ">=3.9")
    assert [c[0] for c in FakeShell.calls][-3:] == ["try_import", "check_examples", "try_start"]
    FakeShell.results = [OK]
    main(["run", str(repo), "--total-timeout", "20"])
    assert FakeShell.misfit_limits[0] == 60 and 0 < FakeShell.misfit_limits[1] <= 20


def test_a_note_if_the_text_of_an_example_shows_that_it_cant_work(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    repo = _make_repo(tmp_path)
    example = "```python\nimport demo\ndemo.run(true)\ndemo.run(1))\n```\n"
    _write(repo, f"```sh\npip install demo\ndemo run\n```\n\n{example}\n## Contributing\n\n{example}")
    FakeShell.results = [OK]
    assert main(["run", str(repo), "--json"]) == EXIT_PASS
    assert json.loads(capsys.readouterr().out)["notes"] == [
        "line 9 isn't valid Python: unmatched ')'", "line 8 uses `true`, which Python spells `True`"]
    _write(repo, f"```sh\npip install demo\ndemo run\n```\n\n<!-- unrot: skip -->\n{example}")
    FakeShell.results = [OK]
    assert main(["run", str(repo), "--json"]) == EXIT_PASS
    assert not json.loads(capsys.readouterr().out)["notes"]


def test_a_program_that_no_step_ran_is_loaded(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    lost = Start("demo", "demo.cli", "ModuleNotFoundError: No module named 'x.y'", "x", "x")
    monkeypatch.setattr(FakeShell, "starts", [
        Start("demo-win", "demo.win", "ModuleNotFoundError: No module named 'winreg'"), lost])
    repo = _make_repo(tmp_path)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n')

    def run(use: str, result: BlockResult = OK, says: str = "") -> tuple[str, bool]:
        _write(repo, f"```sh\npip install demo\n```\n\n{says}\n\n```sh\n{use}\n```\n")
        FakeShell.results, FakeShell.calls = [OK, result], []
        main(["run", str(repo), "--json"])
        return json.loads(capsys.readouterr().out)["verdict"], any(
            c[:2] == ("try_start", "demo") for c in FakeShell.calls)

    assert run("demo --token your-token") == ("fail", True)
    assert run("uvx demo --token your-token") == ("fail", True)
    assert run("demo --token your-token", says="Get x.y first.") == ("works-so-far", True)
    assert run("demo") == ("pass", False)
    assert run("other --token your-token") == ("works-so-far", True)  # no more than a note
    # Only contributors are told to run it.
    assert run("other --token your-token\n```\n\n## Contributing\n\nCall `demo --x`.\n\n"
               "```sh\ndemo --token your-token") == ("works-so-far", False)
    # As the last question about the package: one that hangs takes the shell with it.
    run("demo --token your-token\n```\n\n```python\nfrom demo import x")
    asked = [c[0] for c in FakeShell.calls]
    assert asked.index("check_examples") < asked.index("try_start")
    with monkeypatch.context() as m:  # another release of it is a note of its own
        m.setattr(FakeShell, "old", OldRelease(Release("demo", "1.0", "3.12.3"), "2.0", ">=3.13"))
        (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nrequires-python = ">=3.13"\n')
        assert run("demo --token your-token") == ("works-so-far", False)
    # If a step of the README's failed, only what gets an environment of its own is tried.
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    for settings, verdict, asked_for in (
            ('{"command": "demo"}', "couldn't-verify", []),
            ('{"command": "uvx", "args": ["demo"]}', "fail", [("demo", "demo")])):
        _write(repo, f"```sh\nmake x\n```\n\n```json\n{settings}\n```\n")
        FakeShell.results, FakeShell.calls = [BlockResult(1, "odd\n", 1, 0.1)], []
        main(["run", str(repo), "--json"])
        assert json.loads(capsys.readouterr().out)["verdict"] == verdict
        assert [c[1:] for c in FakeShell.calls if c[0] == "try_start"] == asked_for

    # Named in passing, and run elsewhere: that line is it.
    _write(repo, "```sh\npip install demo\n```\n\nIt has a `demo` command.\n\n```sh\npipx run demo\n```\n")
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    FakeShell.results, FakeShell.calls = [OK, OK], []
    main(["run", str(repo), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert ([b["line"] for b in data["blocks"] if b["status"] == "fail"], data["wont_start"]) == ([8], None)

    # A contributor's clone took the place of the release, which may be fine.
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    for more, alone, verdict in (("", [lost], "fail"), ("", [], "works-so-far"),
                                 ("pip install -r /path/to/x.txt\n", [lost], "couldn't-verify")):
        _write(repo, f"```sh\npip install demo\n```\n\n```sh\n{more}demo --token your-token\n```\n\n"
                     "## Contributing\n\n```sh\npip install -q -e .\n```\n")
        monkeypatch.setattr(FakeShell, "try_start",
                            lambda self, *asked, there=alone: there if asked[4] == "demo" else [lost])
        FakeShell.results = [OK, OK]
        main(["run", str(repo), "--json"])
        assert json.loads(capsys.readouterr().out)["verdict"] == verdict


def test_what_an_app_of_the_readers_is_to_start(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    lost = Start("demo", "demo.main", "AttributeError: 'Server' object has no attribute 'x'", "lib", "lib",
                 "2.0")
    monkeypatch.setattr(FakeShell, "starts", [lost])
    repo = _make_repo(tmp_path)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n')

    def run(command: str, *steps: tuple[str, BlockResult], more: str = "", above: str = "",
            options: tuple[str, ...] = ()) -> tuple[str, list[int], int]:
        text = "".join(f"```sh\n{step}\n```\n\n" for step, _ in steps) + above
        words = command.split()
        settings = json.dumps({"command": words[0], "args": words[1:]})
        _write(repo, f"An MCP server.\n\n{text}```json\n{settings}\n```\n{more}")
        FakeShell.results, FakeShell.calls = [result for _, result in steps], []
        main(["run", str(repo), "--json", *options])
        data = json.loads(capsys.readouterr().out)
        return data["verdict"], [b["line"] for b in data["blocks"] if b["status"] == "fail"], len(
            [c for c in FakeShell.calls if c[0] == "try_start"])

    odd = BlockResult(1, "odd\n", 1, 0.1)
    install = ("pip install demo", OK)
    assert run("uvx demo --all", install) == ("fail", [8], 1)
    # It has an environment of its own, so another step has no part in it.
    assert run("uvx demo", install, ("make x", odd)) == ("fail", [12], 1)
    # The README's author knows: it isn't out yet, say.
    assert run("uvx demo", install, above="<!-- unrot: skip -->\n") == ("pass", [], 0)
    assert run("uvx demo", install, options=("--skip-line", "8")) == ("pass", [], 0)
    # The README's own lines start it, or another release, or it isn't the project's.
    assert run("uvx demo", ("uvx demo", OK))[:2] == ("pass", [])
    assert run("uvx demo==1.0", install)[:2] == ("pass", [])
    assert run("uvx other", install)[:2] == ("pass", [])
    # The README may know.
    assert run("uvx demo", install, more="\nIt needs lib<2.\n")[:2] == ("pass", [])
    monkeypatch.setattr(FakeShell, "starts", [])
    assert run("uvx demo", install) == ("pass", [], 1)


def test_a_command_in_a_table_that_the_program_does_not_have(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    repo = _make_repo(tmp_path)

    def run(text: str) -> tuple[str, list[str]]:
        _write(repo, f"```sh\npip install demo\n```\n\n{text}\n")
        FakeShell.results, FakeShell.calls = [OK], []
        main(["run", str(repo), "--json"])
        data = json.loads(capsys.readouterr().out)
        return data["verdict"], [n for n in data["notes"] if "has no command" in n]

    said = "the installed `demo` has no command `gone`, only go"
    table = "| Command | |\n|---|---|\n| `demo gone <x>` | y |\n| `demo go` | z |"
    assert run(f"{table}\n\nOr `demo gone --all`.") == ("pass", [f"lines 7, 10: {said}"])
    assert run("Run `demo gone`.") == ("pass", [f"line 5: {said}"])
    assert run("`demo gone` was removed in 2.0.") == ("pass", [])
    assert run("## Contributing\n\nRun `demo gone`.") == ("pass", [])
    assert run("Run `demo go`, `demo`, `gone` or `other gone`.") == ("pass", [])
    # Nobody knows what a plugin adds.
    assert run("Run `demo gone`.\n\n```sh\npip install <your-plugin>\n```")[1] == []


def test_the_registries_are_asked_for_what_did_not_run(fake_run, monkeypatch) -> None:
    md = "```sh\npip install demo\n```\n\n```sh\ncat mine.txt\npipx install demo-pro\n```\n"
    lost = BlockResult(1, "cat: mine.txt: No such file or directory\n", 1, 0.1)
    ask = ("ask_registries", "pypi:demo-pro")
    for says, status in ("gone pypi:demo-pro\n", "fail"), ("", "couldn't-verify"):
        monkeypatch.setattr(FakeShell, "registries", says)
        _, blocks, calls = fake_run(md, OK, lost, strict=False)
        assert blocks[1]["status"] == status and ask in calls
    # A step that ran out of time took the container with it.
    began: list[object] = []
    monkeypatch.setattr(FakeShell, "registries", "gone pypi:demo-pro\n")
    monkeypatch.setattr(FakeShell, "container_id", None)
    monkeypatch.setattr(FakeShell, "__init__", lambda self, *args, **more: began.append(more.get("checkout")))
    slow = BlockResult(None, "", 1, 180.0, timed_out=True)
    _, blocks, calls = fake_run(md, OK, slow, strict=False)
    assert blocks[1]["status"] == "fail" and ask in calls and len(began) == 2 and began[1] is None
    # Not if all ran.
    _, blocks, calls = fake_run(md, OK, OK, strict=False)
    assert blocks[1]["status"] == "pass" and ask not in calls


@pytest.mark.parametrize("says", ["`uv sync` makes a virtual environment.", "Or use `uv venv`."])
def test_a_virtual_environment_that_nobody_is_told_to_activate(says: str) -> None:
    [step] = prepare_all(parse(md := f"{says}\n\n```sh\nthing run\n```\n"), md)
    assert not cli._says_venv(step, md, "thing") and cli._says_venv(step, md, UV_PIP)


@pytest.mark.parametrize(("makes", "says"), [
    ("uv venv", True), ("uv venv .venv", True), ("uv venv --python 3.12", True), ("uv venv env", False),
    ("python3 -m venv env", False), ("uv venv env && source env/bin/activate", True)])
def test_uv_finds_only_a_virtual_environment_with_the_usual_name(makes: str, says: bool) -> None:
    [step] = prepare_all(parse(md := f"Virtual environment:\n\n```sh\n{makes}\nuv pip install x\n```\n"), md)
    assert cli._says_venv(step, md, UV_PIP) is says


def test_a_module_that_starts_in_the_readers_uv_project(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    lost = Start("", "demo.main", "ModuleNotFoundError: No module named 'no_such'", "no_such")
    repo = _make_repo(tmp_path)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\n')
    for has, there, verdict in ((set(), [], "fail"), ({"demo"}, [], "pass"), ({"demo"}, [lost], "fail")):
        _write(repo, "```sh\npip install demo\n```\n\n```sh\nuv add demo x\n```\n\n"
                     "```python\nfrom demo.main import run\n```\n")
        answers = iter([[lost], there])
        monkeypatch.setattr(FakeShell, "in_venv", has)
        monkeypatch.setattr(FakeShell, "try_start", lambda self, *asked, a=answers: next(a))
        FakeShell.results = [OK, OK]
        main(["run", str(repo), "--json"])
        assert json.loads(capsys.readouterr().out)["verdict"] == verdict, (has, there)


def test_a_program_that_is_not_there_for_whoever_fills_the_blanks_in(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "commands", ("demo", "demo-check"))
    monkeypatch.setattr(FakeShell, "absent", {"builder", "kubectl", "other", "claude", "my-app"})
    monkeypatch.setattr(FakeShell, "packages_of", lambda self, names: ("demo",))
    repo = _make_repo(tmp_path)

    def notes(use: str, more: str = "") -> list[str]:
        _write(repo, f"```sh\npip install demo\n```\n\n```sh\n{use}\n```\n{more}")
        FakeShell.results = [OK, OK]
        main(["run", str(repo), "--json"])
        return [n for n in json.loads(capsys.readouterr().out)["notes"] if "there is no command" in n]

    said = "there is no command `builder` after the README's installs, only `demo`, `demo-check`"
    assert notes("builder --out <your-folder>") == [f"line 6: {said}"]
    assert notes("ls\nbuilder --out <your-folder>\nother") == [f"line 7: {said}"]
    for use, more in (("demo --out <your-folder>", ""), ("kubectl get <your-pod>", ""),
                      ("claude mcp add demo <your-folder>", ""), ("my-app --out <your-folder>", ""),
                      ("BUILD=1 builder <your-folder>", ""), ("builder <your-folder>", "You need `builder`."),
                      ("builder <your-folder>", "```sh\nnpm install -g builder\n```\n"),
                      ("builder <your-folder>", '```toml\nbuilder = "my_app:main"\n```\n'),
                      ("pip install <your-plugin>\nbuilder x", ""), ("builder x", "")):
        assert notes(use, more) == [], use
    monkeypatch.setattr(FakeShell, "packages_of", lambda self, names: ())
    assert notes("builder --out <your-folder>") == []


def test_a_line_that_the_programs_own_parser_refuses(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    repo = _make_repo(tmp_path)

    def run(use: str, *results: BlockResult, more: str = "") -> tuple[str, list[int]]:
        _write(repo, f"```sh\npip install demo\n```\n\n```sh\n{use}\n```\n{more}")
        FakeShell.results, FakeShell.calls = [OK, *results], []
        main(["run", str(repo), "--json"])
        data = json.loads(capsys.readouterr().out)
        return data["verdict"], [b["line"] for b in data["blocks"] if b["status"] == "fail"]

    blank = "demo go --key your-key\n"
    assert run(blank) == ("works-so-far", [])
    assert run(f"{blank}demo gone x.csv") == ("fail", [7])
    assert run("demo gone --gpus all") == ("fail", [6])
    # That it went wrong for something else first doesn't help it.
    assert run("demo gone x", BlockResult(1, "odd\n", 1, 0.1)) == ("fail", [6])
    # Nobody knows what a plugin adds, a contributor may have another version, and settings have aliases.
    assert run(f"pip install <your-plugin>\n{blank}demo gone x") == ("works-so-far", [])
    assert run(blank, OK, more="\n## Contributing\n\n```sh\ndemo gone --key your-key\n```\n")[0] != "fail"
    assert run(f"{blank}demo gone x", more='\n```json\n{"gone": "go --all"}\n```\n') == ("works-so-far", [])
    # An extra that couldn't be installed may bring it.
    more = "pip install 'demo[more]'\n```\n\n```sh\ndemo gone x"
    assert run(more, BlockResult(1, "odd\n", 1, 0.1), BlockResult(2, "odd\n", 1, 0.1))[1] == []
    assert run(more, OK, BlockResult(2, "odd\n", 1, 0.1))[1] == [10]
    # The project itself is there already.
    assert run(f"pip install git+https://github.com/o/demo@<tag>\n{blank}demo gone x") == ("fail", [8])
    # What passed isn't asked about.
    run("demo gone x", OK)
    assert "refusals" not in [c[0] for c in FakeShell.calls]


@pytest.mark.parametrize("ends", ["\n", "\r\n", "\r"])
def test_the_line_ends_of_the_readme_make_no_difference(tmp_path, monkeypatch, capsys, ends) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    repo = _make_repo(tmp_path)
    # What the reader's own settings call a task is no mistake.
    readme = ("```sh\npip install demo\n```\n\n```yaml\ntasks:\n  - name: gone\n```\n\n"
              "```sh\ndemo gone --key your-key\n```\n")
    (repo / "README.md").write_bytes(readme.replace("\n", ends).encode())
    FakeShell.results = [OK]
    assert main(["run", str(repo), "--json"]) == EXIT_PASS
    data = json.loads(capsys.readouterr().out)
    assert (data["verdict"], [b["start_line"] for b in data["blocks"]]) == ("works-so-far", [2, 6, 11])


def test_a_program_that_the_readme_never_runs_is_only_a_note(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "commands", ("demo-srv",))
    monkeypatch.setattr(FakeShell, "starts", [
        Start("demo-srv", "demo.cli", "ModuleNotFoundError: No module named 'x.y'", "x", "x", "2.1")])
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\npip install demo\n```\n")
    FakeShell.results = [OK]
    assert main(["run", str(repo), "--json"]) == EXIT_PASS
    data = json.loads(capsys.readouterr().out)
    assert data["wont_start"] is None and (
        "the README installs a program that it never has anyone run, `demo-srv`, and that can't start: it "
        "needs `x.y`, which the installed x 2.1 doesn't have") in data["notes"]


_SETTINGS = '```json\n{"command": "demo-x"}\n```\n'


@pytest.mark.parametrize(("readme", "code", "requires", "blamed"), [
    (_SETTINGS, "import no_such", "", 6),
    ("```python\nfrom demo_x.cli import main\n```\n", "import no_such", "", 6),
    # An extra, by a name that packages share.
    ('| Gemini | `pip install "demo-x[gemini]"` |\n|---|---|\n\n```python\nimport demo_x.cli\n```\n',
     "from google import genai", "", None),
    # What only its host has, or the reader's own app.
    ("Install the Clover framework first.\n\n```python\nimport demo_x.cli\n```\n", "import rospy", "", None),
    ("If your app uses LangChain:\n\n```python\nimport demo_x.cli\n```\n",
     "from langchain_core.callbacks import X", "", None),
    (f"macOS only.\n\n{_SETTINGS}", "from EventKit import X", "y; sys_platform == 'darwin'", None),
    # A held-back step writes it.
    ("This writes `schema.py`:\n\n```sh\npython get.py --token <your-token>\n```\n\n"
     "```python\nimport demo_x.cli\n```\n", "from demo_x.schema import X", "", None),
    # A step that wasn't run brings it.
    ("```python\n!pip install no-such-too\nimport demo_x.cli\n```\n", "import no_such", "", None),
    ("<!-- unrot: skip -->\n```sh\npip install more\n```\n\n```python\nimport demo_x.cli\n```\n",
     "import no_such", "", None),
    ("```python\nimport demo_x.cli\n```\n\nmacOS:\n\n```sh\nbrew install more\n```\n",
     "import no_such", "", 6),
    # The function that a decorator hides is in this module, not in the decorator's.
    (_SETTINGS, "from lib_y.wrap import wrap\n@wrap\ndef main():\n    from .app import run", "", None),
    (_SETTINGS, "from lib_y.wrap import wrap\n@wrap\ndef main():\n    from no_such import run", "", 6),
    # Only what a contributor installed can't start.
    ('```json\n{"command": "uvx", "args": ["demo-x"]}\n```\n\n## Development\n\n```sh\npip install -q -e .\n'
     "```\n", "from demo_x._pages import X", "", None),
    # Not run, another program, and a version that nobody tried.
    ('```toml\ndependencies = ["demo-x"]\n```\n', "import no_such", "", None),
    ('```json\n{"command": "docker", "args": ["run", "demo-x"]}\n```\n', "import no_such", "", None),
    ('```json\n{"command": "uvx", "args": ["--from", "demo-x==0.9", "demo-x"]}\n```\n',
     "import no_such", "", None),
    # The README knows about it.
    (_SETTINGS, "import lib_y.gone", "", 6),
    (f'{_SETTINGS}\nIf it stops with an import error: install `"lib-y<2"`.\n', "import lib_y.gone", "", None),
])
def test_who_is_blamed_for_a_program_that_cant_start(
        readme: str, code: str, requires: str, blamed: int | None, tmp_path, monkeypatch, capsys) -> None:
    there = tmp_path / "installed"
    for name, module, needs in ("demo-x", "demo_x", requires), ("lib-y", "lib_y", ""):
        info = there / f"{module}-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n"
                                       + f"Requires-Dist: {needs}\n" * bool(needs))
        (info / "top_level.txt").write_text(f"{module}\n")
        (there / module).mkdir()
        (there / module / "__init__.py").touch()
    (there / "demo_x-1.0.dist-info/entry_points.txt").write_text(
        "[console_scripts]\ndemo-x = demo_x.cli:main\n")
    (there / "demo_x/cli.py").write_text(code + "\ndef main(): pass\n" * ("def main" not in code))
    (there / "demo_x/app.py").write_text("def run(): pass\n")
    (there / "lib_y/wrap.py").write_text(
        "import functools\ndef wrap(f):\n    @functools.wraps(f)\n    def g(): f()\n    return g\n")
    (there / "google").mkdir()
    monkeypatch.setenv("PYTHONPATH", str(there))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)

    def try_start(self, names, programs, modules, timeout, package="", app=None) -> list[Start]:
        if package:
            return []  # it isn't on PyPI
        return read_starts(subprocess.run(["bash", "-c", start_command(names, programs, modules)],
                                          text=True, capture_output=True, check=True).stdout)
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "commands", ("demo-x",))
    monkeypatch.setattr(FakeShell, "try_start", try_start)
    repo = _make_repo(tmp_path)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo-x"\n')
    _write(repo, f"```sh\npip install .\n```\n\n{readme}")
    FakeShell.results = [OK, OK]
    main(["run", str(repo), "--json"])
    r = json.loads(capsys.readouterr().out)
    assert [b["line"] for b in r["blocks"] if b["status"] == "fail"] == [blamed] * (blamed is not None)
    assert r["wont_start"] is None


def test_a_note_if_pip_took_an_old_release_for_its_python(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    old = OldRelease(Release("demo", "1.0", "3.12.3"), "2.0", ">=3.13")
    repo = _make_repo(tmp_path)

    def run(requires: str, command: str = "pip install demo", result: BlockResult = OK,
            old: OldRelease | None = old, table: str = "project") -> tuple[str, str, list[str]]:
        (repo / "pyproject.toml").write_text(f'[{table}]\nname = "Demo"\n{requires}\n')
        _write(repo, f"```sh\n{command}\ndemo run\n```\n")
        monkeypatch.setattr(FakeShell, "old", old)
        monkeypatch.setattr(FakeShell, "asked", [])
        FakeShell.results = [result]
        main(["run", *["--strict"] * strict, str(repo), "--json"])
        data = json.loads(capsys.readouterr().out)
        return data["verdict"], " ".join(data["notes"]), FakeShell.asked

    strict = True
    new = 'requires-python = ">=3.13"'
    note = ("the README installed demo 1.0, not the newest, 2.0: that one needs Python >=3.13, and with "
            "Python 3.12, as here, a reader gets the older one without a warning")
    assert run(new) == ("pass", note, ["demo"])
    assert run('dependencies.python = "^3.13"', table="tool.poetry") == ("pass", note, ["demo"])
    failed = BlockResult(1, "no", 1, 0.1)
    verdict, notes, _ = run(new, result=failed)
    assert note in notes and "last release" not in notes  # it wasn't the last one
    # The repo's own version isn't out yet, or PyPI doesn't answer.
    same, notes, _ = run(new, result=failed, old=None)
    assert same == verdict != "pass" and "ran with its last release, not your copy" in notes
    assert "last release" not in run("", "pip install demo==1.0", failed, None)[1]
    # Also if nobody knows whose mistake it is, but not for a step that waits for a key.
    strict = False
    assert "ran with its last release, not your copy" in run("", "pip install demo", failed, None)[1]
    no_key = BlockResult(1, "Error: OPENAI_API_KEY is not set\n", 1, 0.1)
    assert "last release" not in run("", "pip install demo", no_key, None)[1]
    strict = True
    assert "last release" not in run("", "exit 3\n```\n\n```sh\npip install demo", failed, None)[1]
    # This Python will do, nobody can read it, or the README picks the version: PyPI isn't asked.
    started = time.monotonic()
    for requires, command in (('requires-python = ">=3.9"', "pip install demo"), ("", "pip install demo"),
                              (f'requires-python = ">=3.13{" " * 20_000}x"', "pip install demo"),
                              (new, "pip install 'demo>=1,<2'"), (new, "pip install demo -r x.txt")):
        assert run(requires, command) == ("pass", "", []), command
    assert time.monotonic() - started < 10


def test_uv_add_of_the_repos_own_package_runs_in_a_project(fake_run) -> None:
    dev = "\n## Development\n\n```sh\nuv sync\n```\n"
    for command in ("uv add demo", "uv add 'Demo[all]>=1'", "poetry add demo", "pdm add demo"):
        blocks = "\n".join(f"```sh\n{b}\n```\n" for b in ("pip install uv poetry pdm", command, "ls"))
        md = f"# D\n\n## Use\n\n{blocks}"
        code, _, calls = fake_run(md + dev, OK, OK, OK, OK)
        assert code == EXIT_PASS and [c[0] for c in calls] == [
            "run", "enter_project", "run", "run", "leave_project", "run"], command
    for command in ("uv add other", "uv init x\ncd x\nuv add demo", "uv pip install demo", "uv sync"):
        _, _, calls = fake_run(f"```sh\n{command}\n```\n" + dev, OK, OK)
        assert {c[0] for c in calls} == {"run"}, command


@pytest.mark.parametrize(("before", "command", "tool"), [
    ("", "npm install demo-sdk", "npm"),
    ("", "npx -y demo-sdk@latest init", "npm"),
    ("ls", "npx demo-sdk init", None),  # what they built, or with what that made
    ("ls", "npm install demo-sdk", "npm"),
    ("", "npm install -g demo-sdk", None),
    ("", "go get example.com/demo", "go"),
    ("", "cargo add demo-rs", "cargo"),
])
def test_what_is_for_the_readers_own_project_runs_there(
        tmp_path, fake_run, before: str, command: str, tool: str | None) -> None:
    repo = _make_repo(tmp_path)
    (repo / "package.json").write_text('{"name": "demo-sdk"}')
    (repo / "go.mod").write_text("module example.com/demo\n")
    (repo / "Cargo.toml").write_text('[package]\nname = "demo-rs"\n')
    md = "\n".join(f"```sh\n{b}\n```\n" for b in (before, command) if b)
    _, _, calls = fake_run(md, OK, OK)
    assert [c[1] for c in calls if c[0] == "enter_project_of"] == ([tool] if tool else [])
    _, _, calls = fake_run(f"## Development\n\n{md}", OK, OK)
    assert {c[0] for c in calls} == {"run"}


@pytest.mark.parametrize(("before", "text", "aside"), [
    ("", "", True), ("sudo apt install golang", "", True), ("go build ./...", "", False),
    ("cp .env.example .env", "", False), ("", "Check out this repository. In its root, run:", False),
    ("", "In the root of this repository, run:", False), ("", "In your project, run:", False),
    ("", "Pin it in your go.mod, then:", False), ("", "With Go 1.16 or older:", False),
    ("", "```sh\ngit clone https://x.dev/me/demo\n```", False)])
def test_an_old_go_install_runs_outside_the_repo(
        tmp_path, fake_run, before: str, text: str, aside: bool) -> None:
    repo = _make_repo(tmp_path)
    (repo / "go.mod").write_text("module example.com/demo\n")
    (repo / ".env.example").write_text("A=1\n")
    (repo / "cmd/demo").mkdir(parents=True)
    (repo / "cmd/demo/main.go").write_text("package main\n")
    for verb in "get -u", "install":
        md = "".join(f"```sh\n{b}\n```\n\n" for b in [before] * bool(before))
        md += f"{text}\n\n```sh\ngo {verb} example.com/demo/cmd/demo\n```\n"
        _, _, calls = fake_run(md, *[OK] * 3)
        names = [c[0] for c in calls]
        assert names.count("step_aside") == 2 * aside, (verb, names)
        if aside:
            assert names[-3:] == ["step_aside", "run", "step_aside"]
        for heading, moved in ("", 0), ("## Development\n\n", 2 * aside):
            _, _, calls = fake_run(f"{md}\n{heading}```sh\ngo install ./...\n```\n", *[OK] * 3)
            assert [c[0] for c in calls].count("step_aside") == moved, (verb, heading)


@pytest.mark.parametrize("other", [
    "npm install\nnpm run build", "# or from source\npip install -e .", "go get example.com/x",
    "pip install maturin && maturin develop", "CI=1 npm test", "cargo install --path .", "node tools/a.js"])
def test_a_block_that_needs_the_checkout_too_stays_there(tmp_path, fake_run, other: str) -> None:
    repo = _make_repo(tmp_path)
    (repo / "tools").mkdir()
    for file, text in {"package.json": '{"name": "demo"}', "pyproject.toml": "", "tools/a.js": ""}.items():
        (repo / file).write_text(text)
    assert {c[0] for c in fake_run(f"```sh\nnpm install demo\n{other}\n```\n", OK)[2]} == {"run"}


_BIN = ("node_modules/{0}", "node_modules/.bin/{0}")
_ANY = ("package.json", "go.mod", "Cargo.toml")


@pytest.mark.parametrize(("command", "uses"), [
    ("npm run build", ()), ("npm ci && npm test", ()), ("yarn", ()), ("make x", ("Makefile",)),
    ("CI=1 npm test", ()), ("go vet ./...", ()), ("go build", ()), ("export A=1", ()),
    ("yarn lint", ()),
    ("npm install other", ("package.json",)), ("npx tsc", tuple(p.format("tsc") for p in _BIN)),
    ("npx demo init", (*(p.format("demo") for p in _BIN), *_ANY)),
    ("node -e 'require(\"demo\")'", ("node_modules",)), ("cat > a.js <<E\nx\nE", _ANY),
    ("cd app\nnpm install", ("app",)),
])
def test_a_later_step_runs_where_what_it_uses_is(
        tmp_path, fake_run, command: str, uses: tuple[str, ...]) -> None:
    (_make_repo(tmp_path) / "package.json").write_text('{"name": "demo"}')
    _, _, calls = fake_run(f"```sh\nnpm install demo\n```\n\n```sh\n{command}\n```\n", OK, OK)
    assert [c[0] for c in calls] == ["enter_project_of", "run", "pick_project", "run"]
    assert calls[2][1] == uses


@pytest.mark.parametrize(("command", "uses"), [
    ("go run main.go", ("main.go",)), ("go build -o app main.go", ("main.go",)),
    ("go run .", ("main.go",)), ("go build -v -o app .", ("main.go",)), ("go run ./cmd/x", ("cmd/x",)),
    ("go test ./...", ()),
])
def test_the_readmes_own_program_is_in_the_readers_project(
        tmp_path, fake_run, command: str, uses: tuple[str, ...]) -> None:
    (_make_repo(tmp_path) / "go.mod").write_text("module example.com/demo\n")
    (tmp_path / "demo" / "a.go").write_text("package demo\n")
    commands = "go get example.com/demo", "cat > main.go <<E\nx\nE", command
    _, _, calls = fake_run("\n".join(f"```sh\n{c}\n```\n" for c in commands), OK, OK, OK)
    assert [c[1] for c in calls if c[0] == "pick_project"] == [_ANY, uses]


def test_what_works_on_the_repo_stays_with_it(tmp_path, fake_run) -> None:
    (_make_repo(tmp_path) / "package.json").write_text('{"name": "demo"}')
    commands = "npm install demo", "export A=1", "npm run build", "npx demo"
    _, _, calls = fake_run("\n".join(f"```sh\n{c}\n```\n" for c in commands), OK, OK, OK, OK)
    assert [c[1] for c in calls if c[0] == "pick_project"] == [(), (), ()]  # what they built


def test_npm_works_on_the_repo_again_after_a_project_for_uv_and_npm(tmp_path, fake_run) -> None:
    (_make_repo(tmp_path) / "package.json").write_text('{"name": "demo-sdk"}')
    for command, back in (("npm install\nnpm run build", True), ("npm ls demo-sdk", False),
                          ("uv run a.py", False), ("make", False)):
        commands = "uv add demo", "npm install demo-sdk", command
        _, _, calls = fake_run("\n".join(f"```sh\n{c}\n```\n" for c in commands), OK, OK, OK)
        assert [c[0] for c in calls if c[0].startswith("enter")] == ["enter_project", "enter_project_of"]
        assert [c[1] for c in calls if c[0] == "pick_project"] == [()] * back, command


_RUST = "```rust\nfn main() {\n    demo::x();\n}\n```\n"
_GO = "```go\npackage main\n\nfunc main() {}\n```\n"
_JS = "```js\nconst demo = require('demo')\nconsole.log(demo(3))\n```\n"
_PUT = f"Put this in `src/main.rs`:\n\n{_RUST}"


@pytest.mark.parametrize(("adds", "shown", "command", "wrote"), [
    ("cargo add demo", _PUT, "cargo run", "src/main.rs"),
    ("cargo add demo", _RUST.replace("fn", "// src/main.rs\nfn"), "cargo run --release", "src/main.rs"),
    ("cargo add demo", _PUT, "cargo run --example x", None),
    ("cargo add demo", _PUT, "cargo build", None),
    ("cargo add demo", f"See `examples/main.rs`:\n\n{_RUST}", "cargo run", None),
    ("cargo add demo", f"Add to `src/main.rs`:\n\n{_RUST}", "cargo run", None),
    ("cargo add demo", _PUT.replace("fn main", "fn run"), "cargo run", None),
    ("cargo add other", _PUT, "cargo run", None),
    ("cargo add demo\n```\n\n```sh\ncargo test", _PUT, "cargo run", None),
    ("go get example.com/demo", f"Save as `main.go`:\n\n{_GO}", "go run .", "main.go"),
    ("go get example.com/demo", _GO, "go run .", "main.go"),
    ("go get example.com/demo", _GO.replace("main", "x"), "go run .", None),
    ("npm install demo", f"Create `index.js`:\n\n{_JS}", "node .", "index.js"),
    ("npm install demo", f"Create `index.js`:\n\n{_JS}", "node . | cat", None),
])
def test_the_program_that_a_command_runs_without_naming_it(
        tmp_path, fake_run, adds: str, shown: str, command: str, wrote: str | None) -> None:
    repo = _make_repo(tmp_path)
    (repo / "package.json").write_text('{"name": "demo"}')
    (repo / "go.mod").write_text("module example.com/demo\n")
    (repo / "a.go").write_text("package demo\n")
    (repo / "Cargo.toml").write_text('[package]\nname = "demo"\n')
    clone = "```sh\ngit clone https://github.com/me/demo\n```\n"  # it is about working in the repo, too
    _, _, calls = fake_run(f"```sh\n{adds}\n```\n\n{shown}\n```sh\n{command}\n```\n\n{clone}",
                           OK, OK, OK, OK)
    assert [list(c[1]) for c in calls if c[0] == "write_files"] == ([[wrote]] if wrote else [])


def test_a_command_above_its_install_runs_once_it_is_there(fake_run, monkeypatch) -> None:
    md = "```sh\ndemo run\n```\n\n```sh\npip install demo\n```\n\n```sh\ndemo stop\n```\n"
    missing = BlockResult(127, "bash: line 1: demo: command not found", 1, 0.1)
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    code, blocks, calls = fake_run(md, missing, OK, OK, OK)
    ran = [c[1].strip() for c in calls if c[0] == "run"]
    assert ran == ["demo run", "pip install demo", "demo stop", "demo run"]
    assert code == EXIT_PASS and [b["status"] for b in blocks] == ["pass"] * 3
    # What fails now may have come at the wrong time or place.
    broken = BlockResult(1, "NameError: name 'x' is not defined", 1, 0.1)
    for strict in (True, False):
        _, blocks, _ = fake_run(md, missing, OK, OK, broken, strict=strict)
        assert [b["status"] for b in blocks] == ["couldn't-verify", "pass", "pass"]
        assert blocks[0]["reason"] == "unclear error" and blocks[0]["exit_code"] == 1  # not "not found"
    # Nor is an error blamed that would be the README's mistake in its place.
    no_option = BlockResult(2, "usage: demo [-h]\ndemo: error: unrecognized arguments: run", 1, 0.1)
    for strict in (True, False):
        _, blocks, _ = fake_run(md, missing, OK, OK, no_option, strict=strict)
        assert [b["status"] for b in blocks] == ["couldn't-verify", "pass", "pass"]
        assert "ran again once the README had installed what it needs (exit 2" in blocks[0]["detail"]
    # It hadn't run when the later ones did, so they can't wait for how it went.
    other = BlockResult(1, "something went wrong", 1, 0.1)
    _, blocks, _ = fake_run(md, missing, OK, other, broken, strict=False)
    assert [b["reason"] for b in blocks] == ["unclear error", None, "unclear error"]
    asks = BlockResult(2, "Error: my-data.csv: No such file or directory", 1, 0.1)
    _, blocks, _ = fake_run(md.replace("demo run", "demo my-data.csv"), missing, OK, OK, asks)
    assert blocks[0]["reason"] == "needs your file"
    # The package has another command.
    monkeypatch.setattr(FakeShell, "absent", {"demo"})
    _, _, calls = fake_run(md, missing, OK, OK)
    assert len([c for c in calls if c[0] == "run"]) == 3


def test_a_module_above_the_setup_is_tried_again_after_it(fake_run) -> None:
    md = "```sh\npython -m demo\n```\n\n```sh\npip install demo\n```\n\n```sh\ndemo stop\n```\n"
    missing = BlockResult(1, "ModuleNotFoundError: No module named 'yaml'", 1, 0.1)

    def ran(md: str, *results: BlockResult) -> tuple[list[dict[str, Any]], list[str]]:
        _, blocks, calls = fake_run(md, *results, strict=False)
        return blocks, [c[1].strip() for c in calls if c[0] == "run"]

    blocks, scripts = ran(md, missing, OK, OK, OK)
    assert scripts == ["python -m demo", "pip install demo", "demo stop", "python -m demo"]
    assert [b["status"] for b in blocks] == ["pass"] * 3
    # It still isn't there: that says no more than the first time.
    blocks, _ = ran(md, missing, OK, OK, missing)
    assert blocks[0]["reason"] == "installed further down"
    # Nor does a setup that only contributors do help its users.
    blocks, _ = ran("```sh\npython -m demo\n```\n\n## Development\n\n```sh\npip install -e '.[dev]'\n```\n",
                    missing, OK, OK)
    assert blocks[0]["status"] == "couldn't-verify"
    # No try without a setup that worked, and only from the command that failed.
    blocks, scripts = ran(md, missing, BlockResult(1, "no network", 1, 0.1), OK)
    assert len(scripts) == 3 and blocks[0]["reason"] == "installed further down"
    _, scripts = ran(md.replace("python", "mkdir x\npython", 1),
                     dataclasses.replace(missing, failed_line=2), OK, OK, OK)
    assert "mkdir x" not in scripts[-1] and scripts[-1].endswith("python -m demo")


def test_what_only_the_reader_has_stays_so_after_a_late_run(fake_run, monkeypatch) -> None:
    md = "```sh\nclaude mcp add demo\n```\n\n```sh\nnpm install -g @anthropic-ai/claude-code\n```\n"
    missing = BlockResult(127, "bash: line 1: claude: command not found", 1, 0.1)
    odd = BlockResult(1, "something went wrong", 1, 0.1)
    _, blocks, calls = fake_run(md, missing, OK, odd, strict=False)
    assert len([c for c in calls if c[0] == "run"]) == 3
    assert blocks[0]["reason"] == "another product"


def test_a_comment_above_the_first_command_does_not_count(fake_run, monkeypatch) -> None:
    # The command that isn't there did nothing yet, so the block can run again after the install.
    md = "```sh\n# Say hello\npycowsay hi\n```\n\n```sh\npip install pycowsay\n```\n"
    missing = BlockResult(127, "bash: line 2: pycowsay: command not found", 2, 0.1)
    monkeypatch.setattr(FakeShell, "commands", ("pycowsay",))
    _, blocks, _ = fake_run(md, missing, OK, OK, strict=False)
    assert [b["status"] for b in blocks] == ["pass", "pass"]
    # Here an earlier line has run already.
    _, blocks, calls = fake_run(md.replace("# Say", "echo"), missing, OK, OK, strict=False)
    assert blocks[0]["status"] != "pass" and len([c for c in calls if c[0] == "run"]) == 2


def test_a_late_run_blames_nothing_else(fake_run, monkeypatch) -> None:
    md = "```sh\ndemo new x\n```\n\n```sh\ncd x\n```\n\n```sh\npip install demo\n```\n"
    missing = BlockResult(127, "bash: line 1: demo: command not found", 1, 0.1)
    nowhere = BlockResult(1, "bash: line 1: cd: x: No such file or directory", 1, 0.1)
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    _, blocks, _ = fake_run(md, missing, nowhere, OK, OK)
    assert [b["status"] for b in blocks] == ["couldn't-verify", "couldn't-verify", "pass"]


def test_no_late_run_after_one_that_took_the_shell_with_it(fake_run, monkeypatch) -> None:
    md = "```sh\ndemo a\n```\n\n```sh\ndemo b\n```\n\n```sh\npip install demo\n```\n"
    missing = BlockResult(127, "bash: line 1: demo: command not found", 1, 0.1)
    monkeypatch.setattr(FakeShell, "commands", ("demo",))
    gone = BlockResult(None, "", None, 600, timed_out=True)
    _, blocks, calls = fake_run(md, missing, missing, OK, gone, OK)
    assert len([c for c in calls if c[0] == "run"]) == 4
    assert [b["status"] for b in blocks] == ["couldn't-verify", "couldn't-verify", "pass"]


def test_the_repos_own_examples_run_in_the_repo(tmp_path, fake_run) -> None:
    (_make_repo(tmp_path) / "examples").mkdir()
    (tmp_path / "demo" / "examples" / "a.py").touch()
    for command, back in (("uv run examples/a.py", True), ("uv run ./examples/a.py", True),
                          ("uv run a.py", False), ("uv run other/a.py", False),
                          ("uv run ../demo/examples/a.py", False)):
        _, _, calls = fake_run(f"```sh\nuv add demo\n```\n\nTry it:\n\n```sh\n{command}\n```\n", OK, OK)
        assert (("leave_project",) in calls) == back, command
    fake_run(f"```sh\nuv add demo\n```\n\n```sh\nuv run examples/{'b' * 300}\n```\n", OK, OK)


def test_the_package_may_have_another_name_than_the_repo(tmp_path) -> None:
    def names(text: str | None) -> set[str]:
        if text is not None:
            (tmp_path / "pyproject.toml").write_text(text)
        return cli._package_names(Checkout(tmp_path, "My.Repo", None, None))
    assert names(None) == {"my-repo"}
    assert names('[project]\nname = "Its_Name"\n') == {"my-repo", "its-name"}
    for bad in ("[project", "project = 1", "[project]\nname = 3"):
        assert names(bad) == {"my-repo"}
    (tmp_path / "pyproject.toml").unlink()
    (tmp_path / "pyproject.toml").symlink_to("/dev/zero")
    assert names(None) == {"my-repo"}


def test_version(capsys) -> None:
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert capsys.readouterr().out == f"unrot {version('unrot')}\n"


def test_the_home_folder_is_not_copied(tmp_path, monkeypatch, capsys) -> None:
    (tmp_path / "README.md").write_text("```python\nx\n```\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert main(["run", str(tmp_path)]) == EXIT_ERROR
    assert "your home folder" in capsys.readouterr().err
    assert main(["run", "/"]) == EXIT_ERROR
    assert "the whole disk" in capsys.readouterr().err
    assert main(["plan", str(tmp_path)]) == EXIT_PASS  # copies nothing
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "README.md").write_text("```python\nx\n```\n")
    assert main(["run", str(tmp_path / "project")]) == EXIT_PASS


def test_only_so_much_of_what_docker_prints_is_kept(tmp_path, monkeypatch) -> None:
    # A README can put anything in place of the container's `cat`.
    monkeypatch.setattr(runner, "MAX_ANSWER", 1 << 20)
    for where in ("", " >&2"):
        shell = _session(tmp_path / "docker", f"exec head -c 3000000 /dev/zero{where}")
        with pytest.raises(SessionError, match="docker exec printed more than 1 MB"):
            shell._docker("exec")
    endless = _session(tmp_path / "docker", "exec timeout 20 yes")
    start = time.monotonic()
    with pytest.raises(SessionError, match="printed more than 1 MB"):
        endless._docker("exec")
    assert time.monotonic() - start < 10


def test_what_docker_prints(tmp_path) -> None:
    shell = _session(tmp_path / "docker", "cat; echo no >&2; exit $1")
    big = "x" * 3_000_000  # more than a pipe holds
    assert shell._docker("0", input=big.encode()) == big
    with pytest.raises(SessionError, match=r"docker 3 failed \(exit 3\): no"):
        shell._docker("3", input=big.encode())
    with pytest.raises(SessionError, match="docker exec did not finish within 0s"):
        _session(tmp_path / "docker", "exec sleep 60")._docker("exec", timeout=0.3)


def test_a_file_outside_the_repo_is_not_looked_up(tmp_path) -> None:
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "tax.pdf").write_text("x")
    repo = tmp_path / "demo"
    (repo / "sub").mkdir(parents=True)
    (repo / "sub" / "a.py").write_text("x")
    (repo / "h").symlink_to(tmp_path / "home")
    (repo / "s").symlink_to("sub")

    def found(path: str) -> bool:
        md = f"```sh\npython {path}\n```\n"
        steps = prepare_all(parse(md), md)
        return cli._in_a_folder_of(from_local(repo), steps[0], steps)
    assert found("sub/a.py") and found("s/a.py")
    assert not found("h/tax.pdf") and not found("sub/b.py") and not found("./sub")


def test_judging_has_a_time_limit(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "PLAN_TIMEOUT", 1)
    start = time.monotonic()
    with pytest.raises(cli.UnrotError, match="judging the results took longer than 1s"), cli._judging():
        time.sleep(10)
    assert time.monotonic() - start < 5


def test_only_what_did_not_run_above_an_install_runs_late(fake_run) -> None:
    md = ("```console\n$ echo 1\n1\n$ demo -x\none\n```\n\n"
          "```sh\nsudo apt-get update\nsudo apt-get install demo\n```\n")
    missing = BlockResult(127, "1\nbash: line 2: demo: command not found", 2, 0.1)
    for output, status in (("one\n", "pass"), ("two\n", "couldn't-verify")):
        code, blocks, calls = fake_run(md, missing, OK, BlockResult(0, output, None, 0.1))
        assert [c[1] for c in calls if c[0] == "run"][-1] == "\ndemo -x\n"
        assert (code, blocks[0]["status"]) == (EXIT_PASS, status)


def test_whether_a_folder_has_a_go_program(tmp_path) -> None:
    for name, code in (("lib.go", "// x\npackage demo\n"), ("cmd/a.go", "package main\n"), ("odd/b.go", "")):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(code)
    has_go = cli._go_programs(tmp_path)
    assert [has_go(folder) for folder in ("", "cmd", "odd", "gone")] == [False, True, True, True]
    (tmp_path / "link.go").symlink_to("lib.go")
    assert cli._go_programs(tmp_path)("")


def test_a_clone_with_sudo_does_not_get_your_copy(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(cli, "shares_history", lambda path, slug: True)
    repo = _make_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "remote", "set-url", "origin", "https://github.com/me/demo"],
                   check=True)
    for owner, notes in (("me", 0), ("org", 1)):
        _write(repo, f"```sh\nsudo git clone https://github.com/{owner}/demo\n```\n")
        FakeShell.results, FakeShell.calls = [OK], []
        assert main(["run", str(repo), "--json"]) == EXIT_PASS
        printed = capsys.readouterr()
        assert "your copy" not in printed.err.split("running README.md")[1]
        told = [n for n in json.loads(printed.out)["notes"] if "clones" in n]
        assert len(told) == notes and all("not in your copy" in n for n in told)


def test_a_sudo_that_only_the_late_run_needed_is_told(fake_run, monkeypatch) -> None:
    md = ("```console\n$ demo -x\none\n$ apt-get install -y sl\n```\n\n"
          "```sh\nsudo apt-get update\nsudo apt-get install demo\n```\n")
    missing = BlockResult(127, "bash: line 1: demo: command not found", 1, 0.1)
    root = BlockResult(100, "one\nE: Unable to acquire the dpkg frontend lock, are you root?", 2, 0.1)
    told: list[str] = []
    as_json = report.to_json

    def kept(r: report.RunReport) -> dict[str, object]:
        told.extend(r.notes)
        return as_json(r)
    monkeypatch.setattr(report, "to_json", kept)
    code, blocks, _ = fake_run(md, missing, OK, root, BlockResult(0, "", None, 0.1))
    assert (code, blocks[0]["status"]) == (EXIT_PASS, "pass")
    assert "line 4 only works as root: unrot put `sudo` in front" in told


def test_which_readme_github_shows(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("```python\nx\n```\n")
    said = "GitHub shows .github/README.md on the project's page"
    assert main(["plan", str(repo)]) == EXIT_PASS and said not in capsys.readouterr().out
    (repo / ".github").mkdir()
    (repo / ".github" / "README.md").write_text("```python\ny\n```\n")
    for command in "plan", "run":
        assert main([command, str(repo)]) == EXIT_PASS and said in capsys.readouterr().out
    assert main(["plan", str(repo), "--file", "README.md"]) == EXIT_PASS
    assert said not in capsys.readouterr().out
    (repo / ".github" / "README.md").unlink()
    (repo / ".github" / "README.md").symlink_to("../README.md")
    assert main(["plan", str(repo)]) == EXIT_PASS and said not in capsys.readouterr().out


@pytest.mark.parametrize("works", [True, False])
def test_the_python_that_the_readme_asks_for(tmp_path, monkeypatch, capsys, works: bool) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "use_python", lambda self, minor: works, raising=False)
    trace = "Traceback (most recent call last):\n  File \"<stdin>\", line 1, in <module>\n"
    error = f"{trace}ImportError: cannot import name 'a' from 'warnings' (x)\n"
    FakeShell.results = [BlockResult(1, error, 1, 0.1)]
    repo = _make_repo(tmp_path)
    (repo / "pyproject.toml").write_text('[project]\nname = "demo"\nrequires-python = ">=3.13"\n')
    _write(repo, "# Demo\n\nRequires Python 3.13 or newer.\n\n```sh\npython3 -c 'import demo'\n```\n")
    code = main(["run", "--strict", str(repo), "--json"])
    data = json.loads(capsys.readouterr().out)
    note = ("ran with Python 3.13, which the README asks for" if works else
            "couldn't install Python 3.13, which the README asks for, so this ran with Python 3.12")
    assert note in data["notes"] and len([n for n in data["notes"] if "Python" in n]) == 1
    assert (code, data["verdict"]) == ((EXIT_FAIL, "fail") if works else (EXIT_PASS, "couldn't-verify"))


@pytest.mark.parametrize("works", [True, False])
def test_the_node_that_the_readme_asks_for(tmp_path, monkeypatch, capsys, works: bool) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "use_node", lambda self, major: works and major == 22, raising=False)
    FakeShell.results = [OK]
    repo = _make_repo(tmp_path)
    (repo / "package.json").write_text('{"name": "demo", "engines": {"node": ">=22.13.0 <23"}}')
    _write(repo, "# Demo\n\nNeeds Node.js 20.x – 22.x.\n\n```sh\nmake\n```\n")
    assert main(["run", str(repo), "--json"]) == EXIT_PASS
    note = ("ran with Node.js 22, which the README asks for" if works else
            "couldn't install Node.js 22, which the README asks for, so this ran with Node.js 26")
    assert note in json.loads(capsys.readouterr().out)["notes"]


@pytest.mark.parametrize("gone", [False, True])
def test_the_error_after_a_repair_isnt_the_readmes(tmp_path, monkeypatch, capsys, gone: bool) -> None:
    def mend(self, shell, step, steps, result, *_):
        if self.before:
            return None
        self.before[step.block.index] = result
        # Without the repair, and in the same words, this is the README's mistake.
        return replace(result, output=too_new, timed_out=gone), 4

    too_new = "node:internal/crypto/hash:79\n\nError: unsupported {\n  code: 'ERR_OSSL_EVP_UNSUPPORTED'\n}\n"
    missing = BlockResult(1, "sh: 1: pack: not found\n", 1, 0.1)
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    repo = _make_repo(tmp_path)
    _write(repo, "# Demo\n\n```sh\nnpm run build\n```\n\n```sh\nmake\n```\n")
    FakeShell.results = [replace(missing, output=too_new)]
    assert main(["run", str(repo), "--json"]) == EXIT_FAIL
    capsys.readouterr()
    monkeypatch.setattr(Repairs, "mend", mend)
    FakeShell.results = [missing, OK]
    main(["run", str(repo), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["verdict"] != "fail" and data["blocks"][0]["status"] == "couldn't-verify"
    assert data["blocks"][1]["status"] == "pass" or gone  # then there is no shell for it
    assert len(FakeShell.results) == int(gone)


def test_another_error_after_a_repair_isnt_shown(tmp_path, monkeypatch, capsys) -> None:
    def mend(self, shell, step, steps, result, *_):
        if self.before:
            return None
        self.before[step.block.index] = result
        return replace(result, output="mkdir: cannot create directory 'out': File exists\n"), 4

    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(Repairs, "mend", mend)
    FakeShell.results = [BlockResult(1, "sh: 1: pack: not found\n", 1, 0.1)]
    repo = _make_repo(tmp_path)
    _write(repo, "# Demo\n\n```sh\nnpm run build\n```\n")
    main(["run", str(repo), "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["blocks"][0]["status"] == "couldn't-verify" and "pack" in str(data["blocks"][0])
    assert "File exists" not in str(data) and "its first error is shown" in str(data["notes"])


@pytest.mark.parametrize(("package", "action"), [
    ('{"name": "shop", "private": true}', "run"), ('{"name": "shop"}', "couldn't-verify")])
def test_only_an_apps_missing_script_is_run(tmp_path, capsys, package: str, action: str) -> None:
    (tmp_path / "package.json").write_text(package)
    (tmp_path / "README.md").write_text("# Shop\n\n```sh\nnpm install\n```\n\n```sh\nnode index.js\n```\n")
    assert main(["plan", str(tmp_path), "--json"]) == EXIT_PASS
    assert json.loads(capsys.readouterr().out)["blocks"][1]["action"] == action


# -- a folder of a bigger repo --------------------------------------------------

def _monorepo(tmp_path: Path, readme: str = "", **files: str) -> Path:
    """packages/app of demo, with packages/core beside it."""
    repo = _make_repo(tmp_path)
    app = repo / "packages" / "app"
    app.mkdir(parents=True)
    (repo / "packages" / "core").mkdir()
    (repo / "packages" / "core" / "c.txt").write_text("core\n")
    (app / "a.txt").write_text("app\n")
    _write(app, readme)
    for name, text in files.items():
        (repo / name).write_text(text)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    return app


@pytest.fixture
def run_app(tmp_path, monkeypatch, capsys):
    """Run the README of _monorepo() on a FakeShell: the calls, stdout and stderr."""
    def run(readme: str, *results: BlockResult, **files: str):
        monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
        monkeypatch.setattr(cli, "ShellSession", FakeShell)
        FakeShell.results, FakeShell.calls = list(results), []
        shutil.rmtree(tmp_path / "demo", ignore_errors=True)
        main(["run", "--strict", "--annotations", str(_monorepo(tmp_path, readme, **files))])
        return FakeShell.calls, *capsys.readouterr()
    return run


def test_the_readme_of_a_folder_may_start_further_up(run_app) -> None:
    calls, _, _ = run_app("```sh\ncd packages/app\ncat a.txt\n```\n\n```sh\ncd app\n```\n\n"
                          "```sh\ncd demo/packages/core\n```\n\n```sh\ncd core\n```\n", OK, OK, OK, OK)
    assert [c for c in calls if c[0] == "leave_for"] == [
        ("leave_for", "packages", "app/a.txt", "up"), ("leave_for", "app"), ("leave_for", "demo", "up", "up")]


_WORKSPACE = {"package.json": '{"private": true, "workspaces": ["packages/*"]}',
              "packages/app/package.json": '{"name": "@demo/app"}',
              "packages/core/package.json": '{"name": "@demo/core"}'}


def test_a_neighbour_is_for_the_readers_project_too(run_app) -> None:
    main_file = "`index.js`:\n\n```js\nrequire('@demo/core')\n```\n\n"
    calls, _, _ = run_app(f"```sh\nnpm install @demo/core\n```\n\n{main_file}```sh\nnode .\n```\n",
                          OK, OK, **_WORKSPACE)
    assert ("enter_project_of", "npm") in calls
    assert ("write_files", {"index.js": "require('@demo/core')\n"}, True) in calls
    # Not a step that needs what is beside the folder.
    calls, _, _ = run_app("```sh\nnpm install @demo/core\ncat ../core/c.txt\n```\n", OK, **_WORKSPACE)
    assert ("enter_project_of", "npm") not in calls
    calls, _, _ = run_app("```sh\nuv add app\n```\n\n```sh\npython ../gone.py\n```\n\n"
                          "```sh\ncat ../core/c.txt\n```\n", OK, OK, OK)
    assert [c[0] for c in calls] == ["enter_project", "run", "run", "leave_project", "run"]


def test_the_readme_of_a_folder_clones_the_repo(run_app, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_WORKSPACE", "")
    calls, out, err = run_app("```sh\ngit clone https://github.com/example/demo\n```\n\n"
                              "```sh\ncat ./a.txt\n```\n", OK, BlockResult(1, "no", 1, 0.1))
    assert "it gets your copy, not GitHub's" in err and "(in your copy of example/demo)" in err
    assert ("enter_clone", "demo", "./a.txt") in calls
    assert "not your copy" not in out and "::error file=README.md,line=6" in out


def test_a_fork_whose_folder_clones_the_original(tmp_path, monkeypatch) -> None:
    app = _monorepo(tmp_path)
    seen = []

    def shares(path: Path, slug: str) -> bool:
        seen.append((path, slug))
        return True
    monkeypatch.setattr(cli, "shares_history", shares)
    steps = _steps("```sh\ngit clone https://github.com/org/demo\n```\n")
    tested, other, _ = cli._as_cloned(from_local(app), steps)
    assert (tested.slug, tested.also, tested.path, other) == ("example/demo", "org/demo", app, "org/demo")
    assert seen == [(tmp_path / "demo", "org/demo")]


def test_what_the_readme_of_a_folder_can_name(tmp_path) -> None:
    app = _monorepo(tmp_path)
    (tmp_path / "demo" / "notes.txt").write_text("x\n")
    (tmp_path / "outside.txt").write_text("x\n")
    exists = cli._copied_files(from_local(app))
    assert all(map(exists, ["a.txt", "../core/c.txt", "../core", "../..", "../../hello.txt"]))
    assert not any(map(exists, ["../../notes.txt", "../../../outside.txt", "../gone", "x" * 5000, "a\0b"]))
    assert cli._package_names(from_local(app)) == {"app"}  # not the repo's


_SETUP = "```sh\nnpm install\n```\n\n"


@pytest.mark.parametrize(("around", "readme", "action"), [
    ("private", "```sh\nnode seed.js\n```\n", "run"),  # an app's, which has lost it
    ("public", "```sh\nnode seed.js\n```\n", "couldn't-verify"),  # an example of a package: the reader's own?
    ("private", "In the `tools` folder:\n\n```sh\nnode seed.js\n```\n", "couldn't-verify"),
])
def test_a_script_that_a_folder_does_not_have(tmp_path, capsys, around: str, readme: str,
                                              action: str) -> None:
    package = {"private": '{"private": true}', "public": '{"name": "demo"}'}[around]
    app = _monorepo(tmp_path, _SETUP + readme, **{
        "package.json": package, "packages/app/package.json": '{"private": true}'})
    (tmp_path / "demo" / "tools").mkdir()
    (tmp_path / "demo" / "tools" / "seed.js").write_text("x\n")
    subprocess.run(["git", "-C", str(tmp_path / "demo"), "add", "."], check=True)
    assert main(["plan", str(app), "--json"]) == EXIT_PASS
    assert json.loads(capsys.readouterr().out)["blocks"][1]["action"] == action


def test_an_example_of_a_package_is_not_judged_as_an_app(run_app, monkeypatch) -> None:
    seen, build = [], report.build

    def spy(*args, **kwargs):
        seen.append(args[-1])
        return build(*args, **kwargs)
    monkeypatch.setattr(report, "build", spy)
    for package, publishes in (('{"private": true}', False), ('{"name": "demo"}', True)):
        run_app("```sh\nls\n```\n", OK, **{"package.json": package})
        assert seen.pop() is publishes


def test_the_plan_knows_the_files_beside_the_folder(tmp_path, capsys) -> None:
    app = _monorepo(tmp_path, "```sh\ncd ../core\npython run.py\n```\n\n"
                              "```sh\ncd ../core\npython gone.py\n```\n")
    (app.parent / "core" / "run.py").write_text("x\n")
    subprocess.run(["git", "-C", str(app.parent), "add", "."], check=True)
    assert main(["plan", str(app), "--json"]) == EXIT_PASS
    assert [b["action"] for b in json.loads(capsys.readouterr().out)["blocks"]] == ["run", "couldn't-verify"]


def test_what_was_not_copied_with_a_folder_is_said(tmp_path, capsys, monkeypatch) -> None:
    app = _monorepo(tmp_path, "```sh\ncat ../new/x.txt\n```\n")
    assert main(["plan", str(app)]) == EXIT_PASS and "Note" not in capsys.readouterr().out
    new = tmp_path / "demo" / "packages" / "new"
    new.mkdir()
    (new / "x.txt").write_text("x\n")
    (tmp_path / "demo" / ".DS_Store").write_text("x\n")
    assert main(["plan", str(app)]) == EXIT_PASS
    assert "not in git yet (if a step needs it, `git add` it): packages/new\n" in capsys.readouterr().out
    # The new package itself has the same step.
    _write(new, "```sh\ncat ../core/c.txt\n```\n")
    assert main(["plan", str(new)]) == EXIT_PASS
    assert "only this folder was copied" in (out := capsys.readouterr().out) and "tracks no file" in out
    _write(new, "```sh\ncat x.txt\n```\n")
    assert main(["plan", str(new)]) == EXIT_PASS and "only this" not in capsys.readouterr().out
    monkeypatch.setenv("HOME", str(tmp_path / "demo"))
    assert main(["plan", str(app)]) == EXIT_PASS and "that is a home folder" in capsys.readouterr().out


def test_that_the_repo_goes_along_is_always_said(tmp_path, run_app, monkeypatch) -> None:
    said = (f"unrot: copying the repo around packages/app into the container too: {tmp_path / 'demo'}, "
            "what git tracks there and its history")
    assert f"{said} ...\n" in run_app("```sh\nls\n```\n", OK)[2]
    for size, much in (((1_240_000_000, 7), "1.2 GB, 7 files"), ((30_000, 20_000), "0.0 GB, 20,000 files")):
        monkeypatch.setattr(cli, "copy_size", lambda checkout, size=size: size)
        assert f"{said} ({much}) ...\n" in run_app("```sh\nls\n```\n", OK)[2]


def test_a_big_copy_is_announced(tmp_path, monkeypatch) -> None:
    co = from_local(_make_repo(tmp_path))
    assert cli._copying(co) is None
    monkeypatch.setattr(cli, "MANY_FILES", 10)
    assert "copying the folder into the container (0.0 GB, " in (cli._copying(co) or "")


def test_a_file_whose_changes_git_ignores_stays_out(tmp_path, capsys, monkeypatch) -> None:
    app = _monorepo(tmp_path, "```sh\ncat ../../conf.yml\n```\n")
    repo = tmp_path / "demo"
    (repo / "conf.yml").write_text("key: changeme\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    assert main(["plan", str(app)]) == EXIT_PASS and "Note" not in capsys.readouterr().out
    subprocess.run(["git", "-C", str(repo), "update-index", "--skip-worktree", "conf.yml"], check=True)
    assert main(["plan", str(app)]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "as they may hold secrets: conf.yml" in out and "git add" not in out
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    FakeShell.results, FakeShell.calls = [BlockResult(1, "no", 1, 0.1)], []
    main(["run", str(app)])
    assert "as they may hold secrets: conf.yml" in capsys.readouterr().out


def test_claude_does_not_get_what_settings_beside_the_folder_hold(tmp_path, monkeypatch) -> None:
    app = _monorepo(tmp_path, "```sh\ncat ../../.env\n```\n")
    (tmp_path / "demo" / ".env").write_text("A_KEY=tracked-by-mistake-1\n")
    subprocess.run(["git", "-C", str(tmp_path / "demo"), "add", "-f", ".env"], check=True)
    seen = []

    def look(*args, **kwargs):
        assert FakeShell.calls[-1] == ("close",)  # or what the README left running would go on meanwhile
        seen.append(set(kwargs["beside"]))
        raise cli.UnrotError("stop here")
    monkeypatch.setattr(cli, "take_key", lambda wanted: "key")
    monkeypatch.setattr(cli, "connect", lambda key: object())
    monkeypatch.setattr(cli, "look", look)
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    FakeShell.results, FakeShell.calls = [BlockResult(1, "tracked-by-mistake-1\nodd\n", 1, 0.1)], []
    assert main(["run", "--ai", str(app)]) == EXIT_ERROR
    assert tmp_path / "demo" / ".env" in seen[0] and app / "a.txt" not in seen[0]


@pytest.mark.docker
def test_an_error_out_of_the_projects_own_code_names_the_place(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "run.py").write_text("import os\n\nos.makedirs('runs/1')\n")
    _write(repo, "```bash\npython3 run.py\n```\n\n```bash\npython3 run.py\n```\n")
    assert main(["run", str(repo), "--image", base_image, "--json"]) == EXIT_PASS
    [first, second] = json.loads(capsys.readouterr().out)["blocks"]
    assert first["status"] == "pass" and first["raised_in"] is None
    assert second["raised_in"] == {"file": "run.py", "line": 3, "installed": False}


@pytest.mark.parametrize(("install", "supplied", "why"), [
    ("uv venv", True, ", which unrot could install only later"),  # its first try had no network, say
    ("pip install uv", True, " before the README installs it"),
    ("make setup", False, " before the README installs it")])
def test_a_note_on_a_step_that_ran_late(install: str, supplied: bool, why: str) -> None:
    md = f"```sh\nuv sync\n```\n\n```sh\n{install}\n```\n"
    steps = prepare_all(parse(md), md)
    assert _why_late("uv", steps[0], steps, supplied) == f"{why}, so it ran again at the end"


def test_ctrl_c_while_unrot_loads_ends_it_quietly() -> None:
    settings = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))
    module, _, name = settings["project"]["scripts"]["unrot"].partition(":")
    press = ("import os, signal, sys\nclass Loads:\n    def find_spec(self, name, *_):\n"
             "        if name == 'unrot.planner':\n            os.kill(os.getpid(), signal.SIGINT)\n"
             "sys.meta_path.insert(0, Loads())\n")
    for start in ("import runpy; runpy.run_module('unrot', run_name='__main__')",
                  f"from {module} import {name}; sys.exit({name}())"):
        r = subprocess.run([sys.executable, "-c", press + start, "--version"], capture_output=True, text=True,
                           check=False)
        assert (r.returncode, r.stdout, r.stderr) == (130, "", "")


@pytest.mark.parametrize("args", [["run", "--", "x", "--json"], ["run", "x", "--", "--json"],
                                  ["plan", "--", "x", "--json"]])
def test_an_option_after_two_dashes(args: list[str], capsys) -> None:
    assert main(args) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "nothing after `--` is read as an option: put --json in front of the `--`" in err
    assert main(["run", "--nope", "--", "x"]) == EXIT_ERROR
    assert "there is no option --nope" in capsys.readouterr().err


@pytest.mark.parametrize(("given", "limit"), [((), DEFAULT_LIMIT), (("--ai-limit", "0.05"), 0.05)])
def test_the_spending_limit_is_passed_on(tmp_path, monkeypatch, given: tuple[str, ...], limit: float) -> None:
    limits = []

    def look(client: object, most: float, *args, **kwargs):
        limits.append(most)
        raise cli.UnrotError("stop here")
    monkeypatch.setattr(cli, "take_key", lambda wanted: "key")
    monkeypatch.setattr(cli, "connect", lambda key: object())
    monkeypatch.setattr(cli, "look", look)
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    FakeShell.results, FakeShell.calls = [BlockResult(1, "odd\n", 1, 0.1)], []
    repo = _make_repo(tmp_path)
    _write(repo, "```sh\ndemo\n```\n")
    assert main(["run", "--ai", *given, str(repo)]) == EXIT_ERROR
    assert limits == [limit]


def test_a_spending_limit_without_ai(tmp_path, capsys) -> None:
    (tmp_path / "README.md").write_text("```python\nx\n```\n")
    assert main(["run", "--ai-limit", "5", str(tmp_path)]) == EXIT_ERROR
    assert "needs --ai" in capsys.readouterr().err


def test_notes_on_what_the_container_did_not_get_or_hide(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(cli, "ensure_image", lambda image: "x")
    monkeypatch.setattr(cli, "ShellSession", FakeShell)
    monkeypatch.setattr(FakeShell, "metadata_open", "no iptables")
    FakeShell.results, FakeShell.calls = [OK], []
    repo = _make_repo(tmp_path)
    (repo / ".gitignore").write_text("local.cfg\n*.log\n")
    (repo / "local.cfg").write_text("x\n")
    (repo / "debug.log").write_text("x\n")
    _write(repo, "```sh\nls\n```\n")
    assert main(["run", str(repo)]) == EXIT_PASS
    out = " ".join(capsys.readouterr().out.split())
    assert "left out what git ignores in your folder, as a new user doesn't have it: local.cfg" in out
    assert "debug.log" not in out
    assert "could ask for its credentials (169.254.169.254): no iptables" in out


def test_a_plan_with_many_shown_files_takes_little_time(tmp_path) -> None:
    (tmp_path / "README.md").write_text("".join(
        f"Create `conf{i}.yaml`:\n\n```yaml\na: {i}\n```\n\n```sh\ndemo -c conf{i}.yaml\n```\n\n"
        for i in range(200)))
    with cpu_limit(3):
        assert main(["plan", str(tmp_path)]) == EXIT_PASS


@pytest.mark.parametrize(("script", "ignored", "status"), [
    ("git clone https://github.com/x/demo\ncd demo", "", "fail"),
    ("git clone https://github.com/x/demo\ncd demo", "ex/tr*.py", "couldn't-verify"),  # a step may make it
    ("git clone https://github.com/x/other\ncd other", "", "couldn't-verify"),
    ("git clone -b old https://github.com/x/demo\ncd demo", "", "couldn't-verify"),
    ("pip install demo", "", "couldn't-verify")])
def test_a_step_runs_a_file_that_the_project_lacks(tmp_path: Path, script: str, ignored: str,
                                                   status: str) -> None:
    (tmp_path / "ex").mkdir()
    (tmp_path / "ex" / "a.py").touch()
    (tmp_path / ".gitignore").write_text(ignored)
    md = f"# Demo\n\n```sh\n{script}\n```\n\n```sh\npython ex/train.py\n```\n"
    steps = prepare_all(parse(md), md)
    gone = "python: can't open file '/home/ubuntu/demo/ex/train.py': [Errno 2] No such file or directory\n"
    r = report.build("README.md", steps, {0: BlockResult(0, "", None, 1.0), 1: BlockResult(2, gone, 1, 0.1)},
                     markdown=md, own={"demo"})
    assert r.blocks[1].status == "couldn't-verify"
    cli._lacks_files(Checkout(path=tmp_path, name="demo", slug="x/demo", sha=None), r, steps, {"demo"}, md)
    assert (r.verdict, r.sure) == (status, False)
    if status == "fail":
        assert r.blocks[1].detail == "exit 2 at line 9: the project has no `ex/train.py`"
