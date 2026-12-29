"""End-to-end output checks (design doc 3.4): `unrot run` in Docker."""

import pytest

from tests.test_checkout import _make_repo
from unrot import cli
from unrot.cli import EXIT_FAIL, EXIT_PASS, main

pytestmark = pytest.mark.docker


def _run(tmp_path, base_image, readme: str) -> int:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text(readme)
    return main(["run", "--strict", str(repo), "--image", base_image])


def test_shown_output_matches_despite_version_and_path(tmp_path, base_image, capsys) -> None:
    readme = (
        "```console\n"                                          # 1
        "$ python3 --version\n"                                 # 2
        "Python 3.9.0\n"                                        # 3
        "$ python3 -c 'import os; print(os.getcwd())'\n"        # 4
        "/Users/alice/code/demo\n"                              # 5
        "$ cat hello.txt\n"                                     # 6
        "hello\n"                                               # 7
        "```\n"                                                 # 8
        "\n"
        "```bash\n"                                             # 10
        "echo built in 0.5s; echo done\n"                       # 11
        "```\n"
        "\n"
        "Output:\n"
        "\n"
        "```text\n"                                             # 16
        "built in 12.3s\n"                                      # 17
        "...\n"
        "```\n"
    )
    assert _run(tmp_path, base_image, readme) == EXIT_PASS
    out = capsys.readouterr().out
    assert "README.md:2   console  pass" in out
    assert "README.md:11  bash     pass" in out
    assert "README.md:17  text     skipped  output shown for line 11" in out


def test_shown_output_differs_is_a_failure(tmp_path, base_image, capsys) -> None:
    readme = (
        "```console\n"            # 1
        "$ cat hello.txt\n"       # 2
        "hello, world\n"          # 3
        "```\n"
        "\n"
        "```bash\n"               # 6
        "echo never\n"
        "```\n"
    )
    assert _run(tmp_path, base_image, readme) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "README.md:2  console  fail         output differs at line 3" in out
    assert "README.md:7  bash     not reached  an earlier block failed" in out
    assert "Shown output not found in the real output (from README.md:3):" in out
    assert "  - hello, world    (README line 3)" in out


def test_output_fence_differs(tmp_path, base_image, capsys) -> None:
    readme = "```sh\necho 2\n```\n\n```\n3\n```\n"
    assert _run(tmp_path, base_image, readme) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "output differs at line 6" in out
    assert "  - 3    (README line 6)" in out and "  + 2" in out


def test_failing_command_is_reported_before_output(tmp_path, base_image, capsys) -> None:
    # A non-zero exit is the failure; the output check only runs after exit 0.
    readme = "```console\n$ ls nope\nnope\n```\n"
    assert _run(tmp_path, base_image, readme) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "exit 2 at line 2" in out and "output differs" not in out


def test_pip_install_output_is_not_compared(tmp_path, base_image, capsys) -> None:
    # False-positive guard: installer output shown in a README is
    # illustrative; the version printed after it is still checked, masked.
    readme = (
        "```console\n"
        "$ pip install --no-index --find-links /nowhere nothing-here || true\n"
        "Collecting nothing-here\n"
        "  Downloading nothing_here-1.0.0-py3-none-any.whl (12 kB)\n"
        "Successfully installed nothing-here-1.0.0\n"
        "$ python3 -c 'print(\"nothing-here 1.0.0\")'\n"
        "nothing-here 2.3.4\n"
        "```\n"
    )
    assert _run(tmp_path, base_image, readme) == EXIT_PASS, capsys.readouterr().out


def test_shown_output_that_scrolled_off_is_not_a_mismatch(tmp_path, base_image, capsys) -> None:
    readme = "```console\n$ echo start; seq 100000; echo end\nstart\n1\n...\nend\n```\n"
    assert _run(tmp_path, base_image, readme) == EXIT_PASS


def test_mismatch_after_truncated_output_is_a_failure(tmp_path, base_image, capsys) -> None:
    readme = "```console\n$ echo start; seq 100000; echo end\nstart\n100000\nthe end\n```\n"
    assert _run(tmp_path, base_image, readme) == EXIT_FAIL
    assert "output differs at line 5" in capsys.readouterr().out


def test_a_slow_block_says_that_it_is_still_running(tmp_path, base_image, capsys, monkeypatch) -> None:
    monkeypatch.setattr(cli, "STILL_RUNNING", 2)  # more than `true` takes on a busy machine
    assert _run(tmp_path, base_image, "```sh\nsleep 5\n```\n\n```sh\ntrue\n```\n") == EXIT_PASS
    out, err = capsys.readouterr()
    assert "unrot: still running README.md:2 (2s, limit 600s) ...\n" in err and "still" not in out
    assert "still running README.md:6" not in err
