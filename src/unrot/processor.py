"""What was made for another kind of processor than this machine's.

unrot's container has the processor of the machine it runs on: arm64 on a new
Mac, x86_64 on most others. A README's download is often for one of the two
only. That is right for the readers it is meant for, and says nothing about
the README, so such a step couldn't be verified (docs/design.md, section 4).

Pure functions: they read what an error says. Whether a program really is for
another processor, its file tells (ShellSession.processor_of).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

# An ELF file's number for its processor, as the README of a download would call it.
_BY_NUMBER = {3: "x86", 21: "ppc64", 22: "s390x", 40: "arm", 62: "x86_64", 183: "arm64", 243: "riscv64"}
_ALSO_CALLED = {"amd64": "x86_64", "x64": "x86_64", "x86-64": "x86_64", "aarch64": "arm64", "armhf": "arm",
                "armv6l": "arm", "armv7l": "arm", "i386": "x86", "i686": "x86", "ppc64le": "ppc64",
                "ppc64el": "ppc64"}
_A_PROCESSOR = r"(?:x86[_-]64|amd64|x64|aarch64|arm64|armhf|armv[67]l|i[36]86|riscv64|ppc64(?:le|el)?|s390x)"


@dataclass(frozen=True)
class Clue:
    what: str
    """The program or package file that the error is about, "" if it doesn't say."""
    made_for: str
    """The processor that it is for, "" if only the file can tell."""
    end: int
    """Where in the output it says so."""


def name(called: str) -> str:
    """One name for each processor: arm64 for "aarch64"."""
    return _ALSO_CALLED.get(called.lower(), called.lower())


def of_program(start: Iterable[int]) -> str:
    """The processor that a Linux program is for, from the first 20 bytes of its file; "" if it is none."""
    data = bytes(start)
    if len(data) < 20 or data[:4] != b"\x7fELF":
        return ""
    number = int.from_bytes(data[18:20], "big" if data[5] == 2 else "little")
    return _BY_NUMBER.get(number, "unknown")


def is_other(made_for: str, ours: str) -> bool:
    """Whether what is for one processor can't be for the other. An x86_64 machine can run programs for
    x86, so if one doesn't start there, that isn't why."""
    return bool(made_for and ours) and made_for != ours and (made_for, ours) != ("x86", "x86_64")


# The kernel's "Exec format error", as the shells, sudo, env, make and languages pass it on. It can also be
# about a file that is no program at all.
_CANT_EXECUTE = re.compile(
    r"(?:^|[\s:'\"\u2018])(?P<a>[^\s:'\"\u2018\u2019]+)['\"\u2019]?: (?:cannot execute binary file: )?"
    r"[Ee]xec format error[ \t]*(?:\(os error 8\))?$"
    r"|\bExec format error: '(?P<b>[^'\n]+)'"
    r"|\bspawn (?P<c>\S+) ENOEXEC\b"
    # sudo, env and make then give it to `sh`, as if it were a script: "./demo: 1: Syntax error: ..."
    r"|^(?P<d>[^\s:]+): \d+: (?:Syntax error: |cannot open |[^\n]*: (?:not found|File name too long)$)[^\n]*",
    re.MULTILINE)
# What starts programs for x86_64 on an ARM Mac (Rosetta) or elsewhere (QEMU) lacks their part of the system.
_EMULATED = re.compile(
    r"^[ \t]*rosetta error: failed to open elf at (?:/[\w.]+){0,5}/ld-(?:linux|musl)-(?P<a>x86[-_]64)\b"
    rf"|^[ \t]*(?:/[^\s:]*/)?qemu-(?P<b>{_A_PROCESSOR})(?:-static)?: Could not open '(?:/[\w.]+){{0,5}}/ld-",
    re.MULTILINE)
# bash, below that: "block.sh: line 4:   134 Trace/breakpoint trap   demo --version"
_TRAPPED = re.compile(r": line \d+: +\d+ Trace/breakpoint trap +(?:\(core dumped\) +)?(?:sudo )?"
                      r"([^\s;|&()]+)")
_DPKG = re.compile(r"^dpkg: error processing (?:archive|package) (\S+) \(--\w+\):\n"
                   rf"[ \t]*package architecture \(({_A_PROCESSOR})\) does not match system \([\w-]+\)",
                   re.MULTILINE)
# apt takes the file, and then finds nothing that it needs.
_APT = re.compile(rf"^ ([\w.+-]+):({_A_PROCESSOR}) : (?:Pre-)?Depends: ", re.MULTILINE)
_APT_GIVES_UP = re.compile(r"^E: (?:Unable to correct problems|Unmet dependencies)[^\n]*", re.MULTILINE)
_WHEEL = re.compile(r"^ERROR: (\S+\.whl) is not a supported wheel on this platform\."
                    r"|\bA path \((\S+\.whl)\) dependency is incompatible with the current platform",
                    re.MULTILINE)
_OTHER_SYSTEM = re.compile(r"macosx|win(?:32|_)")
_FOR_LINUX = re.compile(rf"(?:many|musl)?linux(?:_?\d+){{0,3}}_({_A_PROCESSOR})")


def _of_wheel(file: str) -> str:
    """The processor or system that a wheel is for, by its name; "" if for any."""
    tags = file.removesuffix(".whl").rpartition("-")[2]
    if _OTHER_SYSTEM.match(tags):
        return "macOS" if tags.startswith("macosx") else "Windows"
    processors = {name(m[1]) if (m := _FOR_LINUX.fullmatch(tag)) else "" for tag in tags.split(".")}
    return processors.pop() if len(processors) == 1 else ""


def clue(output: str) -> Clue | None:
    """The last thing in a command's output that says or may mean that something is for another processor."""
    found: list[Clue] = []
    for m in _CANT_EXECUTE.finditer(output):
        found.append(Clue(m["a"] or m["b"] or m["c"] or m["d"], "", m.end()))
    for m in _EMULATED.finditer(output):
        by = _TRAPPED.search(output, m.end())
        found.append(Clue(by[1] if by else "", name(m["a"] or m["b"]), by.end() if by else m.end()))
    found += [Clue(m[1], name(m[2]), m.end()) for m in _DPKG.finditer(output)]
    if (ends := [m.end() for m in _APT_GIVES_UP.finditer(output)]) and (
            needs := [m for m in _APT.finditer(output) if m.end() < ends[-1]]):
        found.append(Clue(needs[-1][1], name(needs[-1][2]), ends[-1]))
    for m in _WHEEL.finditer(output):
        file = m[1] or m[2]
        if made_for := _of_wheel(file):
            found.append(Clue(file, made_for, m.end()))
    return max(found, key=lambda c: c.end, default=None)


# How a README finds out what to download, or a script of its own.
_ASKS = re.compile(r"\buname -[mpa]\b|\bdpkg --print-architecture\b|\barch\b|\bHOSTTYPE\b")
_NOT_THERE = re.compile(
    r"^curl: \(22\) [^\n]* 404$|^\S*(?: [\d: -]*)?ERROR 404: Not Found\.$"
    r"|^ *ERROR: HTTP error 404 while getting ", re.MULTILINE)
# Nothing else that would run again: only a variable, or what tells the system and its processor.
_ADDRESS = re.compile(r"""(?<![^\s"'=])(["']?)(https?://(?:[^\s"'`\\()|;&<>$]"""
                      r"""|\$(?:\((?:uname -[smp]|arch|dpkg --print-architecture)\)|(?!\()))+)"""
                      r"""\1(?=[\s|;&>)]|$)""")


def not_there(output: str) -> bool:
    """Whether curl, wget or pip says that a download isn't there (404)."""
    return _NOT_THERE.search(output) is not None


def asked_address(output: str, command: str, before: str) -> str | None:
    """The one address, as the README's command has it, of a download that isn't there (404), if it is put
    together from what the machine says of its processor: `https://x.dev/demo-$(uname -m).tgz`."""
    if not not_there(output) or not _ASKS.search(f"{before}\n{command}"):
        return None
    found = [m[2] for m in _ADDRESS.finditer(command)]
    # In single quotes the shell leaves it as it is.
    return found[0] if len(found) == 1 and "$" in found[0] and f"'{found[0]}" not in command else None


# What the same address says for x86_64: many a project calls it amd64 or x64.
_OURS_IN = re.compile(r"(?<![A-Za-z0-9])(?:aarch64|arm64)(?![A-Za-z0-9])")


def for_x86_64(address: str, asked: str) -> list[str]:
    """What the address of a download for arm64 would be for x86_64; none if it doesn't name the processor.
    `asked`: as the README has it. If `uname -m` is in there, nothing can have turned its answer into another
    name: it never says amd64, so a file that is only called that is there for nobody."""
    if not _OURS_IN.search(address):
        return []
    names = (["x86_64"] if re.search(r"\$\((?:uname|arch)\b", asked) else
             ["amd64"] if "$(dpkg " in asked else ["x86_64", "amd64", "x64"])
    return [_OURS_IN.sub(called, address) for called in names]


def in_words(what: str, made_for: str, ours: str) -> str:
    """`demo is for another kind of processor (x86_64) than unrot's container (arm64)`"""
    file = (what.rstrip("/").rpartition("/")[2] or "the program")[:80]
    if made_for in ("macOS", "Windows"):
        return f"{file} is for {made_for}, not for Linux"
    kind = "" if made_for == "unknown" else f" ({made_for})"
    return f"{file} is for another kind of processor{kind} than unrot's container ({ours})"
