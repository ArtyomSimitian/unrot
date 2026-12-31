"""Press Enter for a command that asks something, as a reader would to take
its defaults (docs/design.md, section 3.3).

The command gets a terminal of its own from util-linux's `script`, inside the
container. Whenever it goes quiet, it gets an Enter; if it says that nothing
is selected, a space first, which ticks the entry the cursor is on.
"""

from __future__ import annotations

import re
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from typing import IO, NamedTuple

QUIET = 2.0  # seconds without output before the first Enter, and after each one that led to something
_LONGEST_QUIET = 30.0
_MOST_ENTERS = 40
_MOST_REPEATS = 3
_KEPT = 64 * 1024
# How a full-screen program gets the terminal to itself, and how it gives it back.
_SCREEN = re.compile(rb"\x1b\[\?1049([hl])")
_SCREEN_LENGTH = len(b"\x1b[?1049h")

_ESCAPES = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_=>])")
_NONE_SELECTED = re.compile(
    r"(?i)\bselect at least (?:one|1)\b"
    r"|\bat least one (?:\w+ )?(?:must|has to|should) be (?:selected|chosen)\b")
# It asked "Go on? [y/N]", took the Enter for a no, and exits 0 all the same.
# "Abort." at the end is apt's; "Ctrl+C to abort" is only a hint.
_CALLED_OFF = re.compile(
    r"(?im)\b(?:cancell?ed|cancell?ing|abort(?:ed|ing))\b|(?<!to )\babort[.!]?$")
_QUESTION = re.compile(r"[?:]|\[y(?:es)?/n(?:o)?\]", re.IGNORECASE)


def plain(output: str) -> str:
    return _ESCAPES.sub("", output).replace("\r\n", "\n").replace("\r", "\n")


def _last_lines(output: str, n: int) -> str:
    return "\n".join([line.strip() for line in plain(output).split("\n") if line.strip()][-n:])


def called_off(output: str) -> bool:
    return bool(_CALLED_OFF.search(_last_lines(output, 5)))


class _Printed(NamedTuple):
    """What a command has printed by now."""
    length: int = 0
    tail: bytes = b""  # the last _KEPT bytes of it
    full_screen: bool = False

    def since(self, length: int) -> str:
        """What came after that many bytes, as far as it is kept."""
        return self.tail[max(0, len(self.tail) - (self.length - length)):].decode("utf-8", "replace")


def press_enter(command: Sequence[str], timeout: float, quiet: float = QUIET,
                each: Callable[[bytes], None] = lambda lines: None) -> tuple[int | None, str]:
    """Run a command that passes its stdin on to a terminal, and press Enter
    when it waits. Its exit code, or None if it still asks after a number of
    Enters or runs out of time, and the end of its output. All of that goes through
    `each`, in whole lines."""
    p = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    assert p.stdin is not None and p.stdout is not None
    latest = [_Printed()]  # replaced as a whole, so that its parts belong together
    reader = threading.Thread(target=_read, args=(p.stdout, latest, each), daemon=True)
    reader.start()
    code: int | None = None
    try:
        until = time.monotonic() + timeout
        seen = entered = 0  # how much it had printed at the last look, and at the last Enter
        last_output = time.monotonic()
        wait, pressed, repeats = quiet, 0, 0
        on_screen = 0
        asked = ""  # before the last Enter
        while time.monotonic() < until:
            try:
                code = p.wait(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                pass
            printed = latest[0]
            if printed.length > seen:
                seen, last_output = printed.length, time.monotonic()
                continue
            if time.monotonic() - last_output < wait:
                continue
            said = printed.since(entered)
            # A command that is only slow says nothing: ask less and less often.
            wait = quiet if plain(said).strip() else min(2 * wait, _LONGEST_QUIET)
            now = _last_lines(said, 3)
            working = plain(said).endswith("\n") and not _QUESTION.search(now)
            if printed.full_screen:  # with a few more it would have ended, if Enter ends it
                on_screen += 1
                if on_screen > _MOST_REPEATS:
                    break
            if now and not working:
                repeats = repeats + 1 if now == asked else 0
                asked = now
            if working:
                pass  # whole lines without a question: it is busy, and the time limit is enough
            elif pressed == _MOST_ENTERS or repeats == _MOST_REPEATS:
                break
            else:
                pressed += 1
            try:
                if _NONE_SELECTED.search(plain(said)):
                    p.stdin.write(b" ")
                    p.stdin.flush()
                    time.sleep(0.2)
                p.stdin.write(b"\r")
                p.stdin.flush()
            except OSError:
                pass  # it is about to exit
            entered, last_output = seen, time.monotonic()
    finally:
        if p.poll() is None:
            p.kill()
        p.wait()
        reader.join(timeout=10)
        try:
            p.stdin.close()
        except OSError:
            pass
    return code, latest[0].since(0)


def _read(stdout: IO[bytes], latest: list[_Printed],
          each: Callable[[bytes], None] = lambda lines: None) -> None:
    """To the end, however much it is: a command whose output nobody reads would wait for that."""
    length, tail, full_screen = latest[0]
    begun = b""  # the line that hasn't ended yet
    with stdout:  # closed here, as close() elsewhere would wait for a read1() that is under way
        while chunk := stdout.read1(65536):  # type: ignore[attr-defined]
            # The last that was said about the screen, also across two chunks.
            if said := _SCREEN.findall(tail[1 - _SCREEN_LENGTH:] + chunk):
                full_screen = said[-1] == b"h"
            length, tail = length + len(chunk), (tail + chunk)[-_KEPT:]
            latest[0] = _Printed(length, tail, full_screen)
            lines, newline, begun = (begun + chunk).rpartition(b"\n")
            if len(begun) > _KEPT:  # a progress bar's, say
                newline, begun = newline + begun, b""
            if newline:
                each(lines + newline)
        each(begun)
