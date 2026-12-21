"""End-to-end: `unrot run` on a small local repo, in Docker."""

import pytest

from tests.test_checkout import _make_repo
from unrot.cli import EXIT_ERROR, EXIT_FAIL, EXIT_PASS, main

pytestmark = pytest.mark.docker


def _write(repo, text):
    (repo / "README.md").write_text(text)


def test_all_pass(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    _write(repo, "# Demo\n\n```console\n$ cat hello.txt\nhello\n```\n\n```python\nprint(1)\n```\n")
    assert main(["run", str(repo), "--image", base_image]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "README.md:4  console  pass" in out
    assert "README.md:9  python   skipped  not shell (python)" in out
    assert "1 pass, 1 skipped" in out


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
