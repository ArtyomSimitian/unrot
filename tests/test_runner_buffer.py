"""The reader thread's output buffer, without Docker: fed from a fake pipe."""

from __future__ import annotations

from unrot.runner import _BUFFER_LIMIT, _KEPT_ERRORS, _KEPT_MESSAGE, ShellSession, _error_pattern, _matches

PATH = "/tmp/unrot/block_1_ab.sh"


class _Pipe:
    """read1() hands out the given chunks, then EOF."""

    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    def read1(self, n: int) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""


def _feed(chunks: list[bytes]) -> ShellSession:
    s = ShellSession("img")
    s._error_pattern = _error_pattern(PATH)
    s._read_loop(_Pipe(chunks))  # type: ignore[arg-type]
    return s


def test_trim_keeps_whole_lines() -> None:
    # Arrange for the trim point to fall right after a `set -x` "+ ": cut
    # there, the rest of the trace line would read as an error from bash.
    total = _BUFFER_LIMIT + 100
    cut = total - _BUFFER_LIMIT // 2
    head = b"." * (cut - 3) + b"\n+ "
    trace = f"{PATH}: line 7: not an error\n".encode()
    data = head + trace + b"." * (total - len(head) - len(trace))
    s = _feed([data])
    assert s._dropped
    assert s._dropped_errors == []
    assert _matches(_error_pattern(PATH), bytes(s._buf)) == []
    assert s._buf.startswith(b"+ ")


def test_dropped_errors_stay_bounded() -> None:
    # A loop printing errors on made-up lines with long messages, far past
    # the buffer: what is kept for the result must not grow with it.
    lines = b"".join(f"{PATH}: line {n}: {'x' * 500}\n".encode() for n in range(1, 5001))
    s = _feed([lines[i : i + 65536] for i in range(0, len(lines), 65536)] * 3)
    assert 0 < len(s._dropped_errors) <= _KEPT_ERRORS
    assert all(len(msg) <= _KEPT_MESSAGE for _, msg in s._dropped_errors)
    # The first ones are the ones kept: only the first real error counts.
    assert s._dropped_errors[0][0] == 1
    assert len({n for n, _ in s._dropped_errors}) == len(s._dropped_errors)


def test_listen_ports_from_proc_net_tcp() -> None:
    from unrot.runner import _listen_ports

    text = (
        b"  sl  local_address rem_address   st tx_queue rx_queue\n"
        b"   0: 00000000:1F90 00000000:0000 0A 00000000:00000000\n"  # 8080, LISTEN
        b"   1: 0100007F:0CEA 0100007F:D2F0 01 00000000:00000000\n"  # established
        b"   0: 00000000000000000000000000000000:1F40 00000000000000000000000000000000:0000 0A 0\n"  # 8000 v6
    )
    assert _listen_ports(text) == {8080, 8000}
