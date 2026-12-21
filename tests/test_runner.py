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


def test_ssh_clone_is_not_intercepted(base_image: str, tmp_path) -> None:
    # A new user has no SSH key, so this must reach real git and fail.
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        r = s.run("git clone git@github.com:example/demo.git\n", timeout=60)
    assert not r.ok
    assert not r.timed_out
    assert "Cloning into 'demo'..." in r.output  # real git's message, then its error
    assert r.exit_code == 128


def test_other_clones_use_real_git(base_image: str, tmp_path) -> None:
    with ShellSession(base_image, checkout=_repo(tmp_path), start_in_repo=False) as s:
        # -b is not intercepted (T3); a local path is not this repo. Both reach real git.
        r = s.run("git clone -b main /opt/unrot/repo other\ncat other/hello.txt\n")
        assert r.ok, r.output
        assert "Cloning into 'other'..." in r.output
        r = s.run("git --version\n")
    assert r.ok
    assert r.output.startswith("git version")
