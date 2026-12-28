import os
import shutil
import subprocess
from pathlib import Path

import pytest

from unrot import checkout
from unrot.cli import EXIT_ERROR, EXIT_FAIL, main
from unrot.checkout import (clone, clone_folder, cloned_slugs, clones_into, clones_itself, enters, from_local,
                            github_slug, has_remote, shares_history)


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


def test_a_submodule_is_rejected(tmp_path: Path) -> None:
    from unrot.checkout import CheckoutError
    (tmp_path / "lib").mkdir()
    lib, repo = _make_repo(tmp_path / "lib"), _make_repo(tmp_path)
    subprocess.run(["git", "-c", "protocol.file.allow=always", "-C", str(repo), "submodule", "add", "-q",
                    str(lib), "sub"], check=True, capture_output=True)
    with pytest.raises(CheckoutError, match="submodule"):
        from_local(repo / "sub")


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
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))  # would redirect every git call
    co = clone(f"file://{src}", tmp_path / "out")
    assert (co.path / "hello.txt").read_text() == "hello\n"


def test_worktree_is_rejected(tmp_path: Path) -> None:
    from unrot.checkout import CheckoutError
    repo = _make_repo(tmp_path)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(tmp_path / "wt")],
                   check=True, capture_output=True)
    with pytest.raises(CheckoutError, match="worktree"):
        from_local(tmp_path / "wt")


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
    with pytest.raises(checkout.CheckoutError, match=r"read the repo in .*/vendor/lib \((not a git repo|gitfile does not)"):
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
    with pytest.raises(checkout.CheckoutError, match=r"/wt \((not a git repository: /nowhere|gitfile does not)"):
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
