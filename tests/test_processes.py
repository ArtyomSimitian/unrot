"""What unrot makes of the container's lists of processes and ports, without Docker."""

import os
import subprocess

from tests.timing import cpu_limit
from unrot import runner
from unrot.runner import ShellSession


def _with_processes(monkeypatch, listening: str, told: str) -> ShellSession:
    """A session, its shell being process 10, whose container says this about itself."""
    session = ShellSession("none")
    session.container_id, session._shell_pid = "none", "10"

    def answer(*args: str, **_: object) -> str:
        return told if args[-1] == runner._HOLDERS else listening
    monkeypatch.setattr(session, "_docker", answer)
    return session


def _listens(port: int, inode: int) -> str:
    return f"0: 0:{port:X} 0:0 0A 0 0 0 0 0 {inode}\n"


def _process(pid: int, parent: int, *inodes: int) -> str:
    return (f"{pid} (x) S {parent} 0\n/proc/{pid}/fd:\n"
            + "".join(f"l 1 -> socket:[{i}]\n" for i in inodes))


def test_whose_port_it_is(monkeypatch) -> None:
    ports = {8000 + i: i for i in range(1, 8)}
    listening = "".join(_listens(port, inode) for port, inode in ports.items()) + _listens(70000, 1)
    told = "".join([
        _process(1, 0), _process(10, 1), _process(20, 1),
        _process(11, 10, 1), _process(12, 11, 2),  # an earlier job, and what it started now
        _process(13, 10, 3),  # this block's
        _process(21, 20, 4),  # in an earlier terminal
        _process(30, 1, 5),  # a daemon
        _process(40, 41, 6), _process(41, 40, 6)])  # each other's parent
    session = _with_processes(monkeypatch, listening, told)
    session._kept_pids = {20}
    before = runner._Before(set(), {1, 10, 11, 20})
    assert session._new_ports(before) == {8003, 8005, 8006, 8007}  # nothing tells whose 8007 is
    session._terminals = {8004: 20}
    parents, found = session._in_terminals()
    assert parents[12] == 11 and found == {8004: (20, 21)}


def test_a_faked_list_of_processes_does_not_take_hours(monkeypatch) -> None:
    n = 100_000
    listening = "".join(_listens(port, 7) for port in range(1, 65536))
    told = "".join(f"{pid} (x) S {pid + 1} 0\n" for pid in range(1000, 1000 + n))
    told += "".join(f"/proc/{pid}/fd:\nl 1 -> socket:[7]\n" for pid in range(1000, 1000 + n, 50))
    session = _with_processes(monkeypatch, listening, told + f"{1000 + n} (x) S 10 0\n")
    before = runner._Before(set(), {1000 + n})
    with cpu_limit(10):
        assert session._new_ports(before) == set()  # all below an earlier job
        session._terminals = {8000: 10}
        parents, found = session._in_terminals()
        assert len(found) == 65535 and found[8000] == (10, 1000 + n)
        assert len(runner._below(1000 + n, parents, {1000})) == n


def test_a_second_ctrl_c_does_not_stop_the_cleanup(tmp_path) -> None:
    docker = tmp_path / "docker"
    docker.write_text(f"#!/bin/sh\necho $1 $(ps -o sid= -p $$) >{tmp_path}/ran\n")
    docker.chmod(0o755)
    session = ShellSession("none", docker=str(docker))
    session.container_id = "none"
    session.close()
    command, sid = (tmp_path / "ran").read_text().split()
    assert command == "rm" and int(sid) != os.getsid(0)


def test_a_process_and_what_it_started() -> None:
    parents = {1: 0, 2: 1, 3: 1, 4: 2, 5: 3, 6: 4, 7: 9, 9: 7}
    assert runner._below(1, parents, {3}) == [1, 2, 4, 6]
    assert runner._below(7, parents, ()) == [7, 9]


def test_long_command_lines_are_cut() -> None:
    p = subprocess.Popen(["sh", "-c", "sleep 30; :", "sh", "x" * 100_000])
    try:
        # Another program's line may be cut in the middle of a letter.
        told = subprocess.run(["sh", "-c", runner._COMMANDS], capture_output=True, text=True,
                              errors="replace", check=True).stdout
        [line] = [line for line in told.splitlines() if line.startswith(f"{p.pid} (")]
        assert line.partition("\t")[2].startswith("sh -c sleep 30; : sh xxx") and len(line) < 5000
    finally:
        p.kill()
        p.wait()
