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
