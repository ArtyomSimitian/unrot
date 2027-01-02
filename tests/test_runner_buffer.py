"""The reader thread's output buffer, without Docker: fed from a fake pipe."""

from __future__ import annotations

import os
import re
import subprocess
import tarfile
import threading
from types import SimpleNamespace

import pytest

from tests.timing import cpu_limit
from unrot.runner import (_BUFFER_LIMIT, _CHANGES_SHELL, _CLOSE_METADATA, _KEPT_ERRORS, _KEPT_MESSAGE,
                          ShellSession, _bash_errors, _error_pattern, _holders, _installs_now,
                          _last_command, _matches, _merge_errors, _NOTE, _note_each, _on_own_lines,
                          _pipes_download, _real_errors, _without_notices, unhandled)

PATH = "/tmp/unrot/block_1_ab.sh"


class _Pipe:
    """read1() hands out the given chunks, then EOF."""

    def __init__(self, chunks: list[bytes]) -> None:
        self.chunks = chunks

    def read1(self, n: int) -> bytes:
        return self.chunks.pop(0) if self.chunks else b""


def _feed(chunks: list[bytes], text: str = "") -> ShellSession:
    s = ShellSession("img")
    s._text = text
    s._error_pattern = _error_pattern(PATH)
    s._proc = SimpleNamespace(stdout=_Pipe(chunks))  # type: ignore[assignment]
    s._read_loop(s._proc)  # type: ignore[arg-type]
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


def test_an_error_after_an_unfinished_line() -> None:
    error = f"{PATH}: line 2: nope: command not found\n".encode()
    for before in (b"Building... ", b"50%\r", b"\0" * 9, b"\nBuilding... "):
        assert _bash_errors(PATH, before + error) == [(2, b"nope: command not found")]
        assert _on_own_lines(PATH, before + error + error) == before + b"\n" + error + error
    # What `set -x` shows of `x=$(nope 2>&1)`, with a PS4 of the README's own too.
    for trace in (b"+ x='", b"+ ", b"> x='"):
        assert _bash_errors(PATH, trace + error) == []
        assert _on_own_lines(PATH, trace + error) == trace + error
    # A line without an end, as long as it gets.
    assert _feed([b"." * _BUFFER_LIMIT, error, b"1\n" * _BUFFER_LIMIT])._dropped_errors == [
        (2, b"nope: command not found")]


@pytest.mark.parametrize(("raw", "left"), [
    ("a\n[1]+  Terminated              sleep 9\nb\n", "a\nb\n"),
    ("Building... [12]-  Interrupt               ./demo\nb\n", "Building... b\n"),
    ("[2]   Terminated              while true; do\n    sleep 1;\ndone  (wd: ~)\n(wd now: /tmp)\nb\n", "b\n"),
    # Cut off, or not what bash has written: no more than its own line.
    ("[2]   Terminated              while true; do\nb\n", "b\n"),
    ("[1]+  Terminated              sleep 9", ""),
    # `jobs`, and what other programs say.
    ("[1]+  Running                 sleep 9 &\n", "[1]+  Running                 sleep 9 &\n"),
    ("[1]+  Terminated by user\n", "[1]+  Terminated by user\n"),
])
def test_what_bash_says_of_a_stopped_job(raw: str, left: str) -> None:
    assert _without_notices(raw.encode()) == left.encode()


def test_a_flood_after_the_sentinel_does_not_drop_it() -> None:
    """A noisy program in the background can write faster than the waiting
    thread gets to look: it must still find that its command has ended."""
    s = ShellSession("img")
    s._awaited = b"\n__UNROT_ab"
    flood = b"y\n" * (_BUFFER_LIMIT // 2 + 100)
    s._proc = SimpleNamespace(stdout=_Pipe([flood + b"\n__UNROT_ab 0\n" + flood, flood]))  # type: ignore[assignment]
    s._read_loop(s._proc)  # type: ignore[arg-type]
    assert s._buf.startswith(b"\n__UNROT_ab 0\n") and s._dropped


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


@pytest.mark.parametrize("notices", [
    [(1, "71 Killed   sleep 9")], [(1, "warning: x")],
    [(n, "warning: x") for n in range(2, 2 * _KEPT_ERRORS)],
    [(n, "71 Killed   sleep 9") for n in range(2, 2 * _KEPT_ERRORS)]])
def test_a_notice_does_not_hide_a_dropped_error(notices: list[tuple[int, str]]) -> None:
    text = "sleep 9 & kill -9 $!; wait $!; no-such | cat; seq 200000"
    said = "".join(f"{PATH}: line {n}: {msg}\n" for n, msg in [*notices, (1, "no-such: command not found")])
    s = _feed([said.encode(), b"1\n" * _BUFFER_LIMIT], text)
    assert _real_errors(text, s._dropped_errors) == [1]
    # Without a `kill` of its own, something else ended the job, and that counts.
    s = _feed([said.encode(), b"1\n" * _BUFFER_LIMIT], "sleep 9")
    assert _real_errors("sleep 9", s._dropped_errors)[0] in (1, 2)


@pytest.mark.parametrize(("line", "message", "counts"), [
    (2, "71 Killed                  ./worker.sh --all", False),  # by ./stop.sh
    (2, "71 Hangup                  sleep 100", False), (1, "71 Killed   ./worker.sh --all", True),
    (3, "71 Killed   python3 big.py > log 2>&1", True), (4, "71 Killed   cat x | python3 big.py", True),
    (2, "71 Segmentation fault   ./worker.sh --all", True), (3, "71 Killed", True)])
def test_a_job_that_another_line_ended(line: int, message: str, counts: bool, monkeypatch) -> None:
    script = "./worker.sh  --all &\n./stop.sh; sleep 1\npython3 big.py >log 2>&1\ncat x |\n  python3 big.py\n"
    s, errors, killed = ShellSession("img"), [(line, message.encode())], 3
    monkeypatch.setattr(s, "_ran_out_of_memory", lambda: killed)
    s._oom_kills = 3
    assert s._without_stopped(script, errors) == errors * counts
    assert _real_errors(script, errors) == [line]
    killed = 4  # that is what ended it: no line did
    assert s._without_stopped(script, errors) == errors


def test_a_stopped_job_does_not_hide_a_dropped_error() -> None:
    said = "".join(f"{PATH}: line 1: {msg}\n" for msg in ("71 Killed   sleep 9", "nope: command not found"))
    s = _feed([said.encode(), b"1\n" * _BUFFER_LIMIT], "./stop.sh; nope; seq 200000")
    s._ran_out_of_memory = lambda: 0  # type: ignore[method-assign]
    assert s._without_stopped(s._text, s._dropped_errors) == [(1, b"nope: command not found")]


def test_listen_ports_from_proc_net_tcp() -> None:
    from unrot.runner import _listen_ports

    text = (
        b"  sl  local_address rem_address   st tx_queue rx_queue\n"
        b"   0: 00000000:1F90 00000000:0000 0A 00000000:00000000\n"  # 8080, LISTEN
        b"   1: 0100007F:0CEA 0100007F:D2F0 01 00000000:00000000\n"  # established
        b"   0: 00000000000000000000000000000000:1F40 00000000000000000000000000000000:0000 0A 0\n"  # 8000 v6
    )
    assert _listen_ports(text) == {8080, 8000}


@pytest.mark.parametrize(("script", "tool"), [
    ("curl -LsSf https://astral.sh/uv/install.sh | sh\n", "curl"),
    ("# get it\ncurl -fsSL https://x.dev/i.sh \\\n  | sudo -E bash -s -- -y\n", "curl"),
    ("wget -qO- https://x.dev/i.sh | bash", "wget"),
    ("curl https://x.dev/i.sh | FOO=1 sh", "curl"),
    ("curl -sSL https://x.dev/i.py | python3 -", "curl"),
    ("curl https://x.dev/a.json | python3 -m json.tool\n", None),
    ("curl https://x.dev/i.sh | sh\n. ~/.x/env\n", None),  # x's own functions may count on no pipefail
    ("curl https://x.dev/i.sh | sh || true\n", None),
    ("curl https://x.dev/a.json | jq .\n", None),
    ("curl https://x.dev/i.sh | shasum\n", None),
    ("curl https://x.dev/i.sh | head | sh\n", None),
    ("curl https://x.dev/i.sh | sh > log\n", None),
    ("", None),
])
def test_blocks_that_only_pipe_a_download_into_a_shell(script: str, tool: str | None) -> None:
    assert _pipes_download(script) == tool


@pytest.mark.parametrize("size", [1, 7, 61, 80, 1000])
def test_a_sentinel_in_pieces_is_found(monkeypatch: pytest.MonkeyPatch, size: int) -> None:
    # The status text can be long, and the pipe hands it out in any pieces.
    import threading
    import time
    s = ShellSession("img")
    status = "1 " + "9" * 3000

    def send(command: str) -> None:
        marker = command.split("' ")[1].split()[0]
        data = f"out\n{marker[:9]}\n{marker} {status}\n".encode()

        def feed() -> None:
            for i in range(0, len(data), size):
                with s._cond:
                    s._buf += data[i:i + size]
                    s._cond.notify_all()
                if i < 200 * size:
                    time.sleep(0.0002)
        threading.Thread(target=feed, daemon=True).start()
    monkeypatch.setattr(s, "_send", send)
    found, out, _, ended = s._control("true", timeout=20)
    assert (found, ended) == (status, False)
    assert out.startswith(b"out\n")


@pytest.mark.parametrize(("command", "last"), [
    ("cd app && python main.py", " python main.py"),
    ("python app.py; echo after", " echo after"),
    ("python app.py; # done; really", "python app.py; # done; really"),
    ("a && b || c", "a && b || c"),
    ("a || b && c", " c"),
    ("echo 'a; b' \"$(c; d)\"", "echo 'a; b' \"$(c; d)\""),
    ("(cd app; python main.py)", "(cd app; python main.py)"),
    ("python app.py >log 2>&1", "python app.py >log 2>&1"),
    ("while true; do python app.py; done", None),
    ("mkdir x && cd $_", None),
    ("[[ -f a && -f b ]]", "[[ -f a && -f b ]]"),
    ("[[ -f a && -f b ]] && ls", " ls"),
])
def test_where_the_last_command_starts(command: str, last: str | None) -> None:
    at = _last_command(command)
    assert (None if at is None else command[at:]) == last


def test_who_has_which_socket() -> None:
    told = ("7 (a) b) S 1 7 7 0\n9 (sh) S 7 7 7 0\n"
            "/proc/7/fd:\ntotal 0\nlrwx------ 1 u u 64 Dec  1 00:00 3 -> socket:[55]\n\n"
            "/proc/9/fd:\ntotal 0\nlrwx------ 1 u u 64 Dec  1 00:00 3 -> socket:[55]\n")
    assert _holders(told) == ({7: 1, 9: 7}, {"55": {7, 9}})


def _told(*processes: tuple[int, int, str]) -> str:
    return "".join(f"{pid} (x y) S {parent} 1 1\t{command}\n" for pid, parent, command in processes)


@pytest.mark.parametrize("command, installs", [
    ("/usr/bin/python3.12 /usr/bin/pip install -r requirements.txt ", True),
    ("python -m pip install torch>=2; python_version > '3.8' ", True),
    ("/opt/conda/bin/python3.13 /opt/conda/bin/conda env create -f environment.yml ", True),
    ("sudo apt-get install -y ffmpeg ", True),
    ("npm install", True),
    ("uv sync --extra cpu ", True),
    ("uv run app ", True),
    ("uv tool uvx app ", True),
    ("python3 setup.py develop ", True),
    ("bash -c cd app && pip install x; python app.py ", False),  # its pip has a line of its own
    ("python app.py install ", False),
    ("git clone https://github.com/a/b ", False),
    ("bash", False),
    ("", False),
])
def test_what_counts_as_installing(command: str, installs: bool) -> None:
    assert _installs_now(_told((1, 0, "sleep infinity "), (50, 1, command)), {1}) is installs
    assert not _installs_now(_told((1, 0, "sleep infinity "), (50, 1, command)), {1, 50})


def test_uv_run_has_installed_once_it_starts_the_program() -> None:
    assert not _installs_now(_told((50, 1, "uv run app "), (51, 50, "python app ")), {1})
    for compiler in ("/root/.rustup/toolchains/x/bin/rustc --crate-name syn ", "rustc ",
                     "/usr/libexec/cc1plus -quiet ", "/opt/go/pkg/tool/linux_amd64/compile -o a.a "):
        assert _installs_now(_told((50, 1, "cargo build "), (51, 50, compiler)), {1}), compiler
        assert not _installs_now(_told((50, 1, "cargo build "), (51, 50, compiler)), {1, 51})
    for other in ("cargo run ", "target/release/rustc-demo ", "./compile ", "python rustc "):
        assert not _installs_now(_told((50, 1, other)), {1}), other
    assert _installs_now(_told((50, 1, "uv sync "), (51, 50, "python build ")), {1})


@pytest.mark.parametrize(("chunks", "taken"), [
    ([b"a\x1b[?1049hb", b"c"], True), ([b"a\x1b[?10", b"49hb"], True), ([b"a\x1b[?25h"], False),
    ([b"\x1b[?1049h", b"b\x1b[?1049l"], False), ([b"\x1b[?1049h\x1b[?1049l\x1b[?1049h"], True)])
def test_a_program_that_takes_the_whole_screen(chunks: list[bytes], taken: bool) -> None:
    assert (_feed(chunks)._screen_since is not None) is taken


def test_a_note_in_front_of_each_command(tmp_path) -> None:
    script = ("echo a\n\n# b\nfor i in 1 2; do\n  echo $i\ndone\nfalse || echo $?\necho $?\n"
              "echo 'x\ny' && \\\n  echo c")
    noted = _note_each(script, "/tmp/unrot-bg/3.at")
    assert [i for i, line in enumerate(noted.split("\n"), 1) if "3.at" in line] == [1, 4, 7, 9]
    assert _NOTE.sub(b"", noted.encode()).decode() == script
    r = subprocess.run(["bash", "-exc", noted.replace("/tmp/unrot-bg", str(tmp_path))], check=False,
                       capture_output=True, text=True, env={**os.environ, "WHO": "me"})
    assert r.stdout == "a\n1\n2\n1\n0\nx\ny\nc\n" and "builtin" not in r.stderr
    assert (tmp_path / "3.at").read_text() == "9\n"
    # The environment only in front of a loop.
    assert 'WHO="me"' in (tmp_path / "3.loop").read_text()
    assert [i for i, line in enumerate(noted.split("\n"), 1) if "3.loop" in line] == [4]
    # What goes into a file must stay as it is.
    assert _note_each("cat >x <<EOF\na\nEOF\nls", "/x") == "cat >x <<EOF\na\nEOF\nls"


def test_nothing_is_waited_for_after_a_copy_is_interrupted(tmp_path, monkeypatch) -> None:
    # A timer that isn't a daemon keeps Python alive until its ten minutes are over.
    def interrupted(*args, **kwargs):
        waited_for.extend(t for t in threading.enumerate() if isinstance(t, threading.Timer) and not t.daemon)
        raise KeyboardInterrupt

    waited_for: list[threading.Thread] = []
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nexec cat\n")
    docker.chmod(0o755)
    session = ShellSession("image", docker=str(docker))
    session.container_id = "c"
    monkeypatch.setattr(tarfile.TarFile, "add", interrupted)
    with pytest.raises(KeyboardInterrupt):
        session._copy_in(tmp_path, "/there")
    assert waited_for == []


@pytest.mark.parametrize(("script", "line", "counts"), [
    ('UID="$(id -u)" npm start', 1, False), ("UID=$(id -u) GID=$(id -g) \\\n  make up", 1, False),
    ("cd x\nUID=1 a && UID=2 b", 2, False), ("UID=$(id -u)\nmake up", 1, True), ("UID=1; make up", 1, True),
    ("GID=1 UID=1", 1, True), ("UID=1 a && UID=1", 1, True), ("export UID=1 && make up", 1, True),
    ("readonly UID=1", 1, True), ("set -euo pipefail\nUID=1 make up", 2, True),
    ("UID=1 make up\nread UID", 2, True)])
def test_a_variable_of_bash_itself_in_front_of_a_command(script: str, line: int, counts: bool) -> None:
    # bash itself: only then does what comes with it run.
    said = subprocess.run(["bash", "-c", re.sub(r"make up|npm start|\b[ab]\b", "echo ran", script)],
                          check=False, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert said.stderr.count("UID: readonly variable") >= 1
    assert counts or "ran" in said.stdout
    assert _real_errors(script, [(line, b"UID: readonly variable")]) == [line] * counts


@pytest.mark.parametrize(("script", "at", "real"), [
    ("x=$(\n  echo a\n  nope\n  echo b\n)\necho 1 || :", 6, [6]),
    ("x=$(\n  nope || echo none\n  echo b\n)\nls", 4, []),
    ("x=$(\n  nope\n  echo b\n) || echo none\nls", 4, []),
    ("if x=$(\n  nope\n  echo b\n); then\n  ls\nfi", 4, []),
    ("if true; then\n  x=`\n  nope\n  echo b\n  `\nfi\nls", 5, [5]),
    ("x=$(\n  nope || :\n  nope\n)\nls", 4, [4]),  # which of them?
    ("x=$(\n  nope || :\n)\nT=nope\n$T\nls", 5, [5]),
    ("x=$(\n  echo nope\n)\nls\ntool", 5, [5]),
    ("(\n  nope || :\n)\nls", 4, [4]),
])
def test_an_error_in_a_substitution_over_several_lines(script: str, at: int, real: list[int]) -> None:
    """bash counts its lines from its end on. What finds the missing tool goes by bash's number."""
    assert _real_errors(script, [(at, b"nope: command not found")]) == real


def test_an_error_in_a_substitution_is_not_put_on_a_command_below_it() -> None:
    script = "x=$(\n  cd nope && ls\n  echo a\n  echo b\n)\necho 1 || :"
    for at, line in ((5, 5), (6, 2)):
        assert _real_errors(script, [(at, b"cd: nope: No such file or directory")]) == [line]


def test_a_dropped_error_that_is_handled_stands_for_no_other_on_its_line() -> None:
    handled, real = (4, b"nope: command not found"), (4, b"tool: command not found")
    script = "x=$(\n  nope || :; echo b; ls\n)\ntool x"
    assert _real_errors(script, _merge_errors(script, [], [handled, handled, real, real])) == [4]


@pytest.mark.parametrize(("script", "at", "real"), [
    ("have() {\n  nope -q\n}\nhave || echo no  # have it?\nif ! have; then\n  ls\nfi", 2, []),
    ("function have() { nope; }\nhave || echo no", 1, []),
    ("have() {\n  nope\n  echo x\n}\nhave || echo no", 2, [2]),  # its failure isn't have's
    ("have() { nope; echo x; }\nhave || echo no", 1, [1]), ("have() {\n  nope\n}\nhave || :\nhave", 2, [2]),
    ("have() {\n  echo $(nope)\n}\nhave || :", 2, [2]), ("have() {\n  echo `nope`\n}\nhave || :", 2, [2]),
    ("have() {\n  nope\n}\necho have", 2, [2]), ("have() {\n  nope &&\n    ls\n}\nhave || :", 2, [2]),
])
def test_an_error_in_a_function_whose_callers_handle_it(script: str, at: int, real: list[int]) -> None:
    assert _real_errors(script, [(at, b"nope: command not found")]) == real


def test_what_bash_gives_up_at_in_a_function_is_not_handled_by_its_callers() -> None:
    # It doesn't come to the `|| echo no`.
    for command, said in (("UID=5", "UID: readonly variable"), ("echo ${a.b}", "${a.b}: bad substitution")):
        script = f"have() {{\n  {command}\n}}\nhave || echo no\necho on"
        shown = subprocess.run(["bash", "-c", script], check=False, capture_output=True, text=True)
        assert said in shown.stderr and shown.stdout == "on\n"
        assert _real_errors(script, [(2, said.encode())]) == [2]


def test_the_metadata_addresses_get_no_route(tmp_path) -> None:
    # Most Docker networks have no IPv6, so that a real container wouldn't show if one of these is missing.
    (tmp_path / "ip").write_text('#!/bin/sh\necho "$*" >>"$0.log"\n[ "$1" != -6 ]\n')
    (tmp_path / "ip").chmod(0o755)
    (tmp_path / "resolv.conf").write_text("nameserver 10.0.0.1\n")
    script = _CLOSE_METADATA.replace("/etc/resolv.conf", f"{tmp_path}/resolv.conf")
    subprocess.run(["sh", "-c", script], check=True, env={"PATH": f"{tmp_path}:{os.environ['PATH']}"})
    assert (tmp_path / "ip.log").read_text().splitlines() == [
        "route add unreachable 169.254.0.0/16", "-6 route add unreachable fd00:ec2::254",
        "-6 route add unreachable fd20:ce::254"]


@pytest.mark.parametrize(("script", "left"), [
    ("while read -r x; do\n  y+=($x)\ndone < <(cat a.txt | sort)", "< <(cat a.txt | sort)"),
    ("until ! read -r x; do :; done < <(cat a.txt)\nls", "< <(cat a.txt)\nls"),
    ("while read -r x; do\n  ls\ndone < <(cat a.txt || echo b)\nls", "ls"),
    ("while ! cat a.txt; do sleep 1; done\nls", "ls"), ("while read -r x; do cat $x; done < a.txt", ""),
    ("if x; then\n  while read -r y; do :; done < <(cat a.txt)\nfi", ""), ("cat a.txt || ls", ""),
])
def test_which_commands_handle_no_failure(script: str, left: str) -> None:
    assert unhandled(script) == (left, False)
    assert unhandled("cat a.txt\nls") == ("cat a.txt\nls", True)


def test_a_thousand_errors_in_a_long_script_are_looked_up_quickly() -> None:
    long = "\n".join(f"echo {i} && demo run {i} --x 'a b' | tee log" for i in range(2000))
    body = "f() {\n" + "\n".join(f"  demo {i}" for i in range(2000)) + "\n  last x\n}\nf || echo no"
    flood = "for i in $(seq 9); do UID=$i true; done\n" + long
    with cpu_limit(2):
        _real_errors(long, [(i + 1, b"tool%d: command not found" % i) for i in range(1000)])
        _real_errors(body, [(i + 2, b"tool%d: command not found" % i) for i in range(1000)])
        _merge_errors(flood, [], [(1, b"UID: readonly variable")] * 50_000)


def test_what_changes_the_shell() -> None:
    for text in ("cd x", "make\n \n  cd x", "a &&  builtin\n cd x", " x=$(ask)", "(. x)"):
        assert _CHANGES_SHELL.search(text), text
    with cpu_limit(2):
        assert not _CHANGES_SHELL.search(" \n" * 100_000 + "make")
