"""The project's own program, which a README runs, and only links to where it can be downloaded."""

from __future__ import annotations

import io
import json
import platform
import subprocess
import sys
import tarfile
import threading
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from unrot import report
from unrot.cli import main
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.published import Published
from unrot.release import _FETCH, OwnProgram
from unrot.runner import BlockResult

ARM = platform.machine() in ("aarch64", "arm64")
MINE, OTHER = ("arm64", "amd64") if ARM else ("amd64", "arm64")
SAYS = b"#!/bin/sh\necho hello\n"


def _tar(name: str, data: bytes = SAYS) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as t:
        for path, text in ("README.md", b"Demo"), (name, data):
            about = tarfile.TarInfo(path)
            about.size = len(text)
            t.addfile(about, io.BytesIO(text))
    return out.getvalue()


def _zip(name: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name, SAYS)
    return out.getvalue()


class Releases(BaseHTTPRequestHandler):
    """github.com, with the assets of one release."""
    assets: dict[str, bytes] = {}

    def do_GET(self) -> None:
        name = self.path.rpartition("/")[2]
        if name == "latest" and self.assets:
            self.send_response(302)
            self.send_header("Location", "/me/demo/releases/tag/v1.2")
            self.end_headers()
            return
        page = "".join(f'<a href="/me/demo/releases/download/v1.2/{a}">' for a in self.assets).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.assets.get(name, page))

    def log_message(self, *_: object) -> None:
        pass


@pytest.fixture
def github() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Releases)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def _fetched(github: str, to: Path, assets: dict[str, bytes], tool: str = "demo") -> tuple[str, bytes | None]:
    Releases.assets = assets
    ran = subprocess.run([sys.executable, "-I", "-c", _FETCH, tool, "me/demo", str(to), github],
                         check=False, capture_output=True, text=True, timeout=60)
    there = to / tool
    return ran.stdout.strip(), there.read_bytes() if there.exists() else None


@pytest.mark.parametrize("assets", [
    {f"demo_1.2_linux_{MINE}.tar.gz": _tar("demo")},
    {f"demo_1.2_Linux_{MINE}.zip": _zip("demo-1.2/demo")},
    {f"demo-linux-{MINE}": SAYS},
    {"demo-rdma_linux_amd64.tar.gz": b"", "demo-rdma_linux_arm64.tar.gz": b"", "checksums.txt": b"",
     f"demo_linux_{OTHER}.tar.gz": b"", f"demo_linux_{MINE}.tar.gz.sha256": b"",
     f"demo_linux_{MINE}.deb": b"", "demo_darwin_arm64.tar.gz": b"",
     f"demo_linux_{MINE}.tar.gz": _tar("demo")},
])
def test_the_file_for_this_machine_is_taken(assets: dict[str, bytes], github: str, tmp_path: Path) -> None:
    said, got = _fetched(github, tmp_path / "bin", assets)
    assert said == "unrot-release release v1.2 from GitHub" and got == SAYS


@pytest.mark.parametrize("assets", [
    {},
    {f"demo_linux_{OTHER}.tar.gz": _tar("demo")},
    {f"demo-server_linux_{MINE}.tar.gz": _tar("demo")},  # something else
    {f"other_linux_{MINE}.tar.gz": _tar("demo")},
    {f"demo_linux_{MINE}.tar.gz": _tar("demo.txt")},
    {f"demo_linux_{MINE}.tar.gz": _tar("demo", b"just a text")},
    {f"demo_linux_{MINE}.tar.gz": _tar("demo", b"MZ for Windows")},
    {"demo_1.2.tar.gz": _tar("demo")},  # the source, most likely
])
def test_nothing_is_taken_that_may_be_another_thing(assets: dict[str, bytes], github: str,
                                                    tmp_path: Path) -> None:
    said, got = _fetched(github, tmp_path / "bin", assets)
    assert not said and got is None


class Shell:
    def __init__(self, said: str = "\nunrot-release release v1.2 from GitHub\n") -> None:
        self.said, self.asked = said, 0

    def fetch(self, tool: str, command: str) -> str:
        self.asked += 1
        return self.said


DOWNLOAD = "Get it from the [releases page](https://github.com/me/demo/releases).\n\n"
RUNS = "```sh\ndemo hello\n```\n"


def _gets(markdown: str, tool: str = "demo", programs: frozenset[str] = frozenset({"demo"}),
          said: str | None = None) -> tuple[bool, OwnProgram]:
    it = OwnProgram("me/demo", {"demo"}, Published(programs=programs), markdown, Path("/nowhere"),
                    lambda _: False, lambda _: True)
    shell = Shell() if said is None else Shell(said)
    return it.get(shell, tool, prepare_all(parse(markdown), markdown), 3), it


def test_a_program_that_the_readme_links_to() -> None:
    got, it = _gets(DOWNLOAD + RUNS)
    assert got and it.got == {"demo": "release v1.2 from GitHub"}
    assert it.notes == ["line 3 needs `demo`, the project's own program, and no command that unrot could run "
                        "installs it. So unrot took release v1.2 from GitHub"]
    example = "```sh\ncurl -sO https://raw.githubusercontent.com/me/demo/main/examples/widget.yaml\n```\n"
    assert _gets(example + DOWNLOAD + RUNS)[0]
    got, it = _gets(DOWNLOAD + RUNS, said="\nunrot-release \n")
    assert got and it.notes[0].endswith("So unrot built it from the repo")


@pytest.mark.parametrize("markdown", [
    "# Demo\n\n" + RUNS,  # it says nothing of how to get it
    "```sh\npip install demo\n```\n" + DOWNLOAD + RUNS,  # which left it missing, and that is a mistake
    # Each leaves it out of the PATH, and the README doesn't say so.
    "```sh\ncurl -LO https://github.com/me/demo/releases/download/v1/demo.tgz\ntar xzf demo.tgz\n```\n"
    + DOWNLOAD + RUNS,
    "```sh\ncurl -LO https://github.com/$REPO/releases/latest/download/demo.tgz\n```\n" + DOWNLOAD + RUNS,
    "```sh\nnpm install demo\n```\n" + DOWNLOAD + RUNS,
    "[Changelog](https://github.com/me/demo/releases)\n\n" + RUNS,  # nothing to download
    "```sh\ncurl -fsSL https://demo.dev/get | sh\n```\n" + DOWNLOAD + RUNS,
    "```sh\nsudo make install\n```\n" + DOWNLOAD + RUNS,
    "```sh\ncurl -sO https://raw.githubusercontent.com/me/demo/main/demo.py\n```\n" + DOWNLOAD + RUNS,
    "```sh\ncurl -s https://raw.githubusercontent.com/me/demo/main/install | sh\n```\n" + DOWNLOAD + RUNS,
    DOWNLOAD + RUNS + "```sh\ncargo install demo\n```\n",  # further down
])
def test_one_that_the_readme_has_to_get(markdown: str) -> None:
    assert not _gets(markdown)[0]


def test_only_the_projects_own() -> None:
    assert not _gets(DOWNLOAD + RUNS, tool="other")[0]
    assert not _gets(DOWNLOAD + RUNS, programs=frozenset())[0]
    assert not _gets(DOWNLOAD + RUNS, said="")[0]
    assert not _gets(DOWNLOAD + RUNS, tool="uv", programs=frozenset({"uv"}))[0]


def _status(result: BlockResult, lacked: list[BlockResult] | None = None) -> report.BlockReport:
    steps = prepare_all(parse(DOWNLOAD + RUNS), DOWNLOAD + RUNS)
    return report.build("README.md", steps, {0: result}, markdown=DOWNLOAD + RUNS, own={"demo"},
                        programs={"demo"}, lacking={0: lacked or []}, got={"demo"}).blocks[0]


NOT_THERE = BlockResult(127, "bash: line 1: demo: command not found\n", 1, 0.1)


def test_with_it_the_step_counts() -> None:
    b = _status(BlockResult(0, "hi\n", None, 0.1), [NOT_THERE])
    assert b.status == "pass" and "with demo installed by unrot" in b.detail


def test_what_fails_with_it_blames_nobody() -> None:
    wrong = BlockResult(2, "error: unrecognized subcommand 'hello'\n", 1, 0.1)
    assert _status(wrong, [NOT_THERE]).status == "fail"
    b = _status(BlockResult(**{**vars(wrong), "own_release": "release v1.2 from GitHub"}), [NOT_THERE])
    assert b.status == "couldn't-verify" and "took release v1.2 from GitHub" in b.detail


def test_what_has_nothing_to_do_with_it_still_counts() -> None:
    markdown = DOWNLOAD + RUNS + "\n```sh\npip install demo-lint-nope\n```\n"
    nope = ("ERROR: Could not find a version that satisfies the requirement demo-lint-nope (from versions: "
            "none)\nERROR: No matching distribution found for demo-lint-nope\n")
    r = report.build("README.md", prepare_all(parse(markdown), markdown), {
        0: BlockResult(0, "hi\n", None, 0.1),
        1: BlockResult(1, nope, 1, 0.1, own_release="release v1.2 from GitHub")}, markdown=markdown,
        own={"demo"}, programs={"demo"}, lacking={0: [NOT_THERE]}, got={"demo"})
    assert r.blocks[1].status == "fail"


def test_every_step_after_it_is_marked() -> None:
    _, it = _gets(DOWNLOAD + RUNS, said="\nunrot-release \n")
    step = prepare_all(parse("```sh\nmake report\n```\n"), "")[0]
    assert it.marked(step, NOT_THERE).own_release == "what it built from the repo"
    assert not it.marked(step, BlockResult(0, "", None, 0.1)).own_release


GO = """package main

import ("fmt"; "os")

func main() {
	if len(os.Args) != 2 || os.Args[1] != "hello" { fmt.Println("Error: unknown command"); os.Exit(1) }
	fmt.Println("hi")
}
"""


@pytest.mark.docker
@pytest.mark.parametrize("command, strict, verdict", [
    ("hello", False, "pass"), ("hallo", False, "couldn't-verify"), ("hello", True, "fail")])
def test_a_go_program_is_built(tmp_path: Path, capsys: pytest.CaptureFixture[str], command: str, strict: bool,
                               verdict: str) -> None:
    (tmp_path / "go.mod").write_text("module example.com/me/demo\n\ngo 1.24\n")
    (tmp_path / "main.go").write_text(GO)
    (tmp_path / "README.md").write_text(DOWNLOAD + f"```sh\ndemo {command}\n```\n")
    main(["run", str(tmp_path), "--json", *["--strict"] * strict])
    told = json.loads(capsys.readouterr().out)
    assert told["verdict"] == verdict
    assert ("So unrot built it from the repo" in str(told["notes"])) == (not strict)
