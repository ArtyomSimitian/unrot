"""cpu_limit: a slow machine gets more time, slow code doesn't."""

import pytest

from tests import timing
from tests.timing import cpu_limit


def _busy() -> None:
    sum(i * i for i in range(300_000))


@pytest.mark.parametrize("machine", [1, 1000, 0.1])
def test_code_over_the_limit_fails(monkeypatch: pytest.MonkeyPatch, machine: float) -> None:
    monkeypatch.setattr(timing, "_work", lambda: machine * timing.USUAL)
    with pytest.raises(AssertionError, match="slower than usual: a note"), cpu_limit(1e-5, "a note"):
        _busy()


def test_a_slow_machine_gets_more_time(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = iter([0.0, 9.0])  # the block "took" 9 s
    monkeypatch.setattr("time.process_time", lambda: next(clock))
    monkeypatch.setattr(timing, "_work", lambda: 4 * timing.USUAL)
    with cpu_limit(3):
        pass
