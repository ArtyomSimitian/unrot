"""answer.py on the machine's own `script`; in a container: test_runner.py."""

import io
import shutil
import sys
import time

import pytest

from unrot import answer
from unrot.answer import _KEPT, _Printed, _read, called_off, plain, press_enter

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


def test_a_command_that_prints_a_lot_ends_as_it_does() -> None:
    code, output = _ask("print('0123456789' * 500_000); input('Go on? '); print('Done')")
    assert code == 0 and len(output) == _KEPT and plain(output).endswith("\nGo on? \nDone\n")


@pytest.mark.parametrize("size", [3, 7, 65536])
def test_all_of_the_output_is_looked_at_in_whole_lines(size: int) -> None:
    class Pipe(io.BytesIO):
        def read1(self, _: int | None = -1) -> bytes:
            return super().read1(size)

    said = b"nope: not found\n" + b"0123456789\n" * 10_000 + b"." * (_KEPT + 9) + b"\nGo on? "
    seen: list[bytes] = []
    _read(Pipe(said), [_Printed()], seen.append)
    assert b"".join(seen) == said and seen[0].startswith(b"nope: not found\n") and seen[-1] == b"Go on? "


def test_a_program_that_prints_without_end_has_until_the_time_limit() -> None:
    start = time.monotonic()
    code, output = _ask("while 1: print('y')", 2)
    assert code is None and len(output) == _KEPT and time.monotonic() - start < 10


def test_what_keeps_the_output_open_is_not_waited_for() -> None:
    start = time.monotonic()
    assert press_enter(["sh", "-c", "sleep 25 & echo hi"], 20) == (0, "hi\n")
    assert time.monotonic() - start < 20


@pytest.mark.parametrize("size", [1, 3, 7, 65536])
def test_what_is_kept_of_the_output(size: int) -> None:
    class Pipe(io.BytesIO):
        def read1(self, _: int | None = -1) -> bytes:
            return super().read1(size)

    latest = [_Printed()]
    said = "\x1b[?1049h" + "\u00e9" * _KEPT
    _read(Pipe(said.encode()), latest)
    now = latest[0]
    assert now.full_screen and now.length == len(said.encode()) and len(now.tail) == _KEPT
    # Whole characters, wherever a chunk ended; nothing twice, and nothing left out.
    assert now.since(0) == "\u00e9" * (_KEPT // 2) and now.since(now.length - 4) == "\u00e9" * 2
    assert now.since(now.length) == ""
    _read(Pipe(b"\x1b[?1049lDone"), latest)
    assert not latest[0].full_screen and latest[0].since(now.length) == "\x1b[?1049lDone"
