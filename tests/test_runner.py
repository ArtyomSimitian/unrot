"""Integration tests: each one starts a real container."""

import pytest

from unrot.runner import ShellSession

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
    )
    assert r.ok, r.output
    lines = r.output.splitlines()
    assert lines[0] == "ubuntu"
    assert lines[1] == "sudo-ok"
    assert lines[2].startswith("Python 3.12")
    assert lines[3:] == ["pip-ok", "False", "tools-ok"]


# -- repo checkout and the git clone wrapper ------------------------------

def _repo(tmp_path):
    from tests.test_checkout import _make_repo
    from unrot.checkout import from_local
    repo = _make_repo(tmp_path)
    (repo / "uncommitted.txt").write_text("wip\n")  # T1: copied as-is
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
    # GIT_SSH_COMMAND=false and an unroutable git:// keep this offline: what
    # matters is that real git ran and failed, not why.
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        r = s.run(
            f"export GIT_SSH_COMMAND=false GIT_PROXY_COMMAND=false\ngit clone {url}\n", timeout=60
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
            "echo done\n"
        )
        r = s.run(script)
        assert r.ok, r.output
        assert r.output.splitlines()[0] != "Cloning into 'demo'..."  # -q is quiet
        assert r.output.endswith("done\n")
        r = s.run("ln -s /nowhere dangling\ngit clone https://github.com/example/demo dangling\n")
    assert r.exit_code == 128 and "already exists" in r.output


def test_other_clones_use_real_git(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        # -b is not intercepted (T3); a local path is not this repo. Both reach real git.
        r = s.run("git clone -b main /opt/unrot/repo other\ncat other/hello.txt\n")
        assert r.ok, r.output
        assert "Cloning into 'other'..." in r.output
        r = s.run("git --version\n")
    assert r.ok
    assert r.output.startswith("git version")


# -- robustness (audit 1.7, 1.8, M8, M9, M10, M13) ------------------------

def _containers() -> set[str]:
    import subprocess
    from unrot.runner import LABEL
    out = subprocess.run(["docker", "ps", "-aq", "--no-trunc", "--filter", f"label={LABEL}"],
                         capture_output=True, text=True, check=True).stdout
    return set(out.split())


def test_failed_start_leaves_no_container(base_image: str, tmp_path) -> None:
    from unrot.checkout import Checkout
    from unrot.runner import SessionError
    before = _containers()
    missing = Checkout(path=tmp_path / "does-not-exist", name="x", slug=None, sha=None)
    with pytest.raises(SessionError):
        with ShellSession(base_image, checkout=missing):
            pass
    assert _containers() == before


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
        s.start()
        cid = s.container_id
        assert cid in _containers()
        s.close()
    assert s._proc is None
    assert cid not in _containers()


def test_timeout_removes_container(base_image: str) -> None:
    s = ShellSession(base_image)
    s.start()
    cid = s.container_id
    assert s.run("sleep 30\n", timeout=1).timed_out
    assert cid not in _containers()


def test_huge_output_is_bounded_and_fast(shell: ShellSession) -> None:
    from unrot.runner import MAX_OUTPUT
    r = shell.run("head -c 20000000 /dev/zero | tr '\\0' 'x'\necho END\n", timeout=60)
    assert r.ok
    assert r.output.startswith("[... output truncated ...]\n")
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


# -- shell semantics (D1-D3; audit 1.10, M2-M5) ---------------------------


@pytest.mark.parametrize(
    "text",
    [
        "echo a > f\ngrep -q x f && echo found\n",  # D1: last line `a && b`, a fails
        "! true\n",
        "test -n '' || echo empty\n",
        "yes | head -n 1\n",  # D2: SIGPIPE under pipefail is not an error
        "if false; then echo no; fi\n",
    ],
)
def test_handled_or_harmless_failures_pass(shell: ShellSession, text: str) -> None:
    r = shell.run(text)
    assert r.ok, r.output
    assert r.failed_line is None


def test_failure_inside_a_pipeline_counts(shell: ShellSession) -> None:
    r = shell.run("echo start\nfalse | cat\necho never\n")  # D2: pipefail
    assert not r.ok
    assert r.failed_line == 2
    assert r.output == "start\n"


def test_syntax_error_fails_before_anything_runs(shell: ShellSession) -> None:
    r = shell.run("touch ran\nif then\n")
    assert r.exit_code == 2 and r.failed_line == 2
    assert "syntax error" in r.output
    assert shell.run("test ! -e ran\n").ok  # bash -n stopped it before line 1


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
