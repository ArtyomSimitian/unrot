"""Libraries of the system that a build needs, and the README doesn't name."""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from unrot.cli import main
from unrot.libraries import _MAKES, _USES_WEBKIT, Libraries, lacking

NO_PROGRAM = """  warning=Could not run `PKG_CONFIG_ALLOW_SYSTEM_CFLAGS="1" "pkg-config" "--libs" "--cflags" \
"glib-2.0" "glib-2.0 >= 2.48"`
  The pkg-config command could not be found."""


@pytest.mark.parametrize("output, packages", [
    (NO_PROGRAM, ["pkg-config", "libglib2.0-dev"]),
    ("Could not run `PKG_CONFIG_ALLOW_SYSTEM_LIBS=1 pkg-config --libs --cflags dbus-1 'dbus-1 >= 1.6'`",
     ["libdbus-1-dev"]),
    ("  The system library `openssl` required by crate `openssl-sys` was not found.", ["libssl-dev"]),
    ("  Could not find directory of OpenSSL installation, and this `-sys` crate cannot", ["libssl-dev"]),
    ("  = note: rust-lld: error: unable to find library -lsqlite3", ["libsqlite3-dev"]),
    ("/usr/bin/ld: cannot find -lasound: No such file or directory", ["libasound2-dev"]),
    ("icu.go:8:11: fatal error: unicode/uregex.h: No such file or directory", ["libicu-dev"]),
    ("Package libpcap was not found in the pkg-config search path.", ["libpcap-dev"]),
    ("Package 'webkit2gtk-4.1', required by 'virtual:world', not found in the pkg-config search path",
     ["libwebkit2gtk-4.1-dev"]),
    # A text within a text, as `unwrap()` shows it.
    (r'''on an `Err` value: "Could not run `A=\"1\" \"pkg-config\" \"--libs\" \"libudev\"`\nThe pkg-config '''
     'command could not be found.', ["pkg-config", "libudev-dev"]),
    ("Unable to find libclang: \"couldn't find any valid shared libraries\"", ["libclang-dev"]),
    ("main.c:3:10: fatal error: config.h: No such file or directory", []),  # the project's own
    ("/usr/bin/ld: cannot find -ldemo: No such file or directory", []),
    ('main.go:3:10: fatal error: sqlite3.h: No such file or directory\n    3 | #include "sqlite3.h"', []),
    ("demo.c:1:10: fatal error: security/config.h: No such file or directory", []),
    ("E: Unable to locate package libssl-dev", []),
    ("Setting up pkg-config:amd64 (1.8.1-2build1) ...", []),
])
def test_what_a_build_lacks(output: str, packages: list[str]) -> None:
    assert [*lacking(f"   Compiling demo v1.0.0\n{output}\nerror: build failed\n")] == packages


@pytest.mark.parametrize("part", ["Could not run `pkg-config ", "Package ", "fatal error: a/", "ld: ", " ",
                                  "a", "\n", "failed to execute command: ", "-l", "`"])
def test_no_output_takes_long(part: str) -> None:
    began = time.monotonic()
    lacking(part * (40_000 // len(part)))
    assert time.monotonic() - began < 5


class Shell:
    def __init__(self, works: bool = True, makes: bool = False) -> None:
        self.asked: list[str] = []
        self.works, self.makes = works, makes

    def look(self, command: str, timeout: float = 30) -> str:
        self.asked.append(command)
        if "makes-it" in command:
            return "makes-it\nlooked\n" if self.makes else "looked\n"
        return "unrot-installed\n" if self.works and "apt-get" in command else ""


SSL = "The system library `openssl` required by crate `openssl-sys` was not found."


def test_the_note_says_whether_the_readme_names_it() -> None:
    def note(readme: str) -> str | None:
        return Libraries(readme).install(Shell(), SSL, "cargo build", 3)
    assert note("# Demo") == ("line 3 needs libssl-dev from apt, and no command above it in the README "
                              "installs it, nor does its text say so: unrot did")
    assert "nor does" not in (note("You need the headers of OpenSSL.") or "nor does")


def test_each_is_installed_once_and_not_for_python() -> None:
    it, shell = Libraries(""), Shell()
    assert it.install(shell, SSL, "pip install demo", 3) is None and not shell.asked
    assert it.install(shell, SSL, "cargo build", 3) and it.install(shell, SSL, "cargo build", 3) is None
    assert Libraries("").install(Shell(works=False), SSL, "cargo build", 3) is None
    # The project's own, which a forgotten `make install` would bring; and who compiles by hand.
    assert Libraries("").install(Shell(makes=True), SSL, "cargo build", 3) is None
    assert Libraries("").install(Shell(), SSL, "cc demo.c -lssl", 3) is None


ALSA = "Could not run `pkg-config --libs --cflags alsa`"


def test_a_library_has_more_than_one_name() -> None:
    note = Libraries("You need the development files of ALSA.").install(Shell(), ALSA, "cargo build", 3)
    assert note and "libasound2-dev" in note and "nor does" not in note


@pytest.mark.parametrize("files, makes", [
    ({"README.md": "libmagic"}, False),
    ({"Makefile": "headers:\n\t./gen > include/magic.h\n"}, True),
    ({"native/Makefile": "all: libmagic.a\n"}, True),
    ({"Makefile": "all: notmagic.h\n"}, False),
    ({"my folder/magic.h": ""}, True),
    ({"third_party/magic/.keep": ""}, True),
    ({"node_modules/magic/magic.h": ""}, False),
])
def test_what_the_repo_has_itself(files: dict[str, str], makes: bool, tmp_path: Path) -> None:
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    for name in "magic.h", "libmagic", "magic":
        said = subprocess.run(["bash", "-c", _MAKES.replace("{names}", name)], check=True, cwd=tmp_path,
                              capture_output=True, text=True).stdout
        assert said == ("makes-it\n" if makes else "") + "looked\n"


@pytest.mark.parametrize("folder", [".", "src-tauri", "apps/desktop", "x/y/z"])
def test_an_app_that_shows_web_pages_gets_all_at_once(folder: str, tmp_path: Path) -> None:
    (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    (tmp_path / folder / "Cargo.lock").write_text('[[package]]\nname = "wry"\nversion = "0.1.0"\n')
    told = subprocess.run(["bash", "-c", _USES_WEBKIT], cwd=tmp_path, capture_output=True, text=True,
                          check=False).stdout
    assert ("webkit" in told) is (folder != "x/y/z")


@pytest.mark.docker
def test_a_library_for_cgo(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "go.mod").write_text("module example.com/me/demo\n\ngo 1.24\n")
    (tmp_path / "main.go").write_text(
        'package main\n\n// #cgo LDFLAGS: -lzstd\n// #include <zstd.h>\nimport "C"\n\n'
        "func main() { println(C.ZSTD_versionNumber() > 0) }\n")
    (tmp_path / "README.md").write_text("# Demo\n\n```sh\ngo run .\n```\n")
    main(["run", str(tmp_path), "--json"])
    told = json.loads(capsys.readouterr().out)
    assert told["verdict"] == "pass" and "line 4 needs libzstd-dev from apt" in str(told["notes"])
