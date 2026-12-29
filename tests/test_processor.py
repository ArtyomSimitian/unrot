"""What an error says is for another kind of processor."""

import pytest

from tests.timing import cpu_limit
from unrot.processor import Clue, asked_address, clue, for_x86_64, in_words, is_other, name, of_program

_DEB = ("The following packages have unmet dependencies:\n demo:amd64 : Depends: libc6:amd64 (>= 2.34) but "
        "it is not installable\n              Depends: libx:amd64 but it is not installable\n"
        "E: Unable to correct problems, you have held broken packages.\n")


@pytest.mark.parametrize(("output", "what", "made_for"), [
    ("b.sh: line 4: /usr/local/bin/demo: cannot execute binary file: Exec format error\n",
     "/usr/local/bin/demo", ""),
    ("sh: 1: ./demo: Exec format error\n", "./demo", ""),
    ("OSError: [Errno 8] Exec format error: './demo'\n", "./demo", ""),
    ("fork/exec ./demo: exec format error\n", "./demo", ""),
    ("Error: spawn ./demo ENOEXEC\n", "./demo", ""),
    ("./demo: 1: \ufffdELF\ufffd\ufffd: not found\n", "./demo", ""),
    ("./demo: 1: ELF: not found\n./demo: 2: Syntax error: \"(\" unexpected\nmake: *** [Makefile:2: all] "
     "Error 2\n", "./demo", ""),
    ("error: Failed to spawn: `./demo`\n  Caused by: ./demo: Exec format error (os error 8)\n", "./demo", ""),
    ("qemu-x86_64: Could not open '/lib64/ld-linux-x86-64.so.2': No such file or directory\n", "", "x86_64"),
    ("qemu-aarch64-static: Could not open '/lib/ld-linux-aarch64.so.1': No such file or directory\n", "",
     "arm64"),
    ("dpkg: error processing archive a/demo.deb (--install):\n package architecture (amd64) does not match "
     "system (arm64)\n", "a/demo.deb", "x86_64"),
    (_DEB, "demo", "x86_64"),
    ("ERROR: demo-1.0-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl is not a supported wheel on "
     "this platform.\n", "demo-1.0-cp312-cp312-manylinux_2_17_x86_64.manylinux2014_x86_64.whl", "x86_64"),
    ("  cause: A path (demo-1.0-cp312-cp312-macosx_11_0_arm64.whl) dependency is incompatible with the "
     "current platform\n", "demo-1.0-cp312-cp312-macosx_11_0_arm64.whl", "macOS"),
])
def test_what_it_is_about(output: str, what: str, made_for: str) -> None:
    found = clue(output)
    assert found is not None and (found.what, found.made_for) == (what, made_for)


@pytest.mark.parametrize("output", [
    "ERROR: demo-1.0-py3-none-any.whl is not a supported wheel on this platform.\n",  # its name is wrong
    # x86_64 programs start there, this one just crashes.
    "rosetta error: unexpected thing\n",
    # Two that are no reason, whatever they name.
    "WARNING: AVX512 is not supported on this CPU (x86_64)\n", "Unsupported architecture: x86_64\n",
    # It works once `apt update` has run: no other processor in it.
    _DEB.replace(":amd64", ""),
])
def test_nothing_about_a_processor(output: str) -> None:
    assert clue(output) is None


def test_processors() -> None:
    assert [name(n) for n in ("AMD64", "aarch64", "arm64", "sparc")] == ["x86_64", "arm64", "arm64", "sparc"]
    assert of_program(b"\x7fELF\2\1" + bytes(12) + b"\x3e\0") == "x86_64"
    assert of_program(b"\x7fELF\2\2" + bytes(12) + b"\0\x16") == "s390x"
    assert of_program(b"\x7fELF\2\1" + bytes(12) + b"\1\1") == "unknown"
    assert of_program(b"#!/bin/sh\necho 1234567890") == of_program(b"") == ""
    assert is_other("x86_64", "arm64") and is_other("arm64", "x86_64") and is_other("macOS", "arm64")
    assert not (is_other("x86", "x86_64") or is_other("", "arm64") or is_other("arm64", ""))
    assert in_words("/usr/local/bin/demo", "x86_64", "arm64") == (
        "demo is for another kind of processor (x86_64) than unrot's container (arm64)")
    assert in_words("demo.whl", "macOS", "arm64") == "demo.whl is for macOS, not for Linux"


@pytest.mark.parametrize(("command", "address"), [
    ("curl -fLO https://x.dev/$(uname -s)-$(uname -m).tgz", "https://x.dev/$(uname -s)-$(uname -m).tgz"),
    ('curl -fL "https://x.dev/${A}.tgz" | tar xz', "https://x.dev/${A}.tgz"),
    ('curl -fL "https://x.dev/$A.tgz"; rm x', "https://x.dev/$A.tgz"),
    # Nothing that would run again.
    ("curl -fL https://x.dev/$(cat v).tgz", None), ("curl -fL https://x.dev/${A:-$(rm x)}.tgz", None),
    ("curl -fL https://x.dev/`uname -m`.tgz", None), ('curl -fL "https://x.dev/$A\\".tgz', None),
    ("curl -fL https://x.dev/$((1+1)).tgz", None), ("curl -fL $URL", None),
    ("curl -fL https://x.dev/$A https://x.dev/$B", None), ("curl -fL 'https://x.dev/$A'", None)])
def test_the_address_that_was_asked_for(command: str, address: str | None) -> None:
    gone = "curl: (22) The requested URL returned error: 404\n"
    assert asked_address(gone, command, "A=$(uname -m)") == address
    assert asked_address("curl: (22) The requested URL returned error: 500\n", command, "uname -m") is None


def test_the_same_address_for_x86_64() -> None:
    def called(commands: str) -> list[str]:
        return [a.removeprefix("https://x.dev/demo-").removesuffix(".tgz")
                for a in for_x86_64("https://x.dev/demo-arm64.tgz", commands)]
    # `uname -m` never says amd64: if only that file is there, the link is dead for everybody.
    assert called("curl -LO https://x.dev/demo-$(uname -m).tgz") == ["x86_64"]
    assert called("A=$(dpkg --print-architecture)\ncurl -LO https://x.dev/demo-$A.tgz") == ["amd64"]
    assert called("A=$(uname -m | sed 's/x86_64/x64/')") == ["x86_64", "x64"]
    assert called('A=$(uname -m); [ $A = x86_64 ] && A=amd64') == ["x86_64", "amd64"]
    for other in "charm64", "demo-amd64":
        assert for_x86_64(f"https://x.dev/{other}.tgz", "uname -m") == []


def test_a_processor_without_a_name() -> None:
    assert in_words("./demo", "unknown", "x86_64") == (
        "demo is for another kind of processor than unrot's container (x86_64)")


@pytest.mark.parametrize("text", [
    "\n" * 200_000, " " * 200_000, "a" * 200_000, "a:" * 100_000, "a: " * 70_000, "/" * 200_000,
    "'" * 200_000, " demo:amd64 : Depends: x\n" * 9_000, " a:amd64 : Depends: x" + "\n y" * 60_000,
    "rosetta error: failed to open elf at " + "/ld-" * 50_000, "qemu-" * 40_000,
    "qemu-a: Could not open '" * 9_000, "x: 1: ELF" * 20_000, ": line 1: 1 " * 20_000,
    "rosetta error: failed to open elf at /ld-x86-64\n" * 5_000,
    "dpkg: error processing archive x (--install):\n" * 5_000, "unsupported " * 20_000, "uname " * 40_000,
    "ERROR 404" * 30_000, "ERROR: a-" + "linux" * 13_000 + ".whl is not a supported wheel on this platform.",
    "qemu-x86_64: Could not open '" + "/ld-" * 16_300, "a: 1: x" * 20_000, "https://" * 20_000,
    "https://a/" + "$A" * 60_000 + "(", "https://a/" + "$(uname -m)" * 9_000 + "`"])
def test_a_flood_of_output_is_read_fast(text: str) -> None:
    with cpu_limit(2):
        clue(text)
        asked_address(f"{text}\ncurl: (22) x 404", text, "uname -m")


def test_the_last_one_counts() -> None:
    first, last = (f"sh: 1: ./{x}: Exec format error\n" for x in "ab")
    assert clue(first + last) == Clue("./b", "", len(first + last) - 1)
