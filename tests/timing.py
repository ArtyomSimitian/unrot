"""A limit on CPU time that allows for a slow machine."""

import re
import time
from collections.abc import Iterator
from contextlib import contextmanager

# What _work() takes on a machine where the limits in the tests were chosen.
USUAL = 0.15
# A quadratic pattern takes minutes where the limit is seconds, so it still fails.
MOST = 10


def _work() -> float:
    """CPU seconds for a fixed job like the parser's and the rules': regexes and strings."""
    start = time.process_time()
    for i in range(300):
        words = re.findall(r"[a-z]+(?:-[a-z]+)*|\d+", f"pip install foo-bar {i} && cd x\n" * 500)
        " ".join(w.upper() for w in words).split()
    return time.process_time() - start


@contextmanager
def cpu_limit(seconds: float, what: str = "") -> Iterator[None]:
    """Fail if the block takes longer. A GitHub runner is sometimes four times
    slower than another, so over the limit, the machine is measured too."""
    start = time.process_time()
    yield
    used = time.process_time() - start
    if used >= seconds:
        slower = min(max(_work() / USUAL, 1), MOST)
        assert used < seconds * slower, f"{used:.1f}s, on a machine {slower:.1f}x slower than usual: {what}"
