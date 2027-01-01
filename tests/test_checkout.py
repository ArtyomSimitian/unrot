import os
import pwd
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from unrot import checkout
from unrot.cli import EXIT_ERROR, EXIT_FAIL, main
from unrot.checkout import (Checkout, CheckoutError, clone, clone_folder, cloned_slugs, clones_into,
                            clones_itself, copy_size, enters, enters_from_above, from_local, git_parts,
                            github_slug, has_remote, hidden_beside, in_copy, lacks_parts, new_beside,
                            past_the_copy, shares_history, top_folder, write_config)


@pytest.mark.parametrize("url", [
    "https://github.com/Psf/Requests",
    "https://github.com/psf/requests.git",
    "https://github.com/psf/requests/",
    "http://github.com/psf/requests",
    "git@github.com:psf/requests.git",
    "ssh://git@github.com/psf/requests.git",
    "github.com/psf/requests",
    # audit-2 PR 3: browser-pasted URLs and origins with a user or a port
    "https://x-access-token:abc@github.com/psf/requests.git",
    "https://github.com:443/psf/requests",
    "https://www.github.com/psf/requests",
])
def test_github_slug_forms(url: str) -> None:
    assert github_slug(url) == "psf/requests"


@pytest.mark.parametrize("url", [
    "https://github.com/psf/requests?tab=readme-ov-file",
    "https://github.com/psf/requests#readme",
])
def test_browser_urls_only_for_cli_targets(url: str) -> None:
    assert github_slug(url, browser=True) == "psf/requests"
    assert github_slug(url) is None  # git doesn't take these, so a README clone isn't this repo


def test_github_path_keeps_case_and_rejects_dot_git() -> None:
    from unrot.checkout import github_path
    assert github_path("https://github.com/Psf/Requests.git") == "Psf/Requests"
    assert github_path("https://github.com/a/.git") is None
    assert github_slug("https://@github.com/psf/requests") == "psf/requests"  # like the wrapper


@pytest.mark.parametrize("url", [
    "https://gitlab.com/psf/requests",
    "https://github.com/psf",
    "https://github.com/psf/requests/tree/main",
    "requests",
    "https://github.com/-psf/requests",  # GitHub names can't start with "-"
    "https://github.com/psf/req uests",
    "https://github.com/ps?f/requests",
    "https://github.com/psf/requests\x00",
])
def test_github_slug_rejects(url: str) -> None:
    assert github_slug(url) is None


@pytest.mark.parametrize(
    "script",
    [
        "git clone https://github.com/psf/requests.git\ncd requests\n",
        "git clone --depth 1 github.com/psf/requests\n",  # fails in real git, but it is the intent
        "git clone git@github.com:psf/requests.git\n",  # SSH counts for the start dir
        "git clone https://github.com/psf/requests.git; cd requests\n",  # audit M15a
        "git clone https://github.com/psf/requests&&cd requests\n",
        "git clone \\\n  https://github.com/psf/requests\n",  # continuation
        "git clone -b main https://github.com/psf/requests\n",
        "sudo git -C /tmp clone https://github.com/psf/requests\n",
        "GIT_LFS_SKIP_SMUDGE=1 git clone https://www.github.com/psf/requests//\n",
        "git clone https://github.com/psf/requests # the source\n",
        # audit-2 PR 3
        "git clone -c fetch.fsck.badTimezone=ignore https://github.com/psf/requests.git\n",  # requests L65
        "git -c core.x=y -C a -C b --no-pager clone https://github.com/psf/requests\n",
        # third audit, item 8
        "sudo -n git clone https://github.com/psf/requests\n",
        "command -p git clone https://github.com/psf/requests\n",
        "time -p git clone https://github.com/psf/requests\n",
        "cat <<< 'x'\ngit clone https://github.com/psf/requests\n",  # a here-string
        "echo $(( 1 << 2 ))\ngit clone https://github.com/psf/requests\n",
        "echo 'a << b'\ngit clone https://github.com/psf/requests\n",
        "# use cat << EOF to see\ngit clone https://github.com/psf/requests\n",
        "cat <<END-OF-TEXT\nhi\nEND-OF-TEXT\ngit clone https://github.com/psf/requests\n",
        "if true; then git clone https://github.com/psf/requests; fi\n",
        "sudo -E -u me git clone https://github.com/psf/requests\n",
        "env -i PATH=/usr/bin git clone https://github.com/psf/requests\n",
        "sh -c 'git clone https://github.com/psf/requests'\n",
        "bash -c \"cd /tmp && git clone https://github.com/psf/requests\"\n",
        "git clone https://github.com/kennethreitz/requests.git\n",  # its owner before, or a fork's original
    ],
)
def test_clones_itself(script: str) -> None:
    assert clones_itself(script, "psf/requests")


@pytest.mark.parametrize(
    "script",
    [
        "git clone https://github.com/psf/other\n",
        "pip install requests\n",
        "# git clone https://github.com/psf/requests\n",
        "echo git clone https://github.com/psf/requests\n",
        "git clone https://github.com/x/y && echo https://github.com/psf/requests\n",  # audit M15b
        "git log https://github.com/psf/requests\n",
        # audit-2 PR 3: an empty word is not a command separator
        'echo "" git clone https://github.com/psf/requests\n',
        "cat <<EOF\ngit clone https://github.com/psf/requests\nEOF\n",  # heredoc body
        "cat <<'X' > notes.md\n  git clone https://github.com/psf/requests\nX\n",
        # third audit, item 8
        "echo 'one\ngit clone https://github.com/psf/requests\ntwo'\n",  # a multi-line string
        'echo ";" git clone https://github.com/psf/requests\n',  # a quoted separator
        "git -Cb clone https://github.com/psf/requests\n",  # real git rejects -Cb
    ],
)
def test_does_not_clone_itself(script: str) -> None:
    assert not clones_itself(script, "psf/requests")


def test_clones_itself_needs_a_slug() -> None:
    assert not clones_itself("git clone https://github.com/psf/requests\n", None)


def _make_repo(tmp_path: Path, name: str = "demo") -> Path:
    repo = tmp_path / name
    repo.mkdir()

    def run(*a: str) -> None:
        subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True)

    run("init", "-q", "-b", "main")
    (repo / "hello.txt").write_text("hello\n")
    run("add", ".")
    run("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "init")
    run("remote", "add", "origin", "https://github.com/Example/Demo.git")
    return repo


def test_an_origin_too_long_for_a_programs_argument(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    config = repo / ".git" / "config"
    config.write_text(config.read_text().replace("https://github.com/", "work:" + "a" * 300_000))
    assert from_local(repo).slug is None


@pytest.mark.parametrize(("origin", "slug"), [
    ("git@github.com-work:Me/Demo.git", "me/demo"), ("ssh://git@ssh.github.com:443/me/demo.git", "me/demo"),
    ("work:me/demo", "me/demo"), ("git@work:me/demo.git", "me/demo"), ("ssh://git@work/me/demo", "me/demo"),
    ("gh:me/demo", "me/demo"), ("github.com-lab:me/demo", None),
    ("lab:me/demo", None), ("git@gitlab.com:me/demo.git", None), ("git@github.mycorp.com:me/demo.git", None),
    ("ssh://git@gitlab.com:443/me/demo.git", None), ("https://gitlab.com/me/demo", None),
    ("/srv/me/demo", None), ("../me/demo", None), ("work:me/demo/more", None), ("notgithub:me/demo", None),
])
def test_an_origin_by_the_users_own_name_for_github(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, origin: str, slug: str | None) -> None:
    # What `ssh -G` prints, which reads ~/.ssh/config: an alias's host, or else the name itself.
    ssh = tmp_path / "bin" / "ssh"
    ssh.parent.mkdir()
    ssh.write_text('#!/bin/sh\ncase $2 in work) h=ssh.github.com ;; *lab) h=gitlab.com ;; *) h=$2 ;; esac\n'
                   'echo "user git"; echo "hostname $h"\n')
    ssh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{ssh.parent}{os.pathsep}{os.environ['PATH']}")
    config = tmp_path / "gitconfig"
    config.write_text('[url "git@github.com:"]\n\tinsteadOf = gh:\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    repo = _make_repo(tmp_path)
    _git(repo, "remote", "set-url", "origin", origin)
    co = from_local(repo)
    assert co.slug == slug and co.github_name.lower() == ("demo" if slug else "")
    if origin.startswith("github.com-lab"):
        return  # without ssh, nothing tells that this is another host
    ssh.unlink()
    (ssh.parent / "git").symlink_to(shutil.which("git") or "")
    monkeypatch.setenv("PATH", str(ssh.parent))
    assert from_local(repo).slug == (None if "work" in origin and "github" not in origin else slug)


def test_a_clone_that_lacks_something(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    assert lacks_parts(repo) is None and lacks_parts(tmp_path) is None
    _git(tmp_path, "clone", "-q", "--shared", "demo", "borrows")
    assert "from another folder" in (lacks_parts(tmp_path / "borrows") or "")
    _git(repo, "sparse-checkout", "set", "docs")
    assert "sparse-checkout" in (lacks_parts(repo) or "")


def test_from_local(tmp_path: Path) -> None:
    co = from_local(_make_repo(tmp_path))
    assert co.name == "demo"
    assert co.slug == "example/demo"
    assert co.sha and len(co.sha) == 40


def test_from_local_subfolder_does_not_borrow_parent_repo(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "docs").mkdir()
    co = from_local(repo / "docs")  # audit M18
    assert (co.name, co.slug, co.sha, co.inside) == ("docs", None, None, "example/demo")


def test_a_shallow_or_detached_checkout_is_partial(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    assert not from_local(repo).partial
    subprocess.run(["git", "clone", "-q", "--depth=1", f"file://{repo}", str(tmp_path / "shallow")],
                   check=True)
    assert from_local(tmp_path / "shallow").partial
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "--detach"], check=True)
    assert from_local(repo).partial


@pytest.mark.skipif(os.geteuid() != 0, reason="only root can give a folder away")
def test_from_local_of_another_users_folder(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    subprocess.run(["chown", "-R", "1234", str(repo)], check=True)
    assert from_local(repo).slug == "example/demo"


@pytest.mark.parametrize(("block", "folder"), [
    ("cd demo", ""), ("cd demo/ && ls", ""), ("# first\ncd ./demo/api && ls", "api"), ("cd demo-2", None),
    ("ls\ncd demo", None), ("cd", None), ("", None),
])
def test_enters(block: str, folder: str | None) -> None:
    assert enters(block, "demo") == folder


def test_from_local_without_git(tmp_path: Path) -> None:
    (tmp_path / "plain").mkdir()
    co = from_local(tmp_path / "plain")
    assert (co.slug, co.sha) == (None, None)


def test_clone_pins_ref(tmp_path: Path) -> None:
    src = _make_repo(tmp_path)
    first = from_local(src).sha
    (src / "hello.txt").write_text("changed\n")
    subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-qam", "second"], check=True)
    co = clone(f"file://{src}", tmp_path / "out", ref=first)
    assert co.sha == first
    assert (co.path / "hello.txt").read_text() == "hello\n"


def test_clone_of_another_branch_or_tag(tmp_path: Path) -> None:
    src = _make_repo(tmp_path)

    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        *args], check=True, capture_output=True)
    git("tag", "v1")
    git("checkout", "-qb", "feature/x")
    (src / "hello.txt").write_text("feature\n")
    git("commit", "-qam", "second")
    feature = from_local(src).sha
    git("checkout", "-q", "main")
    co = clone(f"file://{src}", tmp_path / "branch", ref="feature/x")
    assert (co.sha, (co.path / "hello.txt").read_text()) == (feature, "feature\n")
    co = clone(f"file://{src}", tmp_path / "tag", ref="v1")
    assert (co.sha, (co.path / "hello.txt").read_text()) == (from_local(src).sha, "hello\n")


def _git(folder: Path, *args: str) -> str:
    me = ["-c", "user.name=t", "-c", "user.email=t@x.invalid", "-c", "protocol.file.allow=always"]
    return subprocess.run(["git", "-C", str(folder), *me, *args], check=True, capture_output=True,
                          text=True).stdout


def _lay_over(top: Path, to: Path) -> Path:
    """The .git that a worktree or submodule gets in the container, made here instead, next to its files."""
    shutil.copytree(top, to, ignore=lambda folder, names: {".git"} & {*names})
    parts = git_parts(top)
    (to / "tmp").mkdir()
    write_config(top, to / "tmp")
    for source, wanted in [*parts, (to / "tmp", lambda name: True)]:
        for path in source.rglob("*"):
            name = path.relative_to(source)
            if path.is_file() and all(wanted(p.as_posix()) for p in (name, *name.parents)):
                (to / ".git" / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, to / ".git" / name)
    shutil.rmtree(to / "tmp")
    return to


def test_a_submodule_gets_a_git_folder_of_its_own(tmp_path: Path) -> None:
    (tmp_path / "lib").mkdir()
    lib, repo = _make_repo(tmp_path / "lib"), _make_repo(tmp_path)
    _git(repo, "submodule", "add", "-q", str(lib), "sub")
    co = from_local(repo / "sub")
    assert (co.name, co.sha) == ("sub", from_local(lib).sha)
    copy = _lay_over(repo / "sub", tmp_path / "copy")
    assert _git(copy, "status", "--short") == "" and _git(copy, "remote", "get-url", "origin") == f"{lib}\n"


def test_clone_rejects_option_like_ref(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        clone("file:///nowhere", tmp_path / "x", ref="--upload-pack=evil")


def test_clone_of_missing_repo_fails_fast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Over HTTPS GitHub answers 401 for a missing repo; git must not wait on
    # a credential prompt. A local server answers 401 to everything, so this
    # tests exactly that, offline. Runs in a thread so a hang fails the test.
    import http.server
    import threading

    auth_seen: list[str] = []

    class Unauthorized(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            if self.headers.get("Authorization"):
                auth_seen.append(self.headers["Authorization"])
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    # Third audit, item 7: the host's ~/.netrc and askpass programs must not
    # answer the 401 with the user's credentials.
    home = tmp_path / "home"
    home.mkdir()
    (home / ".netrc").write_text("machine 127.0.0.1 login me password hunter2\n")
    askpass = tmp_path / "askpass"
    askpass.write_text("#!/bin/sh\necho hunter2\n")
    askpass.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SSH_ASKPASS", str(askpass))
    monkeypatch.setenv("SSH_ASKPASS_REQUIRE", "force")
    monkeypatch.setenv("GIT_ASKPASS", str(askpass))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Unauthorized)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    outcome: list[BaseException | None] = []

    def go() -> None:
        try:
            clone(f"http://127.0.0.1:{server.server_port}/nope.git", tmp_path / "x")
            outcome.append(None)
        except BaseException as e:  # noqa: BLE001
            outcome.append(e)

    try:
        t = threading.Thread(target=go, daemon=True)
        t.start()
        t.join(60)
    finally:
        server.shutdown()
        server.server_close()
    assert outcome, "git clone hung on a credential prompt"
    err = outcome[0]
    assert isinstance(err, subprocess.CalledProcessError)
    assert "401" in err.stderr or "Authentication failed" in err.stderr or "terminal prompts" in err.stderr
    assert auth_seen == [], "credentials were sent"


def test_clone_ignores_host_attributes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = _make_repo(tmp_path)
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    (home / ".config" / "git" / "attributes").write_text("* text eol=crlf\n")
    monkeypatch.setenv("HOME", str(home))
    co = clone(f"file://{src}", tmp_path / "out")
    assert (co.path / "hello.txt").read_bytes() == b"hello\n"


def test_clone_ignores_host_git_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A global config with a hook-like insteadOf rewrite must not apply to
    # unrot's clone: the user's config, credentials and hooks stay out.
    src = _make_repo(tmp_path)
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text(f'[url "file:///nowhere/"]\n\tinsteadOf = file://{src}\n')
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("GIT_CONFIG_GLOBAL")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))  # would redirect every git call
    co = clone(f"file://{src}", tmp_path / "out")
    assert (co.path / "hello.txt").read_text() == "hello\n"


def test_a_worktree_gets_a_git_folder_of_its_own(tmp_path: Path) -> None:
    repo, tree = _make_repo(tmp_path), tmp_path / "wt"
    (repo / ".gitignore").write_text(".env\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "second")
    _git(repo, "worktree", "add", "-q", "-b", "feature", str(tree))
    (repo / "main-only.txt").write_text("x\n")
    _git(repo, "add", ".")  # staged there, not here
    (tree / "hello.txt").write_text("changed\n")
    (tree / "staged.txt").write_text("x\n")
    _git(tree, "add", "staged.txt")
    (tree / ".env").write_text("x\n")
    co = from_local(tree)
    # A reader's clone, and so `cd demo`, has the repo's name, not the worktree's.
    assert (co.name, co.slug) == ("demo", "example/demo") and co.ignored == {".env"}
    (repo / ".git" / "worktrees" / "wt" / "index.lock").write_text("")
    # Neither the programs that a repo's config names may run, nor may it say where the files are.
    _git(repo, "config", "core.fsmonitor", f"touch {tmp_path}/ran; false")
    _git(repo, "config", "uploadpack.packObjectsHook", f"touch {tmp_path}/ran; false")
    assert not in_copy(co)(".git") and in_copy(co)("hello.txt") and copy_size(co)[0] > 100
    copy = _lay_over(tree, tmp_path / "copy")
    assert not (tmp_path / "ran").exists()
    assert not (copy / ".git" / "index.lock").exists()
    _git(copy, "config", "--unset", "core.fsmonitor")
    assert _git(copy, "status", "--short", "--branch") == "## feature\n M hello.txt\nA  staged.txt\n"
    assert _git(copy, "remote", "get-url", "origin") == "https://github.com/Example/Demo.git\n"
    assert _git(copy, "log", "--oneline", "main").count("\n") == 2
    assert not (copy / ".git" / "worktrees").exists() and _git(copy, "worktree", "list").count("\n") == 1


def test_a_worktree_with_relative_paths(tmp_path: Path) -> None:
    repo, tree = _make_repo(tmp_path), tmp_path / "wt"
    _git(repo, "worktree", "add", "-q", "-b", "feature", str(tree))
    # As `git worktree add --relative-paths` writes them, from git 2.48 on.
    (tree / ".git").write_text("gitdir: ../demo/.git/worktrees/wt\n")
    (repo / ".git" / "worktrees" / "wt" / "gitdir").write_text("../../../../wt/.git\n")
    assert from_local(tree).name == "demo"
    assert _git(_lay_over(tree, tmp_path / "copy"), "status", "--short", "--branch") == "## feature\n"


def test_a_worktree_of_a_bare_repo(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    for bare, name in (("shop.git", "shop"), ("proj/.bare", "proj")):
        (tmp_path / bare).parent.mkdir(exist_ok=True)
        _git(tmp_path, "clone", "-q", "--bare", str(repo), bare)
        tree = tmp_path / f"{name}-wt"
        _git(tmp_path / bare, "worktree", "add", "-q", "-b", "feature", str(tree))
        assert from_local(tree).name == name
        assert _git(_lay_over(tree, tmp_path / f"{name}-copy"), "status", "--short") == ""


def test_a_folder_that_git_tracks_brings_the_repo_around_it(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    for name in ("packages/app/a.txt", "packages/core/c.txt", "packages/app-2/x.txt"):
        (repo / name).parent.mkdir(parents=True)
        (repo / name).write_text("x\n")
    (repo / ".gitignore").write_text("*.log\n")
    _git(repo, "add", ".")
    for name in ("packages/app/new.txt", "packages/app/a.log", "packages/core/.env", "packages/core/b.log",
                 "notes.txt", "keys/id_rsa", "packages/app-2/new.txt"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x\n")
    co = from_local(repo / "packages" / "app")
    assert (co.path, co.name, co.within) == (repo / "packages" / "app", "app", "packages/app")
    assert (co.top, co.top_name, co.slug, co.inside) == (repo, "demo", "example/demo", None)
    wanted = in_copy(co)
    files = [p.relative_to(repo) for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts]
    copied = {str(p) for p in files if all(wanted(str(q)) for q in (p, *p.parents))}
    assert copied == {"hello.txt", ".gitignore", "packages/app/a.txt", "packages/app/new.txt",
                      "packages/core/c.txt", "packages/app-2/x.txt"}
    assert wanted(".") and wanted(".git") and wanted(".git/HEAD") and not wanted("keys")
    assert sorted(new_beside(co)) == ["keys", "notes.txt", "packages/app-2/new.txt", "packages/core/.env"]


def test_what_never_comes_along_with_a_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Some people keep their settings in git, with their home as the repo's folder."""
    home = _make_repo(tmp_path, "me")
    (home / "nvim").mkdir()
    (home / "nvim" / "init.lua").write_text("x\n")
    _git(home, "add", ".")

    def top(folder: Path = home / "nvim") -> Path | None:
        co = from_local(folder)
        assert (co.top is None) == (co.beside == frozenset()) == (co.slug is None)
        return co.top
    assert top() == home
    # A plain folder in there.
    (home / "proj").mkdir()
    (home / "proj" / "x").write_text("x\n")
    assert top(home / "proj") is None
    # The home of who runs unrot, also as a link; or a folder above that.
    monkeypatch.setenv("HOME", str(home))
    assert top() is None
    (tmp_path / "link").symlink_to(home)
    monkeypatch.setenv("HOME", str(tmp_path / "link"))
    assert top() is None
    monkeypatch.setenv("HOME", str(tmp_path / "gone"))
    user = pwd.struct_passwd(("me", "x", 1000, 1000, "", str(tmp_path / "link"), "/bin/sh"))
    with monkeypatch.context() as m:
        m.setattr(pwd, "getpwall", lambda: [user])
        assert top() is None
    monkeypatch.setenv("HOME", str(home / "nvim" / "deeper"))
    assert top() is None
    monkeypatch.setenv("HOME", "")
    assert top() == home
    # Another user's: with sudo, HOME is root's.
    user = pwd.struct_passwd(("me", "x", 1000, 1000, "", str(home), "/bin/sh"))
    service = pwd.struct_passwd(("www", "x", 33, 33, "", str(home), "/bin/false"))
    monkeypatch.setattr(pwd, "getpwall", lambda: [service])
    assert top() == home
    monkeypatch.setattr(pwd, "getpwall", lambda: [service, user])
    assert top() is None
    monkeypatch.setattr(pwd, "getpwall", lambda: [])
    (home / ".ssh").mkdir()  # of a machine whose users we don't know
    assert top() is None


def test_a_repo_does_not_say_itself_what_is_around_it(tmp_path: Path) -> None:
    """core.worktree in the .git of a stranger's zip."""
    work = tmp_path / "work"
    work.mkdir()
    zipped = _make_repo(work, "zip")
    (zipped / "app").mkdir()
    (zipped / "app" / "a.txt").write_text("x\n")
    _git(zipped, "add", ".")
    assert from_local(zipped / "app").top == zipped
    (work / "other-client.txt").write_text("secret\n")
    _git(zipped, "config", "core.worktree", str(work))
    _git(zipped, "add", str(work / "other-client.txt"), str(zipped / "app"))
    for folder in (zipped, zipped / "app"):
        co = from_local(folder)
        assert (co.path, co.top, co.beside) == (folder, None, frozenset())


def _bare_shaped(zipped: Path, worktree: str) -> None:
    """Make a folder a git repo without a .git, whose index has its own files."""
    _git(zipped.parent, "init", "-q", "--bare", str(zipped))
    _git(zipped, "config", "core.bare", "false")
    _git(zipped, "config", "core.worktree", worktree)
    _git(zipped, "--work-tree", str(zipped.parent), "add", "-f", str(zipped / "README.md"),
         str(zipped / "app" / "README.md"))


def test_a_folder_laid_out_as_a_repo_does_not_get_the_one_around_it(tmp_path: Path) -> None:
    """A stranger's zip, unpacked in a private repo. git asked in there answers for the zip's repo,
    whose files are where its core.worktree says: those of the private one."""
    repo = _make_repo(tmp_path)
    zipped = repo / "zip"
    (zipped / "app").mkdir(parents=True)
    for folder in (zipped, zipped / "app"):
        (folder / "README.md").write_text("x\n")
    _bare_shaped(zipped, "../")
    for _tracked in (False, True):  # also if the user has added the zip to the private repo
        for folder in (zipped, zipped / "app"):
            assert top_folder(folder) == repo and _git(folder, "ls-files", ".")
            co = from_local(folder)
            assert (co.path, co.top, co.slug, co.beside) == (folder, None, None, frozenset())
        _git(repo, "add", "-f", "zip/README.md", "zip/app/README.md")
    # The files that say so taken out, it is a folder like any other.
    for name in ("HEAD", "config", "index"):
        (zipped / name).unlink()
    assert from_local(zipped).top == from_local(zipped / "app").top == repo


def test_a_folder_that_only_seems_to_be_in_a_repo(tmp_path: Path) -> None:
    repo, zipped = _make_repo(tmp_path), tmp_path / "demo" / "zip"
    (tmp_path / "lib").mkdir()
    lib = _make_repo(tmp_path / "lib")

    def put() -> None:
        shutil.rmtree(zipped, ignore_errors=True)
        zipped.mkdir()
        (zipped / "README.md").write_text("x\n")

    def alone() -> bool:
        try:
            co = from_local(zipped)
        except CheckoutError:  # nothing is copied at all
            return True
        return (co.path, co.top, co.beside) == (zipped, None, frozenset())
    # Somebody's folder where a submodule, or a file, of the repo was.
    _git(repo, "submodule", "add", "-q", str(lib), "zip")
    put()
    assert alone()
    _git(repo, "rm", "-q", "-f", "--cached", "zip")
    shutil.rmtree(zipped)
    zipped.write_text("x\n")
    _git(repo, "add", "zip")
    zipped.unlink()
    put()
    assert alone()
    # The files as the repo has them, but a .git that git itself passes over.
    _git(repo, "rm", "-q", "--cached", "zip")
    _git(repo, "add", "zip/README.md")
    assert from_local(zipped).top == repo
    (zipped / ".git").symlink_to("gone")
    assert alone()
    (zipped / ".git").unlink()
    (zipped / ".git").mkdir()
    assert alone()
    # One that shares the objects of the repo around it, or is a link to its .git.
    put()
    (zipped / "HEAD").write_text("ref: refs/heads/main\n")
    (zipped / "commondir").write_text("../.git\n")
    assert alone()
    put()
    (zipped / ".git").symlink_to("../.git")
    assert alone()


def test_submodules_beside_the_folder_come_along(tmp_path: Path) -> None:
    for name in ("inner", "lib"):
        (tmp_path / name).mkdir()
    inner, lib, repo = _make_repo(tmp_path / "inner"), _make_repo(tmp_path / "lib"), _make_repo(tmp_path)
    _git(lib, "submodule", "add", "-q", str(inner), "deep")
    _git(lib, "commit", "-qm", "x")
    _git(repo, "submodule", "add", "-q", str(lib), "third_party/lib")
    _git(repo, "submodule", "add", "-q", str(lib), "gone")
    _git(repo, "submodule", "deinit", "-q", "-f", "gone")
    _git(repo, "submodule", "add", "-q", str(lib), "moved")
    _git(repo, "-C", "third_party/lib", "submodule", "update", "--init", "-q")
    (repo / "app").mkdir()
    (repo / "app" / "a.txt").write_text("x\n")
    _git(repo, "add", ".")
    (repo / "third_party" / "lib" / "deep" / "notes.txt").write_text("x\n")
    # Not through a link, whatever git tracks where that leads to.
    shutil.rmtree(repo / "moved")
    (repo / "moved").symlink_to("third_party/lib")
    co = from_local(repo / "app")
    ours = {"third_party/lib", "third_party/lib/.git", "third_party/lib/hello.txt", "third_party/lib/deep",
            "third_party/lib/deep/.git", "third_party/lib/deep/hello.txt", "gone", "moved"}
    assert ours <= co.beside and "third_party/lib/deep/notes.txt" not in co.beside
    assert not any(name.startswith(("gone/", "moved/")) for name in co.beside)
    assert "third_party/lib/deep/notes.txt" in new_beside(co)
    # One whose own config says that its files are elsewhere.
    _git(repo, "config", "-f", ".git/modules/third_party/lib/config", "core.worktree", str(tmp_path))
    assert "third_party/lib/hello.txt" not in from_local(repo / "app").beside


@pytest.mark.parametrize("mark", ["skip-worktree", "assume-unchanged"])
def test_a_tracked_file_with_a_secret_stays_out(tmp_path: Path, mark: str) -> None:
    repo = _make_repo(tmp_path)
    (repo / "app").mkdir()
    for name in ("app/mine.yml", "conf.yml", "sparse.yml", "other.yml"):
        (repo / name).write_text("key: changeme\n")
    _git(repo, "add", ".")
    _git(repo, "update-index", f"--{mark}", "app/mine.yml", "conf.yml", "sparse.yml")
    (repo / "conf.yml").write_text("key: real\n")
    (repo / "sparse.yml").unlink()  # as a sparse checkout does
    co = from_local(repo / "app")
    assert "other.yml" in co.beside and "conf.yml" not in co.beside and hidden_beside(co) == ["conf.yml"]
    assert in_copy(co)("app/mine.yml")  # in the folder that was given


def test_what_git_has_encrypted_stays_out(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "app").mkdir()
    (repo / ".gitattributes").write_text("*.key filter=git-crypt\n*.bin filter=lfs\n")
    for name in ("app/mine.key", "a.key", "b.bin", "c.txt"):
        (repo / name).write_text("real\n")
    _git(repo, "add", ".")
    assert "a.key" in from_local(repo / "app").beside  # as it is in git, if git-crypt isn't set up
    _git(repo, "config", "filter.git-crypt.smudge", "git-crypt smudge")
    _git(repo, "config", "filter.lfs.smudge", "git-lfs smudge -- %f")
    co = from_local(repo / "app")
    assert {"b.bin", "c.txt"} <= co.beside and "a.key" not in co.beside and hidden_beside(co) == ["a.key"]
    copied = in_copy(co)
    assert copied("app/mine.key") and copied(".git/config") and not copied(".git/git-crypt")
    assert in_copy(from_local(repo))(".git/git-crypt")  # the whole repo is what the user gave


def test_a_filter_for_all_repos_of_the_user(tmp_path: Path, home: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "app").mkdir()
    (repo / ".gitattributes").write_text("*.key filter=myCrypt\n")
    for name in ("app/a.txt", "a.key"):
        (repo / name).write_text("real\n")
    _git(repo, "add", ".")
    assert hidden_beside(from_local(repo / "app")) == []
    (home / ".gitconfig").write_text(
        '[filter "myCrypt"]\n\tsmudge = decrypt\n[filter "to crypt x"]\n\tsmudge = cat\n')
    co = from_local(repo / "app")
    assert "a.key" not in co.beside and hidden_beside(co) == ["a.key"]


def test_what_a_submodule_has_encrypted_stays_out(tmp_path: Path) -> None:
    lib, repo = _make_repo(tmp_path, "lib"), _make_repo(tmp_path)
    (lib / "docs").mkdir()
    (lib / ".gitattributes").write_text("*.key filter=git-crypt\n")
    for name in ("a.key", "docs/a.txt"):
        (lib / name).write_text("real\n")
    _git(lib, "add", ".")
    _git(lib, "commit", "-qm", "x")
    (repo / "app").mkdir()
    (repo / "app" / "a.txt").write_text("x\n")
    _git(repo, "submodule", "add", "-q", str(lib), "sub/git-crypt")
    _git(repo, "add", ".")
    sub = repo / "sub" / "git-crypt"
    _git(sub, "config", "filter.git-crypt.smudge", "git-crypt smudge")
    co = from_local(repo / "app")
    assert "sub/git-crypt/a.key" not in co.beside and hidden_beside(co) == ["sub/git-crypt/a.key"]
    # Nor the key to it, which is in the .git of the repo around it.
    copied, its = in_copy(co), ".git/modules/sub/git-crypt"
    assert copied(its) and copied(f"{its}/config") and not copied(f"{its}/git-crypt/keys")
    its = ".git/worktrees/git-crypt"  # where git-crypt looks for it in a worktree
    assert copied(its) and copied(f"{its}/HEAD") and not copied(f"{its}/git-crypt/keys")
    [(_, wanted)] = git_parts(from_local(sub / "docs").top or sub)
    assert wanted("config") and not wanted("git-crypt")


def test_a_strangers_index_names_no_other_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, mine = _make_repo(tmp_path), tmp_path / "mine"
    _git(repo, "worktree", "add", "-q", str(mine), "-b", "x")
    zipped = _make_repo(tmp_path, "zipped")
    ask = checkout._git_bytes
    # git adds no such path to an index, but lists one that it finds there.
    listed = f"160000 {'1' * 40} 0\t{mine}\0".encode()
    monkeypatch.setattr(checkout, "_git_bytes", lambda path, *args: (
        listed if path == zipped and "--stage" in args else ask(path, *args)))
    assert checkout._with_submodules(zipped) == [""]


def test_how_much_is_copied(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "app").mkdir()
    (repo / "app" / "a.txt").write_text("x\n")
    _git(repo, "add", ".")
    size, files = copy_size(from_local(repo / "app"))
    (repo / "notes.txt").write_text("x" * 1000)  # stays out
    (repo / "app" / "b.txt").write_text("x" * 1000)
    assert copy_size(from_local(repo / "app")) == (size + 1000, files + 1)


@pytest.mark.parametrize(("block", "found"), [
    ("cd app", ("app", "", 1)), ("cd packages/app && ls", ("packages", "app", 2)),
    ("cd ./packages/core", ("packages", "core", 2)), ("cd demo", ("demo", "", 3)),
    ("cd demo/packages/app", ("demo", "packages/app", 3)), ("cd app/gone", ("app", "gone", 1)),
    ("cd core", None), ("cd docs", None), ("ls\ncd app", None), ("cd ../core", None),
])
def test_enters_from_above(tmp_path: Path, block: str, found: tuple[str, str, int] | None) -> None:
    for name in ("packages/app", "packages/core", "docs"):
        (tmp_path / "demo" / name).mkdir(parents=True)
    co = Checkout(path=tmp_path / "demo" / "packages" / "app", name="app", slug=None, sha=None,
                  top=tmp_path / "demo", top_name="demo")
    assert enters_from_above(block, co) == found


def test_a_folder_with_the_name_of_its_repo(tmp_path: Path) -> None:
    (tmp_path / "demo" / "demo" / "in").mkdir(parents=True)
    (tmp_path / "demo" / "docs").mkdir()
    co = Checkout(path=tmp_path / "demo" / "demo", name="demo", slug=None, sha=None, top=tmp_path / "demo",
                  top_name="demo")
    assert enters_from_above("cd demo/in", co) == ("demo", "in", 1)
    assert enters_from_above("cd demo/docs", co) == ("demo", "docs", 2)
    assert enters_from_above("cd demo/gone", co) == ("demo", "gone", 1)


def test_github_slug_rejects_dot_segments() -> None:
    assert github_slug("https://github.com/../x") is None
    assert github_slug("https://github.com/x/.") is None


@pytest.mark.parametrize(("block", "folder"), [
    ("git clone https://github.com/o/demo\ncd demo\nmkdir out || true", "demo"),
    ("git clone https://github.com/o/demo.git || exit 1\ncd demo", "demo"),
    ("git clone --depth 1 https://github.com/o/demo && cd demo", "demo"),
    ("[ ! -d demo ] && git clone https://github.com/o/demo", None),
    ("[ -d demo ] || git clone https://github.com/o/demo", None),
    ("git clone https://github.com/o/demo || true", None),
    ("test -d demo || git clone https://github.com/o/demo", None),
    ("! test -d demo && git clone https://github.com/o/demo", None),
    ("[[ ! -d demo ]] && git clone https://github.com/o/demo", None),
    ("npm test && git clone https://github.com/o/demo", "demo"),
    ("[ -d demo ] ||\n  git clone https://github.com/o/demo", None),
    ("sudo apt install -y git && git clone https://github.com/o/demo", "demo"),
    ("if [ ! -d demo ]; then\n  git clone https://github.com/o/demo\nfi", None),
    ("git clone https://github.com/o/demo /tmp/x", None),
    ("cd ~/ws\ngit clone https://github.com/o/demo", None),
    ("git clone https://github.com/o/other", None),
    ("git clone https://github.com/o/demo\ncd demo\nif [ -f x ]; then\n  ls\nfi", "demo"),
    ("if true; then ls; fi\ngit clone https://github.com/o/demo", "demo"),
    ("git  clone https://github.com/o/demo || true", None),
    ("git -C .. clone https://github.com/o/demo", None),
    ("echo $'it\\'s'\ngit clone https://github.com/o/demo", "demo"),
])
def test_the_folder_that_a_later_clone_makes(block: str, folder: str | None) -> None:
    assert clones_into(block, "o/demo") == folder


def test_a_commit_is_checked_out_on_the_default_branch(tmp_path: Path) -> None:
    src = _make_repo(tmp_path)
    first = from_local(src).sha
    subprocess.run(["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                    "commit", "-q", "--allow-empty", "-m", "second"], check=True)
    assert first
    # git's short name for the branch is heads/main then.
    subprocess.run(["git", "-C", str(src), "tag", "main", first], check=True)
    co = clone(f"file://{src}", tmp_path / "out", ref=first)
    assert co.sha == first

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(co.path), *args], check=True, capture_output=True,
                              text=True).stdout.strip()
    assert git("symbolic-ref", "HEAD") == "refs/heads/main"
    assert not co.newest and clone(f"file://{src}", tmp_path / "newest").newest
    git("pull", "--quiet")  # as in "to update: git pull"
    assert git("rev-parse", "HEAD") == from_local(src).sha


@pytest.mark.parametrize(("block", "folder"), [
    ("git clone https://github.com/o/demo.git --recursive", "demo"),
    ("git clone --depth 1 https://github.com/o/demo my-demo", "my-demo"),
    ("git clone https://github.com/o/other", None), ("pip install demo", None),
])
def test_clone_folder(block: str, folder: str | None) -> None:
    assert clone_folder(block, "o/demo") == folder


def test_what_git_ignores_is_known(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / ".gitignore").write_text("node_modules/\n.env\n*.log\nbuild/\n")
    for name in ("node_modules/x/a.js", ".env", "src/a.log", "src/a.py", "build/README.md", "tracked.log",
                 "new.py"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x\n")
    subprocess.run(["git", "-C", str(repo), "add", "-f", "tracked.log"], check=True)
    assert from_local(repo).ignored == {"node_modules", ".env", "src/a.log", "build"}
    assert from_local(repo / "src").ignored == {"a.log"}
    assert from_local(repo / "build").ignored == set()  # asked for by name
    assert from_local(tmp_path).ignored == set()  # not a repo


@pytest.mark.docker
def test_a_new_user_does_not_get_what_git_ignores(tmp_path: Path, base_image: str, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / ".gitignore").write_text(".env\nnode_modules/\n__pycache__/\n")
    for folder in ("node_modules", "__pycache__"):
        (repo / folder).mkdir()
        (repo / folder / "x.js").write_text("x\n")
    (repo / ".env").write_text("KEY=1\n")
    (repo / "new.txt").write_text("wip\n")
    steps = "ls -A | xargs echo has:\n"
    for before in ("", "git clone https://github.com/example/demo\ncd demo\n"):
        (repo / "README.md").write_text(f"# Demo\n\n```sh\n{before}{steps}false\n```\n")
        assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
        out = capsys.readouterr().out
        assert "has: .git .gitignore README.md hello.txt new.txt\n" in out
        assert "a new user doesn't have it: .env, node_modules\n" in out


@pytest.mark.parametrize(("script", "slugs"), [
    ("git clone https://github.com/A/Demo.git && cd Demo", ["a/demo"]),
    ("git clone --depth 1 http://github.com/a/demo x\ngit clone https://github.com/b/c", ["a/demo", "b/c"]),
    # What the git wrapper leaves to git itself, and no clone.
    ("git clone git@github.com:a/demo.git", []), ("git clone -b dev https://github.com/a/demo", []),
    ("git clone --branch=dev https://github.com/a/demo", []), ("curl https://github.com/a/demo", []),
])
def test_cloned_slugs(script: str, slugs: list[str]) -> None:
    assert cloned_slugs(script) == slugs


def test_a_clone_with_sudo_is_the_real_gits() -> None:
    script = "sudo -E git clone https://github.com/a/demo\ngit clone https://github.com/b/c sudo"
    assert cloned_slugs(script) == ["a/demo", "b/c"]
    assert cloned_slugs(script, as_root=False) == ["b/c"]


@pytest.mark.parametrize(("script", "past"), [
    ("sudo git clone https://github.com/A/Demo.git /opt/demo", True),
    ("git clone -b dev https://github.com/a/demo", True), ("git clone -bv1 https://github.com/a/demo", True),
    ("git clone --branch=v1 https://github.com/a/demo", True),
    ("git clone https://github.com/a/demo --branch v1", True),
    ("uv pip install git+https://github.com/a/demo", True),
    ("uvx --from git+https://github.com/a/demo.git@v1 demo", True),
    ("uv add 'demo[x] @ git+https://github.com/a/demo#egg=demo'", True),
    ("cargo install --git https://github.com/a/demo", True),
    # The wrapper has the copy for these.
    ("git clone https://github.com/a/demo", False), ("git clone -b main https://github.com/a/demo", False),
    ("git clone --branch main --depth 1 https://github.com/a/demo", False),
    ("pip install git+https://github.com/a/demo", False),
    ("uv run pip install git+https://github.com/a/demo", False),
    # Not this project.
    ("sudo git clone https://github.com/a/demo-tools", False),
    ("git clone -b dev https://github.com/b/lib", False),
    ("uv pip install git+https://github.com/a/demo2", False), ("uv add demo", False),
    ("sudo git clone git@gitlab.com:a/demo.git", False), ("uv add git+https://example.com/a/demo", False),
])
def test_what_gets_the_project_past_the_copy(script: str, past: bool) -> None:
    assert past_the_copy(script, {"a/demo", None}, "main") == past


def test_shares_history(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def git(folder: str, *args: str) -> None:
        me = ["-c", "user.name=t", "-c", "user.email=t@x.invalid"]
        subprocess.run(["git", "-C", str(tmp_path / folder), *me, *args], check=True, capture_output=True)

    for name in ("up/demo", "up/other", "up/empty", "own"):
        (tmp_path / name).mkdir(parents=True)
        git(name, "init", "-q", "-b", "main")
    for name in ("up/demo", "up/other", "own"):
        git(name, "commit", "-q", "--allow-empty", "-m", name)
    git(".", "clone", "-q", "up/demo", "fork")
    git("fork", "commit", "-q", "--allow-empty", "-m", "mine")
    monkeypatch.setattr(checkout, "_GITHUB", f"{tmp_path}/up/")

    def shares(name: str, up: str) -> bool | None:
        return shares_history(tmp_path / name, up)
    assert shares("fork", "demo") and not shares("fork", "other") and shares("fork", "other") is False
    assert shares("own", "demo") is False
    assert shares("fork", "gone") is None and shares("fork", "empty") is None
    # Fetched, but not what this one is made of.
    git("own", "fetch", "-q", "../up/demo", "main:theirs")
    assert shares("own", "demo") is False
    # The original went on since: only an older tag is in the fork.
    git("up/demo", "commit", "-q", "--allow-empty", "-m", "new")
    assert shares("fork", "demo") is False
    git("up/demo", "tag", "-a", "v1", "-m", "v1", "HEAD~1")
    assert shares("fork", "demo") is True
    assert has_remote(tmp_path / "fork") and not has_remote(tmp_path / "own")

    def silent(*args: object, timeout: float, **more: object) -> None:
        assert timeout <= 10  # `unrot plan` waits for it
        raise subprocess.TimeoutExpired("git", timeout)
    run = subprocess.run

    def slow(command: list[str], **more: Any) -> Any:
        return silent(timeout=0) if "rev-list" in command else run(command, **more)
    monkeypatch.setattr(subprocess, "run", slow)
    assert shares("fork", "demo") is None  # too long a history is no reason to stop
    monkeypatch.setattr(subprocess, "run", silent)
    assert shares("fork", "demo") is None


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty one, so that nobody's own git settings count."""
    home = tmp_path / "home"
    (home / ".config" / "git").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    for name in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL"):
        monkeypatch.delenv(name, raising=False)
    return home


@pytest.mark.parametrize("config", [
    None,  # git's own default place
    "[core]\n\texcludesFile = ~/mine\n",
    "[include]\n\tpath = ~/more\n",
])
def test_the_users_own_ignore_file_counts(tmp_path: Path, home: Path, config: str | None) -> None:
    repo = _make_repo(tmp_path)
    (home / ("mine" if config else ".config/git/ignore")).write_text(".env\nscratch/\nhello.txt\n")
    (home / "more").write_text("[core]\n\texcludesFile = ~/mine\n")
    if config:
        (home / ".gitconfig").write_text(config)
    (repo / ".gitignore").write_text("*.log\n")
    (repo / "scratch").mkdir()
    for name in (".env", "new.py", "scratch/a.log", "scratch/b.py"):
        (repo / name).write_text("x\n")
    assert from_local(repo).ignored == {".env", "scratch"}  # not hello.txt, which is tracked
    assert from_local(repo / "scratch").ignored == {"a.log"}  # asked for by name


def test_what_is_new_beside_the_folder_and_ignored(tmp_path: Path, home: Path) -> None:
    repo = _make_repo(tmp_path)
    (repo / "app").mkdir()
    (repo / "app" / "a.txt").write_text("x\n")
    _git(repo, "add", ".")
    (home / ".config" / "git" / "ignore").write_text(".idea/\n")
    (repo / ".idea").mkdir()
    for name in ("new.txt", ".idea/x.xml"):
        (repo / name).write_text("x\n")
    assert new_beside(from_local(repo / "app")) == ["new.txt"]


def test_the_repos_config_chooses_no_ignore_file(tmp_path: Path, home: Path) -> None:
    repo = _make_repo(tmp_path)
    (tmp_path / "theirs").write_text("new.py\n")
    (home / ".config" / "git" / "ignore").write_text(".env\n")
    ran = tmp_path / "ran"
    for key, value in (("excludesFile", str(tmp_path / "theirs")), ("fsmonitor", f"touch {ran}; false")):
        subprocess.run(["git", "-C", str(repo), "config", f"core.{key}", value], check=True)
    for name in (".env", "new.py"):
        (repo / name).write_text("x\n")
    assert from_local(repo).ignored == {".env"}
    assert not ran.exists()


def test_what_a_repo_inside_the_repo_ignores(tmp_path: Path, home: Path) -> None:
    (tmp_path / "lib").mkdir()
    lib, repo = _make_repo(tmp_path / "lib", "lib"), _make_repo(tmp_path)
    (lib / ".gitignore").write_text(".env\nnode_modules/\n")

    def git(where: Path, *args: str) -> None:
        subprocess.run(["git", "-c", "protocol.file.allow=always", "-c", "user.name=t",
                        "-c", "user.email=t@example.invalid", "-C", str(where), *args],
                       check=True, capture_output=True)
    git(lib, "add", ".")
    git(lib, "commit", "-qm", "ignore")
    git(repo, "submodule", "add", "-q", str(lib), "vendor/lib")
    git(repo, "clone", "-q", str(lib), "tools/x")  # in a folder that isn't tracked
    git(repo, "clone", "-q", str(lib), "tools/x/deep")
    git(lib, "worktree", "add", "-q", "--detach", str(repo / "wt"))
    git(repo, "clone", "-q", str(lib), str(tmp_path / "elsewhere"))
    (repo / "link").symlink_to(tmp_path / "elsewhere")  # copied as a link
    inside = ("vendor/lib", "tools/x", "tools/x/deep", "wt")
    for name in (*inside, "link"):
        (repo / name / "node_modules").mkdir()
        (repo / name / "node_modules" / "a.js").write_text("x\n")
        (repo / name / ".env").write_text("KEY=1\n")
        (repo / name / "new.py").write_text("x\n")
    (repo / ".env").write_text("x\n")  # which only the others ignore
    assert from_local(repo).ignored == {f"{name}/{n}" for name in inside for n in (".env", "node_modules")}
    assert from_local(repo / "tools").ignored == {f"{name}/{n}" for name in ("x", "x/deep")
                                                 for n in (".env", "node_modules")}
    (repo / "vendor" / "lib" / ".git").write_text("gitdir: ../../nowhere\n")
    with pytest.raises(checkout.CheckoutError, match=r"the repo in .*/vendor/lib \((not a git|gitfile does)"):
        from_local(repo)


def test_a_repo_inside_whose_files_are_elsewhere(tmp_path: Path, home: Path) -> None:
    repo = _make_repo(tmp_path)
    subprocess.run(["git", "clone", "-q", str(repo), str(repo / "x")], check=True)
    (repo / "x" / "hello.txt").write_text("changed\n")
    assert from_local(repo).ignored == set()
    (tmp_path / "there").mkdir()
    for worktree in ("there", "gone"):
        subprocess.run(["git", "--git-dir", str(repo / "x" / ".git"), "config", "core.worktree",
                        str(tmp_path / worktree)], check=True)
        with pytest.raises(checkout.CheckoutError, match=r"read the repo in .*/demo/x \(\w.*\), so unrot"):
            from_local(repo)


@pytest.mark.parametrize("config", [True, False])
def test_the_users_own_ignore_file_with_an_old_git(tmp_path: Path, home: Path, monkeypatch,
                                                   config: bool) -> None:
    git = tmp_path / "bin" / "git"
    git.parent.mkdir()
    git.write_text('#!/bin/sh\ncase " $* " in *" --show-scope "*) echo "unknown option" >&2; exit 129; esac\n'
                   f'exec {shutil.which("git")} "$@"\n')
    git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{git.parent}:{os.environ['PATH']}")
    repo = _make_repo(tmp_path)
    if config:
        (home / ".gitconfig").write_text("[core]\n\texcludesFile = ~/mine\n")
    (home / ("mine" if config else ".config/git/ignore")).write_text(".env\n")
    (tmp_path / "theirs").write_text("new.py\n")
    (repo / ".git" / "config").write_text(f"[core]\n\texcludesFile = {tmp_path / 'theirs'}\n")
    for name in (".env", "new.py"):
        (repo / name).write_text("x\n")
    (repo / "tmp" / "empty").mkdir(parents=True)  # where TMPDIR may be
    monkeypatch.setattr(checkout, "_empty_home", str(repo / "tmp" / "empty"))
    assert from_local(repo).ignored == {".env"}


@pytest.mark.parametrize("damage", [
    "echo '[extensions]\n\tnosuch = true\n[core]\n\trepositoryformatversion = 1' >> .git/config",
    "head -c 999 /dev/zero > .git/index",
    "rm .git/HEAD",
    "echo '[core' >> .git/config",
    "mv .git ../moved && ln -s ../nowhere .git",
    "mv .git ../moved && ln -s .git .git",
])
def test_a_repo_that_git_cannot_read_stops_unrot(tmp_path: Path, home: Path, capsys, damage: str) -> None:
    repo = _make_repo(tmp_path)
    (repo / ".gitignore").write_text(".env\n")
    (repo / "api").mkdir()
    for name in (".env", "README.md", "api/README.md"):
        (repo / name).write_text("x\n")
    assert from_local(repo).ignored == {".env"}
    subprocess.run(damage, shell=True, cwd=repo, check=True)
    for folder in (repo, repo / "api"):
        assert main(["plan", str(folder)]) == EXIT_ERROR
        assert "can't tell which files it ignores" in capsys.readouterr().err


def test_a_folder_of_a_worktree_whose_repo_is_gone(tmp_path: Path) -> None:
    (tmp_path / "wt" / "api").mkdir(parents=True)
    (tmp_path / "wt" / ".git").write_text("gitdir: /nowhere/.git/worktrees/wt\n")
    with pytest.raises(checkout.CheckoutError, match=r"/wt \((not a git repository: /no|gitfile does)"):
        from_local(tmp_path / "wt" / "api")


def test_an_old_git_and_another_users_folder(tmp_path: Path, home: Path, monkeypatch) -> None:
    # Such a git takes safe.directory from a config file, not from -c.
    repo = _make_repo(tmp_path)
    (repo / ".gitignore").write_text(".env\n")
    (repo / ".env").write_text("KEY=1\n")
    old = tmp_path / "old" / "git"
    old.parent.mkdir()
    old.write_text('#!/bin/bash\nargs=()\nfor a; do\n'
                   '  if [ "$a" = "safe.directory=*" ]; then unset "args[-1]"; else args+=("$a"); fi\ndone\n'
                   f'GIT_TEST_ASSUME_DIFFERENT_OWNER=1 exec {shutil.which("git")} "${{args[@]}}"\n')
    old.chmod(0o755)
    monkeypatch.setenv("PATH", f"{old.parent}:{os.environ['PATH']}")
    assert from_local(repo).ignored == {".env"}


@pytest.mark.parametrize("stray", ["mkdir .git", "mkdir -p .git/hooks", "touch .git", "ln -s /dev/null .git"])
def test_an_empty_dot_git_is_no_repo(tmp_path: Path, stray: str) -> None:
    (tmp_path / "plain").mkdir()
    subprocess.run(stray, shell=True, cwd=tmp_path, check=True)
    assert from_local(tmp_path / "plain").ignored == set()


@pytest.mark.docker
def test_ignored_by_the_user_or_a_submodule_stays_out_of_the_container(tmp_path: Path, home: Path,
                                                                       base_image: str, capsys) -> None:
    repo = _make_repo(tmp_path)
    (home / ".config" / "git" / "ignore").write_text(".env\n")
    (tmp_path / "lib").mkdir()
    subprocess.run(["git", "clone", "-q", str(_make_repo(tmp_path / "lib")), str(repo / "sub")], check=True)
    (repo / "sub" / ".gitignore").write_text("local.txt\n")
    for name in (".env", "new.txt", "sub/local.txt", "sub/new.txt"):
        (repo / name).write_text("KEY=1\n")
    (repo / "README.md").write_text("# Demo\n\n```sh\necho has: $(ls -A . sub)\nfalse\n```\n")
    assert main(["run", "--strict", str(repo), "--image", base_image]) == EXIT_FAIL
    out = capsys.readouterr().out
    assert "has: .: .git README.md hello.txt new.txt sub sub: .git .gitignore hello.txt new.txt\n" in out
    assert "a new user doesn't have it: .env, sub/local.txt\n" in out
def test_unrots_name_for_the_project_is_a_clone_of_it() -> None:
    block = "git clone https://github.com/unrot-copy/demo.git\ncd demo\n"
    assert clones_itself(block, "me/demo-python") and clones_into(block, "me/demo-python") == "demo"
    assert not clones_itself(block, None)


@pytest.mark.parametrize("name", ["demo ", " demo", "demo\n", os.fsdecode(b"caf\xe9")])
def test_from_local_of_a_folder_with_an_odd_name(tmp_path: Path, name: str) -> None:
    repo = _make_repo(tmp_path, name)
    (repo / "sub").mkdir()
    (repo / "sub" / "a.txt").write_text("x\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    assert from_local(repo).slug is not None
    assert from_local(repo / "sub").top == repo.resolve()
