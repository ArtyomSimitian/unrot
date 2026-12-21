"""End-to-end: `unrot run` on a small local repo, in Docker."""

import pytest

from tests.test_checkout import _make_repo
from unrot import cli
from unrot.cli import EXIT_ERROR, EXIT_FAIL, EXIT_PASS, main
from unrot.parser import parse



def _write(repo, text):
    (repo / "README.md").write_text(text)


@pytest.mark.docker
def test_all_pass(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "# Demo\n\n```console\n$ cat hello.txt\nhello\n```\n\n```python\nprint(1)\n```\n")
    assert main(["run", str(repo), "--image", base_image]) == EXIT_PASS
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
    assert main(["run", str(repo), "--image", base_image]) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "README.md:2   bash  pass" in out
    assert "README.md:8   bash  fail         exit 2 at line 9" in out
    assert "README.md:13  bash  not reached  an earlier block failed" in out
    assert "  | 1" in out and "missing-file" in out


def test_bad_target(capsys) -> None:
    assert main(["run", "not a repo!"]) == EXIT_ERROR
    assert "not a folder" in capsys.readouterr().err


# -- errors are exit 2, never exit 1 (exit 1 means "the README is broken") --

@pytest.mark.parametrize("target", ["./missing-dir", "../typo", "nope/.."])
def test_dot_paths_are_not_github_repos(target, capsys, tmp_path, monkeypatch) -> None:
    # Missing local paths must never be sent to GitHub as owner/repo.
    monkeypatch.chdir(tmp_path)
    assert main(["run", target]) == EXIT_ERROR
    err = capsys.readouterr().err
    assert "cloning" not in err


def test_file_target(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "# x\n")
    assert main(["run", str(repo / "README.md")]) == EXIT_ERROR
    assert "is a file" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["../outside.md", "/etc/hostname"])
def test_file_outside_repo(tmp_path, capsys, name) -> None:
    repo = _make_repo(tmp_path)
    (tmp_path / "outside.md").write_text("# x\n")
    assert main(["run", str(repo), "--file", name]) == EXIT_ERROR
    assert "inside the repo" in capsys.readouterr().err


def test_non_utf8_readme(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_bytes(b"# caf\xe9\n")
    assert main(["run", str(repo)]) == EXIT_ERROR
    assert "not valid UTF-8" in capsys.readouterr().err


@pytest.mark.parametrize("value", ["0", "-5", "nan", "inf", "soon"])
def test_bad_timeouts(tmp_path, value, capsys) -> None:
    with pytest.raises(SystemExit) as e:
        main(["run", str(tmp_path), "--block-timeout", value])
    assert e.value.code == 2  # argparse's usage error


def test_docker_missing_is_exit_2(tmp_path, capsys, monkeypatch) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```bash\necho hi\n```\n")
    def no_docker(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "docker")
    monkeypatch.setattr(cli, "ensure_image", no_docker)
    assert main(["run", str(repo)]) == EXIT_ERROR
    assert "docker: not found" in capsys.readouterr().err


def test_unexpected_error_is_exit_2(tmp_path, capsys, monkeypatch) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "```bash\necho hi\n```\n")
    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(cli, "ensure_image", boom)
    assert main(["run", str(repo)]) == EXIT_ERROR
    assert "internal error: RuntimeError: boom" in capsys.readouterr().err


def test_bom_readme_still_parses(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_bytes("\ufeff```python\nx\n```\n".encode())
    assert main(["run", str(repo)]) == EXIT_PASS
    assert "not shell (python)" in capsys.readouterr().out


def test_empty_and_all_skipped_readmes(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "# Nothing here\n")
    assert main(["run", str(repo)]) == EXIT_PASS
    assert "No code blocks in README.md." in capsys.readouterr().out
    _write(repo, "```python\nx\n```\n")
    assert main(["run", str(repo)]) == EXIT_PASS
    assert "Nothing was verified" in capsys.readouterr().out


def test_readme_timeout_is_a_failure(capsys) -> None:
    from pathlib import Path
    from unrot.runner import BlockResult
    from unrot.select import prepare
    steps = [prepare(b) for b in parse("```sh\ntrue\n```\n\n```sh\ntrue\n```\n\n```sh\ntrue\n```\n")]
    results = {0: BlockResult(0, "", None, 1.0)}
    assert cli._print_table(Path("README.md"), steps, results, out_of_time=1, total_timeout=60) is True
    out = capsys.readouterr().out
    assert "fail         README timeout: --total-timeout 60s" in out
    assert "not reached" in out


def test_screen_lines_collapse_progress_bars() -> None:
    assert cli._screen_lines("10%\r50%\r100%\nerror: boom\n") == ["100%", "error: boom"]
    assert cli._screen_lines("") == []
    assert cli._screen_lines("a\r\nb\n") == ["a", "b"]


def _steps(md: str):
    from unrot.select import prepare

    return [st for st in (prepare(b) for b in parse(md)) if st.script is not None]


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
    ],
)
def test_start_dir_rule(md: str, in_repo: bool) -> None:
    assert cli._start_in_repo(_steps(md), "example/demo") is in_repo


# -- pure Python: result parsing and output tails ---------------------------


def test_result_parsing() -> None:
    from unrot.runner import _result

    path = "/tmp/unrot/block_1_ab.sh"
    assert _result("0 ", path, b"", "", 0).ok
    assert _result("1 ", path, b"", "", 0).exit_code == 1  # ends non-zero
    r = _result("0 ", path, f"{path}: line 3: x: command not found\n".encode(), "", 0)
    assert (r.ok, r.failed_line) == (False, 3)
    r = _result("0 ", path, f"{path}: line 3: warning: something\n".encode(), "", 0)
    assert r.ok
    r = _result("0 ", path, b"/tmp/unrot/block_0_zz.sh: line 9: old noise\n", "", 0)
    assert r.ok  # another block's messages don't count
    assert _result("x y", path, b"", "", 0).exit_code == 1  # forged: no crash
    r = _result("2 syntax", path, f"noise: line 99: x\n{path}: line 4: syntax error\n".encode(), "", 0)
    assert (r.exit_code, r.failed_line) == (2, 4)


def test_tail_cuts_on_character_boundaries() -> None:
    from unrot.runner import MAX_OUTPUT, _decode, _tail

    data = b"x" + "é".encode() * MAX_OUTPUT
    out = _tail(data)
    assert out.startswith("[... output truncated ...]\n")
    assert "\ufffd" not in out
    assert _decode(b"\xff") == "\ufffd"
    assert _tail(b"short") == "short"
