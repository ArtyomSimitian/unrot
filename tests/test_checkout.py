import subprocess
from pathlib import Path

import pytest

from unrot.checkout import clone, clones_itself, from_local, github_slug


@pytest.mark.parametrize("url", [
    "https://github.com/Psf/Requests",
    "https://github.com/psf/requests.git",
    "https://github.com/psf/requests/",
    "http://github.com/psf/requests",
    "git@github.com:psf/requests.git",
    "ssh://git@github.com/psf/requests.git",
    "github.com/psf/requests",
    # audit-2 PR 3: browser-pasted URLs and origins with a user or a port
    "https://github.com/psf/requests?tab=readme-ov-file",
    "https://github.com/psf/requests#readme",
    "https://x-access-token:abc@github.com/psf/requests.git",
    "https://github.com:443/psf/requests",
    "https://www.github.com/psf/requests",
])
def test_github_slug_forms(url: str) -> None:
    assert github_slug(url) == "psf/requests"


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
        "git -c core.x=y -C a -Cb clone https://github.com/psf/requests\n",
        "if true; then git clone https://github.com/psf/requests; fi\n",
        "sudo -E -u me git clone https://github.com/psf/requests\n",
        "env -i PATH=/usr/bin git clone https://github.com/psf/requests\n",
        "sh -c 'git clone https://github.com/psf/requests'\n",
        "bash -c \"cd /tmp && git clone https://github.com/psf/requests\"\n",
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
    assert (co.name, co.slug, co.sha) == ("docs", None, None)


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


def test_clone_rejects_option_like_ref(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        clone("file:///nowhere", tmp_path / "x", ref="--upload-pack=evil")


def test_clone_of_missing_repo_fails_fast(tmp_path: Path) -> None:
    # Over HTTPS GitHub answers 401 for a missing repo; git must not wait on
    # a credential prompt. A local server answers 401 to everything, so this
    # tests exactly that, offline. Runs in a thread so a hang fails the test.
    import http.server
    import threading

    class Unauthorized(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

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
