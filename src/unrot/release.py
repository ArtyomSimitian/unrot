"""The project's own program, for a README that runs it and has no command that installs it: its reader
follows a link to the download page. unrot takes the latest release from GitHub, or builds a Go program from
the repo's own copy, says so in a note, and goes on (docs/design.md, section 4)."""

from __future__ import annotations

import re
import shlex
import sys
from collections.abc import Callable, Collection, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Protocol

from unrot.check import package_name
from unrot.evidence import installs_build
from unrot.installs import commands, own_programs, parse_install
from unrot.planner import Step
from unrot.published import Published
from unrot.report import clean
from unrot.runner import TEMPLATE_DIR, BlockResult
from unrot.verdict import COMMON_TOOLS, installs, installs_repo


class Shell(Protocol):
    """What this needs of a ShellSession."""

    def fetch(self, tool: str, command: str) -> str: ...


_NAME = re.compile(r"[A-Za-z0-9_][\w.-]{0,99}")
_SLUG = re.compile(r"[\w.-]{1,100}/[\w.-]{1,100}")
_NPM_NAME = re.compile(r"(?:@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*")
_GITHUB = "https://github.com"
_MARK = "unrot-release "

# Runs in the container, with the tool, the repo and the folder to put it in. The pages and not the API, which
# answers only 60 questions an hour from one address. Everything here is a stranger's: one file
# with the program's own name comes out of an archive, and only if it is a program for this machine.
_FETCH = r'''
import bz2, gzip, html, io, lzma, os, platform, re, sys, tarfile, urllib.parse, urllib.request, zipfile
tool, slug, to, github = sys.argv[1:]
MOST = 300 << 20
arm = platform.machine() in ("aarch64", "arm64")
site = f"{github}/{slug}/releases/"

def get(url, most):
    ask = urllib.request.Request(url, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(ask, timeout=30) as page:
        data = page.read(most + 1)
        if len(data) > most:
            sys.exit(1)
        return page.url, data

where, _ = get(site + "latest", 20 << 20)
tag = where.partition("/releases/tag/")[2]
if not tag:
    sys.exit(1)
page = get(site + "expanded_assets/" + tag, 20 << 20)[1].decode("utf-8", "replace")
links = re.findall(r'href="(/[^"/]+/[^"/]+/releases/download/[^"]+)"', page)
OURS = {"aarch64", "arm64", "armv8", "arm64v8"} if arm else {"amd64", "x64", "64bit", "linux64", "x86-64"}
OTHERS = {"amd64", "x64", "x86-64", "aarch64", "arm64", "armv8", "arm64v8", "386", "i386", "i686", "x86",
          "32bit", "linux32", "arm", "armv5", "armv6", "armv6l", "armv7", "armv7l", "armhf", "armv6hf",
          "armv7hf", "riscv64", "ppc64", "ppc64le", "powerpc64le", "s390x", "mips", "mipsle", "mips64",
          "mips64le", "loong64", "loongarch64", "sparc64"} - OURS
PLAIN = OURS | {"linux", "unknown", "gnu", "musl", "static", "bin", "cli", "release", "ubuntu"}
ENDS = (".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz", ".zip", ".gz", ".xz", ".bz2")

def parts(name):
    return [x for x in re.split(r"[-_.+]+", re.sub("x86[-_]64", "x8664", name.lower())) if x]

def rank(link):
    """How well an asset's name fits, the lowest first; None if it doesn't."""
    name = urllib.parse.unquote(html.unescape(link.rpartition("/")[2]))
    end = next((e for e in ENDS if name.lower().endswith(e)), "")
    own = name[:len(name) - len(end)] if end else name
    if not own.lower().startswith((tool.lower(), slug.partition("/")[2].lower())):
        return None
    had = [x.replace("x8664", "x86-64") for x in parts(own)]
    words = {*had}
    if words & OTHERS or not ("linux" in words or "linux64" in words) or not words & OURS and arm:
        return None
    mine = {*parts(tool), *parts(slug.partition("/")[2])}
    more = [x for x in had if x not in PLAIN and x not in mine and not re.fullmatch(r"v?\d+\w{0,9}", x)]
    return len(more), not words & OURS, "musl" in words, ENDS.index(end) if end else len(ENDS), name

def program(data, name):
    """Whether these are the bytes of a program that runs here."""
    if data[:2] == b"#!":
        return True
    return data[:5] == b"\x7fELF\x02" and data[18:20] == (b"\xb7\0" if arm else b"\x3e\0")

def files(name, data):
    """The files in what was downloaded, with their names."""
    low = name.lower()
    if low.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for f in z.infolist()[:20000]:
                if not f.is_dir() and f.file_size <= MOST:
                    yield f.filename, lambda f=f: z.open(f).read(MOST)
    elif low.endswith((".tar.gz", ".tgz", ".tar.xz", ".txz", ".tar.bz2", ".tbz")):
        with tarfile.open(fileobj=io.BytesIO(data), mode="r|*") as t:
            for f in t:
                if f.isfile() and f.size <= MOST:
                    yield f.name, lambda f=f: t.extractfile(f).read()
    else:
        opener = {".gz": gzip, ".xz": lzma, ".bz2": bz2}.get(os.path.splitext(low)[1])
        yield tool, lambda: opener.open(io.BytesIO(data)).read(MOST) if opener else data

ranked = sorted((r, link) for link in dict.fromkeys(links) if (r := rank(link)) is not None)
for r, link in ranked[:2]:
    if r[0] > 0:
        break  # of something else: demo-server, demo-rdma
    data = get(github + html.unescape(link), MOST)[1]
    for name, read in files(r[-1], data):
        if name.rpartition("/")[2] == tool and program(found := read(), name):
            os.makedirs(to, exist_ok=True)
            with open(f"{to}/.{tool}.new", "wb") as f:
                f.write(found)
            os.chmod(f"{to}/.{tool}.new", 0o755)
            os.replace(f"{to}/.{tool}.new", f"{to}/{tool}")
            print("\nunrot-release release " + urllib.parse.unquote(tag)[:100] + " from GitHub")
            sys.exit(0)
sys.exit(1)
'''


# The README's words for it: "Get it from the [releases](...) page", or that link under "Installation". A bare
# link to the releases is often a changelog.
_PAGE = re.compile(r"/releases(?![\w-])|\breleases? page\b", re.IGNORECASE)
_BINARY = re.compile(r"\bpre-?(?:built|compiled)\b|\b(?:binar(?:y|ies)|executables?)\b", re.IGNORECASE)
_GETS = re.compile(r"\b(?:download|install|grab|get)|\bput\b"
                   r"|安装|下载|安裝|下載|ダウンロード|インストール", re.IGNORECASE)


def says_how(markdown: str) -> bool:
    """Whether the README's text says that its program is there to download."""
    under = False  # a heading such as "Installation"
    for line in markdown.split("\n"):
        line = line[:2000]
        if re.match(r" {0,3}#{1,6}\s", line):
            under = _GETS.search(line) is not None
        if (under or _GETS.search(line)) and (_PAGE.search(line) or _BINARY.search(line)):
            return True
    return False


# What may install it, too, whatever its name.
_RUNS_SCRIPT = re.compile(r"\|\s*(?:sudo\s+)?(?:ba|da|z)?sh\b|<\(\s*(?:curl|wget)\b"
                          r"|\binstall\.sh\b|\bnpm link\b")

_DOWNLOADS = re.compile(r"/releases/(?:latest|download|tag)\b|\bgh release download\b")


class OwnProgram:
    """Gets the project's own programs for one README, and knows what it got."""

    def __init__(self, slug: str, own: Collection[str], ours: Published, markdown: str,
                 root: Path, built: Callable[[str], bool], go_main: Callable[[str], bool]) -> None:
        """`slug`: its `owner/repo` on GitHub, if known. `own`: what the package is called (package_name).
        `root`: our copy of the repo. `built`, `go_main`: whether a program seems to be the repo's, and a
        folder has a Go program (cli.py)."""
        self._slug, self._own, self._ours, self._markdown = slug, own, ours, markdown
        self._root, self._built, self._go_main = root, built, go_main
        self._tried: set[str] = set()
        self.got: dict[str, str] = {}  # and what of, as in BlockResult.own_release
        self.notes: list[str] = []

    def get(self, shell: Shell, tool: str, steps: Collection[Step], line: int) -> bool:
        """Gets a program that the README line needs, if it is one of the repo's own, and the README
        says how to get it, but not by a command that ran or still will: one that does,
        and left it missing, is the README's to answer for. Whether it is there now."""
        if tool in self._tried or tool in COMMON_TOOLS or not _NAME.fullmatch(tool):
            return False
        self._tried.add(tool)
        folder = self._go_folder(tool)
        if not (tool in self._ours.programs or folder is not None
                or package_name(tool) in self._own and self._built(tool)):
            return False
        script, shown = "\n".join(s.script or "" for s in steps), "\n".join(s.block.text for s in steps)
        if (self._is_got_by(tool, script, shown) or installs(tool, script) or installs_repo(script)
                or installs_build(script, tool) or _RUNS_SCRIPT.search(script)
                or tool in own_programs(script, self._ours)
                or not (says_how(self._markdown) or installs(tool, self._markdown))):
            return False
        print(f"unrot: {tool} is the project's own; getting it as its reader would ...", file=sys.stderr)
        for command in self._ways(tool, folder):
            if found := re.search(rf"^{_MARK}(.*)$", shell.fetch(tool, command), re.MULTILINE):
                source = clean(found[1].strip())
                self.got[tool] = source or "what it built from the repo"
                self.notes.append(
                    f"line {line} needs `{tool}`, the project's own program, and no command that unrot could "
                    "run installs it. So unrot " + (f"took {source}" if source else "built it from the repo"))
                return True
        return False

    def _is_got_by(self, tool: str, script: str, shown: str) -> bool:
        """Whether a command of the README gets a release of the project, or its package, even if that
        doesn't put the program on the PATH: then the README forgets to say how."""
        if _DOWNLOADS.search(shown) or self._slug and re.search(
                rf"[/:]{re.escape(self._slug)}/(?:archive|raw)\b"
                rf"|raw\.githubusercontent\.com/{re.escape(self._slug)}/\S*"
                rf"(?:\.sh\b|/(?:install|setup|get|bin|{re.escape(tool)})(?![\w-]))", shown, re.IGNORECASE):
            return True
        names = {*self._own, *map(package_name, (*self._ours.node, *self._ours.rust, *self._ours.packages))}
        return any(names & {package_name(p.partition("[")[0]) for p in install.packages}
                   for c in commands(script) for words in c.parts
                   if (install := parse_install(words)) is not None)

    def _go_folder(self, tool: str) -> str | None:
        """The folder of the Go program of this name."""
        for module, folder in self._ours.go.items():
            last = re.sub(r"/v\d+$", "", module).rpartition("/")[2]
            for below in (f"{folder}/cmd/{tool}", *([folder] if last == tool else [])):
                if (self._root / below).is_dir() and self._go_main(below):
                    return below
        return None

    def _ways(self, tool: str, folder: str | None) -> Iterator[str]:
        """The sh scripts that may put the program into the folder `$to`, and say what it is."""
        name, whose = shlex.quote(tool), f"[/:]{re.escape(self._slug)}([.]git)?$"
        for package, has in self._ours.node.items():
            if tool in has and _NPM_NAME.fullmatch(package) and self._slug:
                # Another project may have the name there.
                yield (f"npm view {package} repository.url | grep -qiE {shlex.quote(whose)} && "
                       f'npm install -g --no-fund --no-audit --prefix "$to/../npm" {package} >/dev/null && '
                       f'ln -sfn "$to/../npm/bin/"{name} "$to/"{name} && '
                       f"printf '\\n{_MARK}%s\\n' \"{package} $(npm view {package} version) from npm\"")
        if _SLUG.fullmatch(self._slug):
            yield f'python3 -I -c {shlex.quote(_FETCH)} {name} {self._slug} "$to" {_GITHUB}'
        if folder is not None:
            yield (f"cd {TEMPLATE_DIR}/{shlex.quote(folder)} && go build -buildvcs=false "
                   f"-o \"$to/\"{name} . && printf '\\n{_MARK}\\n'")

    def marked(self, step: Step, result: BlockResult) -> BlockResult:
        """The result of a step that came after that. It may use the program through a script, or what an
        earlier step made with it."""
        if result.ok or not self.got:
            return result
        named = (tool for tool in self.got if re.search(
            rf"(?<![\w.-]){re.escape(tool)}(?![\w-])", step.script or ""))
        return replace(result, own_release=self.got[next(named, next(iter(self.got)))])
