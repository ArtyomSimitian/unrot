"""A library of the system that a build needs (Rust's `openssl-sys`, Go's cgo, a compiled npm package) and the
README doesn't name: unrot installs it with apt, runs the step again and leaves a note (docs/design.md,
section 4)."""

from __future__ import annotations

import re
import shlex
import sys
from typing import Protocol

from unrot.needs import commands_in

_MOST_TRIES = 4  # in one README: a build tells of one library at a time
_INSTALL_TIME = 280  # seconds


class Shell(Protocol):
    """What this needs of a ShellSession."""

    def look(self, command: str, timeout: float = ...) -> str: ...


# Ubuntu's packages, by what pkg-config, the linker or an `#include` calls them, without a version at the end.
_PACKAGES = {
    "alsa": "libasound2-dev", "asound": "libasound2-dev", "atk": "libatk1.0-dev",
    "avahi-client": "libavahi-client-dev", "avcodec": "libavcodec-dev", "libavcodec": "libavcodec-dev",
    "libavformat": "libavformat-dev", "libavutil": "libavutil-dev", "libavfilter": "libavfilter-dev",
    "libavdevice": "libavdevice-dev", "libswscale": "libswscale-dev", "libswresample": "libswresample-dev",
    "ayatana-appindicator3": "libayatana-appindicator3-dev", "bz2": "libbz2-dev", "cairo": "libcairo2-dev",
    "cairo-gobject": "libcairo2-dev", "curl": "libcurl4-openssl-dev", "libcurl": "libcurl4-openssl-dev",
    "crypto": "libssl-dev", "dbus": "libdbus-1-dev", "ffi": "libffi-dev", "fontconfig": "libfontconfig-dev",
    "freetype2": "libfreetype-dev", "freetype": "libfreetype-dev", "fuse": "libfuse-dev",
    "fuse3": "libfuse3-dev", "gbm": "libgbm-dev", "gdk": "libgtk-3-dev",
    "gdk-pixbuf": "libgdk-pixbuf-2.0-dev", "gl": "libgl-dev", "glib": "libglib2.0-dev",
    "gio": "libglib2.0-dev", "gobject": "libglib2.0-dev", "gmodule": "libglib2.0-dev",
    "graphene-gobject": "libgraphene-1.0-dev", "gstreamer": "libgstreamer1.0-dev", "gtk+": "libgtk-3-dev",
    "gtk4": "libgtk-4-dev", "libadwaita": "libadwaita-1-dev", "icu-i18n": "libicu-dev",
    "icu-uc": "libicu-dev", "icuuc": "libicu-dev", "javascriptcoregtk": "libjavascriptcoregtk-4.1-dev",
    "jack": "libjack-jackd2-dev", "libgit2": "libgit2-dev", "libinput": "libinput-dev",
    "libmagic": "libmagic-dev", "libpcap": "libpcap-dev", "libpipewire": "libpipewire-0.3-dev",
    "libpq": "libpq-dev", "libpulse": "libpulse-dev", "libsecret": "libsecret-1-dev",
    "libsodium": "libsodium-dev", "libsoup": "libsoup-3.0-dev", "libssh2": "libssh2-1-dev",
    "libssl": "libssl-dev", "libudev": "libudev-dev", "libusb": "libusb-1.0-0-dev", "libxdo": "libxdo-dev",
    "libzstd": "libzstd-dev", "lzma": "liblzma-dev", "liblzma": "liblzma-dev", "magic": "libmagic-dev",
    "mysqlclient": "libmysqlclient-dev", "ncurses": "libncurses-dev", "ncursesw": "libncurses-dev",
    "opus": "libopus-dev", "openssl": "libssl-dev", "pam": "libpam0g-dev", "pango": "libpango1.0-dev",
    "pangocairo": "libpango1.0-dev", "pcap": "libpcap-dev", "pq": "libpq-dev",
    "readline": "libreadline-dev", "sdl2": "libsdl2-dev", "sqlite3": "libsqlite3-dev", "ssl": "libssl-dev",
    "systemd": "libsystemd-dev", "libsystemd": "libsystemd-dev", "udev": "libudev-dev",
    "vips-cpp": "libvips-dev", "vips": "libvips-dev", "vulkan": "libvulkan-dev",
    "wayland-client": "libwayland-dev", "wayland": "libwayland-dev", "webkit2gtk": "libwebkit2gtk-4.1-dev",
    "x11": "libx11-dev", "xcb": "libxcb1-dev", "xcursor": "libxcursor-dev", "xdo": "libxdo-dev",
    "xi": "libxi-dev", "xinerama": "libxinerama-dev", "xkbcommon": "libxkbcommon-dev",
    "xrandr": "libxrandr-dev", "xtst": "libxtst-dev", "xxf86vm": "libxxf86vm-dev", "z": "zlib1g-dev",
    "zlib": "zlib1g-dev", "zmq": "libzmq3-dev", "libzmq": "libzmq3-dev", "zstd": "libzstd-dev",
}
# The same, by the folder or the file of an `#include`.
_HEADERS = {
    "unicode": "libicu-dev", "openssl": "libssl-dev", "sqlite3.h": "libsqlite3-dev",
    "curl": "libcurl4-openssl-dev", "pcap.h": "libpcap-dev", "pcap": "libpcap-dev", "zlib.h": "zlib1g-dev",
    "X11": "libx11-dev", "GL": "libgl-dev", "alsa": "libasound2-dev", "libudev.h": "libudev-dev",
    "libpq-fe.h": "libpq-dev", "systemd": "libsystemd-dev",
    "security/pam_appl.h": "libpam0g-dev", "security/pam_modules.h": "libpam0g-dev",
    "gpgme.h": "libgpgme-dev", "btrfs": "libbtrfs-dev", "zmq.h": "libzmq3-dev", "magic.h": "libmagic-dev",
    "vips": "libvips-dev", "libsecret": "libsecret-1-dev", "ffi.h": "libffi-dev", "bzlib.h": "libbz2-dev",
    "lzma.h": "liblzma-dev", "zstd.h": "libzstd-dev", "readline": "libreadline-dev",
    "ncurses.h": "libncurses-dev", "curses.h": "libncurses-dev", "fuse.h": "libfuse-dev",
    "opus": "libopus-dev", "libusb-1.0": "libusb-1.0-0-dev", "xkbcommon": "libxkbcommon-dev",
    "seccomp.h": "libseccomp-dev", "libvirt": "libvirt-dev", "leveldb": "libleveldb-dev",
    "rocksdb": "librocksdb-dev", "olm": "libolm-dev",
}

# In the words of Rust's pkg-config crate (with and without the program), pkg-config itself and node-gyp, for
# `"glib-2.0 >= 2.48"`, `dbus-1`, `openssl`.
_BY_PKG_CONFIG = re.compile(
    r"\bCould not run `[^`\n]{0,300}?pkg-config\"?[^`\n]{0,100}?[ \"']([A-Za-z][\w.+-]{0,40})[\"']?"
    r"(?: [\"'][^`\n]{0,80})?`"
    r"|\bThe system library `([\w.+-]{1,40})` required by crate `"
    r"|\bPackage '?([\w.+-]{1,40}?)'?,? (?:required by '[^'\n]{0,80}', )?(?:was )?not found in the "
    r"pkg-config search path\b"
    r"|^No package '([\w.+-]{1,40})' found", re.MULTILINE)
_BY_LINKER = re.compile(
    r"\b(?:ld|lld)\b[^\n]{0,80}: (?:error: unable to find library|cannot find) -l:?"
    r"([\w.+-]{1,40}?)(?=$|[:\s])", re.MULTILINE)
_BY_HEADER = re.compile(r"\bfatal error: '?([\w.+-]{1,40})(/[\w.+/-]{1,80})?'?"
                        r"(?:: No such file or directory| file not found)\b")
_BY_WORDS = tuple((re.compile(says), package) for says, package in (
    (r"\bCould not find directory of OpenSSL installation\b|\bCould not find openssl via pkg-config\b",
     "libssl-dev"),
    (r"\bUnable to find libclang\b", "libclang-dev"),
    (r"\bCould not find `protoc`|\bprotoc failed: program not found\b", "protobuf-compiler"),
    (r"\bis `cmake` not installed\?|\bfailed to execute command: [^\n]{0,80}\bcmake\b", "cmake"),
    (r"\bThe pkg-config command could not be found\b|\bpkg-config: (?:command )?not found\b"
     r"|\"pkg-config\": executable file not found in", "pkg-config"),
    (r"\bNASM command not found\b|\bUnable to find nasm\b", "nasm")))
# What builds a project for these languages. pip has its own rules for what doesn't build (evidence.py), and
# who compiles C by hand is told what for.
_BUILDERS = {"cargo", "go", "npm", "npx", "yarn", "pnpm", "bun", "bunx", "node", "make", "just", "task",
             "wasm-pack", "trunk", "tauri", "deno"}


def lacking(output: str) -> dict[str, str]:
    """Ubuntu's packages for what a build didn't find, by its last words, and the name of the library or the
    folder of headers, "" for a program."""
    said = "\n".join(output.split("\n")[-200:])[-40_000:]
    said = said.replace('\\"', '"').replace("\\n", "\n")  # as Rust's `unwrap()` shows a text
    found = {package: "" for says, package in _BY_WORDS if says.search(said)}
    for name in ["".join(m) for m in _BY_PKG_CONFIG.findall(said)] + _BY_LINKER.findall(said):
        found.setdefault(_package(name), name)
    for first, rest in _BY_HEADER.findall(said):
        if f'#include "{first}{rest}"' in said:
            continue  # with quotes it is one of the project's own
        found.setdefault(_HEADERS.get(first) or _HEADERS.get(first + rest, ""), first)
    return {package: name for package, name in found.items() if package}


def _package(name: str) -> str:
    """`webkit2gtk-4.1`, `dbus-1`, `gtk+-3.0`, `gdk-3.0`"""
    name = name.lower()
    return _PACKAGES.get(name) or _PACKAGES.get(re.sub(r"[-.]?\d+(?:\.\d+)*$", "", name), "")


# Whether the repo around the shell has or makes a library, a header or a folder of that name itself.
_MAKES = """cd "$(git rev-parse --show-toplevel 2>/dev/null || pwd)" && for n in {names}; do
  b=${n#lib}; b=${b%.h}
  find . -name node_modules -prune -o -name target -prune -o \\( -name "lib$b.*" -o -name "$b.h" \\
    -o -type d \\( -name "$b" -o -name "lib$b" \\) \\) -print -quit | grep -q . ||
  grep -rqsIE --include='[Mm]akefile*' --include='*.mk' --include=CMakeLists.txt \\
    "(^|[^a-z0-9_])(lib$b[.]|$b[.]h)" . &&
  echo makes-it; done; echo looked"""


# With -q a lock file that isn't there doesn't make it a failure.
_USES_WEBKIT = ("grep -qsE '^name = \"(webkit2gtk|wry)\"' Cargo.lock */Cargo.lock */*/Cargo.lock "
                "../Cargo.lock && echo webkit")


class Libraries:
    """What unrot installed of them for one README."""

    def __init__(self, readme: str) -> None:
        self._readme = readme
        self._there: set[str] = set()
        self._tries = 0

    def install(self, shell: Shell, output: str, command: str, line: int) -> str | None:
        """Installs what a command didn't find; the note on that, or None if it isn't for want of that."""
        if self._tries >= _MOST_TRIES or not any(
                c.name in _BUILDERS or c.name.startswith("./") or c.name in ("sh", "bash")
                for c in commands_in(command)):
            return None
        found = {x: name for x, name in lacking(output).items() if x not in self._there}
        packages = [*found]
        if not packages or packages == ["pkg-config"] and self._there:
            return None
        if names := " ".join(shlex.quote(x) for x in found.values() if x):
            told = shell.look(_MAKES.replace("{names}", names))
            if "makes-it" in told or "looked" not in told:
                return None
        self._tries += 1
        # Tauri's crates ask for one after the other, and each time all is compiled up to there.
        if "libglib2.0-dev" in packages and "webkit" in shell.look(_USES_WEBKIT):
            packages.append("libwebkit2gtk-4.1-dev")
        if any(x.startswith("lib") for x in packages) and "pkg-config" not in self._there:
            packages.append("pkg-config")
        packages = [*dict.fromkeys(packages)]
        self._there |= {*packages}
        names = " ".join(map(shlex.quote, packages))
        print(f"unrot: that needs {', '.join(packages)}; again, with it installed ...", file=sys.stderr)
        if "unrot-installed" not in shell.look(
                f"sudo apt-get -qq update && sudo DEBIAN_FRONTEND=noninteractive timeout {_INSTALL_TIME} "
                f"apt-get -qq install -y {names} >/dev/null && echo unrot-installed", _INSTALL_TIME + 60):
            return None
        named = [x for x in packages if x != "pkg-config"] or packages
        known = any(re.search(re.escape(name), self._readme, re.IGNORECASE)
                    for x in named for name in _names(x))
        them = "it" if len(named) == 1 else "them"
        return (f"line {line} needs {_listed(named)} from apt, and no command above it in the README "
                f"installs {them}{'' if known else ', nor does its text say so'}: unrot did")


def _names(package: str) -> set[str]:
    """What a README may call it: "curl" for libcurl4-openssl-dev, "alsa" for libasound2-dev."""
    return {re.sub(r"^lib(?!clang)|[-\d].*$", "", package),
            *(name for name, its in _PACKAGES.items() if its == package and len(name) > 2)}


def _listed(names: list[str]) -> str:
    *first, last = names
    return f"{', '.join(first)} and {last}" if first else last

