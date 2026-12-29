"""The script that is `git` in the container, run on the host without Docker.
test_runner.py checks that a session really uses it."""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from tests.test_checkout import _git, _make_repo
from unrot.runner import _GIT_WRAPPER

Git = Callable[..., "subprocess.CompletedProcess[str]"]
URL = "https://github.com/example/demo"


@pytest.fixture
def github(tmp_path: Path) -> Path:
    """What GitHub has: the tag v1 with an old hello.txt, main with the one of _make_repo(), and dev."""
    (tmp_path / "github").mkdir()
    repo = _make_repo(tmp_path / "github")
    (repo / "hello.txt").write_text("old\n")
    _git(repo, "commit", "-qam", "old")
    _git(repo, "tag", "v1")
    _git(repo, "branch", "dev")
    (repo / "hello.txt").write_text("hello\n")
    _git(repo, "commit", "-qam", "new")
    return repo


@pytest.fixture
def git(tmp_path: Path, github: Path) -> Git:
    """The wrapper, for a copy of what `git clone OPTIONS` makes of it, with a changed and a new file. Then
    github.com is the folder above."""
    real = shutil.which("git")
    assert real

    def run(cwd: Path, *args: str, options: tuple[str, ...] = (), also: str = "''",
            tmpdir: str = "") -> subprocess.CompletedProcess[str]:
        copy = tmp_path / "copy"
        if not copy.exists():
            subprocess.run([real, "clone", "-q", *options, f"file://{github}", str(copy)], check=True)
            (copy / "hello.txt").write_text("edited\n")
            (copy / "new.txt").write_text("new\n")
            script = _GIT_WRAPPER.replace("@SLUG@", "example/demo").replace("@ALSO@", also).replace(
                "@COPY@", "unrot-copy").replace("/opt/unrot/repo", str(copy))
            (tmp_path / "git").write_text(f"real={real}\n{script}")
        env = os.environ | {"TMPDIR": tmpdir or str(tmp_path), "GIT_CONFIG_COUNT": "1",
                            "GIT_TERMINAL_PROMPT": "0",
                            "GIT_CONFIG_KEY_0": f"url.file://{github.parent}/.insteadOf",
                            "GIT_CONFIG_VALUE_0": "https://github.com/example/"}
        return subprocess.run(["bash", str(tmp_path / "git"), *args], cwd=cwd, env=env, capture_output=True,
                              text=True, check=False)
    return run


@pytest.mark.parametrize("options", [(), ("--no-tags",), ("--depth", "1"), ("--single-branch", "--no-tags")])
@pytest.mark.parametrize(("rev", "then"), [
    ("v1", ["-q", "v1"]), ("dev", ["-b", "dev", "--track", "origin/dev"])])
def test_pip_gets_the_tag_or_branch_that_it_wants(
        tmp_path: Path, git: Git, options: tuple[str, ...], rev: str, then: list[str]) -> None:
    built = tmp_path / "pip-req-build-0a1b2c3d"
    cloned = git(tmp_path, "clone", "--filter=blob:none", "-q", URL, str(built), options=options)
    assert cloned.returncode == 0, cloned.stderr
    assert (built / "hello.txt").read_text() == "edited\n"  # no tag, no branch: that is the user's
    assert rev in git(built, "show-ref", rev).stdout
    went = git(built, "checkout", *then)
    assert went.returncode == 0, went.stderr
    assert (built / "hello.txt").read_text() == "old\n" and not (built / "new.txt").exists()


def test_pips_folder_is_wherever_tmpdir_says(tmp_path: Path, git: Git) -> None:
    (tmp_path / "link").symlink_to(tmp_path)
    for n, tmpdir in enumerate((f"{tmp_path}/", f"{tmp_path}/link", "/nowhere")):
        built = tmp_path / f"pip-req-build-0a1b2c_{n}"
        assert git(tmp_path, "clone", "-q", URL, str(built), tmpdir=tmpdir).returncode == 0
        went = git(built, "checkout", "-q", "v1", tmpdir=tmpdir)
        assert went.returncode == 0, went.stderr
        assert (built / "hello.txt").read_text() == "old\n"


def test_pip_gets_a_tag_that_only_the_original_has(tmp_path: Path, git: Git, github: Path) -> None:
    fork = tmp_path / "github" / "fork"
    _git(tmp_path, "clone", "-q", "--no-tags", str(github), str(fork))
    _git(github, "commit", "-q", "--allow-empty", "-m", "more")
    _git(github, "tag", "v2")
    built = tmp_path / "pip-req-build-0a1b2c3d"
    # The copy is of the fork, and the README names example/demo.
    assert git(tmp_path, "clone", "-q", URL, str(built), also="example/demo",
               options=("--no-tags",)).returncode == 0
    for repo in (tmp_path / "copy", built):
        _git(repo, "remote", "set-url", "origin", f"file://{fork}")
    assert "v2" in git(built, "show-ref", "v2").stdout
    assert git(built, "checkout", "-q", "v2").returncode == 0


def test_only_pips_own_folder_loses_the_changes(tmp_path: Path, git: Git) -> None:
    for name in ("demo", "pip-install-demo", "pip-req-build"):
        assert git(tmp_path, "clone", URL, name).returncode == 0
        assert git(tmp_path / name, "checkout", "-q", "v1").returncode == 1
        assert (tmp_path / name / "hello.txt").read_text() == "edited\n"
    other = tmp_path / "pip-req-build-0a1b2c3d"  # of another project
    _git(tmp_path, "init", "-q", "-b", "main", str(other))
    (other / "x").write_text("x\n")
    git(other, "checkout", "-q", "-b", "new")
    assert (other / "x").exists()


@pytest.mark.parametrize("flag", [["-b", "main"], ["-bmain"], ["--branch=main", "--depth", "1"]])
def test_a_clone_of_the_branch_that_the_copy_is_on(tmp_path: Path, git: Git, github: Path,
                                                   flag: list[str]) -> None:
    git(tmp_path, "clone", *flag, URL, "one")
    assert (tmp_path / "one" / "hello.txt").read_text() == "edited\n"
    github.rename(github.with_name("gone"))  # not public yet
    git(tmp_path, "clone", *flag, URL, "two")
    assert (tmp_path / "two" / "hello.txt").read_text() == "edited\n"


@pytest.mark.parametrize("branch", ["dev", "v1"])
def test_a_clone_of_another_branch_is_githubs(tmp_path: Path, git: Git, branch: str) -> None:
    assert git(tmp_path, "clone", "-b", branch, URL).returncode == 0
    assert (tmp_path / "demo" / "hello.txt").read_text() == "old\n"


def test_a_clone_of_a_branch_that_has_another_name_by_now(tmp_path: Path, git: Git, github: Path) -> None:
    assert git(tmp_path, "clone", "-b", "main", URL).returncode == 0
    _git(github, "branch", "-m", "main", "trunk")
    r = git(tmp_path, "clone", "-b", "main", URL, "again")
    assert r.returncode == 128 and "Remote branch main not found" in r.stderr
