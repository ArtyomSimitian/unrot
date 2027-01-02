"""Integration tests: each one starts a real container."""

import dataclasses
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from unrot.checkout import from_local
from unrot.parser import parse
from unrot import report
from unrot.planner import prepare_all
from unrot.retry import Budget, _enters_pipenv, run_step
from unrot.runner import _ASK_INDEX, MAX_OUTPUT, Limits, SessionError, ShellSession
from unrot.shown import ShownFile
from unrot.usage import Extras

pytestmark = pytest.mark.docker


@pytest.fixture
def shell(base_image: str):
    with ShellSession(base_image) as s:
        yield s


def test_state_carries_over_between_blocks(shell: ShellSession) -> None:
    assert shell.run("cd /tmp\nexport FOO=bar\n").ok
    r = shell.run("pwd\necho $FOO\n")
    assert r.ok
    assert r.output == "/tmp\nbar\n"


def test_failing_line_and_stop_at_first_error(shell: ShellSession) -> None:
    r = shell.run("echo a\nls /nope\necho not-reached\n")
    assert r.exit_code == 2
    assert r.failed_line == 2
    assert "not-reached" not in r.output
    assert r.output.startswith("a\n")


def test_handled_failures_do_not_count(shell: ShellSession) -> None:
    r = shell.run("false || true\nif false; then :; fi\ngrep -q x /dev/null && echo no\necho done\n")
    assert r.ok
    assert r.output == "done\n"


def test_failure_inside_function_points_at_its_line(shell: ShellSession) -> None:
    r = shell.run("f() {\n  echo in-f\n  false\n  echo after-false\n}\nf\necho after-f\n")
    assert r.exit_code == 1
    assert r.failed_line == 3
    assert r.output == "in-f\n"


def test_function_from_earlier_block_points_at_call_site(shell: ShellSession) -> None:
    assert shell.run("f() {\n  false\n}\n").ok
    r = shell.run("echo x\nf\n")
    assert r.failed_line == 2


def test_commands_cannot_read_the_control_channel(shell: ShellSession) -> None:
    # If `cat` could read stdin it would swallow the next control line and hang.
    assert shell.run("cat\n").ok
    assert shell.run("echo next\n").output == "next\n"


def test_multiline_constructs(shell: ShellSession) -> None:
    r = shell.run("for i in 1 2; do\n  echo $i\ndone\ncat <<EOF\nhello\nEOF\necho a \\\n  b\n")
    assert r.ok
    assert r.output == "1\n2\nhello\na b\n"


def test_output_without_trailing_newline(shell: ShellSession) -> None:
    assert shell.run("printf abc").output == "abc"


def test_output_mentioning_the_marker_prefix(shell: ShellSession) -> None:
    r = shell.run("echo '__UNROT_deadbeef 0 '\n")
    assert r.ok
    assert r.output == "__UNROT_deadbeef 0 \n"


def test_exit_after_a_handled_error_does_not_blame_it(shell: ShellSession) -> None:
    r = shell.run("nope_cmd || true\nexit 1\n")
    assert r.shell_exited and r.exit_code == 1
    assert r.failed_line is None, r.output


def test_exit_kills_the_shell(shell: ShellSession) -> None:
    r = shell.run("echo bye\nexit 3\n")
    assert r.shell_exited
    assert r.exit_code == 3
    assert r.output == "bye\n"
    with pytest.raises(RuntimeError):
        shell.run("echo again\n")


def test_timeout(shell: ShellSession) -> None:
    r = shell.run("echo start\nsleep 30\n", timeout=2)
    assert r.timed_out
    assert r.exit_code is None
    assert "start" in r.output


def test_stderr_is_merged(shell: ShellSession) -> None:
    assert shell.run("echo out\necho err >&2\n").output == "out\nerr\n"


def test_image_is_a_new_users_laptop(shell: ShellSession) -> None:
    r = shell.run(
        "whoami\n"
        "sudo -n true && echo sudo-ok\n"
        "python --version\n"
        "pip --version >/dev/null && echo pip-ok\n"
        # PEP 668 marker must be absent so a plain `pip install` works.
        "python -c 'import os, sysconfig; "
        "print(os.path.exists(os.path.join(sysconfig.get_path(\"stdlib\"), \"EXTERNALLY-MANAGED\")))'\n"
        "git --version >/dev/null && gcc --version >/dev/null && echo tools-ok\n"
        # Whatever Docker was started with: pipx refuses to work with 000.
        "umask\n"
    )
    assert r.ok, r.output
    lines = r.output.splitlines()
    assert lines[0] == "ubuntu"
    assert lines[1] == "sudo-ok"
    assert lines[2].startswith("Python 3.12")
    assert lines[3:] == ["pip-ok", "False", "tools-ok", "0022"]


def test_image_has_node_go_and_rust(shell: ShellSession) -> None:
    # Week 2: the common toolchains, on PATH in a fresh non-login shell, and
    # usable offline for a first build.
    r = shell.run("node --version\nnpm --version\ngo version\nrustc --version\ncargo --version\n", timeout=60)
    assert r.ok, r.output
    node, npm, go, rustc, cargo = r.output.splitlines()
    assert node.startswith("v26.") and npm[0].isdigit()
    assert go.startswith("go version go1.27.")
    assert rustc.startswith("rustc 1.100.") and cargo.startswith("cargo 1.100.")
    # npm tells of its own newer version on some runs.
    script = r"""export npm_config_update_notifier=false
mkdir -p /tmp/smoke && cd /tmp/smoke
mkdir js && (cd js && npm init -y >/dev/null && test -f package.json && echo npm-ok)
# `npm install -g` works without sudo, as with nvm
test -w "$(npm root -g)" && echo npm-global-ok
mkdir gohello && cd gohello && go mod init example.com/hello 2>/dev/null
printf 'package main\nimport "fmt"\nfunc main() { fmt.Println("go-ok") }\n' > main.go
GOPROXY=off go build -o hello . && ./hello
cd /tmp/smoke && cargo new -q rshello && cd rshello && cargo build -q --offline && ./target/debug/rshello
"""
    r = shell.run(script, timeout=300)
    assert r.ok, r.output
    assert r.output.splitlines() == ["npm-ok", "npm-global-ok", "go-ok", "Hello, world!"], r.output


# -- repo checkout and the git clone wrapper ------------------------------

def _repo(tmp_path):
    from tests.test_checkout import _make_repo
    from unrot.checkout import from_local
    repo = _make_repo(tmp_path)
    (repo / "uncommitted.txt").write_text("wip\n")  # uncommitted files are copied as-is
    return from_local(repo)


def test_starts_inside_repo(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as s:
        r = s.run("pwd\ncat hello.txt uncommitted.txt\ngit log --oneline | wc -l\n"
                  "touch new && echo writable\n")
    assert r.ok, r.output
    assert r.output == "/home/ubuntu/demo\nhello\nwip\n1\nwritable\n"


def test_readme_clone_becomes_copy(base_image: str, tmp_path) -> None:
    # example/demo does not exist on GitHub, so passing proves no network clone.
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        r = s.run("pwd\ngit clone --depth 1 https://github.com/example/demo.git\ncd demo\ncat hello.txt\n")
        assert r.ok, r.output
        assert r.output == "/home/ubuntu\nCloning into 'demo'...\nhello\n"
        r = s.run("cd ~\ngit clone https://GitHub.com/Example/Demo/ my-copy && ls my-copy\n")
        assert r.ok, r.output
        assert "hello.txt" in r.output
        r = s.run("git clone https://github.com/example/demo\n")
    assert r.exit_code == 128
    assert "already exists" in r.output


@pytest.mark.parametrize(
    "url",
    [
        "git@github.com:example/demo.git",  # a new user has no SSH key
        "ssh://git@github.com/example/demo",
        "git://github.com/example/demo",  # shut down on GitHub (audit 1.5)
        "github.com/example/demo",  # a local path to real git (audit 1.5)
    ],
)
def test_broken_clone_urls_reach_real_git(base_image: str, tmp_path, url: str) -> None:
    # GIT_SSH_COMMAND=false and a git:// proxy that gives up keep this offline:
    # what matters is that real git ran and failed, not why. The proxy reads
    # first, or git may be killed by SIGPIPE (141) while it still writes.
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        r = s.run(
            "printf '#!/bin/sh\\nhead -c1 >/dev/null; exit 1\\n' > ~/proxy; chmod +x ~/proxy; "
            f"export GIT_SSH_COMMAND=false GIT_PROXY_COMMAND=~/proxy\ngit clone {url}\n", timeout=60
        )
    assert not r.ok and not r.timed_out, r.output
    assert r.exit_code == 128
    assert r.failed_line == 2


def test_self_clone_forms(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        script = (
            "git clone -q https://www.github.com/Example/Demo.git//\n"  # quiet, www, case, slashes
            "test -f Demo/hello.txt\n"  # real git keeps the URL's case for the folder
            "mkdir empty && cd empty && git clone https://github.com/example/demo . && cd ~\n"
            "test -f empty/hello.txt\n"
            "git clone https://github.com/example/demo a/b/c\n"  # parents are created
            "test -f a/b/c/hello.txt\n"
            "git -C a clone https://github.com/example/demo\n"
            "test -f a/demo/hello.txt\n"
            "sh -c 'git clone -- https://github.com/example/demo from-sh'\n"  # not just the shell
            "test -f from-sh/hello.txt\n"
            "git clone http://github.com/example/demo from-http\n"  # GitHub leads it to https
            "test -f from-http/hello.txt\n"
            "echo done\n"
        )
        r = s.run(script)
        assert r.ok, r.output
        assert "Cloning into 'Demo'" not in r.output  # -q is quiet
        assert r.output.endswith("done\n")
        r = s.run("ln -s /nowhere dangling\ngit clone https://github.com/example/demo dangling\n")
    assert r.exit_code == 128 and "already exists" in r.output


def test_self_clone_with_common_options(base_image: str, tmp_path) -> None:
    # audit-2 PR 3: psf/requests' README clones with `-c k=v`; none of these
    # options change what ends up on disk, so all stay intercepted (offline).
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        script = (
            "git clone -c fetch.fsck.badTimezone=ignore https://github.com/example/demo.git c1\n"
            "mkdir -p x/y\n"
            "git -c core.quotepath=off --no-pager -C x -C y clone https://github.com/example/demo c2\n"
            "git clone --single-branch --no-tags -v --progress --filter=blob:none --shallow-submodules"
            " -j 2 --jobs=3 --depth=1 --config=a.b=c https://github.com/example/demo c3\n"
            "git clone -qv --config a.b=c --filter blob:none https://github.com/example/demo c7\n"
            "git clone https://user@github.com:443/example/demo c4\n"
            "git clone -- https://github.com/example/demo -dash\n"
            "CDPATH=/tmp git -C x clone https://github.com/example/demo c5\n"
            "mkdir empty-dir && ln -s empty-dir link && git clone https://github.com/example/demo link\n"
            "git clone https://github.com/example/Demo.GIT\n"  # real git keeps the suffix's case
            "git clone -b main --depth 1 https://github.com/example/demo c9\n"  # the branch the copy is on
            "for d in c1 x/y/c2 c3 c7 c4 ./-dash x/c5 link Demo.GIT c9; do\n"
            "  test -f $d/hello.txt || echo missing $d\n"
            "done\n"
            "echo done\n"
        )
        r = s.run(script)
        assert r.ok, r.output
        assert "missing" not in r.output and r.output.endswith("done\n")
        # malformed options are real git's to reject (third audit, item 5)
        for bad in ("--depth=0", "-j abc", "--filter=bogus", "-qvfoo", "-qqbar"):
            r = s.run(f"git clone {bad} https://github.com/example/demo c6\n", timeout=60)
            assert not r.ok and not r.timed_out, (bad, r.output)
        r = s.run("git -Cx clone https://github.com/example/demo c8\n", timeout=60)
    assert r.exit_code == 129  # git's own usage error


def _git(repo, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    return subprocess.run(["git", "-C", str(repo), *who, *args], check=True, capture_output=True,
                          text=True).stdout.strip()


@pytest.mark.parametrize("origin", ["https://github.com/example/demo", "git@gitlab.example:me/demo.git"])
def test_a_pull_leaves_the_copy_as_it_is(base_image: str, tmp_path, origin: str) -> None:
    from tests.test_checkout import _make_repo
    from unrot.checkout import from_local
    repo = _make_repo(tmp_path)
    _git(repo, "remote", "set-url", "origin", origin)
    _git(repo, "tag", "v1")
    (repo / "hello.txt").write_text("edited\n")
    # Neither repo is there, so the real git gets nothing from it.
    with ShellSession(base_image, checkout=from_local(repo)) as s:
        for pull in ("git pull", "git pull origin main", "git pull --rebase origin",
                     "cd .. && git -C demo pull --ff-only", "git pull origin main --tags",
                     "git commit -qam mine && git pull"):
            r = s.run(f"({pull})\ncat hello.txt\n")
            assert r.ok and r.output == "Already up to date.\nedited\n", (pull, r.output)
        assert s.run("git pull -q\n").output == ""
        for real in ("git pull origin gone", "git pull --depth 1", "git pull upstream main",
                     "git pull /tmp main", "git pull --all origin main", "git pull --rebase=ture",
                     "git reset -q --hard HEAD~1 && git checkout -q --detach v1 && git pull",
                     "git switch -qc new && git pull", "cd $(mktemp -d) && git init -q && git pull",
                     "git remote set-url origin https://github.com/example/fork && git pull"):
            r = s.run(f"(export GIT_SSH_COMMAND=false; git switch -q main; {real})\n", timeout=60)
            assert not r.ok and "up to date" not in r.output, (real, r.output)


@pytest.mark.parametrize(("setup", "branch"), [
    ([], "feature"),  # git doesn't know the default branch
    (["update-ref refs/remotes/origin/main main"], "main"),
    (["update-ref refs/remotes/origin/main main", "update-ref refs/remotes/origin/master main"], "feature"),
    (["update-ref refs/remotes/origin/dev main",
      "symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/dev"], "dev"),
    (["update-ref refs/remotes/origin/main main", "checkout -q --detach"], "main"),
    # The project renamed its branch, which git doesn't notice.
    (["update-ref refs/remotes/origin/main main",
      "symbolic-ref refs/remotes/origin/HEAD refs/remotes/origin/master"], "main"),
    (["remote remove origin"], "main"),
])
def test_the_copy_is_on_the_default_branch(base_image: str, tmp_path, setup: list[str], branch: str) -> None:
    from tests.test_checkout import _make_repo
    from unrot.checkout import from_local
    repo = _make_repo(tmp_path)
    _git(repo, "checkout", "-qb", "feature")
    (repo / "new.txt").write_text("staged\n")
    _git(repo, "add", "new.txt")
    _git(repo, "commit", "-qm", "more", "--allow-empty")
    (repo / "hello.txt").write_text("edited\n")
    (repo / "staged.txt").write_text("x\n")
    _git(repo, "add", "staged.txt")
    (repo / "notes.txt").write_text("x\n")
    for command in setup:
        _git(repo, *command.split())
    head = _git(repo, "rev-parse", "HEAD")
    with ShellSession(base_image, checkout=from_local(repo)) as s:
        had = s.copy_state()
        assert had.changed == {"hello.txt", "staged.txt"} and had.new == {"notes.txt"}
        assert had.branches == {"main", "feature"} - {branch}
        r = s.run("git symbolic-ref --short HEAD\ngit rev-parse HEAD\ngit status --porcelain\n"
                  f"git switch {branch}\n")
        assert r.ok, r.output
        assert r.output.startswith(f"{branch}\n{head}\n M hello.txt\nA  staged.txt\n?? notes.txt\n")
        assert f"Already on '{branch}'" in r.output
    assert _git(repo, "rev-parse", "HEAD") == head  # the user's own is as it was


def test_a_pull_with_rebase_refuses_what_the_readme_changed(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as s:
        assert s.run("git pull --rebase\n").output == "Already up to date.\n"
        r = s.run("echo x >> hello.txt\ngit pull --autostash --rebase=false\nexport GIT_SSH_COMMAND=false\n"
                  "git pull --rebase\n", timeout=60)
    assert not r.ok and r.failed_line == 4 and "You have unstaged changes" in r.output, r.output


def test_a_pull_with_rebase_lets_only_the_users_changes_pass(base_image: str, tmp_path) -> None:
    repo = _repo(tmp_path)
    (repo.path / "other.txt").write_text("x\n")
    _git(repo.path, "add", "other.txt")
    with ShellSession(base_image, checkout=repo) as s:
        r = s.run("git pull --rebase\nexport GIT_SSH_COMMAND=false\necho x >> hello.txt\ngit pull --rebase\n",
                  timeout=60)
    assert r.output.startswith("Already up to date.\n") and r.failed_line == 4, r.output


def test_leftovers_of_the_users_work_are_not_in_the_way(base_image: str, tmp_path) -> None:
    from tests.test_checkout import _make_repo
    from unrot.checkout import from_local
    repo = _make_repo(tmp_path)
    _git(repo, "update-ref", "refs/remotes/origin/main", "main")
    _git(repo, "branch", "dev")
    _git(repo, "worktree", "add", "-q", str(tmp_path / "wt"), "dev")
    _git(repo, "remote", "add", "upstream", "https://github.com/a/demo")
    _git(repo, "update-ref", "refs/remotes/upstream/main", "main")
    (repo / ".git" / "hooks").mkdir(exist_ok=True)
    for name in "pre-commit", "post-checkout":
        (repo / ".git" / "hooks" / name).write_text("#!/bin/sh\necho no such tool >&2; exit 1\n")
        (repo / ".git" / "hooks" / name).chmod(0o755)
    (repo / "hello.txt").write_text("stashed\n")
    _git(repo, "stash")
    _git(repo, "-c", "core.hooksPath=/dev/null", "-c", "sequence.editor=sed -i '1i break'", "rebase", "-qi",
         "--root")
    _git(repo, "config", "commit.gpgSign", "true")  # with a key that isn't there
    with ShellSession(base_image, checkout=from_local(repo)) as s:
        assert s.copy_branch() == "main"
        r = s.run("git switch main\ngit switch dev\ngit switch -qc topic\n"
                  "git remote add upstream https://github.com/a/demo\ngit commit -q --allow-empty -m x\n"
                  "git status\ncp hello.txt .git/hooks/\n"
                  "mv .git/hooks/pre-commit.sample .git/hooks/pre-push\n! git stash pop\n")
    assert r.ok and "nothing to commit" in r.output and "rebase" not in r.output, r.output
    assert (repo / ".git" / "hooks" / "pre-commit").exists() and (tmp_path / "wt" / "hello.txt").exists()


def test_empty_destination_goes_to_real_git_from_the_start_folder(base_image: str, tmp_path) -> None:
    # The wrapper used to cd for -C and then hand real git the -C again.
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        r = s.run('mkdir sub\ngit -C sub clone https://github.com/example/demo ""\n', timeout=60)
    assert not r.ok
    assert "cannot change to" not in r.output, r.output


def test_copied_git_config_has_no_credentials(base_image: str, tmp_path) -> None:
    # audit-2 PR 3: actions/checkout leaves its token in .git/config; it must
    # not reach a container that runs the README with the network on.
    import subprocess
    from tests.test_checkout import _make_repo
    from unrot.checkout import from_local
    repo = _make_repo(tmp_path)

    def cfg(*a: str) -> None:
        subprocess.run(["git", "-C", str(repo), "config", *a], check=True)

    token = "ghs_" + "s3cr3t" * 4
    cfg("http.https://github.com/.extraheader", f"AUTHORIZATION: basic {token}")
    cfg("credential.helper", f"!echo password={token}")
    cfg("remote.origin.url", f"https://x-access-token:{token}@github.com/Example/Demo.git")
    cfg(f"url.https://{token}@github.com/.insteadOf", "https://github.com/")
    # third audit, item 6: section-wide forms, a proxy with a password, and
    # a remote with two URLs
    cfg("http.extraheader", f"AUTHORIZATION: bearer {token}")
    cfg("http.cookiefile", f"/tmp/{token}")
    cfg("http.proxy", f"http://me:{token}@proxy.example:3128")
    cfg("--add", "remote.origin.url", f"https://me:{token}@example.com/mirror.git")
    # polish audit, item 5: "@" in the user name, [http "<url>"] sections
    # with userinfo, submodule URLs, and the other files git keeps URLs in
    cfg("submodule.lib.url", f"https://alice@example.com:{token}@github.com/org/lib.git")
    cfg(f"http.https://me:{token}@github.com/.sslVerify", "false")
    git_dir = repo / ".git"
    (git_dir / "FETCH_HEAD").write_text(f"abc\t\tbranch 'main' of https://me:{token}@github.com/x\n")
    (git_dir / "modules" / "lib").mkdir(parents=True)
    (git_dir / "modules" / "lib" / "config").write_text(
        f'[remote "origin"]\n\turl = https://me:{token}@github.com/org/lib.git\n')
    (git_dir / "config.worktree").write_text(f'[remote "fork"]\n\turl = https://me:{token}@github.com/me/x\n')
    # week-2 audit: a URL with ".." in it, and a remote's own proxy (more
    # cases in test_sanitize.py)
    cfg("http.https://github.com/org/my..repo.extraheader", f"AUTHORIZATION: basic {token}")
    cfg("remote.origin.proxy", f"http://me:{token}@proxy.example:3128")
    cfg("core.eol", "lf")  # ordinary settings stay
    with ShellSession(base_image, checkout=from_local(repo)) as s:
        r = s.run("grep -r . .git /opt/unrot/repo/.git --include='*config*' --include=FETCH_HEAD || true\n"
                  "test ! -e .git/FETCH_HEAD && test ! -e /opt/unrot/repo/.git/FETCH_HEAD\n"
                  "git config --get submodule.lib.url\n"
                  "git config --get-all remote.origin.url\n")
    assert r.ok, r.output
    assert token not in r.output and "alice" not in r.output
    assert "https://github.com/org/lib.git" in r.output
    assert "https://github.com/me/x" in r.output
    assert r.output.rstrip().endswith(
        "https://github.com/Example/Demo.git\nhttps://example.com/mirror.git")
    assert "eol = lf" in r.output


def test_other_clones_use_real_git(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        # A local path is not this repo, so it reaches real git.
        r = s.run("git clone -b main /opt/unrot/repo other\ncat other/hello.txt\n")
        assert r.ok, r.output
        assert "Cloning into 'other'..." in r.output
        r = s.run("git --version\n")
    assert r.ok
    assert r.output.startswith("git version")


# -- robustness (audit 1.7, 1.8, M8, M9, M10, M13) ------------------------

def _containers(session_id: str | None = None) -> set[str]:
    import subprocess
    from unrot.runner import LABEL

    label = f"{LABEL}={session_id}" if session_id else LABEL
    out = subprocess.run(["docker", "ps", "-aq", "--no-trunc", "--filter", f"label={label}"],
                         capture_output=True, text=True, check=True).stdout
    return set(out.split())


def test_failed_start_leaves_no_container(base_image: str, tmp_path) -> None:
    from unrot.checkout import Checkout
    from unrot.runner import SessionError
    missing = Checkout(path=tmp_path / "does-not-exist", name="x", slug=None, sha=None)
    s = ShellSession(base_image, checkout=missing)
    with pytest.raises(SessionError):
        with s:
            pass
    # Only this session's container: other tests may run in parallel.
    assert _containers(s.session_id) == set()


def test_repo_name_clash_in_home_is_a_setup_error(base_image: str, tmp_path) -> None:
    from unrot.checkout import Checkout
    from unrot.runner import SessionError
    (tmp_path / "f").write_text("x")
    clash = Checkout(path=tmp_path, name=".bashrc", slug=None, sha=None)
    with pytest.raises(SessionError):
        with ShellSession(base_image, checkout=clash):
            pass


def test_close_removes_container_and_reaps_process(base_image: str) -> None:
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error", ResourceWarning)
        s = ShellSession(base_image)
        try:
            s.start()
            cid = s.container_id
            assert cid in _containers()
        finally:
            s.close()
    assert s._proc is None
    assert cid not in _containers()


def test_timeout_removes_container(base_image: str) -> None:
    s = ShellSession(base_image)
    try:
        s.start()
        cid = s.container_id
        assert s.run("sleep 30\n", timeout=1).timed_out
    finally:
        s.close()
    assert cid not in _containers()


def test_the_container_ends_without_unrot_too(base_image: str) -> None:
    """After `kill -9` or a power cut nobody calls close()."""
    s = ShellSession(base_image, lifetime=5)
    try:
        s.start()
        assert (cid := s.container_id) is not None
        kept = subprocess.run(
            ["docker", "inspect", "-f",
             "{{.HostConfig.AutoRemove}} {{.HostConfig.LogConfig.Type}}", cid],
            check=True, capture_output=True, text=True).stdout
        assert kept.split() == ["true", "none"]
        s.container_id = None  # so that only the container itself can do it
        for _ in range(60):
            if cid not in _containers(s.session_id):
                break
            time.sleep(0.5)
        else:
            subprocess.run(["docker", "rm", "-f", cid], check=False, capture_output=True)
            pytest.fail("the container is still there")
    finally:
        s.close()


def test_the_container_gets_nothing_else_of_this_machine(base_image: str, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_TOKEN", "hunter2")
    with ShellSession(base_image) as s:
        ran, image = (json.loads(subprocess.run(["docker", *ask], check=True, capture_output=True).stdout)[0]
                      for ask in (["inspect", str(s.container_id)], ["image", "inspect", base_image]))
    host = ran["HostConfig"]
    rights = ("Privileged", "CapAdd", "Binds", "Mounts", "VolumesFrom", "Devices", "DeviceRequests",
              "SecurityOpt", "PidMode", "UTSMode", "UsernsMode")
    assert {name: host.get(name) for name in rights if host.get(name)} == {} and ran["Mounts"] == []
    assert host["NetworkMode"] in ("bridge", "default") and host["IpcMode"] in ("private", "")
    assert set(ran["Config"]["Env"]) == set(image["Config"]["Env"])


def test_huge_output_is_bounded_and_fast(shell: ShellSession) -> None:
    from unrot.runner import MAX_OUTPUT
    r = shell.run("head -c 20000000 /dev/zero | tr '\\0' 'x'\necho END\n", timeout=60)
    assert r.ok
    assert r.truncated and r.output.startswith("[... output truncated ...]\n")
    assert not shell.run("echo '[... output truncated ...]'\n").truncated
    assert r.output.endswith("END\n")
    assert len(r.output) <= MAX_OUTPUT + 100
    assert r.duration < 20


def test_non_utf8_output(shell: ShellSession) -> None:
    r = shell.run("printf '\\377\\376 ok\\n'\n")
    assert r.ok
    assert r.output.endswith(" ok\n") and "\ufffd" in r.output


def test_background_child_then_exit_is_detected_quickly(shell: ShellSession) -> None:
    r = shell.run("sleep 60 &\nexit 4\n", timeout=30)
    assert r.shell_exited and r.exit_code == 4
    assert r.duration < 10


# -- the image behaves like a new user's laptop ---------------------------

@pytest.mark.network
def test_pip_install_then_run(shell: ShellSession) -> None:
    r = shell.run("pip install -q --disable-pip-version-check cowsay\ncowsay -t hi >/dev/null && echo ran\n",
                  timeout=300)
    assert r.ok, r.output
    assert r.output.endswith("ran\n")


@pytest.mark.network
def test_pip_install_user_then_run(shell: ShellSession) -> None:
    r = shell.run("pip install -q --user --disable-pip-version-check cowsay\n"
                  "command -v cowsay\n", timeout=300)
    assert r.ok, r.output
    assert r.output.strip().endswith("/home/ubuntu/.local/bin/cowsay")


def test_venv_activation_carries_over(shell: ShellSession) -> None:
    assert shell.run("python -m venv .venv\nsource .venv/bin/activate\n", timeout=120).ok
    r = shell.run("command -v python\n")
    assert r.output == "/home/ubuntu/.venv/bin/python\n"


def test_tools_present_and_uv_absent(shell: ShellSession) -> None:
    r = shell.run("command -v curl git ssh make gcc >/dev/null && echo tools\n"
                  "command -v uv uvx pipx poetry || echo no-extra-tools\n")
    assert r.ok, r.output
    assert r.output == "tools\nno-extra-tools\n"


# -- shell semantics (audit 1.10, M2-M5) ----------------------------------


@pytest.mark.parametrize(
    ("text", "output"),
    [
        ("test -n '' || echo empty\n", "empty\n"),
        ("yes | head -n 1\n", "y\n"),  # no pipefail, as in a new user's terminal
        ("false | cat\n", ""),
        ("if false; then echo no; fi\n", ""),
        # subshells as in bash: they carry on after a failure
        ("x=$(grep -q nope /dev/null; echo fallback)\necho $x\n(false; echo still-here)\n",
         "fallback\nstill-here\n"),
    ],
)
def test_handled_or_harmless_failures_pass(shell: ShellSession, text: str, output: str) -> None:
    r = shell.run(text)
    assert r.ok, r.output
    assert r.failed_line is None
    assert r.output == output


@pytest.mark.parametrize(
    ("text", "line"),
    [
        # second audit, critical 1: these used to pass
        ("nonexistent_cmd && echo done\n", 1),
        ("nonexistent_cmd && echo done\necho next\n", 1),
        ("echo a > f\ngrep -q x f && echo found\n", None),  # ends non-zero: fails, like a script would
        ("echo before\nreturn 1\necho after\n", None),
        ("readonly X=1\nX=2\necho after\n", 2),
        ("echo $(( 1/0 ))\necho after\n", 1),
        ("echo ${1a}\necho after\n", 1),
        ("shopt -s failglob\necho /nope*\necho after\n", 2),
        ("set -o pipefail\nfalse | cat\necho never\n", 2),
        # bash's message doesn't start its line
        ("printf 'Building... '\ncd nodir && make\necho built\n", 2),
    ],
)
def test_real_failures_fail(shell: ShellSession, text: str, line: int | None) -> None:
    r = shell.run(text)
    assert not r.ok, r.output
    assert r.failed_line == line
    assert not r.shell_exited


@pytest.mark.parametrize(
    "text",
    [
        "set -e\n[[ -f nope ]] && rm nope\n",  # second audit, high 2
        "set -euo pipefail\ntest -d dist && rm -rf dist\n",
        "set -e\n! true\n",
        "set -e\nfor x in 1; do false && true; done\n",
        "set -euo pipefail\nyes | head -n 1\n",
        "printf 'false\\necho in-setup\\n' > setup.sh\nset -e\nsource ./setup.sh\n",
    ],
)
def test_set_e_never_kills_the_session(shell: ShellSession, text: str) -> None:
    r = shell.run(text)
    assert not r.shell_exited, r.output
    assert shell.run("echo alive\n").output == "alive\n"


def test_set_e_failure_in_sourced_script_is_blamed_on_the_source_line(shell: ShellSession) -> None:
    r = shell.run("printf 'false\\necho in-setup\\n' > setup.sh\nset -e\nsource ./setup.sh\necho after\n")
    assert not r.ok and r.failed_line == 3
    assert "in-setup" not in r.output


def test_syntax_error_fails_before_anything_runs(shell: ShellSession) -> None:
    r = shell.run("touch ran\nif then\n")
    assert r.exit_code == 2 and r.failed_line == 2
    assert "syntax error" in r.output
    assert shell.run("test ! -e ran\n").ok  # bash -n stopped it before line 1


@pytest.mark.parametrize(("text", "line"), [
    # The line that is to end it is indented, or has a space behind it.
    ("echo a\ncat >c.yml <<EOF\nport: 80\n  EOF\nmake build\n", 2),
    ("cat >app.py <<'EOF' || true\nprint(1)\nEOF \npython3 nosuchfile.py\n", 1),
    ("cat <<EOF", 1),
    ("echo a\nif true; then\n  cat <<EOF\nb\n  EOF\nfi\n", 3),  # which is a syntax error
    ("echo a\nx=\"$(cat <<EOF\nb\n EOF\n)\"\n", 2),
])
def test_a_here_document_that_never_ends(shell: ShellSession, text: str, line: int) -> None:
    r = shell.run(text)
    assert not r.ok and r.failed_line == line, r
    assert "here-document" in r.output


def test_a_here_document_that_bash_ends_itself(shell: ShellSession) -> None:
    r = shell.run("x=$(cat <<EOF\nport: 80\nEOF)\necho \"[$x]\"\neval 'cat <<A\nb'\ncat <<-Z\n\tc\n\tZ\n")
    assert r.ok and r.output.count("here-document") == 2 and "[port: 80]\n" in r.output, r
    assert shell.run("x=$(cat <<EOF\nport: 80\nEOF)").ok
    r = shell.run("x=$(cat <<EOF\nport: 80\nEOF)\necho next\nif then\n")
    assert r.failed_line == 5, r  # the syntax error, not the warning


def test_set_e_is_block_scoped(shell: ShellSession) -> None:
    r = shell.run("set -e\nfalse\necho never\n")
    assert not r.shell_exited  # bash would have exited the session
    assert r.failed_line == 2
    r = shell.run("case $- in *e*) echo still-e ;; *) echo reset ;; esac\n")
    assert r.output == "reset\n"


def test_set_x_is_block_scoped_and_hides_plumbing(shell: ShellSession) -> None:
    r = shell.run("set -x\necho hi\n")
    assert r.ok
    assert "__unrot" not in r.output
    assert r.output.endswith("echo hi\nhi\n")
    assert shell.run("echo plain\n").output == "plain\n"


def test_set_u_error_names_the_line(shell: ShellSession) -> None:
    r = shell.run("set -u\necho $NOT_SET\n")
    assert not r.ok
    assert r.shell_exited and r.failed_line == 2


def test_other_options_are_block_scoped(shell: ShellSession) -> None:
    assert shell.run("set -f\necho /bi?\n").output == "/bi?\n"
    assert shell.run("echo /bi?\n").output == "/bin\n"


def test_aliases_work_across_blocks(shell: ShellSession) -> None:
    assert shell.run("alias hello='echo hi'\nhello\n").output == "hi\n"
    assert shell.run("hello\n").output == "hi\n"


# -- second audit: syntax check, plumbing, I/O, lifecycle --------------------


def test_extglob_turned_on_in_the_block_is_not_a_syntax_error(shell: ShellSession) -> None:
    r = shell.run("shopt -s extglob\ntouch a b\necho !(a)\n")
    assert r.ok, r.output
    assert r.output == "b\n"


def test_broken_path_does_not_break_the_next_block(shell: ShellSession) -> None:
    assert shell.run("export PATH=/nonexistent\n").ok
    r = shell.run("if then\n")
    assert r.exit_code == 2 and r.failed_line == 1  # bash -n still ran
    assert "command not found" not in r.output


def test_readme_cannot_hijack_plumbing(shell: ShellSession) -> None:
    assert shell.run("alias printf='sleep 100'\nsource() { echo hijacked; }\nbash() { return 0; }\n").ok
    r = shell.run("echo fine\n", timeout=20)
    assert r.ok and r.output == "fine\n"
    assert shell.run("if then\n").exit_code == 2


def test_exec_to_dev_null_does_not_hang(shell: ShellSession) -> None:
    r = shell.run("exec >/dev/null\necho hidden\n", timeout=20)
    assert r.ok and not r.timed_out
    assert shell.run("echo visible\n").output == "visible\n"


def test_forged_status_variables(shell: ShellSession) -> None:
    r = shell.run("__unrot_line=bad\nfalse\n")
    assert not r.ok  # no crash on the bad value, and still a failure


def test_debug_trap_and_verbose_are_block_scoped(shell: ShellSession) -> None:
    shell.run("trap 'echo dbg' DEBUG\nset -v\n")
    assert shell.run("echo y\n").output == "y\n"


def test_allexport_does_not_leak_unrot_variables(shell: ShellSession) -> None:
    shell.run("set -a\nY=1\n")
    r = shell.run("env | grep -c '^__unrot' || true\n")
    assert r.output == "0\n"


def test_block_files_cannot_be_replaced(shell: ShellSession) -> None:
    r = shell.run("touch /tmp/unrot/x 2>/dev/null && echo writable || echo locked\n")
    assert r.output == "locked\n"


def test_crlf_blocks_run(shell: ShellSession) -> None:
    r = shell.run("echo a\r\necho b\r\n")
    assert r.ok and r.output == "a\nb\n"


def test_background_noise_between_blocks_stays_bounded(shell: ShellSession) -> None:
    from unrot.runner import _BUFFER_LIMIT

    assert shell.run("(yes > /dev/stderr &) 2>&1\n").ok
    import time

    time.sleep(2)
    with shell._cond:
        # The noise really arrived (and was trimmed), and stayed bounded.
        assert shell._dropped and shell._base > _BUFFER_LIMIT
        assert len(shell._buf) <= _BUFFER_LIMIT
    shell.run("pkill yes || true\n")


def test_set_u_death_blames_the_last_error(shell: ShellSession) -> None:
    r = shell.run("nope_cmd || true\nset -u\necho $NOT_SET\n")
    assert r.shell_exited and r.failed_line == 3


# -- third audit: handled errors, set -e emulation, restore, carry-over --------


@pytest.mark.parametrize("text", [
    "cd missing || mkdir missing\necho ok\n",
    "type no_such_tool || echo 'no tool'\n",
    "source .env 2>&1 || true\n",
    "kill 999999 || true\n",
    "x=$(\n  nope || true\n  echo b\n)\necho $x\n",
])
def test_handled_errors_pass(shell: ShellSession, text: str) -> None:
    r = shell.run(text)
    assert r.ok, r.output


def test_unhandled_error_in_a_chain_still_fails(shell: ShellSession) -> None:
    r = shell.run("cd missing && make\necho next\n")
    assert not r.ok and r.failed_line == 1
    r = shell.run("x=$(\n  echo a\n  cd missing && make\n  echo b\n)\necho 1 || true\necho 2 || true\n")
    assert not r.ok and r.failed_line == 3


def test_set_e_stays_on_after_a_failure_in_a_sourced_function(shell: ShellSession) -> None:
    # third audit, item 2: the return used to leave set -e off, so the rest
    # of the sourced script ran and the block passed.
    script = "set -e\ng() { false; }\nf() { g; echo AFTER-G; }\nf\necho END\n"
    r = shell.run(f"printf '%s' '{script}' > s.sh\nsource ./s.sh\necho block-after\n")
    assert not r.ok and r.failed_line == 7, r.output  # the `source` line
    assert "AFTER-G" not in r.output and "END" not in r.output


def test_function_from_an_earlier_block_keeps_set_e_in_a_sourced_script(shell: ShellSession) -> None:
    # polish audit, item 4: the failing command is in block 1's file, which
    # used to turn -e off without remembering it, so s.sh ran on.
    assert shell.run("f() { false; }\nprintf 'f\\necho BUG\\n' > s.sh\n").ok
    r = shell.run("set -e\nsource ./s.sh\necho after\n")
    assert not r.ok and r.failed_line == 2, r.output
    assert "BUG" not in r.output and "after" not in r.output


def test_nocasematch_does_not_turn_set_E_into_set_e(shell: ShellSession) -> None:
    # polish audit, item 4: `[[ $- == *e* ]]` matched the "E" of set -E.
    assert shell.run("shopt -s nocasematch\nprintf 'false\\necho still-here\\n' > s.sh\n").ok
    r = shell.run("set -E\nsource ./s.sh\n")
    assert r.ok and r.output == "still-here\n", r.output


def test_readme_functions_cannot_hijack_the_restore(shell: ShellSession) -> None:
    # third audit, item 3
    assert shell.run("set() { echo hijacked; }\nshopt() { :; }\nbuiltin() { sleep 100; }\n").ok
    r = shell.run("echo fine\n", timeout=20)
    assert r.ok and r.output == "fine\n", r.output
    assert shell.run("unset -f set shopt\n").ok
    r = shell.run("set -e\nfalse\n", timeout=20)
    assert not r.ok and not r.shell_exited
    assert shell.run("case $- in *e*) echo e ;; *) echo no-e ;; esac\n").output == "no-e\n"


def test_shopt_options_carry_over_like_a_terminal(shell: ShellSession) -> None:
    assert shell.run("shopt -s extglob\n").ok
    r = shell.run("touch a b\necho !(a)\n")
    assert r.ok and r.output == "b\n", r.output


def test_set_v_prints_only_the_short_trap_line(shell: ShellSession) -> None:
    r = shell.run("set -v\nls /nope\n")
    assert not r.ok and r.failed_line == 2
    after = r.output.split("No such file or directory\n", 1)[-1]
    # bash echoes the one-line trap command; the logic behind it stays hidden
    assert "BASH_SOURCE" not in after and "__unrot_rc" not in after, after


def test_errors_in_dropped_output_still_count(shell: ShellSession) -> None:
    r = shell.run("cd /missing && true\nhead -c 600000 /dev/zero | tr '\\0' x\necho\n")
    assert not r.ok and r.failed_line == 1
    assert "truncated" in r.output


def test_xtracefd_does_not_carry_over(shell: ShellSession) -> None:
    assert shell.run("exec 5>/tmp/trace\nBASH_XTRACEFD=5\n").ok
    r = shell.run("echo ${BASH_XTRACEFD-unset}\n")
    assert r.output == "unset\n"


@pytest.mark.parametrize("text", [
    # third audit, item 4: these end the shell, as they would close a
    # user's terminal; what matters is that they fail, never pass.
    "set -e\nset +E\nf() { false; echo in-f; }\nf\n",
    "printf 'if then\\n' > bad.sh\nset -e\nsource ./bad.sh\n",
])
def test_set_e_edge_cases_fail(base_image: str, text: str) -> None:
    with ShellSession(base_image) as s:
        r = s.run(text)
    assert not r.ok, r.output
    assert "in-f" not in r.output


def test_shell_killed_between_blocks(base_image: str) -> None:
    import subprocess

    with ShellSession(base_image) as s:
        subprocess.run(["docker", "exec", str(s.container_id), "pkill", "-KILL", "-x", "bash"], check=False)
        import time

        time.sleep(1)
        r = s.run("echo hi\n", timeout=20)
    assert r.shell_exited and not r.ok


def test_sequential_sessions_do_not_steal_output(base_image: str) -> None:
    # Second audit, high 5: a reader left running on a reused fd.
    for i in range(5):
        with ShellSession(base_image) as s:
            r = s.run(f"echo run-{i}\n", timeout=30)
        assert r.ok and r.output == f"run-{i}\n"


def test_bad_timeouts_are_rejected(base_image: str) -> None:
    with pytest.raises(ValueError):
        ShellSession(base_image, lifetime=float("nan"))
    with ShellSession(base_image) as s, pytest.raises(ValueError):
        s.run("true\n", timeout=float("nan"))


def test_image_with_an_entrypoint(base_image: str, tmp_path) -> None:
    import subprocess

    (tmp_path / "Dockerfile").write_text(f'FROM {base_image}\nENTRYPOINT ["false"]\n')
    import secrets
    tag = f"unrot-test-entrypoint-{secrets.token_hex(4)}"  # unique: tests may run in parallel
    subprocess.run(["docker", "build", "-q", "-t", tag, str(tmp_path)], check=True, capture_output=True)
    try:
        with ShellSession(tag) as s:
            assert s.run("echo ok\n").output == "ok\n"
    finally:
        subprocess.run(["docker", "rmi", "-f", tag], capture_output=True, check=False)


@pytest.mark.parametrize("image", ["--help", "BAD IMAGE", ""])
def test_session_refuses_bad_image_names(image: str) -> None:
    from unrot.image import ImageError

    with pytest.raises(ImageError, match="not a valid image name"):
        ShellSession(image)


# -- a cloud machine's metadata address: never asked here, only the routes ---


def test_no_route_to_a_cloud_machines_credentials(shell: ShellSession) -> None:
    assert shell.metadata_open is None
    r = shell.run("ip route get 169.254.169.254 || true\nip route\n"
                  "sudo ip route del unreachable 169.254.0.0/16 || true\n")
    assert "answers: No route to host\n" in r.output and "answers: Operation not permitted\n" in r.output
    assert r.ok and "\nunreachable 169.254.0.0/16 \n" in r.output
    r = shell.run("gateway=$(ip route | awk '/^default/ {print $3}')\nping -c1 -W5 127.0.0.1\n"
                  "ping -c1 -W5 $gateway\n")
    assert r.ok and r.output.count(" 0% packet loss") == 2


@pytest.mark.parametrize(("options", "remove", "why"), [
    (["--dns", "169.254.1.1"], "", "DNS server"), (["--dns", "10.169.254.1"], "", None),
    ([], "/usr/sbin/ip /usr/bin/ip /sbin/ip /bin/ip", None),  # unrot's own image has it
    ([], "/usr/sbin/ip /usr/bin/ip /sbin/ip /bin/ip", "install iproute2 in the image"),
])
def test_when_the_metadata_address_stays_open(base_image: str, tmp_path, monkeypatch, options: list[str],
                                              remove: str, why: str | None) -> None:
    import secrets
    tag = f"unrot-test-metadata-{secrets.token_hex(4)}"
    (tmp_path / "Dockerfile").write_text(f"FROM {base_image}\nUSER root\nRUN rm -f {remove or '/nothing'}\n")
    subprocess.run(["docker", "build", "-q", "-t", tag, str(tmp_path)], check=True, capture_output=True)
    cid = None
    try:
        cid = subprocess.run(["docker", "run", "-d", "--rm", *options, tag, "sleep", "60"], check=True,
                             capture_output=True, text=True).stdout.strip()
        if remove and why:  # unrot's own isn't on this machine, and isn't fetched for this
            monkeypatch.setattr("unrot.runner.default_tag", lambda: "unrot-base:none")
        told = ShellSession(tag)._close_metadata(cid)
        assert told is None if why is None else told is not None and why in told
    finally:
        if cid:
            subprocess.run(["docker", "rm", "-f", cid], capture_output=True, check=False)
        subprocess.run(["docker", "rmi", "-f", tag], capture_output=True, check=False)


# -- dev servers (week 2) ---------------------------------------------------

def test_server_starts_in_background_and_later_blocks_reach_it(shell: ShellSession) -> None:
    r = shell.run_server("mkdir site && cd site\necho hi > index.html\npython3 -m http.server 8123\n", 2,
                         timeout=60)
    assert r.ok, r.output
    assert r.port == 8123
    assert r.output == ""  # the server's own output went to its log
    r = shell.run("curl -s localhost:8123/index.html\n", timeout=30)
    assert r.ok and r.output == "hi\n", r.output
    # its access log doesn't mix into later blocks either
    r = shell.run("curl -s localhost:8123/ >/dev/null\nsleep 0.5\necho next\n", timeout=30)
    assert r.output == "next\n", r.output
    r = shell.run("grep -c 'GET /index.html' /tmp/unrot-bg/1.log\n", timeout=30)
    assert r.output == "1\n", r.output


def test_server_that_crashes_fails_with_its_log(shell: ShellSession) -> None:
    r = shell.run_server("python3 -c 'import sys; print(\"boom: no config\"); sys.exit(3)'\n", 0, timeout=60)
    assert not r.ok
    assert r.server_error == "exited with 3 before listening"
    assert r.exit_code == 3
    assert "boom: no config" in r.output
    assert shell.run("echo alive\n").output == "alive\n"  # the session goes on


def test_server_that_never_listens_fails_and_is_stopped(shell: ShellSession) -> None:
    r = shell.run_server("echo starting; sleep 300\n", 0, timeout=60, wait=1.5)
    assert not r.ok
    assert r.server_error == "never listened on a port within 1.5s"
    assert r.exit_code == 1
    assert "starting" in r.output
    assert r.duration < 20


def test_port_of_a_setup_line_is_not_the_servers(shell: ShellSession) -> None:
    # week 2 audit: a service started by an earlier line of the block made
    # a crashing server pass.
    r = shell.run_server(
        "python3 -m http.server 8127 >/dev/null 2>&1 &\n"
        "until curl -s localhost:8127 >/dev/null; do sleep 0.1; done\n"
        "python3 -c 'raise SystemExit(4)'\n", 2, timeout=60)
    assert not r.ok and r.port is None
    assert (r.server_error, r.exit_code) == ("exited with 4 before listening", 4)


def test_server_that_listens_and_then_crashes_fails(shell: ShellSession) -> None:
    script = ("import socket, time; s = socket.socket(); s.bind((\"\", 8128)); s.listen(); "
              "time.sleep({}); raise SystemExit(5)")
    # Gone by the first or the second look at its port, whichever comes first.
    for delay in (0, 0.15):
        r = shell.run_server(f"python3 -c '{script.format(delay)}'\n", 0, timeout=60)
        assert not r.ok and r.port is None and r.exit_code == 5, r
        assert r.server_error is not None and r.server_error.startswith("exited with 5 ")


def test_server_that_daemonizes_passes(shell: ShellSession) -> None:
    # Exits 0 as soon as its child listens, like a process manager.
    r = shell.run_server("sh -c 'python3 -m http.server 8129 & until curl -s localhost:8129 >/dev/null;"
                         " do sleep 0.02; done'\n", 0, timeout=60)
    assert r.ok and r.port == 8129, r.output
    assert shell.run("curl -sf localhost:8129 >/dev/null\n", timeout=30).ok


def test_failed_server_is_killed_with_its_children(shell: ShellSession) -> None:
    # week 2 audit: only the outer process was killed, as with `npm run dev`.
    # The second child ignores SIGTERM.
    r = shell.run_server(
        "sh -c 'sleep 4321 & sh -c \"trap : TERM; sleep 4322; sleep 4323\" & wait'\n", 0, timeout=60, wait=1)
    assert r.server_error == "never listened on a port within 1s"
    r = shell.run("ps -eo stat,args | grep -v '^Z' | grep '[s]leep 432' || echo none\necho alive\n",
                  timeout=30)
    assert r.ok and r.output == "none\nalive\n", r.output  # and no "Killed" from bash
    # a crashed server's children too
    r = shell.run_server("sh -c 'sleep 4324 & exit 6'\n", 0, timeout=60)
    assert r.exit_code == 6
    r = shell.run("ps -eo stat,args | grep -v '^Z' | grep '[s]leep 4324' || echo none\n", timeout=30)
    assert r.output == "none\n", r.output


def test_server_keeps_variables_functions_and_options(shell: ShellSession) -> None:
    # What `setsid` would lose. Tracing shows the README's commands only.
    assert shell.run("plain=unexported\nshopt -s extglob\n"
                     "serve() { echo \"$plain $PWD $1\"; python3 -m http.server \"$1\"; }\ncd /tmp\n").ok
    r = shell.run_server("set -aex\necho setup\nserve 8131\n", 2, timeout=60)
    assert r.ok and r.port == 8131, r.output
    assert "setup\n" in r.output and "__unrot_before" not in r.output, r.output
    r = shell.run("grep -c '^unexported /tmp 8131$' /tmp/unrot-bg/2.log\n"
                  "tr '\\0' '\\n' < /proc/$(pgrep -f 'http.server 8131')/environ | grep -c __unrot || true\n"
                  "case $- in *[ae]*) echo kept;; esac\n", timeout=30)
    assert r.output == "1\n0\n", r.output


def test_server_log_is_bounded_and_on_its_own_line(shell: ShellSession) -> None:
    r = shell.run_server("printf no-newline\npython3 -c 'print(\"x\" * 300000); exit(1)'\n", 1, timeout=60)
    assert r.output.startswith("no-newline\n--- server log ("), r.output[:80]
    assert len(r.output) <= MAX_OUTPUT
    r = shell.run_server("head -c 60000 /dev/zero | tr '\\0' y\n"
                         "python3 -c 'print(\"x\" * 300000); exit(1)'\n", 1, timeout=60)
    assert "--- server log (" in r.output and len(r.output) <= MAX_OUTPUT + 40


def test_run_server_on_a_dead_session(base_image: str) -> None:
    s = ShellSession(base_image)
    with pytest.raises(RuntimeError, match="session is not running"):
        s.run_server("python3 -m http.server\n", 0)
    with s:
        pass
    with pytest.raises(RuntimeError, match="session is not running"):
        s.run_server("python3 -m http.server\n", 0)


def test_server_that_kills_the_shell(shell: ShellSession) -> None:
    r = shell.run_server("sleep 0.5; kill -9 $$\n", 0, timeout=60)
    assert not r.ok and r.shell_exited


def test_failure_before_the_server_line_is_a_normal_failure(shell: ShellSession) -> None:
    r = shell.run_server("false\npython3 -m http.server 8124\n", 1, timeout=60)
    assert not r.ok and r.failed_line == 1 and r.server_error is None
    assert not shell.run("curl -s localhost:8124\n", timeout=30).ok


def test_server_sees_the_shell_state(shell: ShellSession) -> None:
    assert shell.run("export GREETING=hey\ncd /tmp\n").ok
    r = shell.run_server(
        "python3 -c \"import os,http.server as h; print(os.environ['GREETING'], os.getcwd(), flush=True);"
        " h.HTTPServer(('', 8125), h.SimpleHTTPRequestHandler).serve_forever()\"\n", 0, timeout=60)
    assert r.ok and r.port == 8125, r.output
    assert shell.run("cat /tmp/unrot-bg/2.log\n").output == "hey /tmp\n"


def test_server_dies_with_the_session(base_image: str) -> None:
    s = ShellSession(base_image)
    try:
        s.start()
        cid = s.container_id
        assert s.run_server("python3 -m http.server 8126\n", 0, timeout=60).ok
    finally:
        s.close()
    assert cid not in _containers()


def test_apt_does_not_wait_for_a_yes(base_image: str) -> None:
    # Removing a package asks too, and needs no network.
    with ShellSession(base_image) as shell:
        r = shell.run("sudo apt-get remove unzip\n")
        assert (r.exit_code, "Abort." in r.output) == (0, False), r.output
        assert shell.run("sudo apt-get remove apt\n").exit_code != 0  # essential: apt still refuses


# -- week 3 audit ---------------------------------------------------------------

def test_an_error_on_an_earlier_line_is_kept(shell: ShellSession) -> None:
    r = shell.run("cd nope && ls\npython3 -c 'exit(3)'\n")
    assert (r.exit_code, r.failed_line, r.earlier_error) == (3, 2, 1), r.output


def test_a_guessed_server_must_stay_up(shell: ShellSession, monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner.SETTLE", 6.0)
    # A start script: its first server listens, the second one fails.
    script = "bash -c 'python3 -m http.server 8141 & sleep 3; echo no frontend; kill %1; exit 1'\n"
    r = shell.run_server(script, 0, timeout=60, guessed=True)
    assert (r.exit_code, r.server_error) == (1, "exited with 1 right after it started listening"), r
    assert "no frontend" in r.output
    r = shell.run_server("python3 -m http.server 8142\n", 0, timeout=60, guessed=True)
    assert r.ok and r.port == 8142 and r.duration >= 6


def test_a_server_that_loads_its_app_after_it_listens(shell: ShellSession, monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner.SETTLE", 4.0)
    app = ("mkdir -p ~/.local/bin && cat > ~/.local/bin/gunicorn <<'EOF'\n#!/usr/bin/env python3\n"
           "import socket, sys, time\ns = socket.create_server(('', int(sys.argv[1])))\ntime.sleep(1.5)\n"
           "sys.exit(3) if sys.argv[2:] else time.sleep(600)\nEOF\nchmod +x ~/.local/bin/gunicorn\n")
    assert shell.run(app).ok
    r = shell.run_server("gunicorn 8143 bad\n", 0, timeout=60)
    assert (r.exit_code, r.server_error) == (3, "exited with 3 right after it started listening"), r
    r = shell.run_server("gunicorn 8144\n", 0, timeout=60)
    assert r.ok and r.port == 8144


def test_a_start_script_may_end_or_watch(shell: ShellSession) -> None:
    r = shell.run_server("echo written\n", 0, timeout=60, may_end=True)
    assert r.ok and r.port is None and r.output == "written\n", r
    r = shell.run_server("echo boom; exit 3\n", 0, timeout=60, may_end=True)
    assert (r.exit_code, r.server_error) == (3, "exited with 3 before listening"), r
    r = shell.run_server("echo watching; sleep 300\n", 0, timeout=60, wait=1.5, may_end=True)
    assert r.timed_out and r.went_on and (r.server_error, r.output, r.at_line) == (None, "watching\n", 1), r
    # One that is a server is no slower than any other.
    r = shell.run_server("python3 -m http.server 8145\n", 0, timeout=60, may_end=True)
    assert r.ok and r.port == 8145 and r.duration < 8, r


def test_a_wait_is_not_for_an_earlier_blocks_server(shell: ShellSession) -> None:
    assert shell.run_server("python3 -m http.server 8146\n", 0, timeout=60).ok
    r = shell.run("sleep 1 &\nsleep 1 &\nwait\necho done\n", timeout=20)
    assert r.ok and r.output == "done\n", r
    assert shell.stop_server_on("port 8146")
    r = shell.run("curl -s localhost:8146 || echo gone\n", timeout=20)
    assert r.output == "gone\n", r


def test_a_guessed_server_may_be_a_command_that_finishes(shell: ShellSession) -> None:
    r = shell.run_server("printf 'a '\necho seeded --port 5432\n", 1, timeout=60, guessed=True)
    assert r.ok and r.port is None and r.output == "a seeded --port 5432\n", r
    # Longer than a server gets to start listening.
    r = shell.run_server("sleep 3; echo late\n", 0, timeout=60, wait=1, guessed=True)
    assert r.ok and r.output == "late\n", r
    r = shell.run_server("true\necho $(nope) --port 1\n", 1, timeout=60, guessed=True)
    assert (r.exit_code, r.failed_line, r.server_error) == (1, 2, None), r
    r = shell.run_server("echo boom; exit 3\n", 0, timeout=60, guessed=True)
    assert (r.exit_code, r.server_error) == (3, "exited with 3 before listening") and "boom" in r.output
    r = shell.run_server("head -c 100000 /dev/zero | tr '\\0' x\n", 0, timeout=60, guessed=True)
    assert r.ok and r.truncated and len(r.output) <= MAX_OUTPUT + 40
    r = shell.run_server("python3 -m http.server 8140\n", 0, timeout=60, guessed=True)
    assert r.ok and r.port == 8140 and r.output == ""
    r = shell.run_server("echo waiting; sleep 300\n", 0, timeout=3, wait=1, guessed=True)
    assert r.timed_out and (r.exit_code, r.server_error, r.output) == (None, None, "waiting\n"), r


def test_a_block_still_serving_when_its_time_is_up_says_so(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        assert shell.run_server("python3 -m http.server 8141\n", 0, timeout=60).port == 8141
        # An earlier block's server isn't this one's.
        r = shell.run("curl -sf localhost:8141 >/dev/null; python3 -m http.server 8142; true\n", timeout=6)
        assert (r.timed_out, r.went_on, r.port, r.exit_code) == (True, True, 8142, None), r
    with ShellSession(base_image) as shell:
        assert shell.run_server("python3 -m http.server 8141\n", 0, timeout=60).port == 8141
        r = shell.run("sleep 60\n", timeout=3)
        assert (r.timed_out, r.port) == (True, None), r


@pytest.mark.parametrize("command", [
    "python3 -m http.server 8151 &", "python3 -m http.server 8151 & # a comment",
    "nohup python3 -m http.server 8151 > app.log 2>&1 &"])
def test_a_server_that_the_readme_sends_to_the_background(shell: ShellSession, command: str) -> None:
    for stop in ("kill %1", "kill $!"):
        r = shell.run_server(f"cd /tmp\n{command}\n", 1, timeout=60, detached=True)
        assert (r.exit_code, r.port) == (0, 8151), r
        assert shell.run("pwd; curl -sf localhost:8151 >/dev/null\n", timeout=30).output == "/tmp\n"
        # It is the server itself that these mean.
        r = shell.run(f"{stop}\nwait\ncurl -s localhost:8151 || echo gone\n", timeout=30)
        assert r.output.endswith("gone\n"), r


def test_a_server_in_the_background_that_crashes(shell: ShellSession) -> None:
    slow = "python3 -c 'import time; time.sleep(1); import nope'"
    for script in (f"{slow} &\n", f"nohup {slow} > /tmp/app.log 2>&1 &\n"):
        r = shell.run_server(script, 0, timeout=60, detached=True)
        assert (r.exit_code, r.server_error) == (1, "exited with 1 before listening"), r
        assert "No module named 'nope'" in r.output, r.output  # also from the README's own log
    r = shell.run_server("nope-server &\n", 0, timeout=60, detached=True)
    assert r.exit_code == 127 and "nope-server: command not found" in r.output


@pytest.mark.parametrize("log", ["/dev/stdout", "/tmp/a-pipe"])
def test_a_crash_whose_log_is_no_file(shell: ShellSession, log: str) -> None:
    # Held open, so that whoever reads it waits.
    assert shell.run("rm -f /tmp/a-pipe; mkfifo /tmp/a-pipe; sleep 600 <>/tmp/a-pipe &\n", timeout=30).ok
    script = f"python3 -c 'import nope' > {log} 2>&1 &\n"
    r = shell.run_server(script, 0, timeout=60, detached=True)
    assert (r.exit_code, r.server_error) == (1, "exited with 1 before listening"), r
    assert shell.run("echo still here\n", timeout=30).output == "still here\n"


def test_an_error_of_bash_in_a_servers_log_counts(shell: ShellSession, monkeypatch) -> None:
    # As in any other block, though the server starts all the same.
    r = shell.run_server("KEY=\"$(nope)\" python3 -m http.server 8047\n", 0, timeout=30)
    assert (r.ok, r.port, r.failed_line, r.server_error) == (False, 8047, 1, None), r
    assert r.output.endswith("line 1: nope: command not found\n"), r
    monkeypatch.setattr("unrot.runner.DETACHED_WAIT", 1.0)
    r = shell.run_server("KEY=\"$(nope)\" sleep 100 &\n", 0, timeout=30, detached=True)
    assert (r.ok, r.failed_line) == (False, 1), r
    r = shell.run_server("KEY=\"$(nope || echo 1)\" python3 -m http.server 8048\n", 0, timeout=30)
    assert r.ok and r.port == 8048, r
    # One that only looked like a server, and says more than is kept.
    r = shell.run_server("nope | cat; seq 50000\n", 0, timeout=30, guessed=True)
    assert (r.ok, r.failed_line, r.truncated) == (False, 1, True), r


def test_what_never_listens_in_the_background_is_left_alone(shell: ShellSession, monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner.DETACHED_WAIT", 2.0)
    r = shell.run_server("sleep 4331 &\n", 0, timeout=60, detached=True)
    assert (r.exit_code, r.port, r.timed_out, r.server_error) == (0, None, False, None) and r.duration < 20
    assert shell.run("ps -eo args | grep '[s]leep 4331'\n", timeout=30).ok
    r = shell.run_server("true &\n", 0, timeout=60, detached=True)
    assert r.ok and r.port is None and r.duration < 2


def test_an_explicit_server_that_exits_0_still_fails(shell: ShellSession) -> None:
    r = shell.run_server("echo config broken\n", 0, timeout=60)
    assert not r.ok and r.server_error == "exited with 0 before listening"


def test_a_failed_apt_update_is_an_error_of_unrot(shell: ShellSession) -> None:
    from unrot.runner import SessionError
    r = shell.run("stat -c %a /etc/apt/apt.conf.d/99unrot\n"
                  "sudo rm -rf /etc/apt/sources.list.d/*\n"
                  "echo 'deb [trusted=yes] http://nohost.invalid/ubuntu noble main' |"
                  " sudo tee /etc/apt/sources.list >/dev/null\n")
    assert r.ok and r.output == "644\n", r.output
    with pytest.raises(SessionError, match="exit 100"):
        shell.update_apt()


def test_stopping_a_background_job_is_no_error(shell: ShellSession) -> None:
    # bash says "line 1:  67 Killed   sleep 100", as it does for its errors.
    r = shell.run("sleep 100 &\nkill -9 $!\nsleep 0.5\necho done\n")
    assert "Killed" in r.output and r.ok, r


def test_a_job_that_a_script_stops_is_no_error(shell: ShellSession) -> None:
    script = "echo 'kill -9 $(cat /tmp/pid); echo stopped' > /tmp/stop.sh\n"
    assert shell.run(f"{script}sleep 100 &\necho $! >/tmp/pid\n").ok
    r = shell.run("bash /tmp/stop.sh\nsleep 0.5\necho done\n")
    assert "Killed" in r.output and r.ok, r
    # But the command itself is one, wherever bash's message comes.
    r = shell.run("bash -c 'k=ill; k$k -9 $$' >/tmp/log && echo ok\necho end\n")
    assert "Killed" in r.output and (r.ok, r.failed_line) == (False, 1), r


def test_a_crash_is_an_error(shell: ShellSession) -> None:
    # Only bash's notice shows it, as with a background job.
    r = shell.run("python3 -c 'import os; os.abort()' && echo ok\necho end\n")
    assert not r.ok and r.failed_line == 1, r
    r = shell.run("python3 -c 'import os; os.abort()' && echo ok\nkill -0 $$\n")
    assert not r.ok, r


def test_an_exit_after_a_killed_job_names_no_line(shell: ShellSession) -> None:
    r = shell.run("sleep 100 &\nkill -9 $!\nsleep 0.5\necho bye\nexit 3\n")
    assert r.shell_exited and r.failed_line is None, r


@pytest.mark.parametrize(("section", "code"), [
    ("```sh\ngit clone https://github.com/example/demo\ncd demo\ncat demo/x.txt\n```\n", 0),
    ("```sh\ngit clone https://github.com/example/demo ~/.demo\n```\n\n```sh\ncat demo/x.txt\n```\n", 0),
    ("```sh\nmkdir -p ~/ws/src && cd ~/ws/src\n```\n\n```sh\ngit clone https://github.com/example/demo\n```\n\n"
     "```sh\ncd ~/ws\ncat src/demo/demo/x.txt\n```\n", 0),
    ("```sh\ncp demo/x.txt /tmp/y\n"
     "git clone https://github.com/example/demo /tmp/clean\ncat demo/x.txt\n```\n", 0),
    ("```sh\nif [ ! -d demo ]; then git clone https://github.com/example/demo; fi\ncat demo/x.txt\n```\n", 0),
    ("```sh\ngit clone https://github.com/example/demo\ncd demo\ncat gone.txt\n```\n", 1),
])
def test_a_later_clone_next_to_a_folder_of_the_same_name(tmp_path, capsys, section: str, code: int) -> None:
    from unrot.cli import main
    repo = tmp_path / "worktree"
    (repo / "demo").mkdir(parents=True)
    (repo / "demo" / "x.txt").write_text("x\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin",
                    "https://github.com/example/demo"], check=True)
    (repo / "README.md").write_text("# Demo\n\n## Usage\n\n```sh\ncat demo/x.txt\n```\n\n## Contributing\n\n"
                                    + section)
    assert main(["run", "--strict", str(repo)]) == code, capsys.readouterr().out


def test_a_dead_link_piped_into_a_shell_fails(shell: ShellSession) -> None:
    r = shell.run("# install\ncurl -fsS \\\n  http://127.0.0.1:9/install.sh | sh\n")
    assert (r.exit_code, r.failed_line) == (7, 3)
    assert shell.run("false | true\n").ok  # only for that block


def test_a_script_that_stops_before_its_end_passes(shell: ShellSession) -> None:
    # curl can't write the rest and says so (exit 23).
    assert shell.run("{ echo 'echo hi; exit 0'; yes '#' | head -c 1000000; } >/tmp/i.sh\n").ok
    r = shell.run("curl -fsS file:///tmp/i.sh | sh\n")
    assert r.ok and r.output.startswith("hi\n")
    assert shell.run("IFS=$'\\n'\n").ok  # how bash joins a list
    assert shell.run("curl -fsS file:///tmp/i.sh | sh -s -- -y\n").ok
    assert shell.run("echo next\n").output == "next\n"


@pytest.mark.parametrize("code", [3, 23, 141])
def test_the_downloaded_scripts_own_failure_counts(shell: ShellSession, code: int) -> None:
    # The code of a download cut short, but from the script itself.
    assert shell.run(f"echo 'exit {code}' >/tmp/i.sh\n").ok
    assert shell.run("curl -fsS file:///tmp/i.sh | sh\n").exit_code == code


# -- the audit before week 4 -------------------------------------------------------

def test_the_container_has_its_limits(base_image: str) -> None:
    limits = Limits(memory="300m", pids=200, cpus=0.5)
    with ShellSession(base_image, limits=limits) as shell:
        found = subprocess.run(
            ["docker", "inspect", "-f", "{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}} "
             "{{.HostConfig.PidsLimit}} {{.HostConfig.NanoCpus}}", str(shell.container_id)],
            check=True, capture_output=True, text=True).stdout.split()
        assert found == [str(300 << 20), str(300 << 20), "200", "500000000"]
        # What runs out of memory is told apart from what fails on its own.
        r = shell.run("python3 -c 'x = bytearray(900 << 20)'\n", timeout=60)
        assert r.out_of_memory, r
        if r.shell_exited:
            return  # gVisor: the whole container is gone
        assert r.exit_code == 137, r
        # Not if the block passed all the same, nor for the next one.
        r = shell.run("python3 -c 'x = bytearray(900 << 20)' || echo skipped\n", timeout=60)
        assert (r.exit_code, r.out_of_memory) == (0, False), r
        # bash names a line without the command: it only waits for it.
        r = shell.run("python3 -c 'x = bytearray(900 << 20)' &\nwait\necho end\n", timeout=60)
        assert (r.ok, r.out_of_memory, r.failed_line) == (False, True, 2), r
        r = shell.run("sh -c 'kill -9 $$'\n")
        assert (r.exit_code, r.out_of_memory) == (137, False), r


def test_a_process_whose_parent_has_gone_ends(shell: ShellSession) -> None:
    # As a stop script waits for its server.
    r = shell.run("pid=$(sh -c 'sleep 300 >/dev/null 2>&1 & echo $!')\nkill $pid\n"
                  "while kill -0 $pid 2>/dev/null; do sleep 0.1; done\necho stopped\n", timeout=20)
    assert r.ok and r.output == "stopped\n", r
    # The container isn't stopped with the README's own `sleep`.
    r = shell.run("sleep 300 &\nsleep 0.5\nkillall sleep\nsleep 0.5\nkillall -9 sleep || true\n", timeout=20)
    assert r.ok, r
    assert shell.run("echo alive\n").output == "alive\n"


def test_the_container_ends_by_itself(base_image: str) -> None:
    with ShellSession(base_image, lifetime=10) as s:
        for _ in range(60):
            if s.container_id not in _containers():
                return
            time.sleep(0.5)
        pytest.fail("the container is still there")


def test_shared_memory_is_as_large_as_the_memory(base_image: str) -> None:
    with ShellSession(base_image, limits=Limits(memory="300m")) as shell:
        assert shell.run("df -m --output=size /dev/shm | tail -1\n").output.strip() == "300"


def test_waiting_for_a_job_that_the_block_ended(shell: ShellSession) -> None:
    r = shell.run("sleep 300 &\nPID=$!\nkill $PID\nwait $PID\necho \"$?\"\n", timeout=20)
    assert r.ok and r.output == "143\n", r
    assert shell.run("sleep 300 &\nkill $!\nwait $!\n", timeout=20).ok
    r = shell.run("sh -c 'kill -SEGV $$' &\nwait $!\necho next\n", timeout=20)
    assert (r.exit_code, r.failed_line) == (139, 2), r
    r = shell.run("set -e\nsleep 300 &\nkill $!\nwait $!\necho next\n", timeout=20)
    assert (r.exit_code, r.failed_line) == (143, 4), r


@pytest.mark.parametrize("trap", ['trap "exit" INT TERM; trap "kill 0" EXIT',
                                  """trap 'trap "" TERM; kill 0; wait' EXIT"""])
def test_a_script_that_ends_its_process_group(shell: ShellSession, trap: str) -> None:
    # A widespread way to stop what a script has started. In a terminal it reaches nothing else.
    script = f"#!/bin/bash\n{trap}\npython3 -m http.server 18097 >/dev/null 2>&1 &\nsleep 1\necho passed\n"
    assert shell.run("sleep 300 &\necho $! >/tmp/pid\n").ok
    r = shell.run(f"cat >t.sh <<'E'\n{script}E\nchmod +x t.sh\n./t.sh\n", timeout=30)
    assert r.ok and r.output == "passed\n", r
    assert shell.run("kill -0 $(cat /tmp/pid)\necho next\n").output == "next\n"


def test_jobs_as_in_a_terminal(shell: ShellSession) -> None:
    # Without job control, a job in the background doesn't hear of SIGINT, and `fg` is an error.
    r = shell.run("python3 -c 'import time; time.sleep(300)' 2>/dev/null &\nPID=$!\nsleep 1\nkill -INT $PID\n"
                  "wait $PID\n", timeout=30)
    assert r.ok and r.output == "", r
    r = shell.run("sleep 0.5 &\nfg\necho next\n", timeout=30)
    assert r.ok and r.output == "sleep 0.5\nnext\n", r
    assert shell.run("sleep 4 &\n").ok
    assert shell.run("fg\n").ok
    # bash tells of a job that was stopped, with a loop on several lines: no output of the README's.
    r = shell.run("while true; do\n  sleep 1\ndone &\n(sleep 9; echo x) &\nsleep 9 &\nsleep 0.2\ncd /tmp\n"
                  "kill %1 %2\nkill -INT %3\nsleep 0.2\necho next\n", timeout=30)
    assert r.ok and r.output == "next\n", r
    assert shell.run("echo next\n").output == "next\n"


def test_a_command_that_ends_by_an_interrupt(shell: ShellSession) -> None:
    # With job control, bash takes a SIGINT that ended its command for its own.
    code = "import os, signal; print('bye', flush=True); os.kill(os.getpid(), signal.SIGINT)"
    assert shell.run(f'echo "{code}" >app.py\nX=1\nset -u\npython3 app.py 2>/dev/null || true\n').ok
    r = shell.run("echo \"$X$NOPE\"\npython3 app.py 2>/dev/null | cat\n# the end\n")
    assert r.ok and r.output == "1\nbye\n", r
    r = shell.run("python3 app.py 2>/dev/null\n")
    assert (r.exit_code, r.failed_line, r.shell_exited) == (130, 1, False), r
    r = shell.run("echo a\nset -x\npython3 app.py 2>/dev/null || true\necho never\n")
    assert (r.exit_code, r.failed_line) == (130, 3) and "never\n" not in r.output, r
    r = shell.run("nope\npython3 app.py 2>/dev/null || true\n")
    assert r.failed_line == 1, r
    assert shell.run("echo next\n").output == "next\n"


def test_ll_gives_way(shell: ShellSession) -> None:
    r = shell.run("mkdir bin\nprintf '#!/bin/sh\\necho prog $1\\n' >bin/l\nchmod +x bin/l\n"
                  "PATH=$PWD/bin:$PATH\nl hi\nll() { echo mine; }\nll\nalias la='echo my'\n")
    assert r.ok and r.output == "prog hi\nmine\n", r
    assert shell.run("la x\n").output == "my x\n"


def test_what_only_a_terminal_has(shell: ShellSession) -> None:
    r = shell.run("touch a\nll\nla\nbind '\"\\C-g\": \"ls\\n\"'\nstty -ixon && echo next\n")
    assert r.ok and " a\n" in r.output and "\na\n" in r.output and r.output.endswith("next\n"), r
    r = shell.run("echo a\nstty -ixonn\n")
    assert r.failed_line == 2 and "invalid argument" in r.output, r
    r = shell.run("bind nope(\n")
    assert r.exit_code == 2, r


@pytest.mark.parametrize("end", ["\\", "\\\n"])
def test_a_server_whose_last_line_goes_on(shell: ShellSession, end: str) -> None:
    r = shell.run_server(f"echo a\npython3 -m http.server \\\n  --bind 127.0.0.1 \\\n  8131 {end}", 1,
                         timeout=30)
    assert r.ok and r.port == 8131, r
    r = shell.run_server("echo a\necho \\\\ >b; cat b; nope \\\\\n", 1, timeout=30)
    assert r.exit_code == 127 and "syntax error" not in r.output, r


def test_what_bash_runs_before_each_prompt(shell: ShellSession) -> None:
    # As direnv, mise and others do with their hook, to set what belongs to a folder.
    hook = "_hook() { echo loading; if [ -f .envrc ]; then . ./.envrc; fi; false; }\n"
    assert shell.run(f"{hook}PROMPT_COMMAND=_hook\nmkdir demo\necho 'export NAME=joe' >demo/.envrc\n").ok
    assert shell.run("echo \"[$NAME]\"\ncd demo\n").output == "[]\n"
    r = shell.run("echo \"[$NAME]\"\n")
    assert r.ok and r.output == "[joe]\n", r
    # More than one. Of unrot's own commands they see nothing, and their errors don't count.
    assert shell.run("PROMPT_COMMAND=('trap \"echo trapped\" DEBUG' 'N=$((N + 1))' nope)\n").ok
    r = shell.run("echo $N\n(exit 3)\n")
    assert (r.exit_code, r.failed_line, r.output) == (3, 2, "1\n"), r
    assert shell.run("echo $N\n").output == "2\n"
    # One that doesn't end takes the block's time.
    assert shell.run("PROMPT_COMMAND='sleep 60'\n").ok
    assert shell.run("echo next\n", timeout=3).timed_out


def test_a_new_project_takes_both_kinds_of_js(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        shell.run("echo {} >package.json\n")
        shell.enter_project_of("npm")
        r = shell.run("echo 'import fs from \"fs\"; console.log(\"esm\")' >a.js\n"
                      "echo 'require(\"fs\"); console.log(\"cjs\")' >b.js\nnode a.js\nnode b.js\n")
        assert r.ok and r.output.endswith("esm\ncjs\n"), r  # Node warns that it had to look
        # What the README has made of it since stays.
        assert shell.run("npm pkg set type=module\n").ok
        shell.enter_project_of("npm")
        assert "module" in shell.run("npm pkg get type\n").output


def test_block_files_are_not_on_the_containers_disk(shell: ShellSession) -> None:
    # So that a README that fills the disk doesn't stop unrot.
    assert shell.run("stat -f -c %T /tmp/unrot\n").output == "tmpfs\n"
    r = shell.run("touch /tmp/unrot/x\n")
    assert r.exit_code == 1 and "Permission denied" in r.output


def test_the_repo_is_copied_as_it_is(base_image: str, tmp_path) -> None:
    checkout = _repo(tmp_path)
    repo = tmp_path / "demo"
    (repo / "run.sh").write_text("#!/bin/sh\necho ran\n")
    (repo / "run.sh").chmod(0o750)
    (repo / "private").write_text("p\n")
    (repo / "private").chmod(0o600)
    (repo / "empty").mkdir()
    (repo / "empty").chmod(0o700)
    (repo / "dead").symlink_to("/nowhere")
    (repo / "link").symlink_to("hello.txt")
    os.link(repo / "hello.txt", repo / "hard")
    long = "d" * 120 + "/" + "f" * 200
    (repo / long).parent.mkdir()
    (repo / long).write_text("long\n")
    with open(os.fsencode(repo) + b"/caf\xe9", "w") as f:
        f.write("latin\n")
    with ShellSession(base_image, checkout=checkout) as shell:
        r = shell.run("stat -c '%a %U:%G %N' run.sh private empty dead link\n./run.sh\n"
                      f"cat hard {long} caf$'\\xe9'\ngit status --short hello.txt\n")
        assert r.ok, r.output
        assert r.output == ("750 ubuntu:ubuntu 'run.sh'\n600 ubuntu:ubuntu 'private'\n"
                            "700 ubuntu:ubuntu 'empty'\n777 ubuntu:ubuntu 'dead' -> '/nowhere'\n"
                            "777 ubuntu:ubuntu 'link' -> 'hello.txt'\n"
                            "ran\nhello\nlong\nlatin\n")


def test_a_package_that_asks_gets_its_defaults(base_image: str) -> None:
    script = ("printf 'Template: demo/q\\nType: string\\nDefault: mine\\nDescription: What?\\n' "
              "> /tmp/demo.templates\n"
              "cat > /tmp/demo.config <<'EOF'\n#!/bin/sh\n. /usr/share/debconf/confmodule\n"
              "db_x_loadtemplatefile /tmp/demo.templates demo\n"
              "db_input critical demo/q || true\ndb_go || true\ndb_get demo/q; echo \"got $RET\" >&2\nEOF\n"
              "chmod +x /tmp/demo.config\n"
              "sudo debconf -o demo /tmp/demo.config\n")
    with ShellSession(base_image) as shell:
        r = shell.run(script, timeout=60)
        assert r.ok and "What?" not in r.output and "got mine" in r.output, r.output
        # A README that asks for the questions gets them.
        r = shell.run("sudo DEBIAN_FRONTEND=teletype debconf -o demo /tmp/demo.config\n", timeout=60)
        assert "What?" in r.output, r.output


@pytest.mark.parametrize("setup", [
    "cd() { return 1; }; mktemp() { exit 3; }; alias cd=false\n",
    "mkdir -p ~/bad; printf '#!/bin/sh\\nexit 1\\n' > ~/bad/mktemp; chmod +x ~/bad/mktemp; "
    "PATH=~/bad:$PATH\n",
])
def test_leaving_the_repo_is_not_up_to_the_readme(base_image: str, tmp_path, setup: str) -> None:
    repo = _repo(tmp_path)
    (tmp_path / "demo" / "dead").symlink_to("/nowhere")  # git won't clone into it
    with ShellSession(base_image, checkout=repo) as shell:
        shell.leave_repo("other")
        assert shell.run("\\builtin pwd\n").output == "/home/ubuntu/demo\n"
        assert shell.run(setup).ok
        shell.leave_repo("dead")
        assert shell.run("\\builtin pwd\n").output.startswith("/tmp/")


def test_entering_the_clone_that_has_what_a_block_needs(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        def where(*needs: str) -> str:
            shell.enter_clone("de mo", needs)
            return shell.run("\\builtin pwd\n").output.strip()
        assert shell.run("mkdir -p 'de mo/.git' other; touch 'de mo/setup.py' 'de mo/a.txt' a.txt\n").ok
        assert where() == where("a.txt") == where("nowhere.py") == "/home/ubuntu"
        assert where("nowhere.py", "setup.py") == "/home/ubuntu/de mo"
        assert where("setup.py") == "/home/ubuntu/de mo"  # already there
        assert shell.run("cd ../other\n").ok and where("setup.py") == "/home/ubuntu/other"
        assert shell.run("cd ..; touch 'de mo/de mo'\n").ok and where("de mo") == "/home/ubuntu/de mo"


def test_going_back_to_where_an_earlier_block_began(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        def back(*needs: str, anyway: bool = False) -> tuple[bool, str]:
            went = shell.back_to(["/home/ubuntu", top, "/home/ubuntu/de"], needs, anyway)
            return went, shell.run("\\builtin pwd; cd ~/'de mo'/web\n").output.strip()
        top = "/home/ubuntu/de mo"
        web = f"{top}/web"
        assert shell.run("mkdir -p 'de mo/web/in' 'de mo/api' api; cd 'de mo/web'\n"
                         "touch a.txt ../b.txt ../f\n").ok
        assert shell.folder() == web
        assert back("api/") == (True, top)  # the nearest
        assert back("b.txt") == back("nowhere", "b.txt") == (True, top)
        for needs in (("in/",), ("a.txt", "b.txt"), ("nowhere",), ("f/",), ()):
            assert back(*needs) == (False, web)
        assert back(anyway=True) == (True, top)
        assert shell.run("cd() { return 1; }; \\builtin cd /tmp\n").ok
        assert not shell.back_to([top], ["b.txt"]) and shell.folder() == "/tmp"


def test_a_new_terminal_for_what_an_installer_put_there(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        assert shell.run("mkdir -p .demo work; echo 'echo works' >.demo/demo; chmod +x .demo/demo\n").ok
        assert shell.open_terminal_for("demo") is None
        assert shell.run("echo 'export PATH=~/.demo:$PATH' >>~/.bashrc; export A=1; cd work\n").ok
        assert shell.run("demo\n").exit_code == 127
        assert shell.open_terminal_for("demo") is None  # by this step itself, of which a part ran again
        shell.begin_step()
        assert shell.run("demo\n").exit_code == 127
        assert shell.open_terminal_for("other") is None and shell.open_terminal_for("demo") == ".bashrc"
        assert shell.run("demo; echo $A $PWD\n").output == "works\n1 /home/ubuntu/work\n"


# As uv makes one, but for its Python, which has what is in lib/.
_UVS = """mkdir -p {0}/.venv/bin {0}/lib; echo 'uv = 1.0' >{0}/.venv/pyvenv.cfg
printf '#!/bin/sh\\necho works $VIRTUAL_ENV\\n' >{0}/.venv/bin/demo; touch {0}/lib/yml.py
printf '#!/bin/sh\\nPYTHONPATH=%s/lib exec python3 "$@"\\n' ~/{0} >{0}/.venv/bin/python
chmod +x {0}/.venv/bin/*
"""


def test_the_environment_that_uv_made(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        assert shell.run(_UVS.format("app") + "mkdir -p app/src other/.venv/bin\n"
                         "cp app/.venv/bin/demo other/.venv/bin/; touch other/.venv/pyvenv.cfg\n").ok
        # What an earlier step's job prints in between is no answer.
        assert shell.run("while sleep 0.001; do echo tick; done & sleep 0.1\n").ok
        assert not any(shell.enter_venv_with("demo") for _ in range(20))
        assert shell.run("kill $!\n").ok
        assert shell.run("cd other\n").ok and not shell.enter_venv_with("demo")  # not uv's
        assert shell.run("cd ../app/src; WAS=$PATH\n").ok
        assert not shell.enter_venv_with("other") and not shell.enter_venv_with(module="numpy")
        for has in ({"program": "demo"}, {"module": "yml"}):
            assert shell.enter_venv_with(**has)
            assert shell.run("demo; python -c 'import yml'\n").output == "works /home/ubuntu/app/.venv\n"
            shell.leave_venv()
            r = shell.run('[[ $PATH == "$WAS" ]] && echo "${VIRTUAL_ENV-none}"\ndemo\n')
            assert (r.output.splitlines()[0], r.exit_code) == ("none", 127), r
        # Also if the step puts something in front.
        assert shell.enter_venv_with("demo") and shell.run("PATH=~/x:$PATH\n").ok
        shell.leave_venv()
        assert shell.run('[[ $PATH == ~/x:"$WAS" ]] && PATH=$WAS\n').ok
        # What a step activates itself stays.
        assert shell.enter_venv_with("demo")
        assert shell.run("export _OLD_VIRTUAL_PATH=$PATH\n").ok
        shell.leave_venv()
        assert shell.run("demo\n").ok
        assert shell.run("unset VIRTUAL_ENV; VIRTUAL_ENV=/mine PATH=$WAS\n").ok
        assert not shell.enter_venv_with("demo")


def test_an_environment_for_uv_pip(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        # It stands for uv: `uv venv --seed --system-site-packages FOLDER`.
        assert shell.run("mkdir ~/bin; printf '#!/bin/sh\\npython3 -m venv \"$4\"\\n' >~/bin/uv\n"
                         "chmod +x ~/bin/uv; export PATH=$PATH:~/bin\n").ok
        assert shell.make_venv() and shell.make_venv()
        ours = "/home/ubuntu/.unrot/venv"
        r = shell.run("echo $VIRTUAL_ENV; command -v python pip; echo $PATH | grep -o unrot/venv | wc -l\n")
        assert r.output == f"{ours}\n{ours}/bin/python\n{ours}/bin/pip\n1\n"
        # Its programs stay, but a later `uv pip install` is to find the `.venv` that is there by then.
        shell.leave_venv()
        assert shell.run("echo ${VIRTUAL_ENV-none}; command -v pip\n").output == f"none\n{ours}/bin/pip\n"
        assert shell.run(_UVS.format("app") + "cd app\n").ok and shell.enter_venv_with("demo")
        assert shell.run("demo\n").output == "works /home/ubuntu/app/.venv\n"


def test_opening_a_new_terminal_before_a_step(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        shell.open_terminal()  # nothing has run
        assert shell.run("mkdir work; cd work; A=1\n"
                         "echo 'export PATH=~/.demo:$PATH B=2; cd /' >>~/.bashrc\n").ok
        assert shell.run("echo $B\n").output == "\n"
        shell.open_terminal()
        assert shell.run("echo $A $B $PWD ${PATH%%:*}\n").output == (
            "1 2 /home/ubuntu/work /home/ubuntu/.demo\n")


def test_a_repo_with_a_folder_of_its_own_name(base_image: str, tmp_path) -> None:
    repo = _repo(tmp_path)
    (tmp_path / "demo" / "demo").mkdir()
    (tmp_path / "demo" / "demo" / "in.txt").touch()
    with ShellSession(base_image, checkout=repo) as shell:
        def where(*needs: str) -> str:
            shell.leave_for("demo", needs)
            return shell.run("\\builtin pwd; cd ~/demo\n").output.strip()
        inside = "/home/ubuntu/demo"
        assert where() == where("gone.txt") == where("in.txt") == where("in.txt", "hello.txt") == inside
        assert where("gone.txt", "hello.txt") == "/home/ubuntu"
        assert shell.run("rm -r demo; ln -s /nowhere demo\n").ok and where() == inside
        assert shell.run("rm demo\n").ok and where() == "/home/ubuntu"


def test_a_folder_of_a_repo_starts_in_that_repo(base_image: str, tmp_path) -> None:
    repo = tmp_path / "demo"
    _repo(tmp_path)
    for name in ("packages/app/a.txt", "packages/core/c.txt", "packages/app/run.sh", "top.sh"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("#!/bin/sh\necho hi\n")
        (repo / name).chmod(0o755)
    subprocess.run(["git", "-C", str(repo), "add", "packages", "top.sh"], check=True)
    (repo / "packages" / "core" / ".env").write_text("x\n")
    (repo / "packages" / "app" / "wip.txt").write_text("wip\n")
    (repo / "packages" / "app" / "wip.txt").chmod(0o755)
    app = from_local(repo / "packages" / "app")
    start = "/home/ubuntu/demo/packages/app"
    with ShellSession(base_image, checkout=app) as shell:
        def where() -> str:
            return shell.run(f"\\builtin pwd; cd {start}\n").output.strip()
        r = shell.run("pwd; cat ../core/c.txt | wc -l; ls -A ../core ../..; git status --short\n"
                      "git log --oneline | wc -l\n")
        assert r.ok and r.output.split() == [
            start, "2", "../..:", ".git", "hello.txt", "packages", "top.sh", "../core:", "c.txt",
            "A", "a.txt", "A", "run.sh", "A", "../core/c.txt", "A", "../../top.sh", "??", "wip.txt",
            "1"], r.output
        shell.write_files([ShownFile("wip.txt", "mine\n", 1)])  # which git doesn't know
        assert shell.run("cat wip.txt\n").output == "wip\n"
        # `cd packages/app`, as from the top: but not if that is here, too.
        shell.leave_for("packages", [], 2)
        assert where() == "/home/ubuntu/demo"
        shell.leave_for("packages", ["app/a.txt"], 2)
        assert where() == "/home/ubuntu/demo"
        assert shell.run("mkdir -p packages/app\n").ok
        shell.leave_for("packages", [], 2)
        assert where() == start
        shell.leave_for("packages", ["app/gone.txt"], 2)
        assert where() == start
        shell.leave_for("packages", ["app/a.txt"], 2)
        assert where() == "/home/ubuntu/demo"
        assert shell.run("rm -r packages\n").ok
        # A file of the repo's stays, wherever the shell is, and so does a program.
        assert shell.run("cd ../..\n").ok
        shell.write_files([ShownFile("top.sh", "echo mine\n", 1)])
        assert shell.run("./top.sh\n").output == "hi\n" and not shell.reach("top.sh")
        # cargo builds in the top folder of a workspace.
        assert shell.run("mkdir -p target/debug; cp top.sh target/debug/built\n").ok
        assert shell.run(f"cd {start}\n").ok and shell.reach("built")
        assert shell.run("built\n").output == "hi\n"
        # Also if the shell is elsewhere by now, and in the README's own folder first.
        assert shell.run("cp a.txt ours; cp a.txt ../../ours; cp a.txt ../../theirs; cd /tmp\n").ok
        assert shell.reach("ours") and shell.reach("theirs")
        assert not shell.reach("top.sh") and not shell.reach("wip.txt")
        assert shell.run("readlink $(type -p ours theirs)\n").output.split() == [
            f"{start}/ours", "/home/ubuntu/demo/theirs"]
        # The README's own clone doesn't go where a folder of its name is.
        assert shell.run(f"cd {start}; mkdir demo\n").ok
        shell.leave_repo("demo")
        assert where().startswith("/tmp/")
    with ShellSession(base_image, checkout=app, start_in_repo=False) as shell:
        assert shell.run("git clone https://github.com/example/demo\n").ok
        shell.enter_clone("demo", ["c.txt"], "packages/app")
        assert shell.run("pwd\n").output == "/home/ubuntu\n"
        shell.enter_clone("demo", ["packages"], "packages/app")
        assert shell.run("pwd; cd ..\n").output == "/home/ubuntu/demo\n"
        shell.enter_clone("demo", ["a.txt"], "packages/app")
        assert shell.run("pwd\n").output == f"{start}\n"


def test_a_worktree_with_a_submodule(base_image: str, tmp_path) -> None:
    def git(folder: Path, *args: str) -> None:
        subprocess.run(["git", "-C", str(folder), "-c", "user.name=t", "-c", "user.email=t@x.invalid", "-c",
                        "protocol.file.allow=always", *args], check=True, capture_output=True)
    (tmp_path / "up").mkdir()
    repo, lib = _repo(tmp_path).path, _repo(tmp_path / "up").path
    git(repo, "submodule", "add", "-q", str(lib), "lib")
    git(repo, "commit", "-qm", "lib")
    git(repo, "worktree", "add", "-q", "-b", "feature", str(tmp_path / "wt"))
    git(tmp_path / "wt", "submodule", "update", "-q", "--init")
    (tmp_path / "wt" / "hello.txt").write_text("changed\n")
    for checkout in (from_local(tmp_path / "wt"), from_local(tmp_path / "wt" / "lib")):
        with ShellSession(base_image, checkout=checkout) as shell:
            r = shell.run("pwd; git status --short --branch; cat hello.txt; git remote get-url origin; ls\n")
            assert r.ok and r.output == (
                f"/home/ubuntu/lib\n## main...origin/main\nhello\n{lib}\nhello.txt\n"
                if checkout.name == "lib" else
                "/home/ubuntu/demo\n## feature\n M hello.txt\nchanged\nhttps://github.com/Example/Demo.git\n"
                "hello.txt\nlib\n"), r.output
            r = shell.run("git submodule update --init; cat lib/hello.txt; git status --short\n")
            assert checkout.name == "lib" or r.ok and r.output.endswith("hello\n M hello.txt\n"), r.output


def test_leaving_the_repo_with_a_dead_shell(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        assert shell.run("exit\n").shell_exited
        shell.leave_repo("demo")
    with ShellSession(base_image) as shell:
        subprocess.run(["docker", "exec", str(shell.container_id), "pkill", "-KILL", "-x", "bash"],
                       check=False)
        shell.leave_repo("demo")
        assert shell.run("echo hi\n", timeout=20).shell_exited


def test_a_clone_of_the_same_project_under_another_owner(base_image: str, tmp_path) -> None:
    repo = dataclasses.replace(_repo(tmp_path), also="org/demo")
    with ShellSession(base_image, checkout=repo, start_in_repo=False) as shell:
        # Two repos at "GitHub": org/demo and org/other.
        assert shell.run("git init -q --bare -b main up/demo.git; git clone -q up/demo.git w 2>&1; cd w\n"
                         "echo theirs > theirs.txt; git add .; git -c user.name=t -c user.email=t@x.invalid "
                         "commit -qm x; git push -q origin HEAD:main; cd ..; cp -r up/demo.git up/other.git\n"
                         "git config --global url.file://$HOME/up/.insteadOf https://github.com/org/\n").ok
        r = shell.run("git clone https://github.com/org/demo.git\ncat demo/uncommitted.txt\n")
        assert r.ok and r.output == "Cloning into 'demo'...\nwip\n"
        r = shell.run("git clone -q https://github.com/org/other\ncat other/theirs.txt\n")
        assert r.output == "theirs\n"


@pytest.mark.parametrize(("option", "there"), [
    ("", ""), ("--recursive", "ab"), ("--recurse-submodules", "ab"), ("--recurse-submodules=sub/a", "a"),
])
def test_a_clone_gets_the_submodules_it_asks_for(base_image: str, tmp_path, option: str, there: str) -> None:
    repo = tmp_path / "demo"

    def git(folder, *args: str) -> None:
        subprocess.run(["git", "-c", "protocol.file.allow=always", "-c", "user.name=t", "-c",
                        "user.email=t@example.invalid", "-C", str(folder), *args], check=True,
                       capture_output=True)
    _repo(tmp_path)
    for name in "ab":
        (lib := tmp_path / f"lib-{name}").mkdir()
        git(lib, "init", "-q")
        (lib / "file").write_text(name)
        git(lib, "add", ".")
        git(lib, "commit", "-qm", "x")
        git(repo, "submodule", "add", "-q", str(lib), f"sub/{name}")
        subprocess.run(["cp", "-r", str(lib), str(repo / f"lib-{name}")], check=True)
        git(repo, "config", "-f", ".gitmodules", f"submodule.sub/{name}.url", f"/tmp/lib-{name}")
        git(repo, "submodule", "--quiet", "deinit", "-f", f"sub/{name}")
        subprocess.run(["rm", "-rf", str(repo / ".git" / "modules")], check=True)
    git(repo, "add", ".gitmodules", "sub")
    git(repo, "commit", "-qm", "submodules")
    from unrot.checkout import from_local
    with ShellSession(base_image, checkout=from_local(repo), start_in_repo=False) as shell:
        r = shell.run("git config --global protocol.file.allow always\ncp -r /opt/unrot/repo/lib-* /tmp\n"
                      f"git clone {option} https://github.com/example/demo x\ncat x/sub/*/file || true\n",
                      timeout=60)
    assert r.ok, r.output
    assert r.output.endswith(f"\n{there}") if there else "No such file" in r.output, r.output


def test_an_image_whose_home_is_the_root_is_refused(base_image: str, tmp_path) -> None:
    import secrets
    tag = f"unrot-test-home-{secrets.token_hex(4)}"
    (tmp_path / "Dockerfile").write_text(f"FROM {base_image}\nENV HOME=/\n")
    subprocess.run(["docker", "build", "-q", "-t", tag, str(tmp_path)], check=True, capture_output=True)
    try:
        with pytest.raises(SessionError, match="without a home directory"), ShellSession(tag):
            pass
    finally:
        subprocess.run(["docker", "rmi", "-f", tag], capture_output=True, check=False)


def test_a_server_after_a_heredoc(shell: ShellSession) -> None:
    r = shell.run_server("cat > app.py <<'EOF'\nimport http.server as h\n"
                         "h.HTTPServer(('', 8124), h.SimpleHTTPRequestHandler).serve_forever()\nEOF\n"
                         "python3 app.py\n", 4, timeout=60)
    assert r.ok and r.port == 8124, r
    assert shell.run("curl -s localhost:8124/app.py | head -1\n").output == "import http.server as h\n"


def test_a_project_of_the_readers_own(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        shell.leave_project()
        assert shell.run("pwd\n").output == "/home/ubuntu/demo\n"
        shell.enter_project()
        r = shell.run("pwd\npython -c 'import tomllib; tomllib.load(open(\"pyproject.toml\", \"rb\"))'\n"
                      "echo '# mine' >> pyproject.toml\nmkdir sub\ncd sub\n")
        assert r.ok and r.output == "/home/ubuntu/my-project\n", r.output
        shell.leave_project()
        assert shell.run("pwd\n").output == "/home/ubuntu/demo\n"
        shell.enter_project()
        assert "# mine" in shell.run("cat pyproject.toml\n").output
        shell.enter_project()  # where a README's own `uv init` left the shell
        assert shell.run("mkdir /tmp/x; cd /tmp/x; touch pyproject.toml\n").ok
        shell.enter_project()
        assert shell.run("pwd\n").output == "/tmp/x\n"


def test_an_empty_folder_for_the_readers_project(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        shell.make_project(False)
        assert shell.run("pwd; cd ~/my-project; ls -A\n").output == "/home/ubuntu/demo\n.git\n"
        shell.leave_project_for(["gone"], False)
        assert shell.run("echo x >a; pwd\n").output == "/home/ubuntu/my-project\n"
        shell.make_project(True)
        assert shell.run("ls -A; grep name pyproject.toml\n").output == (
            '.git\na\npyproject.toml\nname = "my-project"\n')
        shell.leave_project_for([], True)
        assert shell.run("pwd\n").output == "/home/ubuntu/demo\n"


def test_a_project_of_the_readers_own_for_other_tools(base_image: str, tmp_path) -> None:
    repo = _repo(tmp_path)
    for tool, file in ("go", "go.mod"), ("cargo", "Cargo.toml"), ("npm", "package.json"):
        with ShellSession(base_image, checkout=repo) as shell:
            shell.enter_project_of(tool)  # npm works in a folder without a project
            here = shell.run("pwd\n").output
            assert here == f"/home/ubuntu/{'demo' if tool == 'npm' else 'my-project'}\n"
            shell.run(f"mkdir -p ~/demo/sub; cd ~/demo; touch {file}\n")
            shell.enter_project_of(tool)
            made = shell.run(f"pwd; test -s {file} && echo made\n").output
            assert made == "/home/ubuntu/my-project\nmade\n"
            for uses, needs, there in (["gone", file], [file], True), ([file], ["sub"], False), (
                    [file], [], True), (["sub"], [], False), ([file], [], True), ([], [], False):
                shell.pick_project(uses, needs)
                at = f"/home/ubuntu/{'my-project' if there else 'demo'}\n"
                assert shell.run("pwd\n").output == at, (uses, needs)
            assert shell.run("mkdir /tmp/x; cd /tmp/x\n").ok
            shell.pick_project([file], [])  # the README's own folder
            shell.enter_project_of(tool)
            assert shell.run("pwd\n").output == "/tmp/x\n"


def test_the_readmes_main_file_takes_the_place_of_a_new_projects(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        shell.enter_project_of("cargo")
        shell.write_files([ShownFile("src/main.rs", "fn main() {}\n", 1)])
        assert shell.run("pwd; cat src/main.rs\n").output == "/home/ubuntu/my-project\nfn main() {}\n"


def test_a_program_that_the_readme_built(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        shell.run("git init -q .; mkdir bin; for f in bin/made ours; do printf '#!/bin/sh\\necho hi\\n' >$f; "
                  "chmod +x $f; done; git add -f ours\n")
        assert shell.reach("made") and shell.run("cd /tmp; made\n").output == "hi\n"
        shell.run("cd ~/demo\n")
        assert not shell.reach("ours") and not shell.reach("gone") and not shell.reach("x;y")
        shell.run("cp bin/made bin/ls; cp bin/made bin/gone2; sudo ln -s /nope /usr/local/bin/gone2\n")
        assert not shell.reach("ls") and not shell.reach("gone2")  # something has that name
        # The README's own install step finds nothing in its way, and the program after it.
        r = shell.run("cd bin\nsudo ln -s $PWD/made /usr/local/bin/made\nsudo rm /usr/local/bin/made\n"
                      "sudo cp made /usr/local/bin/\nmade\nmv made was\nmade\n")
        assert r.output == "hi\nhi\n", r.output
        shell.run("mkdir -p ~/demo/data ~/new/sub; cp was ~/demo/tool; cp was ~/new/other; cd ~/demo/data\n")
        assert shell.reach("tool") and shell.run("tool\n").output == "hi\n"  # of the folder above
        assert not shell.reach("ours")
        shell.run("cd ~/new/sub\n")
        assert shell.reach("other") and shell.run("PATH=/usr/bin:/bin\ncd /\n").ok
        assert shell.reach("tool") and shell.run("tool; type -t other\n").output == "hi\nfile\n"
    (tmp_path / "own").mkdir()
    repo = _repo(tmp_path / "own")
    (repo.path / "ours").write_text("#!/bin/sh\n")
    (repo.path / "ours").chmod(0o755)
    with ShellSession(base_image, checkout=repo) as shell:  # a copy without git
        shell.run("rm -rf .git; cp ours made\n")
        assert shell.reach("made") and not shell.reach("ours")


@pytest.fixture
def quick(monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner.HOLDS", 1.0)
    monkeypatch.setattr("unrot.runner._POLL", 0.5)


def test_a_web_server_nobody_saw_coming_keeps_its_terminal(shell: ShellSession, quick: None) -> None:
    serve = "import http.server as http; http.test(http.SimpleHTTPRequestHandler, port=8143)"
    r = shell.run(f"mkdir 'a b' && cd 'a b'\nexport FOO=1\n\npython3 -c '{serve}'\n", timeout=60)
    assert (r.ok, r.port, r.kept_terminal, r.lines_left) == (True, 8143, True, False), r
    # The next block is in the same place, and can use it.
    r = shell.run("echo $FOO ${PWD##*/}\ncurl -sf localhost:8143 >/dev/null\nls /nope\n")
    assert (r.output.splitlines()[0], r.failed_line) == ("1 a b", 3), r
    # One that more commands come after, and one that takes the shell's place.
    r = shell.run("(exec python3 -m http.server 8144); true\necho next\n", timeout=60)
    assert (r.ok, r.exit_code, r.port, r.lines_left, r.timed_out) == (False, None, 8144, True, False), r
    assert shell.run("exec python3 -m http.server 8145\n", timeout=60).kept_terminal
    assert shell.run("echo $FOO\n").output == "1\n"


def test_a_server_that_prints_a_lot_is_still_read(shell: ShellSession, quick: None) -> None:
    # More than a pipe holds, after it got the terminal to itself: it would hang.
    script = ("cat > loud.py <<'E'\nimport http.server as h\nclass Loud(h.BaseHTTPRequestHandler):\n"
              "    def do_GET(self):\n        print('x' * 30000, flush=True)\n"
              "        self.send_response(200)\n        self.end_headers()\n"
              "h.ThreadingHTTPServer(('', 8147), Loud).serve_forever()\nE\n")
    assert shell.run(script).ok
    assert shell.run("python3 loud.py\n", timeout=60).kept_terminal
    r = shell.run("for i in {1..100}; do curl -sf -m 5 localhost:8147 || exit 1; done; echo all\n",
                  timeout=60)
    assert r.ok and r.output == "all\n", r


def test_an_open_port_alone_is_no_web_server(shell: ShellSession, quick: None) -> None:
    r = shell.run("python3 -c 'import socket, time; s = socket.create_server((\"\", 8146)); time.sleep(4)'\n",
                  timeout=60)
    assert r.ok and not r.kept_terminal, r


def test_after_a_job_with_a_page_of_its_own(shell: ShellSession, quick: None) -> None:
    job = "while sleep 0.2; do echo at work; done & exec python3 -m http.server 8146"
    assert shell.run(f"echo '{job}' >job.sh\n").ok
    r = shell.run("bash job.sh\n", timeout=6)
    assert (r.ok, r.port, r.timed_out, r.went_on) == (False, 8146, True, True), r
    # It is stopped, and the next block runs.
    assert shell.run("curl -s localhost:8146\n").exit_code == 7


def test_enter_is_pressed_for_a_command_that_asks(shell: ShellSession) -> None:
    ask = "python3 -c 'print(\"hello\", input(\"Name? \") or \"you\")'"
    script = f"export A=1\n{ask}\necho $A done\nls /nope\n"
    r = shell.run(script)
    assert (r.failed_line, "EOF when reading" in r.output) == (2, True), r
    done = shell.answer(script, 2)
    assert done is not None and done.answered and done.failed_line == 4, done
    assert "hello you" in done.output and "1 done" in done.output
    done = shell.answer("bash -c 'read -p \"Sure? [y/N] \" x </dev/tty; [[ $x ]] || echo Cancelled'\n", 1)
    assert done is None
    assert shell.answer("cd /tmp && ls\n", 1) is None
    assert shell.answer("ls /nope\n", 1) is None


# -- the audit of the runner ---------------------------------------------------------

_SERVE = "import http.server as h; h.HTTPServer((\"\", {}), h.SimpleHTTPRequestHandler).serve_forever()"


def test_a_port_of_an_earlier_block_is_not_this_ones(shell: ShellSession, quick: None) -> None:
    late = f"import time; time.sleep(4); {_SERVE}"
    assert shell.run(f"python3 -c '{late.format(8150)}' >/dev/null 2>&1 &\n").ok
    r = shell.run("sleep 8; echo it failed; false\n", timeout=60)
    assert (r.exit_code, r.kept_terminal) == (1, False), r
    # Nor when the plan knows the server.
    assert shell.run(f"python3 -c '{late.format(8151)}' >/dev/null 2>&1 &\n").ok
    r = shell.run_server("python3 -c 'import time; time.sleep(7); 1/0'\n", 0, timeout=60)
    assert (r.exit_code, r.server_error) == (1, "exited with 1 before listening"), r
    # The kept terminal's server opens another port.
    second = "h.HTTPServer((\"\", 8153), h.SimpleHTTPRequestHandler).serve_forever()"
    both = f"import threading; threading.Timer(6, lambda: {second}).start(); {_SERVE}"
    assert shell.run(f"python3 -c '{both.format(8152)}'\n", timeout=60).kept_terminal
    r = shell.run("sleep 9; false\n", timeout=60)
    assert (r.exit_code, r.kept_terminal) == (1, False), r


def test_a_server_run_by_an_earlier_daemon_counts(shell: ShellSession) -> None:
    # Like Gradle's: the daemon isn't the shell's job, and starts the server.
    daemon = "until [ -e /tmp/go ]; do sleep 0.1; done; exec python3 -m http.server 8154"
    assert shell.run(f"(setsid bash -c '{daemon}' >/dev/null 2>&1 &)\n").ok
    r = shell.run_server("touch /tmp/go; sleep 100\n", 0, timeout=30)
    assert r.ok and r.port == 8154, r


def test_a_job_that_goes_on_talking_is_no_server(shell: ShellSession, monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner.HOLDS", 4.0)
    monkeypatch.setattr("unrot.runner._POLL", 0.5)
    r = shell.run("cat > job.py <<'E'\nimport http.server as h, threading, time\n"
                  "s = h.HTTPServer(('', 8155), h.SimpleHTTPRequestHandler)\n"
                  "threading.Thread(target=s.serve_forever, daemon=True).start()\n"
                  "for i in range(5):\n    print('epoch', i, flush=True); time.sleep(2)\n"
                  "raise SystemExit('diverged')\nE\npython3 job.py\n", timeout=60)
    assert (r.exit_code, r.kept_terminal) == (1, False) and "diverged" in r.output, r


def test_commands_after_a_server_on_its_line(shell: ShellSession, quick: None) -> None:
    r = shell.run(f"python3 -c '{_SERVE.format(8156)}'; echo after\n", timeout=60)
    assert (r.ok, r.kept_terminal, r.lines_left) == (False, True, True), r
    r = shell.run(f"export FOO=1 && cd /tmp && python3 -c '{_SERVE.format(8157)}'\n", timeout=60)
    assert (r.ok, r.kept_terminal, r.lines_left) == (True, True, False), r
    assert shell.run("echo $FOO $PWD\n").output == "1 /tmp\n"


def test_an_error_before_a_server_counts(base_image: str, quick: None) -> None:
    with ShellSession(base_image) as shell:
        r = shell.run(f"cd nope && ls\npython3 -c '{_SERVE.format(8158)}'\n", timeout=60)
        assert (r.ok, r.exit_code, r.failed_line, r.kept_terminal) == (False, 1, 1, True), r
        assert shell.run("echo next\n").output == "next\n"
        r = shell.run("cd nope && ls\npython3 -c 'import socket, time; "
                      "s = socket.create_server((\"\", 8159)); time.sleep(60)'\n", timeout=5)
        assert (r.timed_out, r.port, r.failed_line) == (True, None, 1), r


def test_any_of_the_new_ports_may_be_the_web_servers(shell: ShellSession, quick: None) -> None:
    both = f"import socket; s = socket.create_server((\"\", 5678)); {_SERVE.format(8160)}"
    r = shell.run(f"python3 -c '{both}'\n", timeout=60)
    assert r.ok and r.port == 8160, r


def test_the_new_terminal_has_the_environment(shell: ShellSession, quick: None) -> None:
    # Where the server's own can't be read, or is the one bash began with.
    assert shell.run(f"export FOO='a b'\nsudo python3 -c '{_SERVE.format(8161)}'\n", timeout=60).kept_terminal
    r = shell.run(f"export BAR=2\n(python3 -c '{_SERVE.format(8162)}'; echo x)\n", timeout=60)
    assert r.kept_terminal, r
    assert shell.run("echo $FOO $BAR ${PATH:+path}\n").output == "a b 2 path\n"


def test_an_answered_command_fails_as_in_a_block(shell: ShellSession) -> None:
    assert shell.run("cat > /tmp/bad.py <<'E'\ninput('Go on? ')\nraise SystemExit('no registry')\nE\n"
                     "echo 'input(\"Go on? \")' > /tmp/ask.py\n").ok
    assert shell.answer("python3 /tmp/bad.py; echo finished\n", 1) is None
    assert shell.answer("for i in 1 2; do python3 /tmp/bad.py; done; echo z\n", 1) is None
    assert shell.answer("python3 /tmp/ask.py; cd /nope && ls; echo z\n", 1) is None
    done = shell.answer("for i in 1 2; do python3 /tmp/ask.py $i $UID; done\n", 1)
    assert done is not None and done.ok, done


def test_all_that_an_answered_command_prints_counts(shell: ShellSession) -> None:
    # Of 280 KB, the end is what is kept.
    assert shell.answer("nope | cat; seq 50000\n", 1) is None
    ask = "read -p 'Go on? ' x; seq 50000\n"
    done = shell.answer(ask, 1, asked=["Go on? "])
    assert done is not None and done.ok and "Go on?" not in done.output, done
    assert shell.answer(ask, 1, asked=["Your name? "]) is None


def test_a_command_that_needs_more_than_the_environment_is_not_answered(shell: ShellSession) -> None:
    assert shell.run("DIR=x\nexport OUT=y\nask() { python3 -c 'input()'; }\nalias q=ls\n").ok
    ask = "python3 -c 'input()'"
    assert shell.answer(f"{ask} $OUT\n", 1) is not None
    for command in (f"{ask} $DIR", f"{ask} \"${{DIR}}\"", "ask", f"q; {ask}", f"name=$({ask})"):
        assert shell.answer(f"{command}\n", 1) is None, command


def test_a_command_given_up_is_stopped(shell: ShellSession) -> None:
    assert shell.answer("sleep 4331; echo\n", 1, timeout=3) is None
    r = shell.run("ps -eo args | grep '[s]leep 4331' || echo none\n")
    assert r.output == "none\n", r


def test_a_download_that_a_shell_was_to_run(shell: ShellSession) -> None:
    dead = "curl -fsSL http://127.0.0.1:9/i.sh"
    for command in (f'bash -c "$({dead})"', f"bash <({dead})", f"{dead} | python3 -", f"{dead} | sh"):
        r = shell.run(f"echo first\n{command}\n")
        assert (r.ok, r.failed_line) == (False, 2), (command, r)
    r = shell.run("echo 'echo hi' >/tmp/i.sh\nbash -c \"$(curl -fsSL file:///tmp/i.sh)\"\n")
    assert r.ok and r.output == "hi\n", r
    assert shell.run(f'bash -c "$({dead})" || true\n').ok


def test_without_the_folder_for_logs(shell: ShellSession) -> None:
    assert shell.run("rm -rf /tmp/unrot-bg\n").ok
    r = shell.run("echo hello\n")
    assert r.ok and r.output == "hello\n", r
    assert shell.run("rm -rf /tmp/unrot-bg\n").ok
    assert shell.run_server("python3 -m http.server 8163\n", 0, timeout=30).ok


def test_the_memory_an_answered_command_ran_out_of(base_image: str) -> None:
    with ShellSession(base_image, limits=Limits(memory="300m")) as shell:
        assert shell.answer("python3 -c 'input(); b = [bytearray(10**7) for _ in range(100)]'\n", 1) is None
        r = shell.run("ls /nope\n")
        assert not r.ok and not r.out_of_memory, r


def test_unrots_own_additions_stay_out_of_syntax_errors(shell: ShellSession) -> None:
    r = shell.run("echo a\nmytool <your key>\n")
    assert r.exit_code == 2 and "mytool <your key>" in r.output and "builtin" not in r.output, r
    r = shell.run("cd /tmp && mytool <your key>\n")
    assert r.exit_code == 2 and "`cd /tmp && mytool <your key>'" in r.output, r


def test_the_last_line_can_use_the_one_before(shell: ShellSession) -> None:
    assert shell.run("mkdir made\ncd $_\n").ok
    assert shell.run("mkdir made && cd $_\n").ok


def test_the_users_name_is_set(shell: ShellSession) -> None:
    assert shell.run("[ \"$USER\" = \"$(id -un)\" ]\n[ \"$LOGNAME\" = \"$USER\" ]\n").ok


def test_conda_is_answered_with_its_hook_loaded(shell: ShellSession) -> None:
    assert shell.run("mkdir ~/bin && printf '#!/bin/sh\\nread -r a </dev/tty && echo made' >~/bin/conda\n"
                     "chmod +x ~/bin/conda && export PATH=~/bin:$PATH\n"
                     "conda() { command conda \"$@\"; }\n").ok
    done = shell.answer("conda create -n x --shell $SHELL\n", 1)
    assert done is not None, done
    assert "made" in done.output, done


def test_a_new_terminal_with_a_locale_that_is_not_there(shell: ShellSession, quick: None) -> None:
    assert shell.run("export LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8\n").ok
    assert shell.run(f"python3 -c '{_SERVE.format(8166)}'\n", timeout=60).kept_terminal
    r = shell.run("sleep 60\n", timeout=2)
    assert r.timed_out and r.went_on, r
    r = shell.run("echo $LANG\n")
    assert r.ok and r.output == "en_US.UTF-8\n", r


def test_exported_functions_are_in_the_new_terminal(shell: ShellSession, quick: None) -> None:
    assert shell.run("greet() { echo hi; }\nexport -f greet\n").ok
    assert shell.run(f"python3 -c '{_SERVE.format(8164)}'\n", timeout=60).kept_terminal
    assert shell.run("bash -c greet\n").output == "hi\n"


def test_a_server_whose_environment_cannot_be_read(shell: ShellSession, quick: None) -> None:
    r = shell.run(f"sudo python3 -c '{_SERVE.format(8165)}'\necho never\n", timeout=20)
    assert (r.timed_out, r.port) == (True, 8165), r


# A `pip` that only takes its time.
SLOW_PIP = ("mkdir -p ~/.local/bin && export PATH=~/.local/bin:$PATH\n"
            "printf '#!/usr/bin/env python3\\nimport sys, time\\ntime.sleep(float(sys.argv[2]))\\n' "
            "> ~/.local/bin/pip\nchmod +x ~/.local/bin/pip\n")


def test_a_block_that_still_installs_gets_more_time(shell: ShellSession, monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner.LOOK_AGAIN", 0.5)
    assert shell.run(SLOW_PIP).ok
    r = shell.run("pip install 6\necho installed\nsleep 1\n", timeout=3, install_timeout=60)
    assert r.ok and r.output == "installed\n" and r.duration > 6, r
    # What comes after the install has the usual time, not all that is left.
    # It counts from the last look that saw the install, so maybe a bit before its end.
    r = shell.run("pip install 5\necho installed\nsleep 100\n", timeout=3, install_timeout=60)
    assert r.timed_out and r.output == "installed\n" and 5 < r.duration < 20, r


@pytest.mark.parametrize("script, install_timeout, least, most", [
    ("pip install 100\n", None, 2, 6),  # the user's own limit
    ("pip install 100\n", 6, 6, 12),  # never longer than the README has
    ("pip download 100\n", 60, 2, 10),  # nothing is installed
    ("sleep 100  # pip install 100\n", 60, 2, 10),
])
def test_a_block_that_installs_for_too_long_is_stopped(
        shell: ShellSession, monkeypatch, script, install_timeout, least, most) -> None:
    monkeypatch.setattr("unrot.runner.LOOK_AGAIN", 0.5)
    assert shell.run(SLOW_PIP).ok
    r = shell.run(script, timeout=2, install_timeout=install_timeout)
    assert r.timed_out and least <= r.duration < most, r


def test_an_earlier_blocks_install_gives_no_more_time(shell: ShellSession) -> None:
    assert shell.run(SLOW_PIP + "pip install 100 >/dev/null 2>&1 &\n").ok
    r = shell.run("sleep 100\n", timeout=2, install_timeout=60)
    assert r.timed_out and r.duration < 10, r


@pytest.mark.parametrize("guessed", [False, True])
def test_a_server_that_installs_first_gets_more_time(shell: ShellSession, monkeypatch, guessed) -> None:
    monkeypatch.setattr("unrot.runner.LOOK_AGAIN", 0.5)
    assert shell.run(SLOW_PIP).ok
    # In the lines before it, and in the command itself.
    r = shell.run_server("pip install 5\nsh -c 'pip install 5; python3 -m http.server 8171'\n", 1,
                         timeout=3, install_timeout=60, guessed=guessed)
    assert r.ok and r.port == 8171 and r.duration > 10, r


def test_a_server_that_never_listens_after_its_install(shell: ShellSession, monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner.LOOK_AGAIN", 0.5)
    assert shell.run(SLOW_PIP).ok
    r = shell.run_server("sh -c 'pip install 4; sleep 100'\n", 0, timeout=30, wait=2, install_timeout=60)
    assert r.server_error and r.server_error.startswith("never listened on a port within "), r
    assert 5 <= float(r.server_error.split()[-1][:-1]) < 12, r


def _shown(name: str, text: str, guessed: bool = False) -> ShownFile:
    return ShownFile(name, text, 1, guessed)


def test_files_the_readme_shows(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        text = "print('it''s $HOME `x` \\\\')\n"
        shell.write_files([_shown("main.py", text)], outside=True)
        r = shell.run("pwd\ncat main.py\n")
        assert r.output == f"/home/ubuntu/my-files\n{text}"
        shell.write_files([_shown("main.py", "2\n")], outside=True)  # its next version
        assert shell.run("cat main.py\necho mine > main.py; echo > out.txt\n").output == "2\n"
        # A command changed it since: a reader doesn't write the same version again.
        shell.write_files([_shown("main.py", "2\n")], outside=True)
        assert shell.run("cat main.py\n").output == "mine\n"
        shell.write_files([_shown("main.py", "3\n", guessed=True)], outside=True)
        assert shell.run("cat main.py\n").output == "mine\n"
        shell.write_files([_shown("main.py", "4\n")], outside=True)
        assert shell.run("cat main.py\n").output == "4\n"
        shell.leave_files(["other.txt"], False)  # the repo hasn't got it either
        shell.leave_files(["out.txt", "main.py"], False)
        assert shell.run("pwd\n").output == "/home/ubuntu/my-files\n"
        shell.leave_files(["hello.txt"], False)
        assert shell.run("pwd\n").output == "/home/ubuntu/demo\n"


def test_lines_for_a_dotenv_file(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        shell.write_files([_shown(".env", "A=1\n")], outside=True)  # beside what reads it
        assert shell.run("pwd\ncat .env\nprintf B=2 > .env\n").output == "/home/ubuntu/demo\nA=1\n"
        shell.write_files([_shown(".env", "A=3\n"), _shown(".env", "C=4\n")])
        assert shell.run("grep . .env\n").output == "B=2\nA=3\nC=4\n"


@pytest.mark.network
def test_a_go_program_gets_a_module(base_image: str, tmp_path) -> None:
    program = 'package main\n\nimport "rsc.io/quote/v3"\n\nfunc main() { println(quote.HelloV3()) }\n'
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        shell.write_files([_shown("main.go", program)], outside=True)
        r = shell.run("go run . && grep -c rsc.io/quote go.mod\n")
        assert r.ok and "Ahoy, world!" in r.output, r


def test_a_script_for_node_finds_what_the_readme_installed(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        shell.write_files([_shown("a.py", "1\n")], outside=True)
        assert shell.run("ls\ncd ~/demo\nmkdir -p node_modules/x\n").output == "a.py\n"
        shell.write_files([_shown("a.mjs", "1\n")], outside=True)
        assert shell.run("pwd\nls node_modules\ncd ~/demo\n").output == "/home/ubuntu/my-files\nx\n"
        shell.write_files([_shown("b.js", "1\n")], outside=True)  # once is enough
        assert shell.run("ls -x\nls node_modules\n").output.split() == [
            "a.mjs", "a.py", "b.js", "node_modules", "x"]


def test_the_commands_that_are_not_there(base_image: str) -> None:
    with ShellSession(base_image) as shell:
        assert shell.run("f() { :; }\n").ok
        assert shell.lacks(["ls", "nope", "f", "a b", "$(x)"]) == {"nope", "a b", "$(x)"}
        assert shell.lacks([]) == set()
        assert shell.run("exit\n").shell_exited and shell.lacks(["nope"]) == set()


def test_files_beside_those_of_the_repo(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path)) as shell:
        # The block needs something that is in the repo.
        shell.write_files([_shown("c.yaml", "4\n"), _shown("hello.txt", "5\n")], outside=True,
                          needs=["c.yaml", "hello.txt"])
        assert shell.run("pwd\ncat c.yaml\n").output == "/home/ubuntu/my-files\n4\n"
        shell.leave_files([], True)
        shell.write_files([_shown("c.yaml", "4\n"), _shown("new.txt", "5\n")], outside=True,
                          needs=["hello.txt"])
        assert shell.run("pwd\ncat c.yaml new.txt\n").output == "/home/ubuntu/demo\n4\n5\n"
        shell.write_files([_shown("hello.txt", "mine\n")])  # never over the repo's own
        assert shell.run("grep -c mine hello.txt\nrm -rf /tmp/* 2>/dev/null\n").output == "0\n"
        shell.write_files([_shown("late.txt", "6\n")])
        assert shell.run("cat late.txt\n").output == "6\n"


def test_an_earlier_server_can_be_stopped(shell: ShellSession) -> None:
    for port in (8123, 8124):
        assert shell.run_server(f"python3 -m http.server {port}\n", 0).port == port
    assert not shell.stop_server_on("Address already in use: 81230")
    assert not shell.stop_server_on("Address already in use")  # which one?
    assert shell.stop_server_on("Address already in use: ('', 8123)")
    assert not shell.stop_server_on("Address already in use: ('', 8123)")
    r = shell.run("curl -s -o /dev/null localhost:8124 && echo up\ncurl -s localhost:8123 || echo down\n")
    assert r.output == "up\ndown\n"
    assert shell.run_server("python3 -m http.server 8123\n", 0).port == 8123


def test_a_server_in_a_terminal_of_its_own_can_be_stopped(shell: ShellSession, quick: None) -> None:
    assert shell.run_server("python3 -m http.server 8161\n", 0).port == 8161
    assert shell.run("(python3 -m http.server 8162); true\n", timeout=60).kept_terminal
    assert shell.stop_server_on("[Errno 98] Address already in use: 8162")
    assert not shell.stop_server_on("listen tcp :8163: bind: address already in use")
    r = shell.run("curl -s -o /dev/null localhost:8161 && echo up\ncurl -s localhost:8162 || echo down\n")
    assert r.output == "up\ndown\n"
    assert shell.run("python3 -m http.server 8162\n", timeout=60).kept_terminal
    assert shell.stop_server_on("[Errno 98] Address already in use") is False  # two again
    assert shell.stop_server_on("port 8161 is in use") and shell.stop_server_on("Address already in use")


def test_stopping_a_server_leaves_what_runs_beside_it(shell: ShellSession, quick: None) -> None:
    r = shell.run("(python3 -m http.server 8171) &\nsleep 1\n"
                  "(python3 -m http.server 8172); true\n", timeout=60)
    assert r.kept_terminal
    assert shell.stop_server_on("Address already in use: ('', 8172)")
    r = shell.run("curl -s -o /dev/null localhost:8171 && echo up\ncurl -s localhost:8172 || echo down\n")
    assert r.output == "up\ndown\n"


def test_a_loop_that_never_ends_leaves_a_shell_for_the_next(shell: ShellSession) -> None:
    for loop in ("sleep 0.3", "date; sleep 1", ":") * 2:
        r = shell.run(f"export A=1\nwhile true; do {loop}; done\n", timeout=2.6)
        assert (r.timed_out, r.went_on) == (True, True), (loop, r)
        assert shell.run("echo here\n").output == "here\n"


def test_a_loop_whose_command_has_just_ended_leaves_a_shell(shell: ShellSession) -> None:
    for i in range(8):
        r = shell.run(f"export A={i}\nwhile true; do date; done\n", timeout=1.5)
        assert (r.timed_out, r.went_on) == (True, True), (i, r)
        assert shell.run("echo $A\n").output == f"{i}\n"
    # What the loop itself has exported counts, if its command can tell.
    assert shell.run("while true; do export A=new; sleep 984; done\n", timeout=2).went_on
    assert shell.run("echo $A\n").output == "new\n"


def test_where_a_block_is_that_does_not_end(shell: ShellSession, quick: None) -> None:
    r = shell.run("export A=1\nset -x\nfor i in 1 2; do\n  :\ndone\necho \\\n  a; sleep 988\necho no\n",
                  timeout=3)
    assert (r.timed_out, r.went_on, r.at_line, r.full_screen) == (True, True, 6, False), r
    assert "unrot" not in r.output and shell.run("echo $A\n").output == "1\n"
    r = shell.run("echo a\n(python3 -m http.server 8181); true\necho b\n", timeout=60)
    assert (r.lines_left, r.at_line) == (True, 2), r
    # Not in a file that the block writes, nor in what bash says of a mistake.
    assert shell.run("cat > x <<EOF\necho a\nEOF\ncat x\n").output == "echo a\n"
    r = shell.run("echo a\necho )\n")
    assert r.failed_line == 2 and "builtin" not in r.output, r


def test_a_full_screen_program_does_not_wait_for_its_time_to_be_up(shell: ShellSession, quick: None) -> None:
    r = shell.run("export A=1\nprintf '\\e[?1049h'; sleep 989\n", timeout=60)
    assert (r.timed_out, r.went_on, r.full_screen, r.at_line) == (True, True, True, 2) and r.duration < 30, r
    assert shell.run("echo $A\n").output == "1\n"
    # One that is over gave the terminal back.
    r = shell.run("printf '\\e[?1049h'; sleep 0.5; printf '\\e[?1049l'\nsleep 3; echo z\n", timeout=60)
    assert r.ok and not r.full_screen, r
    # Nor is one that still works on something, and says so.
    r = shell.run("printf '\\e[?1049h'; for i in {1..9}; do echo $i; sleep .7; done; echo > x\n", timeout=60)
    assert r.ok and r.duration > 5, r


def test_a_guessed_server_that_never_listens_has_a_line_too(shell: ShellSession) -> None:
    r = shell.run_server("echo a\nsleep 986\n", 1, timeout=4, guessed=True)
    assert (r.timed_out, r.went_on, r.at_line) == (True, True, 2), r


def test_a_block_that_never_ends_leaves_a_shell_for_the_next(shell: ShellSession) -> None:
    assert shell.run("export A=1; cd /tmp; sleep 987 &\n").ok
    r = shell.run("export B=2\npython3 -c 'while True: pass'\ntouch /tmp/after\n", timeout=3)
    assert (r.timed_out, r.went_on, r.exit_code) == (True, True, None), r
    r = shell.run("echo $A $B $PWD\npgrep -xf 'sleep 987' >/dev/null && echo there\n"
                  "ps -eo stat,args | grep 'while [T]rue' | grep -v '^Z'\nls /tmp/after 2>&1; :\n")
    lines = r.output.splitlines()
    assert lines[:2] == ["1 2 /tmp", "there"] and "while" not in r.output, r
    # What an earlier block's job prints still has somewhere to go.
    assert shell.run("while sleep 0.2; do echo tick; date +%s > /tmp/new; mv /tmp/new /tmp/tick; done &\n").ok
    assert shell.run("sleep 985\n", timeout=2).went_on
    assert shell.run("sleep 12; (( $(date +%s) - $(cat /tmp/tick) < 5 ))\n").ok
    # The same for a command that was taken for a server.
    r = shell.run_server("export C=3\nsleep 986\n", 1, timeout=3, guessed=True)
    assert (r.timed_out, r.went_on) == (True, True), r
    assert shell.run("echo $A $C; ! pgrep -xf 'sleep 986'\n").output == "1 3\n"


@pytest.mark.parametrize(("theirs", "public", "hidden"), [
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled\n",
     f"{'a' * 40}\tHEAD\n", True),
    # Nothing comes from GitHub at all, or it answers for the repository now.
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled\n",
     "fatal: could not read Username for 'https://github.com': terminal prompts disabled\n", False),
    ("fatal: unable to access 'https://github.com/x/y/': The requested URL returned error: 429\n",
     f"{'a' * 40}\tHEAD\n", False),
    ("fatal: unable to access 'https://github.com/x/y/': Could not resolve host: github.com\n",
     "fatal: unable to access 'https://github.com/git/git/': Could not resolve host: github.com\n", False),
    (f"{'b' * 40}\tHEAD\n", f"{'a' * 40}\tHEAD\n", False),
])
def test_a_repository_that_github_hides(monkeypatch, theirs: str, public: str, hidden: bool) -> None:
    session = ShellSession("none")
    session.container_id = "none"
    monkeypatch.setattr(session, "_docker",
                        lambda *args, **_: public if args[-1].endswith("/git/git") else theirs)
    assert session.hides("https://github.com/x/y") is hidden
    assert session.shows("https://github.com/x/y") is ("\tHEAD" in theirs)


@pytest.mark.parametrize("told, lacks", [
    ("version 1.0\nextra gui\nneeds numpy>=2\n", True),
    ("version 1.0\nextra Foo\n", False),
    ("version 2.0\nextra gui\n", False),  # pip took an older one
    ("version 1.0\nneeds demo-foo>=1\n", False),  # comes with it now
    ("version 1.0\nneeds foobar>=1\n", True),
    ("version 1.0\nneeds foo>=1; python_version < '4'\n", False),
    ("version 1.0\nneeds foo>=1; extra == 'gui'\n", True),  # only with another one
    ("", False),
])
def test_an_extra_that_the_newest_release_lacks(monkeypatch, told: str, lacks: bool) -> None:
    session = ShellSession("none")
    session.container_id = "none"
    monkeypatch.setattr(session, "_docker", lambda *args, **_: told)
    assert session.lacks_extra("demo", "1.0", "foo") is lacks


@pytest.mark.parametrize("mine, told, newest", [
    ("1.0", "version 1.0\n", True), ("0.9", "version 1.0\n", False), ("1.0", "", False),
    (None, "version 1.0\n", False),
])
def test_the_newest_release(monkeypatch, mine: str | None, told: str, newest: bool) -> None:
    session = ShellSession("none")
    monkeypatch.setattr(session, "extras_of", lambda name: mine and Extras(mine, (), ()))
    monkeypatch.setattr(session, "_docker", lambda *args, **_: told)
    assert session.is_newest("demo") is newest


def test_git_knows_who_the_reader_is(shell: ShellSession) -> None:
    made = "git init -q x && cd x && touch a && git add a && git commit -qm a"
    assert shell.run(made + "\n").ok
    named = "git config --global user.name Me && git commit -q --allow-empty -m b && git log -1 --format=%an"
    assert shell.run(named + "\n").output.strip() == "Me"


def test_the_commands_of_an_installed_package(shell: ShellSession) -> None:
    assert shell.commands_of({"pip"}) and "pip3" in shell.commands_of({"no-such", "pip"})
    assert shell.commands_of(set()) == shell.commands_of({"no-such"}) == ()
    assert shell.packages_of({"no-such", "pip"}) == ("pip",)
    assert shell.run("echo still here\n").output == "still here\n"


def test_a_server_that_speaks_only_tls(shell: ShellSession, quick: None) -> None:
    r = shell.run(
        "openssl req -newkey rsa:2048 -nodes -x509 -keyout /tmp/k.pem -out /tmp/c.pem -subj /CN=x 2>&-\n"
        "python3 -c 'import http.server as h, ssl; "
        "s = h.HTTPServer((\"\", 8161), h.SimpleHTTPRequestHandler); "
        "c = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER); c.load_cert_chain(\"/tmp/c.pem\", \"/tmp/k.pem\"); "
        "s.socket = c.wrap_socket(s.socket, server_side=True); s.serve_forever()' 2>/dev/null\n", timeout=60)
    assert (r.ok, r.port, r.kept_terminal) == (True, 8161, True), r


@pytest.mark.parametrize("guessed", [True, False])
def test_a_game_that_draws_on_no_screen_is_stopped_soon(shell: ShellSession, quick: None, monkeypatch,
                                                        guessed: bool) -> None:
    monkeypatch.setattr("unrot.runner.DRAWS", 2.0)
    game = ("head -c 9999 /dev/zero > /tmp/libSDL2-2.0.so.0\n"
            "python3 -c 'import mmap, time; f = open(\"/tmp/libSDL2-2.0.so.0\", \"rb\"); "
            "m = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ); time.sleep(99)'\n")
    r = shell.run_server(game, 1, timeout=60, guessed=True) if guessed else shell.run(game, timeout=60)
    assert (r.timed_out, r.no_screen, r.went_on, r.at_line) == (True, True, True, 2) and r.duration < 30, r
    assert shell.run("echo on\n").output == "on\n"
    r = shell.run("sleep 8\n", timeout=60)  # it draws nothing
    assert r.ok and not r.no_screen
    # ffmpeg has it too, and may be at work on a film.
    work = game.replace("python3 -c", "PYTHONHOME=$home /tmp/ffmpeg -c").replace("sleep(99)", "sleep(8)")
    r = shell.run('cp "$(readlink -f "$(command -v python3)")" /tmp/ffmpeg\n'
                  "home=$(python3 -c 'import sys; print(sys.base_prefix)')\n" + work, timeout=60)
    assert r.ok and not r.no_screen, r


_PAGE = {"demo-1.0-cp312-cp312-manylinux_2_17_x86_64.whl": False,
         "demo-1.0-cp312-cp312-macosx_11_0_arm64.whl": False}


@pytest.mark.parametrize(("machine", "files", "need", "says"), [
    ("x86_64", _PAGE, "demo", ["here"]),
    ("aarch64", _PAGE, "demo", ["elsewhere", "Linux", "aarch64"]),
    ("aarch64", {**_PAGE, "demo-1.0.tar.gz": False}, "demo", ["here"]),  # pip would build it
    ("aarch64", {**_PAGE, "demo-1.0-py3-none-any.whl": False}, "demo", ["here"]),
    ("aarch64", _PAGE, "demo==9", []),  # there is no such release for anyone
    ("aarch64", {name: "a mistake" for name in _PAGE}, "demo", []),  # taken back
    ("x86_64", {"demo-1.0-cp27-cp27m-manylinux_2_17_x86_64.whl": False}, "demo", []),  # for another Python
    ("x86_64", {}, "demo", []),
    ("x86_64", 404, "demo", []),
    ("x86_64", 403, "demo", ["down"]), ("x86_64", 429, "demo", ["down"]), ("x86_64", 503, "demo", ["down"]),
])
def test_what_pypi_has_for_this_machine(shell: ShellSession, machine, files, need, says) -> None:
    # PyPI, as `python3 -c` finds it: a stand-in, so that any machine can be tried.
    page = files if isinstance(files, int) else {
        "files": [{"filename": name, "yanked": yanked} for name, yanked in files.items()]}
    stand_in = f"""
import io, json, platform, urllib.error, urllib.request
from pip._vendor.packaging import tags
stand_in = {page!r}
def urlopen(request, timeout):
    if isinstance(stand_in, int):
        raise urllib.error.HTTPError(request.full_url, stand_in, "", {{}}, None)
    return io.BytesIO(json.dumps(stand_in).encode())
urllib.request.urlopen = urlopen
platform.machine = lambda: {machine!r}
mine = [tags.Tag("cp312", "cp312", "manylinux_2_17_{machine}"), tags.Tag("py3", "none", "any")]
tags.sys_tags = lambda: iter(mine)
"""
    assert shell.container_id is not None
    ask = ["docker", "exec", shell.container_id, "python3", "-I", "-c", stand_in + _ASK_INDEX, need]
    told = subprocess.run(ask, capture_output=True, text=True, timeout=60, check=False)
    assert (told.stdout.split(), told.stderr) == (says, "")


@pytest.mark.network
def test_what_the_real_pypi_says(shell: ShellSession) -> None:
    assert shell.on_pypi("tabulate>=0.9") == ("here",)
    assert shell.on_pypi("tabulate-no-such-thing-xyz") == shell.on_pypi("tabulate==99") == ()
    assert shell.on_pypi("mlx-metal")[:2] == ("elsewhere", "Linux")
    # Its first files are for older releases of Python.
    assert shell.on_pypi("onnxruntime") == ("here",)
    assert shell.on_pypi("onnxruntime==1.10.0") == ()  # for both processors, but no Python after 3.9


@pytest.mark.network
def test_whether_ubuntus_servers_answer(shell: ShellSession) -> None:
    before = shell.run("ls -A /var/lib/apt/lists\n").output
    assert not shell.apt_is_down()
    # An address that nothing listens on, in place of Ubuntu's.
    names = "archive.ubuntu.com security.ubuntu.com ports.ubuntu.com"
    assert shell.run(f"echo '127.0.0.1 {names}' | sudo tee -a /etc/hosts\n").ok
    assert shell.apt_is_down()
    assert shell.run("ls -A /var/lib/apt/lists\n").output == before


@pytest.mark.parametrize(("code", "away"), [
    (200, False), (404, False), (403, True), (429, True), (503, True)])
def test_a_server_that_turns_us_away(shell: ShellSession, code: int, away: bool) -> None:
    server = ("import http.server as h\nclass H(h.BaseHTTPRequestHandler):\n  def do_GET(self):\n"
              f"    self.send_response({code}); self.end_headers()\n"
              "h.HTTPServer(('127.0.0.1', 8123), H).serve_forever()")
    assert shell.turns_away("http://127.0.0.1:8123/x")  # nobody is there
    assert shell.run(f"cat > s.py <<'E'\n{server}\nE\npython3 s.py >/dev/null 2>&1 &\nsleep 1\n").ok
    assert shell.turns_away("http://127.0.0.1:8123/x") is away


def test_ubuntus_servers_are_down_whatever_a_slow_name_server_does(shell: ShellSession) -> None:
    names = "archive.ubuntu.com security.ubuntu.com ports.ubuntu.com"
    deaf = ("import socket, time; s = socket.socket(type=socket.SOCK_DGRAM); s.bind(('127.0.0.9', 53)); "
            "time.sleep(99)")
    assert shell.run(f"echo '127.0.0.1 {names}' | sudo tee -a /etc/hosts\n"
                     "printf 'nameserver 127.0.0.9\\n%.0s' 1 2 3 | sudo tee /etc/resolv.conf\n"
                     f'sudo python3 -c "{deaf}" >/dev/null 2>&1 &\nsleep 1\n').ok
    assert shell.apt_is_down()


def test_a_later_install_is_used_from_the_next_block_on(shell: ShellSession) -> None:
    """Though bash remembers the first one. ~/.cargo/bin comes before /usr/local/bin on the PATH."""
    first = "printf '#!/bin/sh\\nexit 133\\n' >demo && chmod +x demo && sudo mv demo /usr/local/bin/\n"
    second = "mkdir -p ~/.cargo/bin && printf '#!/bin/sh\\necho built\\n' >~/.cargo/bin/demo\n"
    assert shell.run(first).ok
    assert shell.run("demo\n").exit_code == 133
    assert shell.run(f"{second}chmod +x ~/.cargo/bin/demo\n").ok
    assert shell.run("demo\n").output == "built\n"
    assert shell.run("set +h\n").ok
    assert shell.run("demo\n").output == "built\n"  # `hash` says that it is off
    assert shell.run("rm ~/.cargo/bin/demo\n").ok
    assert shell.run("demo\n").exit_code == 133


def test_a_file_for_another_processor(shell: ShellSession) -> None:
    # The start of a program for a processor that no machine here has (s390x), and an archive.
    made = (r"printf '\177ELF\2\2\1\0\0\0\0\0\0\0\0\0\0\2\0\26' >other; head -c 200 /dev/zero >>other" "\n"
            r"printf '\37\213\10\0junk\0\0\0\0\0\0\0\0\0\0\0\0' >archive; chmod +x other archive" "\n")
    assert shell.run(made).ok
    assert "Exec format error" in shell.run("./other\n").output
    assert shell.processor_of("./other") == "s390x"
    ours = shell.processor_of()
    assert ours in ("x86_64", "arm64") and shell.processor_of("/bin/ls") == shell.processor_of("ls") == ours
    assert not any(map(shell.processor_of, ("./archive", "./gone", "gone")))
    assert shell.run("sudo mv other /usr/local/bin/\n").ok and shell.processor_of("other") == "s390x"


def _reported(shell: ShellSession, script: str) -> list[report.BlockReport]:
    md = f"# T\n\n```sh\n{script}\n```\n"
    [step] = steps = prepare_all(parse(md), md)
    ran = run_step(shell, step, steps, Budget(300, None), md, set())
    return report.build("README.md", steps, {0: ran.result}, markdown=md).blocks


_AS_OTHER = (r"printf '\177ELF\2\2\1\0\0\0\0\0\0\0\0\0\0\2\0\26' >demo" "\n"
             "head -c 200 /dev/zero >>demo\necho >>demo\necho 'a (b' >>demo\nchmod +x demo")


@pytest.mark.parametrize("command", ["./demo", "sudo ./demo --version", "env ./demo", "sh -c ./demo",
                                     "timeout 9 ./demo",
                                     "python -c 'import subprocess; subprocess.run([\"./demo\"])'",
                                     "x=$(./demo)"])
def test_however_a_program_for_another_processor_is_started(shell: ShellSession, command: str) -> None:
    [b] = _reported(shell, f"{_AS_OTHER}\n{command}")
    assert (b.status, b.reason) == ("couldn't-verify", "no build for this machine"), b
    assert "demo is for another kind of processor (s390x) than unrot's container (" in b.detail


def test_packages_for_another_processor(shell: ShellSession) -> None:
    make = ("mkdir -p d/DEBIAN && printf 'Package: demo\\nVersion: 1\\nArchitecture: s390x\\nMaintainer: x\\n"
            "Description: x\\nDepends: libc6\\n' >d/DEBIAN/control && dpkg-deb -b d demo_s390x.deb")
    [b] = _reported(shell, f"{make}\nsudo dpkg -i demo_s390x.deb")
    assert "demo_s390x.deb is for another kind of processor (s390x) than unrot's container (" in b.detail
    [b] = _reported(shell, "sudo apt-get install -y ./demo_s390x.deb")
    assert "demo is for another kind of processor (s390x) than unrot's container (" in b.detail
    wheel = "demo-1.0-cp312-cp312-manylinux_2_17_s390x.whl"
    [b] = _reported(shell, "python -c 'import zipfile; z = zipfile.ZipFile(\"" + wheel + "\", \"w\"); "
                    "z.writestr(\"demo-1.0.dist-info/METADATA\", \"\")'\npip install ./" + wheel)
    assert f"{wheel} is for another kind of processor (s390x) than unrot's container (" in b.detail


def test_a_name_from_the_output_cannot_stop_the_shell(shell: ShellSession) -> None:
    script = "mkfifo /tmp/ff\necho '/tmp/ff: Exec format error'\nf() { return 3; }\nf"
    [b] = _reported(shell, script)
    assert (b.status, b.reason) == ("couldn't-verify", "unclear error")
    assert shell.run("echo here\n").output == "here\n"


def test_an_address_with_the_values_of_the_shell(shell: ShellSession) -> None:
    assert shell.run("ARCH=$(uname -m); set -u\n").ok
    machine = shell.run("uname -m\n").output.strip()
    assert shell.expanded("https://x.dev/${ARCH}/$(uname -m)") == f"https://x.dev/{machine}/{machine}"
    assert not shell.is_there("https://127.0.0.1:9/x")


@pytest.mark.network
def test_after_pipenv_shell_the_environment_is_there(shell: ShellSession) -> None:
    md = ("# T\n\n```sh\npip install pipenv\n```\n\n```sh\npipenv shell\n```\n\n```sh\n"
          "test \"$MODE\" = \"very loud\"\npip --version | grep virtualenvs\ndeactivate\n```\n")
    assert shell.run("mkdir app && cd app && printf 'MODE=\"very loud\"\\n' >.env && touch Pipfile\n").ok
    steps = prepare_all(parse(md), md)
    for step in steps:
        step = dataclasses.replace(step, script=step.block.text)
        ran = run_step(shell, step, steps, Budget(300, None), md, set())
        assert ran.result.ok, ran.result.output


def test_pipenv_shell_without_pipenv(shell: ShellSession) -> None:
    r = shell.run(_enters_pipenv("echo a\npipenv shell\necho b\n"))
    assert (r.exit_code, r.failed_line) == (127, 2)
    assert "pipenv: command not found" in r.output and "\nb\n" not in r.output


def test_pypi_is_asked_with_the_python_that_pip_is_for(shell: ShellSession, monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner._ASK_INDEX", "import sys; print(sys.prefix)")
    assert shell.run("IFS=x\nset -u\npython3 -m venv ~/own\nsource ~/own/bin/activate\n").ok
    assert shell.on_pypi("x")[0].endswith("/own")
    # `pip` is that of the Python outside, then.
    assert shell.run("python3 -m venv --without-pip ~/bare\nsource ~/bare/bin/activate\n").ok
    assert "/bare" not in shell.on_pypi("x")[0]


def test_a_python_that_never_ends_does_not_hold_up_the_shell(shell: ShellSession) -> None:
    fake = "mkdir ~/b && printf '#!/bin/bash\\nsleep 60\\n' >~/b/python3 && chmod +x ~/b/python3"
    assert shell.run(f"{fake}\nPATH=~/b:/bin\n").ok
    shell.on_pypi("x")
    assert shell.run("echo still here\n").output == "still here\n"


def test_a_server_that_hangs_is_asked_only_for_a_short_time(shell: ShellSession, monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner._ASK_TIME", 3)
    monkeypatch.setattr("unrot.runner._ASK_INDEX", "import time; time.sleep(60)")
    since = time.monotonic()
    assert shell.on_pypi("x") == ("down",)
    # Something that takes connections and says nothing, in place of Ubuntu's servers.
    names = "archive.ubuntu.com security.ubuntu.com ports.ubuntu.com"
    hangs = "import socket, time; s = socket.create_server(('127.0.0.1', 80)); time.sleep(60)"
    assert shell.run(f"echo '127.0.0.1 {names}' | sudo tee -a /etc/hosts\n"
                     f'sudo python3 -c "{hangs}" >/dev/null 2>&1 &\nsleep 1\n').ok
    shell.apt_is_down()
    assert time.monotonic() - since < 15
    assert shell.run("echo still here\n").output == "still here\n"


# -- as in a terminal ------------------------------------------------------------------


def test_startup_files_count_as_in_a_terminal(shell: ShellSession) -> None:
    r = shell.run("echo 'export A=1; [ -d /nope ] && B=1' >> ~/.bashrc\nset -eu\nsource ~/.bashrc\necho $A\n")
    assert r.ok and r.output == "1\n", r
    assert shell.run("echo 'export B=2' >> ~/.profile\n. ~/.profile && echo $B\n").output == "2\n"
    # What a script gets of it is what the reader's gets: nothing.
    assert shell.run("env -u A bash -c 'source ~/.bashrc; echo a$A'\n").output == "a\n"
    # A file that isn't there is still an error, at its line.
    r = shell.run("echo a\nsource ~/.bash_login\n")
    assert (r.ok, r.failed_line) == (False, 2) and "No such file" in r.output, r
    # And bash quotes a mistake as the README has it.
    r = shell.run("source ~/.bashrc; )\n")
    assert "source ~/.bashrc; )" in r.output and "builtin" not in r.output, r


def test_a_new_shell_goes_on_as_in_a_terminal(shell: ShellSession) -> None:
    r = shell.run("echo 'tool() { echo it works; }' >> ~/.bashrc\nexec \"$SHELL\"\n")
    assert r.ok and shell.run("tool\n").output == "it works\n", r
    assert shell.run("echo 'export L=1' >> ~/.profile\nexec bash -l\necho $L\n").output == "1\n"
    r = shell.run("cat > start.sh <<'EOF'\nexec bash\nEOF\ncat start.sh\n")
    assert r.output == "exec bash\n", r
    r = shell.run("exec zsh\n")
    assert r.shell_exited and r.exit_code == 127, r


def test_the_terminal_has_a_type_and_a_shell(shell: ShellSession, quick: None) -> None:
    r = shell.run("sh -c 'set -e; green=$(tput setaf 2); echo $TERM $SHELL'\n")
    assert r.ok and r.output.split()[0] == "xterm-256color" and r.output.endswith("/bash\n"), r
    # What the README sets stays, also in a second terminal.
    r = shell.run("export TERM=xterm\npython3 -m http.server 8191\n", timeout=60)
    assert r.kept_terminal and shell.run("sh -c 'echo $TERM'\n").output == "xterm\n", r


def test_a_full_screen_program_that_goes_on_drawing_is_stopped(shell: ShellSession, quick: None,
                                                               monkeypatch) -> None:
    monkeypatch.setattr("unrot.runner.DRAWS", 3.0)
    draw = "printf '\\e[?1049h'; for i in {1..%d}; do printf '\\e[2;%dH%%s' $i; sleep .2; done\n"
    r = shell.run(draw % (400, 3), timeout=60)
    assert (r.timed_out, r.went_on, r.full_screen, r.at_line) == (True, True, True, 1) and r.duration < 30, r
    assert shell.run("echo on\n").output == "on\n"
    # As ncurses does it: a few steps back, or to a column.
    for move in "\\b", "\\e[8G":
        r = shell.run(f"printf '\\e[?1049h'; for i in {{1..200}}; do printf '{move}%s' $i; sleep .2; done\n",
                      timeout=60)
        assert (r.timed_out, r.went_on, r.full_screen) == (True, True, True) and r.duration < 30, r
    # Not one that is over soon, or installs something meanwhile.
    assert shell.run((draw % (5, 3)).replace("done", "done; printf '\\e[?1049l'")).ok
    monkeypatch.setattr(ShellSession, "_installing", lambda self, before: True)
    r = shell.run(draw % (40, 3), timeout=60)
    assert r.ok and r.duration > 7, r


def test_a_script_that_goes_round_its_question_is_stopped(shell: ShellSession, quick: None) -> None:
    loop = ("cat > ask.sh <<'EOF'\nwhile true; do\n  read -p 'Go on? [y/n] ' x\n"
            "  case $x in\n    [YyNn]) exit;;\n    *) echo 'Please answer yes or no.';;\n  esac\ndone\nEOF\n")
    assert shell.run(loop).ok
    r = shell.run("export A=1\nbash ask.sh\n", timeout=60)
    assert (r.timed_out, r.went_on, r.asks_again, r.at_line) == (True, True, True, 2) and r.duration < 30, r
    assert shell.run("echo $A\n").output == "1\n"
    # One that waits for something, and one that says so but doesn't ask.
    r = shell.run("for i in {1..5}; do echo 'Please enter y'; sleep 1; done\n")
    assert r.ok and not r.asks_again, r
    r = shell.run("yes 'Please enter y' | head -c 900M\n", timeout=60)
    assert r.ok and not r.asks_again, r


def test_a_script_that_asks_can_be_told(shell: ShellSession) -> None:
    script = "#!/bin/bash\nset -e\nread -p 'Extras? [Y/n] ' x\necho done"
    assert shell.run(f"cat > ask.sh <<'EOF'\n{script}\nEOF\nchmod +x ask.sh\n").ok
    r = shell.run("echo a\n./ask.sh\n")
    assert (r.exit_code, r.failed_line, r.output) == (1, 2, "a\n"), r
    assert shell.script_of("echo a\n./ask.sh\n", 2) == shell.script_of("echo a\n./ask.sh\n", None) == (
        f"{script}\n")
    assert shell.script_of("echo a\n./ask.sh\n", 1) == ""
    done = shell.answer("echo a\n./ask.sh\n", 2, asked=["Extras? [Y/n] "])
    assert done is not None and done.ok and "done" in done.output
    assert shell.script_of("sh missing.sh\n", 1) == ""
    # It asks nothing, and only goes another way the second time: what comes after it doesn't run.
    script = "if [ ! -f .env ]; then touch .env; exit 1; fi\n[ $1 ] && read -p 'Sure? ' x\necho started"
    assert shell.run(f"cat > start.sh <<'EOF'\n{script}\nEOF\n").ok
    assert shell.run("bash start.sh\ntouch after\n").failed_line == 1
    assert shell.answer("bash start.sh\ntouch after\n", 1, asked=["Sure? "]) is None
    assert shell.run("ls\n").output.split() == ["ask.sh", "start.sh"]


def test_enter_for_a_command_that_an_alias_only_colors(shell: ShellSession) -> None:
    assert shell.run("source ~/.bashrc\n").ok
    ask = "python3 -c 'input(\"Name? \")' ls grep\n"
    assert "ls" in shell.run("alias\n").output
    done = shell.answer(ask, 1)
    assert done is not None and done.ok
    assert shell.run("alias grep='grep -i --color=auto'\n").ok
    assert shell.answer(ask, 1) is None
