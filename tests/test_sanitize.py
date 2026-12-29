"""The scripts that scrub credentials from the repo copy and make it like a new clone, run on the
host without Docker. test_runner.py checks that a session really runs it."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_checkout import _git, _make_repo
from unrot.runner import _AS_NEW_CLONE, _SANITIZE_GIT_CONFIG

TOKEN = "s3cr3tvalue"


@pytest.fixture(params=["git", "no-git"])
def path(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    """PATH for the script: as is, or without git (a custom --image)."""
    if request.param == "git":
        return os.environ["PATH"]
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("sh", "find", "sed", "sort"):
        found = shutil.which(name)
        assert found
        (tools / name).symlink_to(found)
    return str(tools)


def _sanitize(repo: Path, path: str) -> None:
    r = subprocess.run(["sh", "-c", _SANITIZE_GIT_CONFIG, "sh", str(repo)],
                       capture_output=True, text=True, check=False, env={**os.environ, "PATH": path})
    assert (r.returncode, r.stderr) == (0, "")


def _config(tmp_path: Path, text: str, path: str, name: str = "config") -> str:
    """`text` as a git config file, after the script."""
    file = tmp_path / "repo" / ".git" / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    _sanitize(tmp_path / "repo", path)
    return file.read_text()


@pytest.mark.parametrize("text", [
    f'[http "https://github.com/org/my..repo"]\n\textraheader = basic {TOKEN}\n',
    f'[http]\n\tproxy = http://me:{TOKEN}@proxy:3128\n\tproxyAuthMethod = {TOKEN}\n',
    f'[remote "origin"]\n\tproxy = http://proxy/?key={TOKEN}\n',
    f"[core]\n\taskPass = echo {TOKEN}\n\tsshCommand = ssh -i {TOKEN}\n",
    f"[sendemail]\n\tsmtpPass = {TOKEN}\n[github]\n\toauth-token = {TOKEN}\n",
    f'[http "https://github.com/"] extraheader = basic {TOKEN}\n',  # key on the section's line
    f'[http "https://me:{TOKEN}@github.com/"]\n\t# why\n\tsslVerify = false\n',
    f"[core]\n\teditor = vi\n# url = https://me:{TOKEN}@github.com/x\n",
    f'[branch "main"]\n\tremote = https://me:{TOKEN}@github.com/x\n',
    f'[remote "https://me:{TOKEN}@github.com/x"]\n\tpromisor = true\n',
    f'[remote "o"]\n\turl = https://me@corp.com:a {TOKEN}@github.com/x\n',
    f"[http]\n\textraheader = basic {TOKEN}\nnot a config line\n",  # git can't parse it
])
def test_secrets_are_removed(tmp_path: Path, path: str, text: str) -> None:
    assert TOKEN not in _config(tmp_path, text, path)


def test_ordinary_settings_stay(tmp_path: Path, path: str) -> None:
    text = (
        "[core]\n\teditor = vi\n\tbare = false\n"
        '[remote "origin"]\n\turl = https://github.com/org/repo.git\n\turl = https://example.com/a@b/x\n'
        "\tfetch = +refs/heads/*:refs/remotes/origin/*\n"
        '[branch "token"]\n\tremote = origin\n\tmerge = refs/heads/token\n'
        '[http "https://example.com/"]\n\tsslVerify = false\n'
        '[user]\n\temail = someone@example.com\n'
    )
    assert _config(tmp_path, text, path) == text


@pytest.mark.parametrize("name", [
    "config.worktree", "config.bak", "worktrees/w/config.worktree", "modules/a/config",
    "modules/a/modules/b/config",
])
def test_every_config_file_is_scrubbed(tmp_path: Path, path: str, name: str) -> None:
    text = f'[remote "o"]\n\turl = https://me:{TOKEN}@github.com/x\n'
    assert _config(tmp_path, text, path, name) == '[remote "o"]\n\turl = https://github.com/x\n'


def test_a_stale_lock_does_not_stop_the_scrub(tmp_path: Path, path: str) -> None:
    git = tmp_path / "repo" / ".git"
    git.mkdir(parents=True)
    (git / "config.lock").write_text(f"[http]\n\textraheader = {TOKEN}\n")
    assert TOKEN not in _config(tmp_path, f"[http]\n\textraheader = {TOKEN}\n", path)
    assert not (git / "config.lock").exists()


def test_other_clones_inside_the_folder(tmp_path: Path, path: str) -> None:
    # actions/checkout with `path: vendor/dep` leaves its token there
    config = _config(tmp_path, f"[http]\n\textraheader = {TOKEN}\n", path, "../vendor/dep/.git/config")
    assert TOKEN not in config


def test_reflog_and_credential_files(tmp_path: Path, path: str) -> None:
    git = tmp_path / "repo" / ".git"
    for sub in (git, git / "modules" / "lib"):
        (sub / "logs" / "refs").mkdir(parents=True)
        (sub / "logs" / "refs" / "stash").write_text(
            f"0 1 A <a@b.c> 1 +0\tpull https://me:{TOKEN}@github.com/x main: Fast-forward\n")
        (sub / "FETCH_HEAD").write_text(f"abc\t\tbranch 'main' of https://me:{TOKEN}@github.com/x\n")
    (git / "credentials").write_text(f"https://me:{TOKEN}@github.com\n")
    _sanitize(tmp_path / "repo", path)
    for sub in (git, git / "modules" / "lib"):
        assert (sub / "logs" / "refs" / "stash").read_text() == (
            "0 1 A <a@b.c> 1 +0\tpull https://github.com/x main: Fast-forward\n")
        assert not (sub / "FETCH_HEAD").exists()
    assert not (git / "credentials").exists()


def test_a_folder_without_git_is_fine(tmp_path: Path, path: str) -> None:
    (tmp_path / "repo").mkdir()
    (tmp_path / "repo" / "config").write_text(f"token = {TOKEN}\n")  # the repo's own file: not ours to touch
    _sanitize(tmp_path / "repo", path)
    assert TOKEN in (tmp_path / "repo" / "config").read_text()


def test_tokens_in_a_url_query_are_removed(tmp_path: Path, path: str) -> None:
    text = (f'[remote "o"]\n\turl = https://h/x.git?private_token={TOKEN}&ref=main\n'
            f"[lfs]\n\turl = https://h/x?a=1&access_key={TOKEN}\n")
    assert _config(tmp_path, text, path) == (
        '[remote "o"]\n\turl = https://h/x.git?private_token=&ref=main\n'
        "[lfs]\n\turl = https://h/x?a=1&access_key=\n")


def test_a_quoted_url_in_a_config_still_parses(tmp_path: Path, path: str) -> None:
    text = f'[alias]\n\tx = "!curl \\"https://h/api?token={TOKEN}\\""\n\ty = "!curl https://h/?author=bob"\n'
    assert _config(tmp_path, text, path) == text.replace(TOKEN, "")


def test_a_submodule_with_an_unlucky_name(tmp_path: Path, path: str) -> None:
    log = tmp_path / "repo" / ".git" / "modules" / "objects" / "lib" / "logs" / "HEAD"
    log.parent.mkdir(parents=True)
    log.write_text(f"0 1 A <a@b.c> 1 +0\tpull https://me:{TOKEN}@github.com/x main: Fast-forward\n")
    _sanitize(tmp_path / "repo", path)
    assert log.read_text() == "0 1 A <a@b.c> 1 +0\tpull https://github.com/x main: Fast-forward\n"


def test_a_setting_that_an_older_git_refuses(tmp_path: Path) -> None:
    text = "[core]\n\trepositoryformatversion = 1\n[extensions]\n\tworktreeConfig = true\n"
    left = _config(tmp_path, f"{text}\trelativeWorktrees = true\n", os.environ["PATH"])
    assert left == text


def test_the_objects_of_a_submodule_called_logs_are_not_touched(tmp_path: Path, path: str) -> None:
    module = tmp_path / "repo" / ".git" / "modules" / "logs"
    (module / "objects" / "pack").mkdir(parents=True)
    pack = module / "objects" / "pack" / "p.pack"
    pack.write_text(f"https://me:{TOKEN}@github.com/x")
    _sanitize(tmp_path / "repo", path)
    assert pack.read_text() == f"https://me:{TOKEN}@github.com/x"


def _as_new_clone(repo: Path, public: str = "") -> None:
    subprocess.run(["sh", "-c", _AS_NEW_CLONE, "sh", str(repo), public], check=True, capture_output=True)


def test_the_users_settings_for_the_repo_are_not_in_a_new_clone(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    for key, value in (("branch.main.remote", "origin"), ("branch.main.merge", "refs/heads/main"),
                       ("submodule.lib.url", "https://github.com/a/lib"), ("core.eol", "lf")):
        _git(repo, "config", key, value)
    before = _git(repo, "config", "--local", "--list")
    for key, value in (("filter.nb.clean", "/home/me/nb"), ("filter.nb.required", "true"),
                       ("diff.nb.textconv", "nb"), ("commit.gpgSign", "true"), ("gpg.format", "ssh"),
                       ("user.signingKey", "/home/me/id.pub"), ("user.name", "Me"), ("core.pager", "delta"),
                       ("core.hooksPath", "/home/me/hooks"), ("core.fsmonitor", "true"),
                       ("http.https://X.example/a.b.sslVerify", "false")):
        _git(repo, "config", key, value)
    (repo / ".git" / "info" / "attributes").write_text("*.txt filter=nb\n")
    _as_new_clone(repo)
    assert _git(repo, "config", "--local", "--list") == before
    (repo / "hello.txt").write_text("more\n")
    _git(repo, "commit", "-qam", "more")  # neither a filter nor a key


@pytest.mark.parametrize("url", [
    "git@github.com:me/demo.git", "ssh://git@ssh.github.com:443/me/demo", "gh:me/demo"])
def test_an_ssh_origin_gets_the_address_that_everybody_can_read(tmp_path: Path, url: str) -> None:
    public = tmp_path / "public"
    public.mkdir()
    _git(_make_repo(public), "tag", "v1")
    repo = _make_repo(tmp_path)
    _git(repo, "remote", "set-url", "origin", url)

    def origin() -> str:
        return _git(repo, "config", "remote.origin.url").strip()
    _as_new_clone(repo)  # not known to be at GitHub
    assert origin() == url
    _as_new_clone(repo, str(public / "gone"))  # private, or not there yet: the user needs the key
    assert origin() == url
    _as_new_clone(repo, str(public / "demo"))
    assert origin() == str(public / "demo")
    _git(repo, "fetch", "-q", "--tags")
    assert _git(repo, "tag").split() == ["v1"]
    _git(repo, "remote", "set-url", "origin", "https://gitlab.com/me/demo")
    _as_new_clone(repo, str(public / "demo"))
    assert origin() == "https://gitlab.com/me/demo"


@pytest.mark.parametrize("name", ["x.git", ".bare", "."])
def test_a_bare_clone(tmp_path: Path, path: str, name: str) -> None:
    bare = tmp_path / "repo" / name
    (bare / "objects").mkdir(parents=True)
    (bare / "logs").mkdir()
    (bare / "worktrees" / "w").mkdir(parents=True)
    (bare / "HEAD").write_text("ref: refs/heads/main\n")
    secret = f'[remote "o"]\n\turl = https://me:{TOKEN}@github.com/x\n'
    for file in ("config", "config.worktree", "config.lock", "worktrees/w/config.worktree", "FETCH_HEAD",
                 "logs/HEAD", "worktrees/w/config.worktree.lock", "credentials", ".git-credentials"):
        (bare / file).write_text(secret)
    (bare / "notes").write_text(TOKEN)  # not git's
    _sanitize(tmp_path / "repo", path)
    left = {str(f.relative_to(bare)): f.read_text() for f in bare.rglob("*") if f.is_file()}
    clean = secret.replace(f"me:{TOKEN}@", "")
    assert left == {"HEAD": "ref: refs/heads/main\n", "notes": TOKEN, "config": clean, "logs/HEAD": clean,
                    "FETCH_HEAD": clean,  # may be tracked, in a test's own repo
                    "config.worktree": clean, "worktrees/w/config.worktree": clean}
