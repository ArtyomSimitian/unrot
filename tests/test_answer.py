"""answer.py on the machine's own `script`; in a container: test_runner.py."""

import shutil
import sys
import time

import pytest

from unrot import answer
from unrot.answer import called_off, plain, press_enter

pytestmark = pytest.mark.skipif(
    shutil.which("script") is None or not sys.platform.startswith("linux"), reason="no `script`")


def _ask(python: str, timeout: float = 20) -> tuple[int | None, str]:
    code = python.replace("'", '"')
    return press_enter(["script", "-qefc", f"{sys.executable} -c '{code}'", "/dev/null"], timeout, quiet=0.2)


def test_enter_at_each_question() -> None:
    code, output = _ask("a = input('Name? ') or 'x'; b = input('Age? ') or '1'; print(a + b)")
    assert code == 0 and plain(output).split() == ["Name?", "Age?", "x1"]


def test_the_exit_code_is_the_commands() -> None:
    assert _ask("input(); raise SystemExit(3)")[0] == 3


def test_a_space_first_when_nothing_is_selected() -> None:
    code, output = _ask(
        "import sys, tty; tty.setraw(0); picked = 0\nwhile 1:\n"
        "    key = sys.stdin.read(1)\n    if key == ' ': picked = 1\n"
        "    elif picked: break\n    else: print('Select at least one option', flush=True)")
    assert code == 0 and "at least one" in output


def test_a_question_that_wants_a_real_answer_is_given_up() -> None:
    start = time.monotonic()
    assert _ask("while not input('Your key: '): print('It cannot be empty')", 60)[0] is None
    assert time.monotonic() - start < 20


def test_no_more_time() -> None:
    assert _ask("import time; time.sleep(60)", 1)[0] is None


def test_a_slow_command_is_left_alone(monkeypatch) -> None:
    monkeypatch.setattr(answer, "_MOST_ENTERS", 4)  # after 0.2, 0.4, 0.8 and 1.6 s
    assert _ask("import time; time.sleep(2.5)")[0] == 0


def test_a_command_that_works_on_after_its_question(monkeypatch) -> None:
    monkeypatch.setattr(answer, "_MOST_ENTERS", 3)
    for line in ("'Still working...'", "'Compiling', i"):
        code, _ = _ask("import time; input('Go on? ')\n"
                       f"for i in range(6): print({line}, flush=True); time.sleep(0.5)")
        assert code == 0


@pytest.mark.parametrize(("output", "off"), [
    ("Go on? [y/N] \r\nCancelled.\r\n", True), ("\x1b[31mAborted\x1b[0m!", True),
    ("Continue? [Y/n] Abort.", True), ("Press ENTER, or Ctrl+C to abort: \r\nDone", False),
    ("Installed 1 skill", False), ("canceled one\n1\n2\n3\n4\n5\n", False)])
def test_called_off(output: str, off: bool) -> None:
    assert called_off(output) == off


def test_a_full_screen_program_is_left_soon() -> None:
    start = time.monotonic()
    assert _ask(r"import time; print('\x1b[?1049hHello', flush=True); time.sleep(60)", 60)[0] is None
    assert time.monotonic() - start < 20
    code, _ = _ask(r"print('\x1b[?1049h'); input('Go on? '); print('\x1b[?1049lDone')")
    assert code == 0  # Enter was all it wanted
