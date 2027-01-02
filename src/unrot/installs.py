"""Install commands: which package a command installs with which tool.

Two planner rules use it (docs/design.md, 3.2):

- a README that offers one package through several installers gets the first
  one the image can run; the others are left out as alternatives;
- an install command that is only in prose is run, and the README is noted
  as not copy-pasteable.

Pure functions over the README's text. Every pattern here is linear: a
README can be 5 MiB of anything.
"""

from __future__ import annotations

import re
import shlex
from bisect import bisect_right
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import pairwise, takewhile

from unrot.check import CONDAS, is_installer, package_name
from unrot.parser import Block, InlineCode, first_heading
from unrot.published import Published
from unrot.rules import OTHER_SHELL_LANGS, WINDOWS_LANGS, Rules, for_other_os, for_this_os, names_ours
from unrot.script import Scanner, language, prompt, split_lines
from unrot.verdict import installs as mentions_install

# What the image has out of the box (design doc, section 5). Anything else
# (uv, conda, brew, docker, ...) counts only once the README installs it.
IN_IMAGE = {"pip", "npm", "cargo", "go", "apt", "source", "script"}
OTHER_OS_TOOLS = {"brew", "choco", "winget", "scoop", "dnf", "yum", "pacman", "zypper", "apk", "urpmi"}

# Tools that install a Python library, and ones that install a program or a
# system library, which that one may need: apt's graphviz isn't pip's.
_LIBRARY_TOOLS = {"pip", "uv", "poetry", "pdm", "pipenv"}
_SYSTEM_TOOLS = {"apt", "snap", "script"}

_MAX_COMMAND = 4000  # longer ones aren't install commands anyone types


@dataclass(frozen=True)
class Install:
    tool: str
    packages: frozenset[str]
    """Normalized names, extras included: "x", "x[cli]", or for the project
    itself "." and "-r requirements.txt"."""
    runs: bool = False
    """It also runs the package: uvx, `pipx run`, `docker run`."""
    program: bool = False
    """It installs a command, not a library: `uv tool install`, `npm i -g`."""
    origin: str = ""
    """Where from, if not the tool's own index: "git" for a URL, "source"
    for a folder. The same package from another place is another option."""
    project: bool = False
    """It sets up the project the shell is in: `uv sync`, `poetry install`."""

    @property
    def way(self) -> tuple[str, str]:
        return self.tool, self.origin

    @property
    def library(self) -> bool:
        return self.tool in _LIBRARY_TOOLS and not self.runs and not self.program


@dataclass(frozen=True)
class _Command:
    """One command of a script, with the lines it spans."""
    first: int  # 0-based script lines, inclusive
    last: int
    parts: tuple[tuple[str, ...], ...]
    """The words of each part between && ; and ||. Empty: not understood."""


# -- parsing ---------------------------------------------------------------------


def _name(package: str) -> str:
    return package_name(package).strip("-")


def _from_url(url: str) -> str | None:
    """The repo name in a git or archive URL, or an #egg= name."""
    url, _, fragment = url.partition("#")
    for item in fragment.split("&"):
        if item.startswith("egg="):
            return _requirement(item[4:])
    segments = [s for s in url.split("://", 1)[-1].split("/") if s]
    if len(segments) < 3:
        return None
    return _name(segments[2].split("@", 1)[0].removesuffix(".git")) or None


_REQUIREMENT = re.compile(r"([A-Za-z0-9][\w.-]*)\s*(?:\[([\w\s,.-]*)\])?\s*(?:$|[=<>~!;@ ])")


_DIRECT = re.compile(r"([A-Za-z0-9][\w.-]*\s*(?:\[[\w\s,.-]*\])?)\s*@")


def _requirement(word: str) -> str | None:
    """`Foo_Bar[b,a]>=1` -> "foo-bar[a,b]"; "./x[dev]" -> ".[dev]"."""
    if word.startswith("."):
        path, bracket, extras = word.partition("[")
        if path not in (".", "./"):
            return None
        return "." + (f"[{_extras(extras.rstrip(']'))}]" if bracket else "")
    if "://" in word:
        named = _DIRECT.match(word)  # foo @ https://..., foo[bar]@git+https://...
        return _requirement(named[1]) if named else _from_url(word)
    m = _REQUIREMENT.match(word)
    if not m:
        return None
    return _name(m[1]) + (f"[{_extras(m[2])}]" if m[2] else "")


def _extras(text: str) -> str:
    return ",".join(sorted(_name(e.strip()) for e in text.split(",") if e.strip()))


# Options that take the next word as their value, per tool.
_VALUES: dict[str, set[str]] = {
    "pip": {"-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-c", "--constraint", "-t",
            "--target", "--prefix", "--root", "--platform", "--python-version", "--only-binary",
            "--no-binary", "--progress-bar", "--trusted-host", "--timeout", "--retries", "--proxy",
            "--config-settings", "-C", "--upgrade-strategy", "--cache-dir", "--log", "--src", "--abi",
            "--implementation", "--python", "--use-feature", "--use-deprecated", "--report", "--cert"},
    "uv": {"-i", "--index-url", "--extra-index-url", "--index", "--default-index", "-f", "--find-links",
           "-c", "--constraint", "-p", "--python", "--with", "--torch-backend", "--prerelease",
           "--resolution", "--from", "--index-strategy", "--refresh-package", "--directory", "--project",
           "--optional", "--package", "--bounds", "-m", "--marker", "--rev", "--tag", "--branch",
           "--python-version", "--python-platform", "--exclude-newer", "--link-mode", "-C",
           "--config-setting", "-P", "--upgrade-package", "--reinstall-package", "-t", "--target", "--prefix",
           "--only-binary", "--cache-dir", "-w", "--with-editable", "--with-requirements", "--env-file",
           "--constraints", "--overrides", "--allow-insecure-host", "--keyring-provider"},
    "pipx": {"--python", "--pip-args", "-i", "--index-url", "--preinstall", "--suffix", "--spec"},
    "conda": {"-c", "--channel", "-n", "--name", "-p", "--prefix", "--solver"},
    "npm": {"--prefix", "--registry", "--tag", "-w", "--workspace"},
    "poetry": {"-G", "--group", "-E", "--extras", "--source", "--python"},
    "pdm": {"-G", "-dG", "--group", "-p", "--project"},
    "pipenv": {"--python", "-i", "--index", "--pypi-mirror", "--categories", "--extra-pip-args"},
    "pixi": {"-c", "--channel", "-f", "--feature", "--platform", "-e", "--environment"},
    "cargo": {"--git", "--branch", "--tag", "--rev", "--path", "--version", "--vers", "-F", "--features",
              "--profile", "--root", "--target", "--registry", "-j", "--jobs", "--bin"},
    "go": {"-tags", "-ldflags", "-o"},
    "deno": {"-n", "--name", "--root", "-c", "--config", "--import-map", "--lock"},
    "mise": {"-e", "--env", "-p", "--path", "-j", "--jobs"},
    "apt": {"-t", "-o"},
    "docker": {"-v", "--volume", "-p", "--publish", "-e", "--env", "--name", "--gpus", "--network", "--net",
               "--shm-size", "--ipc", "-u", "--user", "-w", "--workdir", "--entrypoint", "--mount",
               "--platform", "--restart", "--env-file", "-h", "--hostname", "-l", "--label", "-m", "--memory",
               "--cpus", "--add-host", "--device", "--runtime", "--security-opt", "--cap-add", "--ulimit",
               "--tmpfs", "--pid", "--expose", "--dns", "--link", "--volumes-from", "--log-driver"},
}
# (words after the tool) that install the packages named next.
_VERBS: dict[str, tuple[tuple[str, ...], ...]] = {
    "pip": (("install",),),
    "uv": (("pip", "install"), ("tool", "install"), ("tool", "run"), ("add",)),
    "pipx": (("install",), ("run",)),
    "easy_install": ((),),
    "conda": (("install",),),
    "npm": (("install",), ("i",), ("add",)),
    "yarn": (("global", "add"), ("add",)),
    "pnpm": (("add",), ("install",), ("i",)),
    "bun": (("add",), ("install",), ("i",)),
    "vlt": (("install",), ("i",), ("add",)),
    "poetry": (("add",),),
    "pdm": (("add",),),
    "pipenv": (("install",),),
    "pixi": (("global", "install"), ("add",)),
    "cargo": (("install",),),
    "go": (("install",), ("get",)),
    "cargo-binstall": ((),),
    "deno": (("install",), ("add",)),
    "mise": (("use",),),
    "volta": (("install",),),
    "bower": (("install",),),
    "brew": (("install",),),
    "docker": (("run",), ("pull",)),
    "apt": (("install",),),
    "snap": (("install",),),
    "choco": (("install",),),
    "winget": (("install",),),
    "scoop": (("install",),),
    "dnf": (("install",),),
    "yum": (("install",),),
    "zypper": (("install",), ("in",)),
    "apk": (("add",),),
    "urpmi": ((),),
    "pacman": (("-S",), ("-Sy",), ("-Syu",)),
}
_NPM_LIKE = {"npm", "yarn", "pnpm", "bun"}
_SAME_TOOL = {"pip3": "pip", "apt-get": "apt", "micromamba": "mamba"}
_PIP = re.compile(r"pip3?(?:\.\d+)?$")
_PYTHON = re.compile(r"python[\d.]*$")
_ASSIGNMENT = re.compile(r"[A-Za-z_]\w*=")
# A variable, a placeholder, a redirection: not a package we can name.
_NOT_A_NAME = re.compile(r"[$*{}`]|^[<>]+$|<[A-Za-z]|\.\.\.")


def _unwrap(words: tuple[str, ...]) -> tuple[str, ...]:
    """Without `sudo`, env assignments and `python -m`."""
    i = 0
    while i < len(words):
        if _ASSIGNMENT.match(words[i]):
            i += 1
        elif words[i] == "sudo":
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 1
        elif _PYTHON.match(words[i]) and words[i + 1 : i + 2] == ("-m",):
            i += 2
        else:
            break
    return words[i:]


def _tool(words: tuple[str, ...]) -> str:
    word = words[0] if words else ""
    return "pip" if _PIP.match(word) else _SAME_TOOL.get(word, word)


# Commands that install the project from its own files, with all it needs.
_PROJECT_INSTALLS = {("uv", "sync"), ("poetry", "install"), ("pdm", "install"), ("pdm", "sync"),
                     ("pipenv", "install"), ("pipenv", "sync"), ("pixi", "install"), ("rye", "sync")}
_CONDA_ENV = {(tool, "env", "create") for tool in ("conda", "mamba", "micromamba")}
_ELSEWHERE = {"--directory", "--project", "-C", "-p", "--manifest-path"}  # another project than this one
_PROJECT = "\0project"  # no shell word: marks one of these as another way to install (_mark_projects)


def _installs_project(words: tuple[str, ...]) -> bool:
    bare = _unwrap(words)
    if words[-1:] == (_PROJECT,):
        return True
    if bare[:3] in _CONDA_ENV:  # `-f baselines/environment.yml` is for something else
        return "-p" not in bare and not any("/" in w.removeprefix("./") for w in bare)
    if bare[:2] not in _PROJECT_INSTALLS or any(w.split("=", 1)[0] in _ELSEWHERE for w in bare):
        return False
    # `pipenv install requests` is about a package.
    return bare[0] != "pipenv" or all(w.startswith("-") for w in bare[2:])


def _project_install(words: tuple[str, ...]) -> Install | None:
    if not _installs_project(words):
        return None
    return Install(_tool(_unwrap(words)), frozenset({"."}), origin="source", project=True)


_SMITHERY = re.compile(r"npx (?:-\S+ )*@smithery/cli(?:@\S+)? install (?:@?[\w.-]+/)?([\w.-]+)")


def parse_install(words: tuple[str, ...]) -> Install | None:
    """The install a command does, or None if it isn't one we can name."""
    if script := _piped_script(words):
        return Install("script", script)
    words = _unwrap(words)
    if words[-1:] == (_PROJECT,):
        return _project_install(words)
    if words[1:2] == ("setup.py",) and _PYTHON.match(words[0]) and {"install", "develop"} & set(words):
        return Install("pip", frozenset({"."}), origin="source")
    if m := _SMITHERY.match(" ".join(words)):  # it sets up an MCP server in the reader's AI client
        return Install("smithery", frozenset({_name(m[1])}))
    tool = _tool(words)
    if tool == "uvx":
        tool, words = "uv", ("uv", "tool", "run", *words[1:])
    if words[:2] == ("cargo", "binstall"):  # a program of its own, which cargo doesn't bring
        tool, words = "cargo-binstall", words[1:]
    values = _VALUES.get({"mamba": "conda", "cargo-binstall": "cargo"}.get(tool, tool), set())
    args = list(words[1:])
    while args and args[0].startswith("-") and tool != "pacman":  # `apt-get -y install`
        del args[: 2 if args[0] in values else 1]
    verb = next((v for v in _VERBS.get("conda" if tool == "mamba" else tool, ())
                 if tuple(args[: len(v)]) == v), None)
    if verb is None:
        return None
    one = verb[-1:] == ("run",)  # only the first word is the package, the rest is its arguments
    packages: set[str] = set()
    extras: list[str] = []
    i = len(verb)
    while i < len(args):
        word = args[i]
        i += 1
        if tool in ("pip", "uv", "pipenv") and i < len(args) and word in (
                "-r", "--requirement", "--requirements"):
            packages.add(f"-r {args[i]}")
            i += 1
        elif tool in ("pip", "uv") and i < len(args) and word in ("--group", "--extra"):
            if verb == ("add",):  # `uv add --group dev x` is about x, and `uv add --extra y x` about x[y]
                extras += [args[i]] if word == "--extra" else []
            else:  # `pip install --group dev`: what the folder's pyproject.toml lists there
                packages.add(f"-r {args[i]}")
            i += 1
        elif tool == "cargo" and word == "--git" and i < len(args):
            packages.add(_from_url(args[i]) or "")
            i += 1
        elif word.startswith("-"):
            i += word in values
        else:
            if _NOT_A_NAME.search(word):
                return None
            packages.add(_package(tool, word) or "")
            if one:
                break
    if "" in packages or not packages:
        return None
    if extras:
        named = (p.partition("[") for p in packages)
        packages = {f"{name}[{_extras(','.join((*extras, more.rstrip(']'))))}]" for name, _, more in named}
    origin = ""
    if all(p.startswith(".") for p in packages):
        origin = "source"
    elif tool in ("pip", "uv", "pipx", "pipenv") and any("://" in w for w in _targets(args, values)):
        origin = "git"
    everywhere = not {"-g", "--global", "--location=global"}.isdisjoint(words)
    program = verb[:1] == ("tool",) or (tool in _NPM_LIKE and (everywhere or verb[:1] == ("global",)))
    return Install(tool, frozenset(packages), runs=one, program=program, origin=origin)


def puts_beside(words: tuple[str, ...]) -> tuple[str, set[str]]:
    """A program, and what a command adds to the environment that it has of its own, a plugin say:
    `pipx inject x y`, `uv tool install x --with y`."""
    bare = _unwrap(words)
    if bare[:2] == ("pipx", "inject"):
        to, *found = [*_targets(list(bare[2:]), _VALUES["pipx"]), ""]
    elif bare[:3] == ("uv", "tool", "install"):
        to = next(_targets(list(bare[3:]), {*_VALUES["uv"], "--with"}), "")
        found = [name for a, b in pairwise((*bare, "")) if a == "--with" or a.startswith("--with=")
                 for name in (b if a == "--with" else a[7:]).split(",")]
    else:
        return "", set()
    program, *added = [(_requirement(w) or "").split("[", 1)[0] for w in (to, *found)]
    return program, {name for name in added if name and name[0] != "."}


def _targets(args: list[str], values: set[str]) -> Iterator[str]:
    """The arguments that aren't options or their values. `-e` has one, but
    it is a target: `pip install -e git+https://...`."""
    skip = False
    for word in args:
        if not skip and not word.startswith("-"):
            yield word
        skip = word in values


def _package(tool: str, word: str) -> str | None:
    if tool in ("pip", "uv", "pipx", "poetry", "pdm", "pipenv"):
        return _requirement(word.split("@", 1)[0] if tool == "uv" and "://" not in word else word)
    if tool in ("conda", "mamba", "pixi"):
        return _requirement(word.rsplit("::", 1)[-1])
    if tool in ("deno", "mise"):  # npm:x, jsr:@std/x, cargo:x, ubi:owner/x
        index, _, name = word.rpartition(":")
        if "/" in index or name.startswith("//"):
            return None
        word = name if name.startswith("@") else name.rsplit("/", 1)[-1]
    if tool in ("npm", "yarn", "pnpm", "bun", "vlt", "bower", "deno", "mise"):
        scope, slash, name = word.rpartition("/")
        return f"{scope}{slash}{name.split('@', 1)[0]}".lower() if name else None
    if tool == "docker":
        return _name(word.rsplit("/", 1)[-1].split("@", 1)[0].split(":", 1)[0])
    if tool == "go":
        return _name(word.split("@", 1)[0].rstrip("/").rsplit("/", 1)[-1])
    return _name(word.rsplit("/", 1)[-1].split("=", 1)[0])  # brew taps, apt, cargo, ...


# Words in the URL of an install script that don't say what it installs.
_NO_NAME = re.compile(r"(?:(?:un)?install(?:er|ation)?(?:-.*)?|setup|get(?:-.*)?|quick-?start|run|bootstrap|"
                      r"sh|bash|scripts?|bin|cli|latest|stable|main|master|releases?|downloads?|static|public|"
                      r"assets|files|(?:linux|unix|macos|darwin)(?:-.*)?|x86-64|amd64|arm64|aarch64|v?\d[\w-]*)?$")


def _piped_script(words: tuple[str, ...]) -> frozenset[str] | None:
    """`curl https://.../tool/install.sh | sh`: the names in the URL, any
    of which may be what it installs. The host's only if the path has no
    other: x.dev/install.sh installs x, x.dev/wizard/setup.sh doesn't."""
    if not words or words[0] not in ("curl", "wget") or "|" not in words:
        return None
    after = _unwrap(words[words.index("|") + 1 :])
    if not after or after[0].rsplit("/", 1)[-1] not in ("sh", "bash", "zsh"):
        return None
    url = next((w for w in words if w.startswith(("https://", "http://"))), None)
    if url is None:
        return None
    host, _, path = url.split("://", 1)[1].partition("/")
    path, _, query = path.partition("?")
    names = {_name(s) for s in re.split(r"[/.:]+", path)}
    hosts = {_name(s) for s in re.split(r"[.:]+", host)}
    if all(_NO_NAME.match(s) or any(h in s.split("-") for h in hosts) for s in names):
        names |= hosts
    names |= {_name(s) for s in re.split(r"[=&]+", query)}
    return frozenset(names - {"", "install", "sh", "com", "org", "io", "dev", "main", "master", "www"})


_SUBSTITUTION = re.compile(r"\$\([^()]*\)")
_SEPARATORS = {"&&", ";", "||", "&"}


def _words(text: str) -> tuple[tuple[str, ...], ...]:
    """The words of each part of a one-line command; () if it isn't plain
    enough to understand (a loop, a heredoc, a subshell)."""
    text = text.replace("\\\n", " ").strip()
    if "\n" in text or len(text) > _MAX_COMMAND:
        return ()
    text = _SUBSTITUTION.sub("$_", text)  # `-v $(pwd):/data` is one word
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""  # a "#" inside a word (git+https://...#egg=x) isn't a comment
    parts: list[tuple[str, ...]] = []
    part: list[str] = []
    try:
        for word in lexer:
            if word.startswith("#"):
                break
            if word in _SEPARATORS:
                parts.append(tuple(part))
                part = []
            elif word in ("(", ")", ";;"):
                return ()
            else:
                part.append(word)
    except ValueError:
        return ()
    parts.append(tuple(part))
    return tuple(p for p in parts if p)


def commands(script: str) -> Iterator[_Command]:
    """The script's commands; comments and blank lines between them aren't."""
    lines = split_lines(script)
    first = 0
    scan: Scanner | None = None
    for i, line in enumerate(lines):
        if scan is None:
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            first, scan = i, Scanner()
        scan.feed(line)
        if not scan.needs_more() or i == len(lines) - 1:
            yield _Command(first, i, _words("\n".join(lines[first : i + 1])))
            scan = None


# -- alternatives ----------------------------------------------------------------


def _is_setup(words: tuple[str, ...]) -> bool:
    """Commands that only prepare an install: pointless without it."""
    bare = _unwrap(words)
    if not bare:
        return True
    if bare[0] in ("cd", "mkdir", "source", ".", "echo", "venv", "virtualenv", "ensurepip"):
        return True
    if bare[:2] in (("uv", "venv"), ("brew", "update"), ("apt", "update"), ("apt-get", "update"),
                    ("conda", "create"), ("conda", "activate"), ("git", "pull"), ("git", "checkout"),
                    ("git", "submodule"), ("gh", "repo")) or bare[:3] in _CONDA_ENV:
        return True
    found = parse_install(words)
    return found is not None and found.tool == "pip" and found.packages <= {"pip", "setuptools", "wheel"}


def _writes(words: tuple[str, ...]) -> bool:
    """`echo "X=1" > settings.env`, which later commands may read."""
    return any(w.startswith(">") for w in words)


# -d, -itd, -p 80:80
_SERVICE = re.compile(r"-[it]*d[it]*$|--detach$|-p|--publish")


def _is_service(words: tuple[str, ...], own: str | None, services: Collection[str] = ()) -> bool:
    """`docker run -d redis`, or `docker pull redis` if the README starts it
    like that (`services`): an image of Docker's own library, not of this
    project. It is the server that pip's redis talks to, not another way to
    install that."""
    bare = _unwrap(words)
    if bare[:1] != ("docker",):
        return False
    image = next(_targets(list(bare[2:]), _VALUES["docker"]), "")
    package = _package("docker", image)
    return "/" not in image and package != own and (
        any(map(_SERVICE.match, bare[2:])) or bare[1:2] == ("pull",) and package in services)


def _services(parsed: list[list[_Command]], own: str | None) -> set[str]:
    """The images that the README runs as a server of their own: with -d or
    -p, or, if it has a `docker compose up`, the ones it pulls for that."""
    parts = [_unwrap(words) for cmds in parsed for c in cmds for words in c.parts]
    composes = any("up" in w and (w[:2] == ("docker", "compose") or w[:1] == ("docker-compose",))
                   for w in parts)
    return {_package("docker", next(_targets(list(w[2:]), _VALUES["docker"]), "")) or ""
            for w in parts if _is_service(w, own) or (composes and w[:2] == ("docker", "pull"))}


def _from_source(cmds: list[_Command]) -> Install | None:
    """A block that is only `git clone URL`, `cd`, `pip install .`: another
    way to install that repo's package."""
    cloned: str | None = None
    found: Install | None = None
    moves = 0
    others = False  # `pip install -r requirements.txt`
    for command in cmds:
        for words in command.parts or [("?",)]:
            bare = _unwrap(words)
            if bare[:1] == ("cd",):
                moves += 1 + (len(bare) == 2 and "/" in bare[1].strip("./"))
            if bare[:2] == ("git", "clone") and cloned is None:
                url = next((w for w in bare[2:] if "://" in w or w.startswith("git@")), "")
                cloned = _from_url(url.replace(":", "/", 1) if url.startswith("git@") else url)
                if url.startswith("git@"):
                    cloned = _name(url.rsplit("/", 1)[-1].removesuffix(".git"))
                if not cloned:
                    return None
            elif bare[:3] in _CONDA_ENV:
                pass  # for the install after it
            elif cloned and (i := _project_install(words) or parse_install(words)) and all(
                    map(_LOCAL.match, i.packages)):
                if (i.project and others) or (found and found.project != i.project):
                    return None  # another way to do that, or a step more
                if i.project and moves != 1:
                    return None  # an example's folder, or none
                others |= i.origin != "source"
                if i.origin == "source":
                    found = i
            elif not (_is_setup(words) or (found and found.project and _tool(bare) == found.tool)):
                return None
    if not cloned or found is None:
        return None
    return replace(found, packages=frozenset(cloned + p[1:] for p in found.packages if p.startswith(".")))


def _clones(cmds: list[_Command]) -> set[str]:
    """The folder names this block's `git clone`s make."""
    return {w.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").lower() for c in cmds for words in c.parts
            if _unwrap(words)[:2] == ("git", "clone") for w in words[2:] if "/" in w}


@dataclass(frozen=True)
class _Option:
    step: int
    command: int
    """Position among the step's commands."""
    line: int  # README line
    install: Install
    available: bool
    through: int = -1
    """The last step, if it goes on over several (from source)."""
    ours: bool = True
    """Not under "# Windows" and the like."""


@dataclass(frozen=True)
class Candidate:
    """What a block runs, as this module needs it."""
    text: str
    lines: tuple[int, ...]
    """README line of each script line."""
    headings: tuple[str, ...]
    prose: str = ""
    """The paragraph before it."""
    forced: bool = False
    """<!-- unrot: run -->: nothing in it is left out."""


@dataclass(frozen=True)
class LeftOut:
    first: int  # 0-based script lines, inclusive
    last: int
    instead: int
    """README line of the install that is run instead."""
    run: tuple[tuple[str, int], ...] | None = None
    """That install's lines, as (text, README line), if it comes later in
    the README but the rest of this block already needs it."""
    cd: str | None = None
    """What is kept of `cd app && uv sync`."""


# Headings under which a README describes ways to install; "" is the text
# above its first section.
_INSTALLING = re.compile(r"install|set ?up|get(?:ting)?[ -]started|quick[ -]?start|requirements|docker|conda"
                         r"|安装|快速开始|安裝|instala|установк|インストール|セットアップ|설치|kurulum",
                         re.IGNORECASE)
# The same for a section inside one about something else ("Usage / Installation").
_INSTALL_HEADING = re.compile(r"\binstall(?:ation|ing)?\b|安装", re.IGNORECASE)
# "The project itself", in whatever folder the shell is in: only the same
# thing within one section.
_LOCAL = re.compile(r"[.]|-r ")
# Where an install from source is a contributor's step of its own, not one
# more way to install.
_CONTRIBUTING = re.compile(r"contribut|\bdevelop(?:ment|ers?|ing)?\b(?! version| on )|\bhacking\b|开发|贡献"
                           r"|^\W*(?:\d+\W+)?dev (?:setup|environment|install\w*)\b",
                           re.IGNORECASE)
# The same in other languages: "Instalación para desarrollo".
_DEVELOPING = re.compile(r"desarroll|desenvolv|développe|entwickl|sviluppa|разработ|開発|開發|개발",
                         re.IGNORECASE)


# A README whose title is a logo may have only this one section with code.
_NO_TITLE = re.compile(r"(?:install(?:ation|ing)?|get(?:ting)? started|quick ?start)\W*$", re.IGNORECASE)
_WAY = re.compile(r"\b(?:install\w*|downloads?|pip|pipx|pypi|uv|poetry|pdm|pipenv|rye|conda|mamba|pixi|brew|"
                  r"homebrew|npm|yarn|pnpm|bun|docker|apt|snap|nix|cargo|source|git|linux|ubuntu|macos|windows)\b",
                  re.IGNORECASE)


def _parts_of(scripts: list[Candidate | None], all_headings: list[tuple[str, ...]]) -> list[str]:
    """The part of the README each script is in: its top-level section below
    the title, with all sections about installing taken as one."""
    tops = {h[:1] for h in all_headings}
    title = next(iter(tops)) if len(tops) == 1 else ()
    ways = {h[1] for h in all_headings if h[1:]}
    below = 1 if title and not (_NO_TITLE.match(title[0]) and all(map(_WAY.search, ways))) else 0
    out = []
    for script in scripts:
        section = script.headings[below:] if script else ()
        # "Usage / Installation" is about installing too, "Contributing /
        # Set up" is not.
        installing = section and (_INSTALLING.search(section[0]) or (
            any(map(_INSTALL_HEADING.search, section)) and not any(map(_CONTRIBUTING.search, section))))
        out.append("" if installing or not section else section[0])
    return out


class _Tools:
    """Which tools the image has, or the README installed so far."""

    def __init__(self) -> None:
        self.known = set(IN_IMAGE)
        self._ran: list[tuple[int, str]] = []
        self._looked: dict[str, int] = {}  # how many of those were searched for each tool
        self._since: dict[str, int] = {}  # the step that installs it

    def ran(self, step: int, text: str) -> None:
        self._ran.append((step, text))

    def installed(self, tool: str, by: int | None = None) -> bool:
        """`by` is a step: whether it is there once that one has run."""
        if tool not in self.known:
            for step, text in self._ran[self._looked.get(tool, 0):]:
                if mentions_install(tool, text):
                    self.known.add(tool)
                    self._since[tool] = step
                    break
            self._looked[tool] = len(self._ran)
        return tool in self.known and (by is None or self._since.get(tool, -1) <= by)


# "Or with uv:", "Alternatively, ...", "Or:"; not "Or-tools" or "Otherwise you may see".
# In Spanish and Italian "or" is one letter, which is "the" in Portuguese: only with a word after it.
_OR = re.compile(
    r"\W*(?:(?:or|oder|ou|или|veya)\b(?!-)|o (?:bien|con|usando|mediante|tramite)\b|oppure\b"
    r"|alternativ(?:ely|amente|ement|a)?\b|または|もしくは|或者|或(?=使用|用)|또는)"
    r"(?!.{0,200}\b(?:also|additionally)\b)", re.IGNORECASE)
_ANOTHER_ONE = re.compile(r"-g$|--global$|--pre$|-i$|--(?:extra-)?index-url|.*(?:[=<>~]=|://)")
_STEP = re.compile(r"\W*(?:step\b|\d+[.):])", re.IGNORECASE)  # "2. Install", which comes after 1
_WITH = r"con|com|usando|avec|mit|через|с"  # "with" and "using"
_RUNS = {(tool, "run") for tool in ("uv", "poetry", "pdm", "pipenv")}  # use a tool, don't install it


def _mark_projects(scripts: list[Candidate | None], parsed: list[list[_Command]], here: list[set[int]],
                   in_list: list[bool]) -> None:
    """Mark `uv sync` and the like as another way to do what the `pip install
    -e .` before or after it does. Only if the README says so, as it may be a
    step of its own, and if the tool isn't there. With the tool, it runs:
    later commands (`poetry run`) need it."""
    pip: list[tuple[int, int]] = []  # steps and commands with a pip install of the project
    found: list[tuple[int, int, int]] = []
    used = _used_folders(parsed)
    tools, ran = _Tools(), ""
    for n, script in enumerate(scripts):
        if script is None:
            continue
        lines = split_lines(script.text)
        for c, command in enumerate(parsed[n]):
            text = "\n".join(lines[command.first : command.last + 1])
            for p, words in enumerate(command.parts):
                if in_list[n] and _installs_project(words):
                    tool = _unwrap(words)[0]
                    if not (tools.installed(tool) or mentions_install(tool, text) or _may_install(tool, ran)):
                        found.append((n, c, p))
                elif in_list[n] and (i := parse_install(words)) and i.tool == "pip" and any(
                        map(_LOCAL.match, i.packages)):
                    pip.append((n, c))
            if command.first in here[n]:
                tools.ran(n, text)
                if not any(map(_installs_project, command.parts)) and not (
                        command.parts and all(_unwrap(w)[:2] in _RUNS for w in command.parts)):
                    ran = f"{ran}\n{text}"[-_MAX_COMMAND:]
    for n, c, p in found:
        words = parsed[n][c].parts[p]
        at = bisect_right(pip, (n, c))
        if not any(_is_other_way(scripts, parsed, (n, c), other, _unwrap(words)[0])
                   for other in pip[max(0, at - 1) : at + 1]) or _venv_needed(parsed, n, words, used):
            continue
        parts = list(parsed[n][c].parts)
        parts[p] = (*words, _PROJECT)
        parsed[n][c] = replace(parsed[n][c], parts=tuple(parts))


def _may_install(tool: str, ran: str) -> bool:
    """Whether the commands before may have installed it in a way that
    mentions_install() doesn't know: `mise use uv`, a Miniconda script."""
    names = r"conda|mamba|miniforge" if tool in CONDAS else rf"(?<![a-z]){re.escape(tool)}(?![a-z])"
    return re.search(names, ran, re.IGNORECASE) is not None


def _venv_needed(parsed: list[list[_Command]], n: int, words: tuple[str, ...], used: dict[str, int]) -> bool:
    """Whether a later block uses the .venv that `uv sync` makes, other than
    one right after it that only activates it (_leave_environments)."""
    last = used.get(".venv", -1) if _made([_Command(0, 0, (words,))], {"uv"}) else -1
    right_after = last == n + 1 and all(c.parts and all(map(_activates, c.parts)) for c in parsed[last])
    return last > n and not right_after


_lines_of = lru_cache(maxsize=2)(split_lines)  # asked for each command of a block


def _label(script: Candidate, cmds: list[_Command], c: int) -> str:
    """What introduces a command: the comment right above it, else the text
    before the block, if only a `cd` or the like comes first."""
    command = cmds[c]
    lines = _lines_of(script.text)
    above = lines[command.first - 1].strip() if command.first else ""
    if above.startswith("#"):
        return above.lstrip("# ")
    first = all(_unwrap(w)[:2] == ("git", "clone") or (_is_setup(w) and not parse_install(w))
                for before in cmds[:c] for w in before.parts or [("?",)])
    return script.prose.strip() if first else ""


# "uv add x  # or: pip install x" is about its own line, not the one above.
_ALSO_SHOWN = re.compile(r"\b(?:pip3?|pipx|uvx?|conda|poetry|pdm|npm|npx|brew)\b.* \S", re.IGNORECASE)


def _gets_the_project(o: _Option, other: _Option, programs: Collection[str]) -> bool:
    """`pip install requests` and `python demo.py`, "Or install it from PyPI": `pipx install demo`."""
    if o.install.tool != "pipx" and not (o.install.tool == "uv" and o.install.program):
        return False  # `poetry add demo` is for a project of the reader's
    return not o.install.origin and any(p.split("[")[0] in programs for p in o.install.packages) and (
        other.install.tool == "pip" and not other.install.origin and not any(
            _LOCAL.match(p) or p.split("[")[0] in programs for p in other.install.packages))


def _said_or(scripts: list[Candidate | None], parsed: list[list[_Command]], options: list[_Option],
             in_list: list[bool], programs: Collection[str]) -> Iterator[tuple[_Option, _Option]]:
    """Installs that the README joins with "or", whatever their packages are
    called: `pip install x`, "# Or from source", `uv pip install -e .`. Of
    two of them, the one whose tool isn't there, and the other. If both are there and get
    the same in one block ("# Or for you only", `pip install --user x`), the second."""
    before: _Option | None = None
    last_available: _Option | None = None
    # A name that easy_install spells another way is the README's mistake.
    ours = (o for o in options if o.ours and o.command >= 0 and o.install.tool != "easy_install")
    for o in sorted(ours, key=lambda o: (o.step, o.command)):
        script = scripts[o.step]
        assert script is not None
        if before is not None and before.step != o.step and not (
                before.step == o.step - 1 and in_list[before.step] and in_list[o.step]):
            before = last_available = None
        line = _lines_of(script.text)[parsed[o.step][o.command].last]
        beside = re.search(r"\s#+\s*([^#(]+)", line)
        if before is not None and (before.step, before.command) != (o.step, o.command) and (
                _OR.match(_label(script, parsed[o.step], o.command))
                or beside and _OR.match(beside[1]) and not _ALSO_SHOWN.search(beside[1])):
            if o.available and not before.available:
                yield before, o
            elif last_available is not None and not o.available:
                if not _gets_the_project(o, last_available, programs):
                    yield o, last_available
            elif (last_available is not None and last_available.step == o.step
                    and last_available.install.way == o.install.way
                    and last_available.install.packages == o.install.packages
                    # Another version, index or place is a step of its own.
                    and not any(_ANOTHER_ONE.match(w)
                                for part in parsed[o.step][o.command].parts for w in part)
                    and _OR.match(_label(script, parsed[o.step], o.command))):
                yield o, last_available
                continue  # a third is one more way than the first
        before = o
        last_available = o if o.available else last_available


def _by_setuptools(scripts: list[Candidate | None], options: list[_Option],
                   kept: set[_Option]) -> Iterator[tuple[_Option, _Option]]:
    """`python setup.py install` under the heading "Setuptools", as client
    generators write it below the section on pip, and the pip install."""
    for o in options:
        heads = scripts[o.step].headings  # type: ignore[union-attr]
        if o.install.origin == "source" and heads[-1:] and heads[-1].strip().lower() == "setuptools":
            for way in options:
                theirs = scripts[way.step].headings  # type: ignore[union-attr]
                if way.step < o.step and way in kept and way.ours and way.available and (
                        way.install.tool == "pip" and way.install.origin != "source"
                        and theirs[:len(heads) - 1] == heads[:-1]):
                    yield o, way
                    break


def _the_same(conda: Install, ways: list[Install]) -> bool:
    """`x-y`, next to pip's `x[y]`, `x.py` next to `x`, `x-all` next to any `x[y]`: nothing else."""
    names: set[str] = set()
    for name, _, extras in (p.partition("[") for pip in ways for p in pip.packages):
        parts = [_name(e.strip()) for e in extras.rstrip("]").split(",") if e.strip()]
        names |= {name, *(f"{name}-{y}" for y in ("py", "python", *parts, *["all"] * bool(parts)))}
    return bool(conda.packages) and all(_name(p) in names for p in conda.packages)


_BY = r"\W*(?:or )?(?:with|via|using|from) \W*"
_BY_CONDA = re.compile(rf"{_BY}(?:conda|mamba)\b", re.IGNORECASE)
_BY_PIP = re.compile(rf"{_BY}(?:pip3?|pypi)\b", re.IGNORECASE)


def _by_conda(scripts: list[Candidate | None], parsed: list[list[_Command]], in_list: list[bool],
              options: list[_Option], kept: set[_Option]) -> Iterator[tuple[_Option, _Option]]:
    """"With pip:" `pip install 'x[y]'`, then "With conda:" `conda install x-y`: on
    conda-forge a package may have another name. Only in one section, and without conda."""
    pip: _Option | None = None
    ways: list[Install] = []  # all of that block
    step = -1  # the block with conda
    for o in options:
        script = scripts[o.step]
        if script is None or o.command < 0 or not in_list[o.step] or not o.ours:
            continue
        label = _label(script, parsed[o.step], o.command)[:80]
        if o.available and o.install.tool == "pip" and o in kept and _BY_PIP.match(label):
            pip = o
            ways = [way.install for way in options if way.step == o.step and way.install.tool == "pip"]
        elif pip is not None and not o.available and o.install.tool in CONDAS and (
                _the_same(o.install, ways)) and (o.step == step or _BY_CONDA.match(label)
                and script.headings == scripts[pip.step].headings):  # type: ignore[union-attr]
            step = o.step
            yield o, pip


# What sets conda up or looks something up, for an install.
_FOR_CONDA = {"config", "search", "repoquery", "update", "info", "list"}


def _conda_left_over(parsed: list[list[_Command]], options: list[_Option],
                     dropped: dict[int, list[tuple[_Option, _Option]]], keep: dict[int, set[int]]
                     ) -> dict[int, int]:
    """`conda config --add channels conda-forge`, where every `conda install` gives way to
    a `pip install`, and nothing else uses conda. {step: README line of the pip install}."""
    lines = [way.line for pairs in dropped.values() for o, way in pairs if o.install.tool in CONDAS]
    if not lines or any(o.available for o in options if o.install.tool in CONDAS):
        return {}
    gone = {(o.step, o.command) for pairs in dropped.values() for o, _ in pairs}
    out: dict[int, int] = {}
    for n, cmds in enumerate(parsed):
        found = [_unwrap(w)[:2] for c, command in enumerate(cmds) for w in command.parts or [("?",)]
                 if (n, c) not in gone or c in keep.get(n, set())]
        fits = [len(w) == 2 and w[0] in CONDAS and w[1] in _FOR_CONDA for w in found]
        if found and all(fits):
            out[n] = lines[0]
        elif any(w[:1] and w[0] in CONDAS and not fit for w, fit in zip(found, fits, strict=True)):
            return {}
    return out


# With a tool that runs it, and without: the same command.
_RUNNERS = ("uv run ", "uvx ", "pipx run ", "poetry run ", "pdm run ", "pipenv run ", "hatch run ")


def _said_or_run(scripts: list[Candidate | None], parsed: list[list[_Command]],
                 left: dict[int, list[LeftOut]]) -> dict[int, list[LeftOut]]:
    """`uv run demo`, "# Or", `demo`: the second does the same again, if the first runs."""
    out: dict[int, list[LeftOut]] = {}
    for n, script in enumerate(scripts):
        if script is None or script.forced:
            continue
        gone = {part.first for part in left.get(n, [])}
        for before, command in pairwise(parsed[n]):
            if len(before.parts) != 1 or len(command.parts) != 1 or before.first in gone:
                continue
            ways = [" ".join(c.parts[0]) for c in (before, command)]
            bare = {next((way[len(r):] for r in _RUNNERS if way.startswith(r)), way) for way in ways}
            above = _lines_of(script.text)[command.first - 1].strip()
            if ways[0] != ways[1] and len(bare) == 1 and above.startswith("#") and _OR.match(
                    above.lstrip("# ")):
                out.setdefault(n, []).append(
                    LeftOut(command.first, command.last, script.lines[before.first]))
    return out


def _runs_itself(words: tuple[str, ...], programs: Collection[str]) -> bool:
    """`pytest`, `python x.py` or a program of the repo's, not through `uv run`."""
    bare = _unwrap(words)
    before = words[:len(words) - len(bare)]
    return not parse_install(words) and (any(map(_PYTHON.match, (*before, *bare[:1]))) or (
        bare[:1] != () and (bare[0] == "pytest" or bare[0].lower() in programs)))


def _cloned_twice(scripts: list[Candidate | None], parsed: list[list[_Command]],
                  available: Callable[[str], bool], programs: Collection[str]) -> dict[int, int]:
    """`git clone x`, `cd x`, `uv sync`, then "Or with pip:" and a block that starts with the
    same clone, and only installs: run too, it would make a clone inside the first one. Not
    if later steps may need what only the second does. {step: README line of the first}."""
    out: dict[int, int] = {}
    for n, script in enumerate(scripts[1:], 1):
        before = scripts[n - 1]
        if script is None or before is None or script.forced or script.headings != before.headings or (
                not _OR.match(script.prose.strip())):
            continue
        one, two = ([w for c in cmds for w in c.parts or [("?",)]] for cmds in (parsed[n - 1], parsed[n]))
        if len(two) < 3 or one[:2] != two[:2] or two[0][:2] != ("git", "clone") or two[1][0] != "cd" or (
                not all(_installs_project(w) or parse_install(w) for w in two[2:])):
            continue
        tools = {_unwrap(w)[0] for w in one[2:] if _installs_project(w)}
        later = [w for cmds in parsed[n + 1:] for c in cmds for w in c.parts]
        runs = any(w[:2] == (tool, "run") for w in later for tool in tools)
        itself = any(_runs_itself(w, programs) for w in later)
        if runs and not itself or not any(available(_tool(_unwrap(w))) for w in two[2:]):
            out[n] = before.lines[parsed[n - 1][0].first]
    return out


_CHECKOUT = re.compile(
    r"\W*(?:or )?(?:[\w-]+ ){0,3}from (?:an? |the )?(?:[\w-]+ )?"
    r"(?:source|clone|checkout|repo(?:sitory)?|git)\b",
    re.IGNORECASE)


def _from_checkout(scripts: list[Candidate | None], parsed: list[list[_Command]], in_list: list[bool],
                   options: list[_Option], kept: set[_Option]) -> dict[int, int]:
    """`pip install x`, then "Or from a clone:" `uv sync` in the next block:
    another way to install, if uv isn't there. {step: README line of the first}."""
    out: dict[int, int] = {}
    for n, script in enumerate(scripts[1:], 1):
        if script is None or script.forced or not (in_list[n] and in_list[n - 1]) or not (
                _OR.match(script.prose.strip()) or _CHECKOUT.match(script.prose.strip()[:200])):
            continue
        words = [w for c in parsed[n] for w in c.parts or [("?",)]]
        if not words or not all(map(_installs_project, words)) or any(
                o.step == n and o.available for o in options):
            continue
        pip = next((o for o in options if o.step == n - 1 and o in kept and o.ours and o.available
                    and not any(map(_LOCAL.match, o.install.packages))), None)
        tool = _unwrap(words[0])[0]
        runs = any(w[:2] in ((tool, "run"), (tool, "shell")) for cmds in parsed[n + 1:]
                   for c in cmds for w in c.parts or ())
        if pip is not None and tool not in ("pip", "pip3", "python", "python3") and not runs:
            out[n] = pip.line
    return out


def _is_other_way(scripts: list[Candidate | None], parsed: list[list[_Command]], project: tuple[int, int],
                  pip: tuple[int, int], tool: str) -> bool:
    """Whether the README offers these two as ways to do the same: the later
    one starts with "Or", is under a heading that is just its tool's name, or
    each has a heading or label for its tool.

    "With uv:" is enough on its own, but not for conda: `conda env create`
    is as often the step before the `pip install -e .`."""
    ours, theirs = scripts[project[0]], scripts[pip[0]]
    assert ours is not None and theirs is not None
    own, other = _label(ours, parsed[project[0]], project[1]), _label(theirs, parsed[pip[0]], pip[1])
    if _OR.match(own if project > pip else other):
        return True
    named = r"conda|mamba" if tool in CONDAS else rf"\b{re.escape(tool)}\b"
    heads, others = ours.headings, theirs.headings
    if len(heads) == len(others) and heads != others and heads[:-1] == others[:-1] and not (
            _STEP.match(heads[-1]) or _STEP.match(others[-1])):
        if re.search(named, heads[-1], re.IGNORECASE) and re.search(r"\bpip\b", others[-1], re.IGNORECASE):
            return True
    if tool in CONDAS:
        return False
    # "#### pip" or "### With uv" below the other one.
    last, before, its = (heads, others, named) if project > pip else (others, heads, r"pip")
    if last and last[-1:] != before[-1:] and re.fullmatch(
            rf"\W*(?:(?:install(?:ation|ing)? )?(?:with|using|via|{_WITH}) )?(?:{its})\W*", last[-1],
            re.IGNORECASE):
        return True
    return len(own) <= 80 and not _STEP.match(own) and re.search(
        rf"^\W*(?:(?:if|when) you (?:use|have|prefer) |(?:install )?(?:with|using|via) )?{named}", own,
        re.IGNORECASE) is not None and re.search(r"\bpip\b", other) is not None


def _join_projects(groups: dict[tuple[object, str], list[_Option]], options: list[_Option],
                   folder_of: Callable[[_Option], object]) -> None:
    """`uv sync` also does what `pip install -e .[dev]` and `pip install -r
    requirements.txt` do: put it with those if nothing else does the same."""
    pip: dict[object, _Option] = {}
    for o in options:
        if o.available and o.ours and o.install.tool == "pip" and (
                o.install.origin == "source" or "-r requirements.txt" in o.install.packages):
            pip.setdefault(folder_of(o), o)
    if not pip:
        return
    for key, group in list(groups.items()):
        projects = [o for o in group if o.install.project and o.command >= 0]
        if not projects or any(o.available for o in group):
            continue
        for o in projects:
            if (other := pip.get(folder_of(o))) is not None:
                target = next((g for g in groups.values() if other in g), None)
                if target is not None and target is not group:
                    group.remove(o)
                    target.append(o)
        if not group:
            del groups[key]


def _two_languages(a: _Option, b: _Option) -> bool:
    """`npm install x` and `pip install x`: a JavaScript and a Python
    library, not two ways to get one program (`npm install -g x`)."""
    return {a.install.tool, b.install.tool} == {"npm", "pip"} and not (a.install.program or b.install.program)


def _split_languages(groups: dict[tuple[object, str], list[_Option]]) -> None:
    """The same with several ways for each: `yarn add x`, and `pip install x` or `uv add x`. Only if all of
    them are for a library: a `brew install x` or `uvx x` beside them says that x is one program. And only
    if each has its npm or pip: `uv add x` also needs uv, and a project of the reader's own."""
    for (where, package), group in list(groups.items()):
        node = [o for o in group if o.install.tool in _NPM_LIKE and not o.install.program]
        rest = [o for o in group if o not in node]
        if all(o.install.library for o in rest) and {"npm", "pip"} <= {
                o.install.tool for o in group if o.available}:
            groups[where, package] = rest
            groups[where, f"{package} (npm)"] = node


# What brings a program of a name, and never the Python module of that name that pip has.
_NOT_PYTHONS = {"npm", "yarn", "pnpm", "bun", "cargo", "cargo-binstall", "go", "script", "apt", "pipx"}
_IMPORTS = re.compile(r"\b(?:import|from|python[\d.]* -m)\s{1,9}([A-Za-z_]\w*)")


def _join_conda(groups: dict[tuple[object, str], list[_Option]]) -> None:
    """conda has no extras: its `x` is another way to do pip's `x[cli]`. Only
    if conda isn't there; with it, pip adds the extra to conda's x."""
    extras: dict[tuple[object, str], list[_Option]] = {}
    for (where, package), group in groups.items():
        if "[" in package and any(o.available and o.ours for o in group):
            extras.setdefault((where, package.split("[", 1)[0]), group)
    for key, target in extras.items():
        group = groups.get(key, [])
        if not any(o.available for o in group):
            target += [o for o in group if o.install.tool in {*CONDAS, "pixi"}]
            group[:] = [o for o in group if o.install.tool not in {*CONDAS, "pixi"}]
            if not group:
                groups.pop(key, None)


def alternatives(scripts: list[Candidate | None], all_headings: list[tuple[str, ...]],
                 exists: Callable[[str], bool], programs: Collection[str] = ()) -> dict[int, list[LeftOut]]:
    """The commands to leave out, by position in `scripts`, because the
    README already installs the same package another way. Of several ways,
    the first whose tool the image has (or an earlier block installs) is
    kept, else the first one that is for this OS."""
    parts = _parts_of(scripts, all_headings)
    parsed = [list(commands(s.text)) if s else [] for s in scripts]
    options: list[_Option] = []
    of_repo: set[int] = set()  # options that install from the repo itself
    tools = _Tools()
    available = tools.installed

    # A title over everything isn't a section: "Robot Development Kit".
    titled = len({h[:1] for h in all_headings}) == 1 and not for_contributors(all_headings[0][:1])
    in_list = [s is not None and not parts[n] and not _CONTRIBUTING.search(
        " / ".join([*s.headings[titled:], s.prose])) and not any(map(_DEVELOPING.search, s.headings[titled:]))
        for n, s in enumerate(scripts)]
    here = [_here(s) for s in scripts]
    # Left out before anything else is chosen: what these blocks install doesn't count.
    shown_twice = _ssh_clones(scripts, parsed, here) | _environment_options(scripts, parsed, here)
    whole_blocks = parsed
    parsed = [[c for c in cmds if c.first not in shown_twice.get(n, {})] for n, cmds in enumerate(parsed)]
    _mark_projects(scripts, parsed, here, in_list)
    own = _own_name(parsed, parts, all_headings)
    services = _services(parsed, own)
    title = all_headings[0][0] if all_headings and all_headings[0] else ""
    entered, used = _entered(parsed), _used_folders(parsed)

    through = -1
    for n, script in enumerate(scripts):
        if script is None or n <= through:
            continue
        lines = split_lines(script.text)
        # From source is one of the ways to install only where the README
        # lists them, and only if no later step goes into the clone.
        listed = in_list[n]
        whole, end = _from_source_blocks(scripts, parsed, n) if listed else (None, n)
        if whole is not None and whole.project and (
                own not in whole.packages or available(whole.tool) or used.get(".venv", -1) > end):
            whole = None  # or the clone is for the other ways to install, too
        if whole is not None and not available(whole.tool) and _needs_clone(parsed, end + 1):
            whole = None
        if whole is not None and not any(entered.get(f, -1) > end for f in _clones(parsed[n])) and not any(
                used.get(f, -1) > end for m in range(n, end + 1) for f in _made(parsed[m], tools.known)):
            first, through = parsed[n][0], end
            options.append(_Option(n, -1, script.lines[first.first], whole, available(whole.tool), end,
                                   first.first in here[n]))
        else:
            for c, command in enumerate(parsed[n]):
                for words in command.parts:
                    if (found := parse_install(words)) is not None and not _is_service(words, own, services):
                        if found.tool == "pipenv" and available("pipenv"):
                            continue  # a later `pipenv run` needs what it installs
                        if found.origin == "source" and listed and own and not _clones(parsed[n]):
                            of_repo.add(len(options))
                        options.append(_Option(n, c, script.lines[command.first], found,
                                               available(found.tool), ours=command.first in here[n]))
                if command.first in here[n]:
                    tools.ran(n, "\n".join(lines[command.first : command.last + 1]))

    missing = {(o.step, parsed[o.step][o.command].first) for o in options
               if o.command >= 0 and not o.available and any(map(_LOCAL.match, o.install.packages))}
    names = {own or "", "-".join(re.findall(r"\w+", title.lower())), *re.findall(r"^[\w-]+", title.lower())}
    folders = _folders(scripts, parsed, names, missing, exists)
    names = names.union(*map(_clones, parsed))
    firsts: tuple[dict[str, int], dict[str, int]] = {}, {}
    for n, cmds in enumerate(parsed):
        goes = {_folder(words[1]) for c in cmds for words in c.parts if words[0] in _CD and words[1:]}
        for since, folder_names in zip(firsts, (_clones(cmds), goes), strict=True):
            for name in folder_names:
                since.setdefault(name, n)
    for k in of_repo if own else ():
        o = options[k]
        if folders[o.step].get(parsed[o.step][o.command].first, ".") == ".":
            packages = frozenset(f"{own}{p[1:]}" for p in o.install.packages)
            options[k] = replace(o, install=replace(o.install, packages=packages))

    def in_order(o: _Option) -> tuple[int, int, str]:
        return o.step, o.command, o.install.tool

    def folder_of(o: _Option) -> object:
        """The folder of the repo it is for, in this part of the README."""
        if o.command < 0:
            return "", next(reversed(folders[o.through].values()), ".")
        everywhere = in_list[o.step] and (o.install.library or o.install.project or (
            o.install.tool in ("pipx", "uv") and not o.available))
        section = "" if everywhere else scripts[o.step].headings  # type: ignore[union-attr]
        return section, folders[o.step].get(parsed[o.step][o.command].first, "")

    groups: dict[tuple[object, str], list[_Option]] = {}
    for o in options:
        if o.install.tool == "script" or (o.install.runs and parts[o.step]):
            continue  # `uvx x serve` under "Usage" is how to use x, not to install it
        for package in o.install.packages:
            where = folder_of(o) if _LOCAL.match(package) else parts[o.step]
            groups.setdefault((where, package), []).append(o)
    _join_projects(groups, options, folder_of)
    _join_conda(groups)
    for o in options:  # an install script joins the packages its URL names
        if o.install.tool == "script":
            for package in o.install.packages:
                if group := groups.get((parts[o.step], package)):
                    group.append(o)
    for (where, package), group in list(groups.items()):
        group.sort(key=in_order)
        if (package != own and any(o.install.tool in _SYSTEM_TOOLS and o.available for o in group)
                and any(o.install.library and o.available for o in group)):
            groups[where, package] = [o for o in group if o.install.library]
            # A name no package has: pip's is still the one that a later
            # `pip install` repeats.
            groups[where, f"{package} (system)"] = [o for o in group if not o.install.library]

    _split_languages(groups)

    kept: set[_Option] = set()
    instead: dict[_Option, set[_Option]] = {}
    imported = {_name(m): n for n, script in enumerate(scripts) if script  # and the last step that does
                for m in _IMPORTS.findall(script.text)}
    for group in groups.values():
        ours = [o for o in group if o.ours]
        if len({o.install.way for o in group}) == 1 or not ours:
            kept.update(group)  # the only way, or all for another OS, which is why they don't run
            continue
        # What these install is only on the PATH once the reader has set that up.
        others = [o for o in ours if o.install.tool not in ("deno", "mise")]
        chosen = next((o for o in [*others, *ours] if o.available), (others or ours)[0])
        for o in group:
            forced = scripts[o.step].forced  # type: ignore[union-attr]
            if o.install.way == chosen.install.way or _two_languages(o, chosen) or forced or (
                    o.available and o.install.tool == "pip" and (
                        chosen.install.tool in _NOT_PYTHONS or chosen.install.program)
                    and any(imported.get(p.split("[")[0], -1) >= o.step for p in o.install.packages)):
                kept.add(o)
            else:
                instead.setdefault(o, set()).add(chosen)

    for o, chosen in [*_said_or(scripts, parsed, options, in_list, programs),
                      *_by_setuptools(scripts, options, kept), *_by_conda(
                          scripts, parsed, in_list, options, kept)]:
        if o not in instead and not scripts[o.step].forced:  # type: ignore[union-attr]
            kept.discard(o)
            instead[o] = {chosen}

    dropped: dict[int, list[tuple[_Option, _Option]]] = {}
    for o in sorted(instead.keys() - kept, key=in_order):
        dropped.setdefault(o.step, []).extend((o, chosen) for chosen in sorted(instead[o], key=in_order))
    keep: dict[int, set[int]] = {}
    for o in kept:
        keep.setdefault(o.step, set()).add(o.command)
    out: dict[int, list[LeftOut]] = {}
    for n, pairs in dropped.items():
        if (last := pairs[0][0].through) > n:
            for m in range(n, last + 1):
                out[m] = [LeftOut(c.first, c.last, pairs[0][1].line) for c in parsed[m]]
            continue
        needed = any(used.get(f, -1) > n for f in _made(parsed[n], tools.known))
        if left := _left_out(parsed[n], pairs, keep.get(n, set()), needed):
            out[n] = _keep_cd(parsed, n, pairs[0][1], left, names, exists, *firsts)
    cloned_twice = _cloned_twice(scripts, parsed, available, programs)
    _leave_clones(scripts, parsed, dropped, out, cloned_twice)
    _leave_environments(scripts, parsed, out)
    _run_in_place(scripts, parsed, here, dropped, out)
    installed_by = _installed_by(groups, kept)
    repeats = _again(scripts, parsed, parts, installed_by)
    repeats |= _managed(parsed, parts, [pair for pairs in dropped.values() for pair in pairs], keep)
    repeats |= _from_checkout(scripts, parsed, in_list, options, kept)
    repeats |= _conda_left_over(parsed, options, dropped, keep) | cloned_twice
    repeats |= {n: line for n, line in _in_docker(parsed, parts, installed_by, own, services).items()
                if not available("docker", n)}
    same = _same_scripts(scripts, parsed, here, in_list, available)
    for more in (same, _said_or_run(scripts, parsed, {n: [*out.get(n, []), *same.get(n, [])]
                                                      for n in {*out, *same}})):
        for n, extra in more.items():
            gone = {part.first for part in out.get(n, [])}
            out[n] = sorted([*out.get(n, []), *(p for p in extra if p.first not in gone)],
                            key=lambda p: p.first)
    for n, line in _other_environments(scripts, parsed, used, available).items():
        out[n] = [LeftOut(c.first, c.last, line) for c in parsed[n]]
    moved_on: dict[int, int] = {}  # README lines that are left out in turn
    for n, line in repeats.items():
        if any(used.get(f, -1) > n for f in _made(parsed[n], tools.known)):
            continue  # a later block goes into its virtualenv
        if n not in out or len(out[n]) < len(parsed[n]):
            out[n] = [LeftOut(c.first, c.last, line) for c in parsed[n]]
            moved_on |= dict.fromkeys(scripts[n].lines, line)  # type: ignore[union-attr]
    left_lines = {scripts[n].lines[p.first]: p.instead  # type: ignore[union-attr]
                  for n, left in out.items() for p in left}
    for n, instead_of in shown_twice.items():
        gone = {i for part in out.get(n, []) for i in range(part.first, part.last + 1)}
        extra = [LeftOut(c.first, c.last, left_lines.get(instead_of[c.first], instead_of[c.first]))
                 for c in whole_blocks[n]
                 if c.first in instead_of and c.first not in gone]
        out[n] = sorted([*out.get(n, []), *extra], key=lambda p: p.first)
    _leave_deactivations(scripts, whole_blocks, out)
    return {n: [part if part.run else replace(part, instead=moved_on.get(part.instead, part.instead))
                for part in left]
            for n, left in out.items()}


def _npm_script(words: tuple[str, ...]) -> tuple[str, tuple[str, ...]]:
    """`yarn dev` and `npm run dev` -> their tool and ("dev",); `npm ci` and
    `yarn` -> ("install",); `npx x`, `pnpm dlx x` and `bunx x` -> ("\\0run", "x"),
    where `yarn create x` runs create-x, as do `deno init --npm x` and `deno create npm:x`; other
    commands as they are, with no tool."""
    bare = _unwrap(words)
    if bare[:3] == ("deno", "init", "--npm"):
        bare = ("deno", "create", *bare[3:])
    elif bare[:2] == ("deno", "create"):
        if not bare[2:] or not bare[2].startswith("npm:") or bare[3:4] not in ((), ("--",)):
            return "", words  # deno refuses `deno create npm:x my-app`, without the `--`
        bare = ("deno", "create", bare[2].removeprefix("npm:"), *bare[3:])
    runs = next((n for n in (1, 2) if bare[:n] in _NODE_RUNS), 0)
    if runs or bare[:2] in _NODE_MAKES:
        package, *rest = [w for w in bare[runs or 2:] if w not in _FOR_THE_RUNNER] or ["-"]
        if not package.startswith("-"):
            scope, slash, name = package.removesuffix("@latest").rpartition("/")
            made = f"{scope}{slash}{name if runs else f'create-{name}'}"
            return _NODE_RUNS.get(bare[:runs], bare[0]), ("\0run", made, *rest)
    if bare[:1] and bare[0] in _NPM_LIKE:
        args = bare[2:] if bare[1:2] == ("run",) else bare[1:]
        if args in ((), ("i",), ("ci",)):
            args = ("install",)
        if not args[0].startswith("-"):  # `yarn -v` is about yarn
            return bare[0], args
    return "", words


def _same_scripts(scripts: list[Candidate | None], parsed: list[list[_Command]], here: list[set[int]],
                  in_list: list[bool], available: Callable[[str, int], bool]) -> dict[int, list[LeftOut]]:
    """`npm install`, "or", `yarn install`; `npm run dev`, "or", `yarn dev`:
    the same script with another tool, in the same section. npm's runs, if
    the other tool isn't there yet. Only if both are in the same folder for sure:
    with no `cd` between them, or after the same `cd app` in blocks of their
    own."""
    npm: dict[object, tuple[int, int]] = {}
    others: list[tuple[int, _Command, str, list[object]]] = []
    moves = 0
    for n, script in enumerate(scripts):
        into: tuple[tuple[str, ...], ...] = ()
        for command in parsed[n] if script else []:
            assert script is not None
            if cds := tuple(words for words in command.parts if _CD.intersection(words)):
                moves += 1
                into += cds
                continue
            found = [_npm_script(words) for words in command.parts]
            tools = {tool for tool, _ in found if tool}
            if len(tools) != 1 or command.first not in here[n]:
                continue
            same = ("" if in_list[n] else script.headings, tuple(args for _, args in found))
            keys: list[object] = [(moves, same)]
            if into and not into[0][-1].startswith(".."):
                keys.append((into, same))
            if "npm" in tools:
                for key in keys:
                    npm.setdefault(key, (n, script.lines[command.first]))
            elif not script.forced:
                others.append((n, command, tools.pop(), keys))
    out: dict[int, list[LeftOut]] = {}
    for n, command, tool, keys in others:
        line = next((npm[key][1] for key in keys if key in npm), None)
        if line is not None and not available(tool, n):
            out.setdefault(n, []).append(LeftOut(command.first, command.last, line))
    return out


def _installed_by(groups: dict[tuple[object, str], list[_Option]],
                  kept: set[_Option]) -> dict[str, tuple[int, int]]:
    """For each package a kept command installs: the first step that shows
    how, and the README line of the install that runs. A step left out
    counts: the install that runs instead does so in its place."""
    done: dict[str, tuple[int, int]] = {}
    for (_, package), group in groups.items():
        runs = next((o for o in group if o in kept and o.ours and o.available and not o.install.runs), None)
        if runs is not None and not _LOCAL.match(package):
            found = (group[0].step, runs.line)
            done[package] = min(done.get(package, found), found)
    return done


def adds_to_project(script: str, names: Collection[str]) -> bool:
    """Whether a script adds one of these packages to a project it expects
    the shell to be in: `uv add x`, without a `uv init` or `cd` before it."""
    for words in (w for c in commands(script) for w in c.parts):
        bare = _unwrap(words)
        if bare[:1] in (("uv",), ("poetry",), ("pdm",)) and bare[1:2] == ("add",):
            found = parse_install(words)
            return found is not None and any(p.split("[", 1)[0] in names for p in found.packages)
        if bare[:1] and (bare[0] in _CD or bare[1:2] in (("init",), ("new",))):
            return False
    return False


_ITS_ENVIRONMENT = re.compile(r"-[np]|--(?:name|prefix)(?:=|$)")


def installs_into_active(script: str) -> bool:
    """Whether a script has conda install something into the environment that
    is active: `conda install x`, without `-n y` or a `conda activate y` before it."""
    for words in (w for c in commands(script) for w in c.parts):
        bare = _unwrap(words)
        if _enters_conda(words) or _activates(words) or words[:2] == ("source", "activate"):
            return False
        if bare[:1] in (("conda",), ("mamba",)) and bare[1:2] == ("install",):
            return not any(map(_ITS_ENVIRONMENT.match, bare[2:]))
    return False


# What runs a package that isn't installed, and the tool that brings it.
_NODE_RUNS = {("npx",): "npm", ("npm", "exec"): "npm", ("npm", "x"): "npm", ("pnpx",): "pnpm",
              ("pnpm", "dlx"): "pnpm", ("yarn", "dlx"): "yarn", ("bunx",): "bun", ("bun", "x"): "bun"}
_FOR_THE_RUNNER = {"-y", "--yes", "--bun", "--"}
_TO_A_CRATE = {"--path", "-p", "--package", "--manifest-path"}
_NODE_MAKES = {("npm", "create"), ("npm", "init"), ("npm", "innit"), ("yarn", "create"), ("pnpm", "create"),
               ("bun", "create"), ("deno", "create")}


def for_a_project_of(script: str, ours: Published, names: Collection[str], has_go: Callable[[str], bool]
                     ) -> tuple[str, bool] | None:
    """Whose project a script is about if it adds a package of the repo's to the one it
    expects the shell to be in: "npm", "go" or "cargo", and whether it only runs that package
    (`npx x`). None if it makes a project or goes somewhere before that. `names`: of
    the repo; `has_go`: whether one of its folders has a Go program."""
    for words in (w for c in commands(script) for w in c.parts):
        bare = _unwrap(words)
        args = [w for w in bare[2:] if not w.startswith("-")]
        if bare[:2] in _NODE_MAKES and args:
            scope, slash, name = args[0].rpartition("/")
            name = "-".join(filter(None, ("create", name.split("@", 1)[0])))
            return ("npm", True) if f"{scope}{slash}{name}".lower() in ours.node else None
        if (runs := next((n for n in (1, 2) if bare[:n] in _NODE_RUNS), 0)) and (
                package := next((w for w in bare[runs:] if not w.startswith("-")), None)):
            if _package("npm", package) in ours.node:
                return "npm", True
            continue
        found = parse_install(words)
        if found is not None and found.tool in ("npm", "yarn", "pnpm", "bun") and not found.program:
            if not {"-w", "--workspace", "--prefix", "-C", "--dir", "--cwd"}.isdisjoint(bare):
                return None
            if not found.packages.isdisjoint({*ours.node, *names}):  # `names`: what it builds, and publishes
                return "npm", False
        elif bare[:2] == ("go", "get") and any(_a_library(w, ours, has_go, "-tool" in bare) for w in args):
            return "go", False
        elif bare[:2] == ("cargo", "add") and _TO_A_CRATE.isdisjoint(bare) and any(
                w.split("@", 1)[0].lower().replace("_", "-") in ours.rust for w in args):
            return "cargo", False
        if bare[:1] and (bare[0] in _CD or bare[1:2] in (("init",), ("new",), ("create",))
                         or bare[:2] in (("git", "clone"), ("go", "mod"))):
            return None
    return None


def gets_go_program(script: str, ours: Published, has_go: Callable[[str], bool]) -> bool:
    """Whether all that a script does is to get a program of the repo's with `go get x/demo` or
    `go install x/demo`, without a version: in the repo that always works, but Go refuses it in any folder
    without a module, where the reader of an install section is."""
    found = [w for c in commands(script) for w in c.parts]
    return found != [] and all(
        words[:2] in (("go", "get"), ("go", "install"))
        and (paths := [w for w in words[2:] if w[:1] != "-"]) != []
        and all("@" not in p and _own_go(p, ours) is not None and not _a_library(p, ours, has_go, False)
                for p in paths) for words in found)


def _own_go(path: str, ours: Published) -> str | None:
    """The repo's own module that a Go path is in."""
    return next((module for module in ours.go if f"{path}/".startswith(f"{module}/")), None)


def _a_library(path: str, ours: Published, has_go: Callable[[str], bool], tool: bool) -> bool:
    """Whether `go get` of this path adds one of the repo's modules to a project. For a program
    it was the way to install that, before Go 1.17: that is about no project."""
    path = path.split("@", 1)[0]
    # github.com/me/demo is demo's first version, whatever its go.mod is at by now (.../demo/v3).
    modules = {**{re.sub(r"/v\d+$", "", module): folder for module, folder in ours.go.items()}, **ours.go}
    for name in sorted(modules, key=len, reverse=True):
        if path == name or path.startswith(f"{name}/"):
            below = path[len(name):].strip("/")
            if ".." in below.split("/"):
                return False
            return tool or below.endswith("...") or not has_go(f"{modules[name]}/{below}")
    return False


def own_programs(script: str, ours: Published) -> set[str]:
    """The commands that a script installs from the repo's published packages:
    `go install github.com/me/demo/cmd/dm@latest`, `npm install -g demo`, `cargo install demo`."""
    found: set[str] = set()
    for words in (w for c in commands(script) for w in c.parts):
        install = parse_install(words)
        if install is None:
            continue
        if install.tool == "go":
            for path in (w.split("@", 1)[0] for w in _unwrap(words)[2:] if "@" in w):
                if any(f"{path}/".startswith(f"{module}/") for module in ours.go):
                    found.add(re.sub(r"/v\d+$", "", path).rpartition("/")[2])
        else:
            packages = ours.rust if install.tool == "cargo" else ours.node if install.program else {}
            found |= {name for p in install.packages for name in packages.get(p, ())}
    return found


# From elsewhere than the usual index, or another version than its newest.
_OTHER_RELEASE = re.compile(
    r"-i$|--(?:[a-z-]*index[a-z-]*|registry|from|spec|vers|version|tag|git|path|branch|rev)(?:=|$)"
    r"|[^-].*(?:@(?!latest$)|[=<>~!]=|[<>])")


def installs_release(script: str, own: Collection[str], ours: Published) -> tuple[str, str] | None:
    """Which of the repo's own packages a script gets the last release of, and where from. None if it
    also installs the repo itself, or another version."""
    found: tuple[str, str] | None = None
    for words in (w for c in commands(script) for w in c.parts):
        install = parse_install(words)
        if install is None:
            continue
        if install.origin == "source" or install.project:
            return None
        args = _unwrap(words)[1:]
        if install.tool == "go":
            paths = [w.partition("@")[0] + "/" for w in args if "@" in w]
            here = next(((m, "its repo") for m in ours.go for p in paths if p.startswith(f"{m}/")), None)
        else:
            names, index = ((own, "PyPI") if install.tool in ("pip", "uv", "pipx") else
                            (ours.node, "npm") if install.tool in ("npm", "yarn", "pnpm", "bun") else
                            (ours.rust, "crates.io") if install.tool in ("cargo", "cargo-binstall") else
                            ((), ""))
            here = next(((name, index) for p in sorted(install.packages)
                         if (name := p.partition("[")[0]) in names), None)
        if here and (install.origin or any(map(_OTHER_RELEASE.match, args))):
            return None
        found = found or here
    return found


# "Development" or "Foo development setup" for the first heading, which may be
# the README's title: not "Robot Development Kit".
_ABOUT_CONTRIBUTING = re.compile(
    r"^\W*(?:\d+\W+)?contribut|contribut(?!ions? (?!welcome|guide|to\b|are\b)\w)|贡献|\bhacking on\b|"
    r"^\W*(?:\d+\W+)?(?:how to|(?:set(?:ting)?[ -]?up|running|installing)\b[^\n]{0,80})"
    r" develop(?:ment|ing)?\b(?:\W*$| (?:environment|set|server|mode|install))|"
    r"^\W*(?:\d+\W+)?(?:[\w.-]+ )?(?:for (?:local )?)?(?:hacking|develop(?:ment|ers?|ing))\W*(?:$|"
    r"(?:and|&|setup|set up|usage|guide|environment|install\w*|instructions|notes|mode|server|docs"
    r"|commands)\b)|"
    r"^\W*(?:\d+\W+)?(?:本地|二次)?开发(?:\W*$|指南|环境|说明|设置|与|和)", re.IGNORECASE)
# Not a README's "Testing", which may be what the project is for.
_TESTS = re.compile(
    r"^\W*(?:\d+\W+)?(?:how to )?run(?:ning)?(?: the| all| our)?(?: unit| integration)? tests?\b"
    r"|^\W*(?:\d+\W+)?(?:unit )?tests\W*$"
    r"|^\W*(?:\d+\W+)?build(?:ing)? (?:and|&) test(?:ing|s)?\b", re.IGNORECASE)
# "Development" and "Contributing" in other languages, as a whole heading.
_ABOUT_CONTRIBUTING_ELSEWHERE = re.compile(
    r"^\W*(?:\d+\W+)?(?:(?:lokale )?entwicklung|mitwirken|desarrollo(?: y [\w ]{1,30})?(?: local)?"
    r"|contribuir|desenvolvimento(?: local)?"
    r"|développement(?: local)?|contribuer|sviluppo(?: locale)?|contribuire"
    r"|(?:локальная )?разработка|участие в разработке"
    r"|работа над (?:исходным )?кодом|(?:本地)?開[發発]|貢獻|개발)\W*$", re.IGNORECASE)
# "OpenAPI client regeneration", "Regenerating the bindings": what the project has in its repo already.
_REGENERATES = re.compile(
    r"^\W*(?:\d+\W+)?(?:(?:[\w.-]+ ){0,3}(?:client|sdk|code|bindings?|stubs?|protos?|schemas?)"
    r" regeneration|(?:how to )?regenerat(?:e|ing)(?: (?:the )?(?:[\w.-]+ ){0,2}"
    r"(?:clients?|sdks?|code|bindings?|stubs?|protos?|schemas?))?(?: locally)?)\W*$", re.IGNORECASE)
# What a distribution does, with what the project publishes.
_PACKAGING = re.compile(r"^\W*(?:\d+\W+)?build(?:ing)? (?:the )?(?:debian|deb|rpm) packages?\W*$",
                        re.IGNORECASE)
_DEVELOPERS = re.compile(
    r"\b(?:windows|mac(?:os)?|linux|python|(?:java|type)script|node(?:\.?js)?|java|go|rust|web) developers\b"
    r"|^\W*(?:quick ?start|getting started) (?:&|and) (?:[a-z]+ )?developers?\b[^\n]*", re.IGNORECASE)
# What the reader develops with the project: "AI-Assisted Game Development", "Developer Kits".
_READERS_WORK = re.compile(
    r"\b(?:game|plugin|app|agentic|ai|[a-z]+-(?:driven|assisted|powered)) develop(?:ment|ers?)\b"
    r"|\bdeveloper (?:kits?|experience)\b|\bper developer\b", re.IGNORECASE)


def for_contributors(headings: tuple[str, ...]) -> bool:
    """Whether a step is for people who work on the project. "Linux / Windows
    Developers" are users."""
    return bool(headings) and (_ABOUT_CONTRIBUTING.search(headings[0][:200]) is not None or any(
        map(_ABOUT_CONTRIBUTING_ELSEWHERE.match, headings)) or any(
        map(_REGENERATES.match, headings[1:])) or any(
        map(_PACKAGING.match, headings)) or any(
        _CONTRIBUTING.search(_READERS_WORK.sub("", _DEVELOPERS.sub("", h))) for h in headings[1:]))


# "For development from source:", "To contribute, clone the repo": how the
# sentence right above a block starts. Not "For the development version".
_FOR_CONTRIBUTORS = re.compile(
    r"\W*(?:for|to) (?:an? )?(?:local |secondary )?(?:repository |repo )?"
    r"(?:develop(?:ment|ers?)?|contribut(?:e|ors?|ing))\b"
    r"(?! (?:versions?|releases?|servers?|mode|builds?|on|with|an?|your|apps?|applications?)\b)"
    r"|\W*(?:local )?(?:development|contributing)(?:\W*$|, (?=from|in|inside|with|using)\b)"  # like a heading
    r"|\W*to (?:work|hack) on (?:the [\w`*.-]+ (?:itself|code|codebase)|(?:the )?[\w`*.-]+ itself"
    r"|the (?:code|codebase|implementation)(?=\W*(?:[,:]|$)))\b",
    re.IGNORECASE)
_TESTING = re.compile(r"^\W*(?:\d+\W+)?(?:test(?:s|ing)?|test (?:coverage|suite)|checks"
                      r"|test(?:s|ing)? (?:and|&) (?:coverage|lint\w*|checks))\W*$", re.IGNORECASE)
_TEST_RUNNER = re.compile(r"(?:^|[\s/])(?:pytest|tox|nox|unittest)(?=\s|$)"
                          r"|\s-e \S*\[(?:dev|tests?)\b", re.MULTILINE)
# Under "Running tests", unless running tests is what the project is for. Or it only gets the code: a
# whole line at a time (`*+`), as a `cd` in it could begin another, which doubles the work with each line.
_RUNS_TESTS = re.compile(
    r"\A(?:\s*(?:\$ )?(?:git clone|cd|git submodule)\b[^\n]*+)+\s*\Z|"
    r"(?<![\w-])(?:pytest|py\.test|tox|nox|unittest|ctest|coverage|mypy|ruff)(?![\w-])"
    r"|(?<![A-Za-z-])(?:run_?)?tests?(?![\w-])|\w[_-]tests?\b|\[(?:dev|tests?|testing)\b")


# "Run the tests:", "# Run tests", "To test the code, run": the project's own, not "your tests".
_SAYS_TESTS = re.compile(
    r"\b(?:run|running|execute)(?: the| all| our)?(?: unit| integration| full)? tests?(?: suite)?\b"
    r"(?! (?:suite|on|against|with|in)\b)"
    r"|\btest (?:the )?(?:code|package|project)\b", re.IGNORECASE)
# What gets a checkout ready for its tests, and runs them or a linter.
_TESTS_IT = re.compile(
    r"(?:\w+=\S+ )*(?:(?:uv|poetry|hatch|pdm) run (?:--(?:extra|group) (?!-)\S+ |--\S+ )*)?"
    r"(?:\S*python[\d.]* -m )?"
    r"(?:pytest|py\.test|tox|nox|unittest|coverage|mypy|ruff|black|flake8|pylint)(?![\w-])"
    r"|uv sync\b|poetry install\b|cd ")
# `pytest tests/`, `uv run --extra test pytest`: the project's own, whatever the text says.
_ITS_TESTS = re.compile(r"\s(?:\./)?tests?(?:/\S*)?(?=\s|$)|\s--cov=\w")
_PIP_INSTALL = re.compile(r"(?:python[\d.]* -m |uv )?pip3? install\s")
_FOR_TESTS = re.compile(r"[^\s\[]*\[(?:\w+,)*(?:dev|tests?|testing)\b\S*|\S*(?:dev|test)[\w-]{0,20}\.txt"
                        r"|(?:pytest|tox|nox)[\w-]*|-\S+")
_RUNS_ONE = re.compile(r"(?<![\w-])(?:pytest|py\.test|tox|nox|unittest)(?![\w-])")
# A plugin for a test tool: running tests is what its users do.
_TEST_TOOL = re.compile(r"(?<![\w-])(?:pytest|tox|nox)-\w", re.IGNORECASE)
# "## Release", "Publishing to PyPI", "Package upload", and the commands for that.
_RELEASING = re.compile(r"\b(?:releas(?:e|ing)|publish(?:ing)?|upload(?:ing)?)\b|发布|上传", re.IGNORECASE)
_RELEASES = re.compile(
    r"(?:python[\d.]* -m |uv run (?:--with twine )?)?twine (?:upload|check)\b"
    r"|(?:uv|poetry|hatch|flit|pdm|npm|cargo) (?:publish|build|version)\b"
    r"|git (?:tag|push|add|commit|checkout|switch|pull|fetch|merge)\b|gh release (?:create|upload)\b"
    r"|python[\d.]* -m build\b|rm -rf? |tail |\w+=\$\(git (?:tag|describe)\b")
# Anyone may check out a release, or push their own work.
_RELEASE_TASK = re.compile(r"(?:make|just|task) (?:release-|publish|upload)[\w-]*$")
_PUBLISHES = re.compile(
    r"\S.*\b(?:publish|upload)\b|git tag\b|git push\b.*(?:\s--(?:follow-)?tags\b|\sv?\d+\.|\sv[A-Z$<{])"
    r"|gh release create\b|(?:(?:uv|poetry|hatch|flit|pdm) build|python[\d.]* -m build)\b|rm -rf? .*\bdist\b")
# "Publish your post", "Release a package with demo".
_BY_READER = re.compile(r"\b(?:your?|with|using)\b", re.IGNORECASE)
_FOR_RELEASES = re.compile(r"build|twine|-\S+")


_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")


def _no_signs(quoted: re.Match[str]) -> str:
    """`--grep "a|b"` is one command, not two."""
    return re.sub(r"[&;|]", " ", quoted[0])


def _pieces(block: Block) -> tuple[list[str], list[str]]:
    """The commands of a block, one by one, and its comments."""
    lines = [m["cmd"] if (m := prompt(ln)) else ln for ln in split_lines(block.text)]
    lines = [ln.strip() for ln in lines if ln and ln.strip()]
    pieces = [part.strip() for ln in lines if not ln.startswith("#")
              for part in re.split(r"&&|[;|]", _QUOTED.sub(_no_signs, ln))]
    return [part for part in pieces if part], [ln for ln in lines if ln.startswith("#")]


def _installs_only(command: str, what: re.Pattern[str]) -> bool:
    m = _PIP_INSTALL.match(command)
    words = re.sub(r"\s#.*", "", command[m.end():]).replace('"', "").replace("'", "").split() if m else []
    return any(not w.startswith("-") for w in words) and all(
        what.fullmatch(w) or words[i - 1] in ("-r", "-e") and w == "." for i, w in enumerate(words))


# "To run the benchmark in a checkout": of code that a user doesn't have.
_IN_CHECKOUT = re.compile(
    r"\W*to (?:run|repeat|reproduce) (?:the|these|this) (?:\w+ )?(?:benchmarks?|tests?|suite)"
    r" (?:in|from) an? (?:\w+ )?checkout\b(?! of your\b)(?!.*\b(?:but|or)\b)", re.IGNORECASE)
_MAKES_DOCS = re.compile(r"(?:\S*python[\d.]* )?setup\.py (?:build_sphinx|apidoc)\b"
                         r"|make -C docs?/? html(?=\s|$)|make html(?=\s|$)")
_GETS_READY = re.compile(r"cd docs?/?$|\S*python[\d.]* -m venv\b|(?:source|\.) \S+/activate$"
                         r"|(?:\S*python[\d.]* -m |uv )?pip3? install (?:-e )?\S*\[docs?\]\S*$")


_LINTS = re.compile(
    r"(?:(?:uv|poetry|hatch|pdm) run )?(?:\S*python[\d.]* -m )?"
    r"(?:mypy|ruff|black|flake8|pylint|isort|pyright|bandit|(?:pre-commit|prek) (?:install|run))(?=\s|$)")
# "# development tools, for contributors", behind the one command of a block.
_BESIDE_FOR_THEM = re.compile(r"\A[^\n#]*\s#(?:[^\n]*,)?\s*for contributors\W*\Z",
                              re.IGNORECASE)


_OWN_TASKS = re.compile(
    r"(?:make|just|task) (?:(?:ci|dev|pre)-?)?"
    r"(?:tests?|check|lint|bench\w*|fix|fmt|format|typecheck|sync|commit)(?![\w])"
    r"|cargo (?:test|bench|clippy|fmt)(?![\w-])")
_ITS_BENCHMARKS = re.compile(
    r"(?:npm|yarn|pnpm|bun) (?:run )?bench(?:marks?)?(?![\w-])"
    r"|(?:(?:uv|poetry|hatch|pdm) run )?(?:(?:\S*python[\d.]*|bash|sh|node) )?"
    r"(?:\./)?(?=(?:[\w.-]+/)*bench(?:es|marks?|marking)?(?:[/_-]|\.(?:py|sh|m?js)(?![\w.])))"
    r"[\w./-]*\.(?:py|sh|m?js)(?![\w./-])"
    r"|git (?:checkout|switch) \S+$")
_TASK_TITLE = re.compile(r"\b(?:tests?|testing|cargo|make|just|task|ci|bench\w*)\b", re.IGNORECASE)


_LINTER_TITLE = re.compile(
    r"pre-?commit|mypy|ruff|black|flake8|pylint|isort|pyright|bandit|lint|formatt", re.IGNORECASE)


# `go test`, `npm test`: the tests of the folder they run in. `npx jest` may be the reader's.
_TESTS_FOLDER = re.compile(
    r"(?:go test|cargo (?:test|bench|nextest run)|(?:npm|yarn|pnpm|bun) (?:run )?(?:test|bench(?:mark)?)"
    r"|make (?:[a-z]+-)*(?:test|bench(?:mark)?))(?![\w-])")
# "(optional) To run unit tests:", and nothing about what they are good for: "to check that it works".
_OPTIONAL_TESTS = re.compile(
    r"\W*optional\W+to run (?:(?:the|all|our) )?(?:(?:unit|integration) )?(?:tests|benchmarks)"
    r"(?: \((?![^()]*\b(?:check|make sure|ensure|verify|see|your?)\b)[^()]*\))?\W*$", re.IGNORECASE)


def _tests_its_folder(block: Block, sentence: str) -> bool:
    """A block that does nothing but run the tests or benchmarks of a Go, Node
    or Rust project, below words that call them optional."""
    commands, _ = _pieces(block)
    return (_OPTIONAL_TESTS.match(sentence) is not None and any(map(_TESTS_FOLDER.match, commands))
            and all(_TESTS_FOLDER.match(c) or c.startswith("cd ") for c in commands))


def _makes_its_docs(block: Block) -> bool:
    """A block that does nothing but build the project's documentation."""
    commands, _ = _pieces(block)
    if "make html" in commands and not any(re.match(r"cd docs?/?$", c) for c in commands):
        return False  # what the reader may do with a tool for that
    return any(map(_MAKES_DOCS.match, commands)) and all(
        _MAKES_DOCS.match(c) or _GETS_READY.match(c) for c in commands)


# What builds or shows a site with the project's documentation, and what only gets ready for that.
_RUN = r"(?:\w+=\S+ )*(?:(?:uv|poetry|hatch|pdm) run (?:--(?:extra|group|with) (?!-)\S+ |--\S+ )*)?"
_ITS_DOCS = re.compile(
    _RUN + r"(?:(?:\S*python[\d.]* -m )?(?:(?:mkdocs|zensical) (?:serve|build)"
    r"|sphinx(?:-(?:auto)?build|-apidoc)?)"
    r"|make -C \S*docs?/?(?: \S+)?$|(?:make|just|task|poe|(?:npm|yarn|pnpm|bun)(?: run)?)"
    r" (?:[a-z]+[-_:])*(?:mk)?docs?(?:[-_:][\w:-]+)?$)(?![\w-])|cd (?:\./)?(?:mk)?docs?/?$")
_FOR_DOCS = re.compile(
    r"(?:npm|yarn|pnpm|bun) (?:ci|install|(?:run )?(?:dev|build|start|preview))$|(?:xdg-)?open \S+$|uv sync\b"
    r"|make (?:html|clean|init|[a-z-]*install[a-z-]*)$|\S*python[\d.]* -m venv\b|(?:source|\.) \S+/activate$"
    r"|(?:\S*python[\d.]* -m |uv )?pip3? install \S*(?:docs?\b|sphinx|mkdocs|zensical)"
    r"|(?:\S*python[\d.]* -m |uv )?pip3? install (?:-e|-r) \S*docs?\b")
_BUILDING_DOCS = re.compile(
    r"^\W*(?:\d+\W+)?build(?:ing)? (?:the |our )?(?:docs|documentation)(?: locally)?\W*$", re.IGNORECASE)
_A_TASK = re.compile(r"(?:make|just|task) [\w:-]+$")
_FOR_ITS_DOCS = re.compile(rf"{_ITS_DOCS.pattern}|{_FOR_DOCS.pattern}|{_A_TASK.pattern}")
_DOCS_TITLE = re.compile(r"docs?\b|documentation|sphinx|zensical|\bsites?\b", re.IGNORECASE)
# `ruff check src tests`: the project's own code. Not `ruff check .`, which may be the reader's.
_LINTS_IT = re.compile(
    _RUN + r"(?:\S*python[\d.]* -m |uvx )?"
    r"(?:mypy|ruff (?:check|format)|black|flake8|pylint|isort|pyright|ty check)"
    r"(?: -[\w-]+)*(?: (?:\./)?(?:src|tests?)\b\S*)+(?: -[\w-]+)*$")
_READERS = re.compile(r"\byour?\b", re.IGNORECASE)


def _works_on_it(block: Block) -> bool:
    """A block that does nothing but build the project's documentation, or lint its code and run
    its tests, whatever the text around it says: a README that isn't about a tool for that
    has it for people who work on the project."""
    commands = [re.sub(r"(?<!\s)\s+#.*", "", c) for c in _pieces(block)[0]]
    last = re.split(r"[.!?]\s+", (block.prose_before or "").strip())[-1]
    if _READERS.search(last):
        return False
    title = "".join(block.headings[:1]) if block.heading_levels[:1] == (1,) else ""
    # `make docs` and `cd docs` are the project's own; `mkdocs serve` alone may be on the reader's.
    said = title and _DOCS_TITLE.search("\n".join([last, *block.headings[1:][-1:]]))
    builds = [c for c in commands if _ITS_DOCS.match(c)]
    if commands and title and not _DOCS_TITLE.search(title) and any(
            map(_BUILDING_DOCS.match, block.headings[1:])) and all(
            map(_FOR_ITS_DOCS.match, commands)):
        return True
    if any(said or c.split()[0] in ("cd", "make", "just", "task", "poe", "npm") for c in builds) and (
            not _DOCS_TITLE.search(title) and all(
                c in builds or _FOR_DOCS.match(c) or _TESTS_FOLDER.match(c) for c in commands)):
        return len(commands) > 1 or not commands[0].startswith("cd ")
    return any(map(_LINTS_IT.match, commands)) and not _LINTER_TITLE.search(title) and all(
        _LINTS_IT.match(c) or _TESTS_IT.match(c) for c in commands)


def _tests_the_project(block: Block, last: str) -> bool:
    """A block that does nothing but run the project's tests, and says so."""
    if any(map(_TEST_TOOL.search, block.headings[:1])):
        return False
    commands, comments = _pieces(block)
    said = "\n".join([last, *block.headings[1:][-1:], *comments])
    return (bool(commands) and all(_TESTS_IT.match(c) or _installs_only(c, _FOR_TESTS) for c in commands)
            and any(map(_RUNS_ONE.search, commands))
            and (_SAYS_TESTS.search(said) is not None
                 or "pytest" not in "".join(block.headings[:1]).lower()
                 and any(map(_ITS_TESTS.search, commands))))


# "Upload to PyPI", not "Installs the latest release from PyPI".
_UPLOADS_IT = re.compile(r"\b(?:upload|publish|release)(?:s|ing)?\b[^\n]{0,80}\b(?:to|on) (?:test)?pypi\b",
                         re.IGNORECASE)
_STARTS_IT = re.compile(r"\S+ (?:install|run|set-?up|start|dev|up|serve|demo)\b")


def _releases_the_project(block: Block) -> bool:
    """A block under "Release" that does nothing but build and publish, or
    one that only runs `make release`, or other tasks of the project's with a comment that says so."""
    commands, comments = _pieces(block)
    if commands and (all(map(_RELEASE_TASK.match, commands)) or all(map(_A_TASK.match, commands)) and any(
            map(_UPLOADS_IT.search, comments)) and not any(map(_STARTS_IT.match, commands))):
        return True
    if not any(_RELEASING.search(h) and not _BY_READER.search(h) for h in block.headings[1:]):
        return False
    return any(map(_PUBLISHES.match, commands)) and all(
        _RELEASES.match(c) or _installs_only(c, _FOR_RELEASES) for c in commands)


# "To run tests:", "To build the docs, run:", "To install demo for contributing, follow these steps:".
_TO_RUN_TESTS = re.compile(
    r"\W*(?:if you want )?to run (?:the |all |our )*(?:package'?s |unit |integration "
    r"|full )*(?:tests?|test suite)"
    r"(?: locally)?(?:, from [`'\"]?[\w./-]+[`'\"]?)?(?:,? (?:run|use|install)\b[^\n]{0,60})?\W*$",
    re.IGNORECASE)
_IT_IS_FOR = re.compile(
    r"\W*(?:to )?build(?:ing)? (?:the |html )*(?:docs"
    r"|documentation)(?: locally)?(?:, (?:run|use)\b[^\n]{0,60})?\W*$"
    r"|\W*(?:to )?(?:install|set up)\b[^\n.]{0,60} for \W{0,2}(?:local )?"
    r"(?:contributing|contributors|development)\W{0,3}(?:$|, (?:follow|run|use|clone)\b)", re.IGNORECASE)
# Not `demo test`, with the README's own tool, on tests of the reader's.
_COMMON = re.compile(
    r"(?:\w+=\S+ )*(?:\$ )?(?:pip3?|uv|poetry|hatch|pdm|\S*python[\d.]*|pytest|py\.test|tox|nox|coverage"
    r"|ctest|cargo|npm|make|just|git|cd|mkdocs|sphinx-build|source|\.|(?:ba)?sh|\./\S+)(?=\s|$)")
# What the sections of a README about its own tests, checks and releases are called.
_ITS_CHECKS = re.compile(
    r"^\W*(?:\d+\W+)?(?:(?:running|run|local|unit|integration|the|our|python|development|code|style) )*"
    r"(?:tests?|testing|lint(?:ing|ers?)?|checks?|quality|benchmarks?|benchmarking|formatting|style"
    r"|type[ -]check(?:s|ing)?|static analysis|validation|working on (?:it|this|the \w+))"
    r"(?: (?:and|&) [\w -]{1,30}| locally)?\W*$|^\W*(?:测试|測試|運行測試|运行测试|執行測試|测试与调试"
    r"|тестирование|проверки качества|pruebas|테스트)\W*$", re.IGNORECASE)
_ITS_RELEASES = re.compile(
    r"^\W*(?:step )?(?:\d+\W+)?"
    r"(?:how to |manual |package |pypi |build(?:ing)? (?:and|&) |packaging (?:and|&) |create a new )*"
    r"(?:releas(?:e|es|ing)|publish(?:ing)?|upload(?:ing)?)"
    r"(?: (?:process|procedure|workflow|pipeline|(?:a )?new versions?|and (?:pypi )?publish(?:ing)?))?"
    r"(?: (?:to|on) (?:test)?pypi)?\W*(?:\([^()]*\)\W*)?$"
    r"|^\W*(?:一键)?发布到 ?pypi\W*$", re.IGNORECASE)
# A script in one of the repo's folders for that.
_ITS_SCRIPT = re.compile(
    r"(?:\w+=\S+ )*(?:(?:uv|poetry|hatch|pdm) run (?:--(?:extra|group) (?!-)\S+ |--\S+ )*)?"
    r"(?:(?:\S*python[\d.]*|bash|sh|node"
    r"|torchrun(?: --?\w[\w-]* [\w.]+)*) )?(?:\./)?(?:tests?|bench(?:marks?)?)/[\w./-]+")
_READIES = re.compile(
    r"git clone |cd |(?:\S*python[\d.]* -m |uv )?venv\b|(?:source|\.) \S+/activate$"
    r"|uv sync\b|poetry install\b"
    r"|maturin develop\b|(?:\S*python[\d.]* -m )?(?:build|compileall)\b|uv build\b|npm (?:ci|install)$")


# "If you want to try it yourself, run": for anyone who reads it.
_TRY_IT = re.compile(r"\btry (?:it|them|this)(?: out)?(?: for)? yourself\b", re.IGNORECASE)


def _runs_its_checks(block: Block) -> bool:
    """A block under "Testing", "Code style", "Benchmarks" or "Working on it"
    that does nothing but run test tools and linters, or scripts in the repo's
    folder for tests, unless the README is about such a tool."""
    if _TRY_IT.search(re.split(r"[.!?]\s+", (block.prose_before or "").strip())[-1]):
        return False
    levels = zip(block.headings, block.heading_levels, strict=True)
    if (_TASK_TITLE.search(title := "".join(block.headings[:1])) or _LINTER_TITLE.search(title)) and (
            block.heading_levels[:1] == (1,)):
        return False
    commands, _ = _pieces(block)
    if commands and all(re.match(r"cargo (?:bench|clippy|fmt)(?![\w-])", c) for c in commands):
        return True
    if not any(_ITS_CHECKS.match(h) for i, (h, level) in enumerate(levels) if i or level > 1):
        return False
    runs = [c for c in commands if not (_READIES.match(c) or _PIP_INSTALL.match(c))]
    bench = re.search(r"bench", "".join(block.headings[-1:]), re.IGNORECASE) is not None
    return bool(runs) and all(
        _TESTS_IT.match(c) or _ITS_SCRIPT.match(c) or _OWN_TASKS.match(c) or _LINTS.match(c)
        or bench and _ITS_BENCHMARKS.match(c) for c in runs)


_INSTALLS_IT = re.compile(
    r"(?!.*(?:\s-e\s|\s\.(?:\s|$)|build|twine|hatch|keyring|test\.pypi))"
    r"(?:\S*python[\d.]* -m |uv )?(?:pip3? install|uv add|pipx install)\s|curl .*/install\.|powershell ")


# What nobody but a maintainer runs. Not `demo upload`, which may be what the project is for.
_PUBLISHES_IT = re.compile(
    r"(?:(?:uv|poetry|hatch|pdm) run (?:--with twine )?)?(?:\S*python[\d.]* -m )?"
    r"(?:twine (?:upload|check)|bump2version|bumpversion|bump-my-version)(?![\w-])"
    r"|\S*python[\d.]* -m build(?![\w-])"
    r"|(?:uv|poetry|hatch|flit|pdm) (?:publish|build|version)(?![\w-])"
    r"|(?:npm|cargo) (?:publish|version)(?![\w-])|poetry config pypi-token\."
    r"|export (?:TWINE|(?:TEST)?PYPI)_\w+="
    r"|git tag (?!-l\b|--list\b)\S|gh (?:release (?:create|upload)|workflow run)\b"
    r"|(?:make|just|task|mise run) (?:prepare-)?(?:release|publish)(?![\w])"
    r"|(?:(?:\S*python[\d.]*|bash|sh) )?(?:[\w.-]*/)*(?:release|publish)[\w-]*\.(?:sh|py)(?=\s|$)")
# What the sections for a new release are called, that hold more than the commands for it.
_FOR_MAINTAINERS = re.compile(
    r"^\W*(?:\d+\W+)?(?:releasing(?: (?:a )?new versions?)?"
    r"|(?:making|cutting|creating|preparing|publishing) (?:a )?(?:new )?release"
    r"|release (?:process|checklist|procedure|workflow)|publishing to pypi"
    r"|(?:notes )?for maintainers|maintainer (?:workflow|notes|guide)|maintainers(?: only)?)\W*$"
    r"|\((?:for )?maintainers(?: only)?\)\W*$", re.IGNORECASE)
_TAGS_IT = re.compile(r"git tag (?:-\S+ )*[\"']?v?\d[^\n]*$")
_COMMITS_IT = re.compile(r"^[ \t]*(?:\$ )?git commit\b[^;&|]{0,200}\brelease\b", re.IGNORECASE | re.MULTILINE)


_TOOL = re.compile(r"(?:(?:uv|poetry|hatch|pdm|pipx) run |uvx )?(?:\S*python[\d.]* -m )?([\w-]+)")


def _is_a_release(block: Block, names: Collection[str]) -> bool:
    """A block under "Release" or "Publishing to PyPI" with a command for that, in
    a README that shows none of its own there (`names` are the project's); or one that
    uploads what was built."""
    commands, _ = _pieces(block)
    own = slug("".join(block.headings[:1]))
    if any(own and c.split()[0].lower().startswith(own.split("-")[0]) for c in commands):
        return False
    # Making releases is what it is for: `uvx demo new 1.0`.
    tools = {package_name(m[1]) for c in commands if (m := _TOOL.match(c))}
    if tools & {own, *map(package_name, names)}:
        return False
    if any(_INSTALLS_IT.match(c) and not _installs_only(c, _FOR_RELEASES) for c in commands):
        return False  # "Install from PyPI:", once it is there
    sections = [h for i, (h, level) in enumerate(
        zip(block.headings, block.heading_levels, strict=True)) if i or level > 1]
    # The title, too: "Publishing a New Release" may be all that a README is about.
    if any(map(_FOR_MAINTAINERS.match, block.headings)) or any(
            map(_FOR_MAINTAINERS.search, sections)) or any(map(_TAGS_IT.match, commands)) and all(
            c.startswith("git ") for c in commands) and not _READERS.search(block.prose_before or ""):
        return True
    if any(map(_ITS_RELEASES.match, sections)):
        return _COMMITS_IT.search(block.text) is not None or any(
            _PUBLISHES_IT.match(c) or _installs_only(c, _FOR_RELEASES) for c in commands)
    return len(commands) > 1 and any(
        re.match(r"(?:python[\d.]* -m )?twine upload\b", c) for c in commands) and all(
        _RELEASES.match(c) or _READIES.match(c) or _installs_only(c, _FOR_RELEASES) for c in commands)


def said_for_contributors(block: Block) -> bool:
    """Whether a block is for people who work on the project by its section,
    by the sentence right above it, or as "Testing" that runs a test suite."""
    # "To contribute, see x. To install:" is about two things; "For development, do x. Run:" isn't.
    *others, last = re.split(r"[.!?]\s+|\n", (block.prose_before or "").strip())
    said = [last, *(s for s in others if re.match(r"\W*for\b", s, re.IGNORECASE))]
    return (for_contributors(block.headings) or any(map(_FOR_CONTRIBUTORS.match, said))
            or any(map(_TESTS.match, block.headings[1:])) and _RUNS_TESTS.search(block.text) is not None
            or bool(block.headings[1:]) and _TESTING.match(block.headings[-1]) is not None
            and _TEST_RUNNER.search(block.text) is not None)


def _only_gets_it(block: Block) -> bool:
    """Whether a block does nothing but install what the project has released, by its name:
    a step for users, wherever it stands."""
    own = slug("".join(block.headings[:1]).split(":")[0])
    commands, _ = _pieces(block)
    return bool(own and commands) and all(
        (m := _GETS_RELEASE.fullmatch(c)) is not None and slug(m[1]) in (own, f"py{own}") for c in commands)


_GETS_RELEASE = re.compile(r"(?:(?:\S*python[\d.]* -m |uv )?pip3? install|uv add|(?:uv tool|pipx) install)"
                           r"(?: (?:-U|--upgrade))? ([\w.-]+)(?:\s+#.*)?")


def block_for_contributors(block: Block, names: Collection[str] = ()) -> bool:
    """The same, or by what it does: it only runs the project's tests, or
    publishes it. `names`: the project's own."""
    if _only_gets_it(block):
        return False
    prose = (block.prose_before or "").strip()
    last, sentence = re.split(r"[.!?]\s+|\n", prose)[-1], re.split(r"[.!?]\s+", prose)[-1].replace("\n", " ")
    return (said_for_contributors(block) or _tests_the_project(block, last) or _releases_the_project(block)
            or _IN_CHECKOUT.match(sentence) is not None or _makes_its_docs(block)
            or _BESIDE_FOR_THEM.match(block.text) is not None or _runs_its_checks(block)
            or _is_a_release(block, names) or _works_on_it(block) or _for_its_tests(block)
            or _tests_its_folder(block, sentence) or _IT_IS_FOR.match(sentence) is not None
            or _TO_RUN_TESTS.match(sentence) is not None and all(map(_COMMON.match, _pieces(block)[0])))


_BEGINS = re.compile(r"(?!.*(?:contribut|\bhack)).*\b(?:quick[ -]?start|getting started)\b", re.IGNORECASE)


def example_for_users(block: Block) -> bool:
    """Whether an example is for the package's users. "Quickstart for Python Developers" is, too."""
    return not block_for_contributors(block) or _BEGINS.match(" ".join(block.headings)) is not None


# `pip install -r requirements-dev.txt`: what the project's own tests need.
_FOR_ITS_TESTS = re.compile(
    r"(?:\S*python[\d.]* -m |uv )?pip3? install [^#\n]*?(?:-r|--requirement)[ =]?(?:[\w.-]*/)*"
    r"(?:(?:tests?|testing|dev|develop(?:ment)?)[-_.]requirements|requirements[-_.](?:tests?|testing|dev"
    r"|develop(?:ment)?))\.(?:txt|in)(?![\w.])", re.IGNORECASE)


def _for_its_tests(block: Block) -> bool:
    """A block that installs what the project's tests need and does nothing for users,
    in a section that isn't about installing or using it."""
    levels = zip(block.headings, block.heading_levels, strict=True)
    sections = [h for i, (h, level) in enumerate(levels) if i or level > 1]
    if not sections or any(_TO_SET_UP.search(h) or _NOT_ENGLISH.search(h) for h in sections):
        return False
    commands, _ = _pieces(block)
    return any(map(_FOR_ITS_TESTS.match, commands)) and (
        _ITS_FIXTURES.match(sections[-1]) is not None
        or all(_FOR_ITS_TESTS.match(c) or _READIES.match(c) or _FROM_HERE.match(c) or _TESTS_IT.match(c)
               or _ITS_SCRIPT.match(c) or _OWN_TASKS.match(c) or _LINTS.match(c) or _NODE_TASK.match(c)
               for c in commands))


_TO_SET_UP = re.compile(
    r"\b(?:instal\w*|set ?up|setting up|get(?:ting)? started|quick ?start|usage|us(?:e|ing)|uso|tutorials?"
    r"|run\w*)\b", re.IGNORECASE)
_NOT_ENGLISH = re.compile(r"[^\W\d_a-zA-Z]")  # it may say "Installation", too
_ITS_FIXTURES = re.compile(r"\W*(?:add|record|captur|updat)ing (?:\w+ )?fixtures\W*$", re.IGNORECASE)
_FROM_HERE = re.compile(r"(?:\S*python[\d.]* -m |uv )?pip3? install (?:(?:-e|--editable) )\S+$")
_NODE_TASK = re.compile(r"(?:npm|yarn|pnpm|bun) (?:run )?(?:re)?(?:generate|test|lint)(?::[\w:-]+)?$")

# What only works on the project, whatever else its block does. By its name it can be nothing else: what its
# own tasks and its tox.ini or noxfile.py have, and the files in its folders for tests.
_ITS_SCRIPTS = (rf"{_RUN}(?:\S*python[\d.]* -m (?:tests?|bench(?:es|marks?)?)\.\w[\w.]*"
                r"|(?:(?:\S*python[\d.]*|(?:ba)?sh) )?(?:\./)?(?:tests?|bench(?:es|marks?)?)/\w[\w./-]*)")
_ITS_TASKS = (rf"(?:\w+=\S+ )*(?:{_OWN_TASKS.pattern}|(?:make|just|task) docs?(?![\w]))"
              rf"|{_RUN}(?:\S*python[\d.]* -m )?(?:tox|nox)(?![\w-])|ctest\b")
# Its tests, its linters and its build, if the block is about a checkout of it.
_ITS_WORK = re.compile(
    rf"{_ITS_SCRIPTS}|{_ITS_TASKS}"
    rf"|{_RUN}(?:\S*python[\d.]* -m )?(?:pytest|py\.test|unittest|coverage|mypy|ruff"
    r"|black|flake8|pylint|isort|pyright|bandit|(?:pre-commit|prek) run)(?![\w-])"
    rf"|{_RUN}\S*python[\d.]* -m build(?![\w-])|(?:uv|poetry|hatch|flit|pdm) build(?![\w-])")
_IN_ITS_CHECKOUT = re.compile(
    r"^[ \t]*(?:\$ )?(?:.*&& ?)?(?:git clone|uv sync|poetry install"
    r"|(?:\S*python[\d.]* -m |uv )?pip3? install (?:\S+ )*?[\"']?\.(?:\[[^\]\n]*\])?[\"']?(?=\s|$))",
    re.MULTILINE)
_BUILDS = re.compile(rf"{_RUN}\S*python[\d.]* -m build(?![\w-])|(?:uv|poetry|hatch|flit|pdm) build(?![\w-])")
_MAY_SET_UP = re.compile(r"(?:make|just|task) (?:(?:ci|dev|pre)-?)?(?:sync|check|fix|commit)\b")
# "Verify the install:", "to check that it works": then the tests are for whoever has just installed it.
_TO_BE_SURE = re.compile(
    r"\b(?:verif(?:y|ies|ying)|make sure|ensure|confirm|smoke"
    r"|check(?:s|ing)? (?:that|if|whether|your?|the (?:install\w*|setup)))\b", re.IGNORECASE)
_YOUR = re.compile(r"\byour\b", re.IGNORECASE)  # not "you can run the tests"
_ITS_TOOLS = re.compile(rf"{_TASK_TITLE.pattern}|{_LINTER_TITLE.pattern}|{_DOCS_TITLE.pattern}"
                        r"|pytest|coverage|\b(?:tox|nox)\b", re.IGNORECASE)


def leaves_its_work(block: Block, left: str, names: Collection[str] = ()) -> bool:
    """Whether the commands `left` of a block, from the one that it stopped at on, only test, lint or
    build the project itself: `pip install -e .`, then `pytest`. What a user needs of it is done by then.
    Not in a README about a tool for that, whose readers do it, too, nor to see whether an install works."""
    title = "".join(block.headings[:1]) if block.heading_levels[:1] == (1,) else ""
    sections = block.headings[1:] if title else block.headings
    last = re.split(r"[.!?]\s+|\n\s*\n", (block.prose_before or "").strip())[-1]
    above = "\n".join([*sections, last, *re.findall(r"(?:^|\s)#.*", block.text)])
    if _ITS_TOOLS.search(re.sub(r"[-_.]", " ", " ".join([title, *names]))) or _TO_BE_SURE.search(above) or (
            _YOUR.search(above) or _BEGINS.match(" ".join(sections))):
        return False
    commands = [re.sub(r"\s+#.*", "", c) for c in _pieces(
        replace(block, text=re.sub(r"\s*\\\n\s*", " ", left)))[0]]
    if not commands or not _ITS_WORK.match(commands[0]) or not all(
            _ITS_WORK.match(c) or _READIES.match(c) or _LINTS.match(c) or _PUBLISHES_IT.match(c)
            or _FOR_ITS_TESTS.match(c) or _FROM_HERE.match(c) for c in commands):
        return False
    checks = any(_ITS_CHECKS.match(h) or _TESTS.match(h) for h in sections)
    here = _IN_ITS_CHECKOUT.search(block.text)
    if re.match(_ITS_SCRIPTS, commands[0]) or _MAY_SET_UP.match(commands[0]):
        # `python tests/demo.py` under "Demo" is how to use it, and `make sync` may set it up.
        return checks or here is not None and not any(map(_TO_SET_UP.search, sections[-1:]))
    if _BUILDS.match(commands[0]):  # after a mere `git clone` that may be how to install it
        return checks or here is not None and "git clone" not in here[0]
    return (checks or re.match(_ITS_TASKS, commands[0]) is not None
            or _ITS_TESTS.search(commands[0]) is not None or here is not None)


_ENVIRONMENTS = (("venv",), ("virtualenv",), ("uv", "venv"), ("conda", "create"))
_CONDA_VALUES = {"-n", "--name", "-p", "--prefix", "-c", "--channel"}


def _environment(cmds: list[_Command]) -> str | None:
    """The tool of a block that only makes a virtual environment for Python
    and activates it: `uv venv`, then `source .venv/bin/activate`."""
    makes = set()
    for words in (w for c in cmds for w in c.parts or [("?",)]):
        bare = _unwrap(words)
        if bare[:1] in _ENVIRONMENTS:
            makes.add(bare[0])
        elif bare[:2] == ("uv", "venv"):
            makes.add("uv")
        elif len(bare) > 2 and bare[0] in CONDAS and bare[1] == "create":
            packages = [w for before, w in pairwise(bare[1:])
                        if not w.startswith("-") and before not in _CONDA_VALUES]
            if not all(re.match(r"python(?![\w-])", p) for p in packages):
                return None  # it installs things, too
            makes.add("conda")
        elif not (_activates(words) or bare[1:2] == ("activate",)):
            return None
    return makes.pop() if len(makes) == 1 else None


def _other_environments(scripts: list[Candidate | None], parsed: list[list[_Command]], used: dict[str, int],
                        available: Callable[[str, int], bool]) -> dict[int, int]:
    """`python -m venv .venv`, "with uv:" `uv venv`, "with Anaconda:" `conda
    create`, in blocks one after the other: ways to make one environment.
    {step: README line of the block that runs instead}."""
    out: dict[int, int] = {}
    group: list[tuple[int, str]] = []

    def leave_out() -> None:
        if len({tool for _, tool in group}) < len(group):
            return  # two environments, not two ways
        chosen = next((n for n, tool in group if tool == "venv" or available(tool, n)),
                      group[0][0] if group else 0)
        for n, _ in group:
            script, extra = scripts[n], _made(parsed[n], {"uv"}) - _made(parsed[chosen], {"uv"})
            if n != chosen and script and not script.forced and not any(
                    used.get(folder, -1) > group[-1][0] for folder in extra):
                out[n] = scripts[chosen].lines[0]  # type: ignore[union-attr]

    headings: tuple[str, ...] | None = None
    for n, script in enumerate(scripts):
        if script is None:
            continue
        tool = _environment(parsed[n])
        if tool is None or script.headings != headings:
            leave_out()
            group = []
        headings = script.headings
        if tool is not None:
            group.append((n, tool))
    leave_out()
    return out


# A heading that is only the name of a way: "Option 2: ...", "Linux (using conda)".
_OPTION = re.compile(r"\W*(?:option|method|方式|方法)\s*(?:\d+|[a-d]|[一二三四])\b", re.IGNORECASE)
_ENVIRONMENT_WORDS = re.compile(
    r"(?=.*(?:conda|mamba|venv|virtualenv|\buv\b|\bpip\b))(?:[\W\d]|\b(?:"
    r"(?:ana|mini|micro)?(?:conda|mamba)|miniforge|venv|virtualenv|uv|pip|python3?|using|use|with|via|or|a|an|the|native|linux|ubuntu|recommended|install|"
    r"installation|installing|setup|set|up|virtual|environments?|env)\b)+$", re.IGNORECASE)


def _environment_options(scripts: list[Candidate | None], parsed: list[list[_Command]],
                         here: list[set[int]]) -> dict[int, dict[int, int]]:
    """"Option A: conda" `conda create`, "Option B: venv" `python -m venv`,
    each with the same commands around it: leave out the one whose tool isn't
    there. Only under headings side by side that say they are ways to do one
    thing, as two headings may be two projects. {step: {its commands' first
    script lines: README line of the block that runs instead}}."""
    tools, ran = _Tools(), ""
    able: dict[object, tuple[tuple[str, ...], int]] = {}  # the first block that can run
    unable: list[tuple[int, object]] = []
    for n, script in enumerate(scripts):
        if script is None:
            continue
        found = _environment_and_rest(parsed[n]) if _names_a_way(script.headings) else None
        if found is not None and len(here[n]) == len(split_lines(script.text)):
            tool, rest = found
            same: object = (script.headings[:-1], rest)
            if tool == "venv" or tools.installed(tool) or _may_install(tool, ran):
                able.setdefault(same, (script.headings, script.lines[parsed[n][0].first]))
            elif not script.forced and (tool == "conda" or not rest):  # `uv pip install x` tells for itself
                unable.append((n, same))
        text = "\n".join(line for i, line in enumerate(split_lines(script.text)) if i in here[n])
        tools.ran(n, text)
        ran = f"{ran}\n{text}"[-_MAX_COMMAND:]
    out: dict[int, dict[int, int]] = {}
    # sections whose conda environment isn't made: {theirs: (the other one, its line)}
    gone: dict[tuple[str, ...], tuple[tuple[str, ...], int]] = {}
    for n, same in unable:
        headings = scripts[n].headings  # type: ignore[union-attr]
        other, line = able.get(same, (headings, 0))
        if other != headings:
            out[n] = {c.first: line for c in parsed[n]}
            if any(_unwrap(w)[:1] and _unwrap(w)[0] in CONDAS for c in parsed[n] for w in c.parts):
                gone[headings] = other, line
    does: dict[tuple[str, ...], set[tuple[str, ...]]] = {}
    for n, script in enumerate(scripts):
        if script and script.headings in {other for other, _ in gone.values()}:
            does.setdefault(script.headings, set()).update(w for c in parsed[n] for w in c.parts)
    for n, script in enumerate(scripts):
        if not script or n in out or script.headings not in gone or script.forced:
            continue
        other, line = gone[script.headings]
        enters = {c.first: line for c in parsed[n] if c.parts and all(map(_enters_conda, c.parts))}
        others = [w for c in parsed[n] if c.first not in enters for w in c.parts or [("?",)]
                  if not _enters_conda(w)]
        if not parsed[n] or not any(map(_enters_conda, parsed[n][0].parts)):
            continue
        if does[other].issuperset(others):  # what the other section runs, too
            out[n] = {c.first: line for c in parsed[n]}
        elif line < script.lines[0]:  # that section has run by now, else this has to wait for conda
            out[n] = enters
    return out


def _enters_conda(words: tuple[str, ...]) -> bool:
    bare = _unwrap(words)
    return len(bare) > 1 and bare[0] in CONDAS and bare[1] == "activate"


def _names_a_way(headings: tuple[str, ...]) -> bool:
    return bool(headings) and len(headings[-1]) < 200 and not _STEP.match(headings[-1]) and bool(
        _OPTION.match(headings[-1]) or _ENVIRONMENT_WORDS.match(headings[-1]))


def _environment_and_rest(cmds: list[_Command]) -> tuple[str, frozenset[object]] | None:
    """The tool a block makes its virtual environment with, and what else
    the block does."""
    makes, rest = [], set()
    for c in cmds:
        only = replace(c, parts=tuple(w for w in c.parts if _unwrap(w)[:3] not in _CONDA_ENV))
        if len(only.parts) < len(c.parts):
            makes.append("conda")
        for words in only.parts or ([] if c.parts else [("?", str(c.first))]):
            if tool := _environment([replace(c, parts=(words,))]):
                makes.append(tool)
            elif not (_activates(words) or _unwrap(words)[1:2] == ("activate",)):
                found = parse_install(words)
                rest.add((found.packages, found.origin) if found and found.library else words)
    return (makes[0], frozenset(rest)) if len(makes) == 1 else None


_SUBMODULES = ("--recursive", "--recurse-submodules")
_REPO_URL = re.compile(r"(?:git\+)?(?:(https)://|(?:ssh://)?git@)([\w.-]+)[:/]([\w.-]+/[\w.-]+?)(?:\.git)?/?$")


def _ssh_clones(scripts: list[Candidate | None], parsed: list[list[_Command]],
                here: list[set[int]]) -> dict[int, dict[int, int]]:
    """`git clone git@github.com:x/y` or `gh repo clone x/y`, "or" the same with https:// in
    the same section, also for `pip install git+ssh://...`: a new user has no key and no login.
    A block goes only if the other one does all it does; in one block, the two
    are next to each other. As _environment_options()."""
    https: dict[object, list[tuple[int, int]]] = {}
    ssh: list[tuple[int, int, object]] = []
    for n, script in enumerate(scripts):
        if script is None:
            continue
        for c, command in enumerate(parsed[n]):
            words = command.parts[0] if len(command.parts) == 1 else ()
            bare = _unwrap(words)
            if bare[:3] == ("gh", "repo", "clone") and re.fullmatch(r"[\w.-]+/[\w.-]+", "".join(bare[3:4])):
                # The same clone, for those who have GitHub's own program and an account.
                options = (w for w in bare[4:] if w != "--")
                words = bare = ("git", "clone", f"git@github.com:{bare[3]}", *options)
            if command.first not in here[n] or not (bare[:2] == ("git", "clone") or (
                    _tool(bare) == "pip" and bare[1:2] == ("install",))):
                continue
            urls = [url for w in words if (url := _REPO_URL.match(w))]
            if len(urls) != 1:
                continue
            others = tuple(w for w in bare[1:] if w != urls[0][0] and w not in _SUBMODULES)
            same: object = (script.headings, others, urls[0][2].lower(), urls[0][3].lower())
            if urls[0][1]:
                https.setdefault(same, []).append((n, c))
            elif not script.forced:
                ssh.append((n, c, same))
    out: dict[int, dict[int, int]] = {}
    does = {m: {w for command in parsed[m] for w in command.parts} for at in https.values() for m, _ in at}
    for n, c, same in ssh:
        rest = [w for i, other in enumerate(parsed[n]) if i != c for w in other.parts or [("?",)]
                ] if len(parsed[n]) < 50 else [("?",)]  # looking at more for each clone would be quadratic
        for m, d in https.get(same, [])[:5]:
            instead = scripts[m]
            assert instead is not None
            line = instead.lines[parsed[m][d].first]
            if m == n and abs(c - d) == 1:
                out.setdefault(n, {})[parsed[n][c].first] = line
                break
            if m != n and does[m].issuperset(rest):
                out[n] = {other.first: line for other in parsed[n]}
                break
    return out


_PYTHON_PACKAGES = re.compile(r"python3?(?:-(?:pip|venv|dev|virtualenv|setuptools|wheel))?$|virtualenv$")


_A_VERSION = (r"(?:an? |any )?(?:specific|particular|certain|exact|older|previous|different)"
              r" (?:\w+ )?(?:version|release)s?")
# "To install a specific version:", "If you need an older version of it, run", "Install a specific
# version:", not "You need to install a specific version of x:"
_OTHER_VERSION = re.compile(
    r"\W*(?:(?:or|alternatively),? )?(?:"
    r"(?:to|you can(?: also)?|if you (?:want|need|prefer|would like)(?: to)?)"
    rf" (?:(?:install|get|use|pin|download) )?{_A_VERSION}\b"
    rf"|install(?:ing)? {_A_VERSION}\W*$)", re.IGNORECASE)
_PINNED = re.compile(r"[\w\]]==")
_REAL_VERSION = re.compile(r"==\d")  # it may not exist, or a later step may need it: it runs


def _again(scripts: list[Candidate | None], parsed: list[list[_Command]], parts: list[str],
           installed_by: dict[str, tuple[int, int]]) -> dict[int, int]:
    """Blocks that only make a virtualenv or install pip itself, and then
    install what an earlier block did, or that show how to install another version
    of that: {step: README line of that one}."""
    out = {}
    for n, (script, cmds) in enumerate(zip(scripts, parsed, strict=True)):
        if script is None or parts[n]:
            continue
        about = re.split(r"[.!?]\s+", script.prose.strip())[-1] or "".join(script.headings[-1:])
        pins = _OTHER_VERSION.match(about) is not None
        line, prepares, plain = 0, pins and _PINNED.search(script.text) is not None \
            and not _REAL_VERSION.search(script.text), True
        for words in (w for c in cmds for w in c.parts or [("?",)]):
            bare, found = _unwrap(words), parse_install(words)
            if bare[:1] in _ENVIRONMENTS or bare[:2] in _ENVIRONMENTS:
                prepares = True
            elif found and found.tool == "apt" and all(map(_PYTHON_PACKAGES.match, found.packages)):
                prepares = True
            elif found and (found.tool == "pip" or prepares and pins) and not found.origin and all(
                    p in installed_by and installed_by[p][1] < script.lines[0] for p in found.packages):
                line = line or max(installed_by[p][1] for p in found.packages)
            elif not (_is_setup(words) or bare[0] == "ln") or _writes(words):
                plain = False
        if prepares and plain and line:
            out[n] = line
    return out


_MANAGES = re.compile(r"(?:install|inject|upgrade|reinstall|update|add)$")
_UPGRADING = re.compile(r"\W*(?:how to )?(?:upgrad|updat|uninstall)", re.IGNORECASE)


def _managed(parsed: list[list[_Command]], parts: list[str],
             dropped: list[tuple[_Option, _Option]], keep: dict[int, set[int]]) -> dict[int, int]:
    """Later blocks that only change an install that was left out, with the
    same tool: `pipx install x`, then `pipx inject x y` or `pipx upgrade x`.
    After an upgrade, restarting x or asking for its version is part of it.
    In a section on upgrading, `uv cache clean x` is for who used uv, too.
    {step: README line of the install that runs instead}."""
    left = {(o.install.tool, p.split("[", 1)[0]): (o.step, chosen.line)
            for o, chosen in reversed(dropped) if not o.available for p in o.install.packages}
    tools = {tool: at for (tool, _), at in left.items()}
    out = {}
    for n, cmds in enumerate(parsed):
        found: list[int] = []
        upgrading = bool(_UPGRADING.match(parts[n]))
        for words in (w for c in cmds for w in c.parts or [("?",)]):
            bare = _unwrap(words)
            named = ((_tool(bare), (_requirement(w) or "").split("[", 1)[0]) for w in bare[1:])
            step, line = next((left[x] for x in named if x in left), (n, 0))
            if upgrading and not line:
                step, line = tools.get("uv" if bare[:1] == ("uvx",) else _tool(bare), (n, 0))
            restarts = bare[:1] in ((), ("systemctl",))
            if any(found) and (restarts or bare[1:] in (("--version",), ("-V",), ("version",))):
                continue
            found.append(line if step < n and (upgrading or any(map(_MANAGES.match, bare[1:3]))) else 0)
        # A section on upgrading is a part of its own, but still about the same install.
        if found and all(found) and (upgrading or not parts[n]) and n not in keep:
            out[n] = found[0]
    return out


def _in_docker(parsed: list[list[_Command]], parts: list[str],
               installed_by: dict[str, tuple[int, int]], own: str | None,
               services: set[str]) -> dict[int, int]:
    """Blocks that only run the project in Docker, once it is installed
    another way: they build the repo's image, or use one with the name of
    an installed package. {step: README line of that install}."""
    # courseradl is the image of coursera-dl.
    packages = {p.split("[", 1)[0].replace("-", ""): at for p, at in reversed(installed_by.items())}
    out: dict[int, int] = {}
    for n, cmds in enumerate(parsed):
        if parts[n]:
            continue
        line = 0
        for words in (w for c in cmds for w in c.parts or [("?",)]):
            bare = _unwrap(words)
            if bare[:1] == ("docker",):
                step, at = n, 0
                if bare[1:2] == ("build",) and bare[-1] in (".", "./"):
                    step, at = installed_by.get(own or "", (n, 0))
                elif (image := parse_install(bare)) and not _is_service(words, own, services):
                    step, at = packages.get(next(iter(image.packages)).replace("-", ""), (n, 0))
                line = line or (at if step < n else 0)
            elif not (_is_setup(words) or bare[:2] == ("git", "clone") or bare[0] == "alias"):
                line = 0
                break
        if line:
            out[n] = line
    return out


def _from_source_blocks(scripts: list[Candidate | None], parsed: list[list[_Command]],
                        n: int) -> tuple[Install | None, int]:
    """_from_source(), also when a clone's install is in the next blocks of
    the same section or its subsections. And the last block of them."""
    found = _from_source(parsed[n])
    if found is not None or not _only_clones(parsed[n]):
        return found, n
    headings = scripts[n].headings  # type: ignore[union-attr]
    cmds = list(parsed[n])
    for m in range(n + 1, min(n + 4, len(scripts))):
        after = scripts[m]
        if after is None or not (after.headings == headings or (
                len(headings) > 2 and len(after.headings) == len(headings)
                and after.headings[:-1] == headings[:-1])):
            break
        cmds += parsed[m]
        if (found := _from_source(cmds)) is not None:
            return found, m
    return None, n


def _needs_clone(parsed: list[list[_Command]], n: int) -> bool:
    """Whether step n installs from a requirements file without a clone of
    its own: then the one before it has to stay."""
    return n < len(parsed) and not _clones(parsed[n]) and any(
        (i := parse_install(words)) is not None and any(p.startswith("-r ") for p in i.packages)
        for c in parsed[n] for words in c.parts)


def _only_clones(cmds: list[_Command]) -> bool:
    return bool(_clones(cmds)) and all(_unwrap(w)[:2] == ("git", "clone") or _is_setup(w)
                                       for c in cmds for w in c.parts or [("?",)])


def _own_name(parsed: list[list[_Command]], parts: list[str],
              all_headings: list[tuple[str, ...]]) -> str | None:
    """The package this README is about, if it installs it by name: the one
    that is in the title or has the name of a repo it clones."""
    title = slug(all_headings[0][0]).replace("-", "") if all_headings and all_headings[0] else ""
    repos = {_name(r) for cmds in parsed for r in _clones(cmds)}
    installs = [i for cmds, part in zip(parsed, parts, strict=True) if not part
                for c in cmds for words in c.parts if (i := parse_install(words)) and i.origin != "source"]
    names = [p for i in installs for p in sorted(i.packages) if not _LOCAL.match(p) and "[" not in p]
    # One from a git URL is as often a dependency: `pip install git+.../transformers`.
    return next((p for p in names if p in repos or (len(p) > 2 and p.replace("-", "") in title)), None)


_CD = {"cd", "pushd", "popd"}
_ANY_FOLDER = re.compile(r"[$<{]|your")  # `cd <repo>`


def _installs_local(command: _Command) -> bool:
    return any((i := parse_install(words)) is not None and any(map(_LOCAL.match, i.packages))
               for words in command.parts)


def _folders(scripts: list[Candidate | None], parsed: list[list[_Command]], names: set[str],
             missing: set[tuple[int, int]], exists: Callable[[str], bool]) -> list[dict[int, str]]:
    """The folder that each `pip install -e .` (by its first line) installs
    from: the path of the `cd` in its own block, or of one right before it
    that is only a `cd`; "." is the repo, which may go by one of the names.

    An install whose tool isn't there (`missing`) is most likely another way
    to do one that is, so it needs more to count as one of its own: without a
    `cd`, it is for the folder of the install before it, and a single other
    folder is the same one if the repo doesn't have it (it is the repo under
    another name)."""
    # A clone after the last install is of data or weights.
    last = max((n for n, cmds in enumerate(parsed) if any(map(_installs_local, cmds))), default=-1)
    clones = {frozenset(w.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git").lower()
                        for w in _unwrap(words)[2:] if not w.startswith("-"))
              for cmds in parsed[:last + 1]
              for c in cmds for words in c.parts if _unwrap(words)[:2] == ("git", "clone")}
    repo = names | {"", ".", "..", "~", "-"} | (frozenset.intersection(*clones) if clones else set())
    out: list[dict[int, str]] = []
    unsure: list[tuple[int, int]] = []
    now, only_moved = ".", False
    shell = "."  # the last folder gone into, whichever block did it
    before: str | None = None  # the folder of the last install
    last_missing = False
    there: dict[str, bool] = {}  # whether the repo has a folder
    sure: set[str] = set()  # the folders of installs whose tool is there
    for n, (script, cmds) in enumerate(zip(scripts, parsed, strict=True)):
        found: dict[int, str] = {}
        out.append(found)
        if script is None:
            continue
        lines = split_lines(script.text)
        moved = only_moved
        if not only_moved:
            now = "."
        only_moved = bool(cmds) and all(words[0] in _CD for c in cmds for words in c.parts)
        for command in cmds:
            outside = now, moved, shell
            for words in command.parts:
                if words[0] in _CD:
                    back = words == ("cd",) or words[0] == "popd"
                    path = re.sub(r"^(?:\.\.?/)+", "", "" if back else words[-1].rstrip("/"))
                    to = path.lower()
                    if to not in there:
                        there[to] = exists(path)
                    now = "." if to.rsplit("/", 1)[-1] in repo or _ANY_FOLDER.search(to) else to
                    shell, moved = now, True
                elif (i := parse_install(words)) is not None and any(map(_LOCAL.match, i.packages)):
                    is_missing = (n, command.first) in missing
                    if not is_missing or moved:
                        if not moved and last_missing and before is not None and before in (".", shell):
                            now = before  # the other way to do the one before
                        before = found.setdefault(command.first, now)
                        last_missing = is_missing
                        if not is_missing:
                            sure.add(before)
                        for m, first in unsure:  # no install before those
                            out[m][first] = before
                        unsure = []
                    elif before is not None:
                        found.setdefault(command.first, before)
                    else:
                        unsure.append((n, command.first))
            if lines[command.first].lstrip().startswith("("):  # a subshell
                now, moved, shell = outside
    for m, first in unsure:
        out[m][first] = "."
    folders = {f for found in out for f in found.values()}
    others = folders - {"."}
    if len(folders) == 1 or missing and len(sure) < 2 and len(others) == 1 and not there[min(others)]:
        return [dict.fromkeys(found, ".") for found in out]
    return out


def _entered(parsed: list[list[_Command]]) -> dict[str, int]:
    """For each folder a block goes into without cloning it itself, the
    last such block."""
    last: dict[str, int] = {}
    for n, cmds in enumerate(parsed):
        folders = {words[1].removeprefix("./").split("/")[0].lower()
                   for c in cmds for words in c.parts if words[0] == "cd" and words[1:]}
        last.update(dict.fromkeys(folders - _clones(cmds), n) if folders else {})
    return last


def _leave_environments(scripts: list[Candidate | None], parsed: list[list[_Command]],
                        out: dict[int, list[LeftOut]]) -> None:
    """Leave out `poetry shell` or `conda activate x` in the block after an
    `uv sync` or the like that is left out: there is no such environment."""
    for n in sorted(out):
        projects = [w for c in parsed[n] for w in c.parts if w[-1] == _PROJECT]
        if not projects or len(out[n]) < len(parsed[n]) and not (out[n][0].last - out[n][0].first):
            continue
        tools, folders = {_unwrap(w)[0] for w in projects}, _made(parsed[n], {"uv"})
        m = n + 1
        while m < len(scripts) and scripts[m] is not None and m not in out and parsed[m] and all(
                c.parts and all(_activates(w) in folders or (
                    _unwrap(w)[0] in tools and _unwrap(w)[1:2] in (("shell",), ("activate",), ("env",)))
                    for w in c.parts) for c in parsed[m]):
            line = out[n][0].instead
            out[m] = [LeftOut(c.first, c.last, line) for c in parsed[m]]
            m += 1


def _leave_clones(scripts: list[Candidate | None], parsed: list[list[_Command]],
                  dropped: dict[int, list[tuple[_Option, _Option]]], out: dict[int, list[LeftOut]],
                  twice: Collection[int]) -> None:
    """`git clone x`, `cd x`, `uv sync`, and the same with `pip install .` in the next block or the one
    before: of a block whose install is left out, the clone goes too, else there is one within the other.
    Not if the other block goes, as one that clones `twice`."""
    for n, pairs in dropped.items():
        chosen = pairs[0][1]
        if chosen.step in twice:
            continue
        first, last = sorted((n, chosen.step))
        gone = {part.first for part in out.get(n, [])}
        rest = [words for c in parsed[n] if c.first not in gone for words in c.parts or [("?",)]]
        if not gone or len(rest) != 2 or rest[0][:2] != ("git", "clone") or rest[1][0] != "cd" or any(
                scripts[first + 1:last]):
            continue
        same = [words for c in parsed[chosen.step] for words in c.parts]
        if same[:2] == rest and not any(words[0] in _CD for words in same[2:]):
            out[n] = [LeftOut(c.first, c.last, chosen.line) for c in parsed[n]]


def _leave_deactivations(scripts: list[Candidate | None], parsed: list[list[_Command]],
                         out: dict[int, list[LeftOut]]) -> None:
    """Leave out a `deactivate` if what activated the environment is left out."""
    line = 0  # README line of what runs instead, while the environment isn't there
    active = False  # whether an earlier one still is
    for n, script in enumerate(scripts):
        gone = {part.first: part.instead for part in out.get(n, [])}
        for command in parsed[n] if script else ():
            for words in command.parts:
                if _activates(words) or _enters_conda(words):
                    active = active or command.first not in gone
                    line = 0 if active else gone[command.first]
            if command.parts != (("deactivate",),) or command.first in gone:
                continue
            active = False
            if line and not (script and script.forced):
                out[n] = sorted([*out.get(n, []), LeftOut(command.first, command.last, line)],
                                key=lambda part: part.first)


def _keep_cd(parsed: list[list[_Command]], n: int, chosen: _Option, left: list[LeftOut],
             names: set[str], exists: Callable[[str], bool], cloned: dict[str, int],
             entered: dict[str, int]) -> list[LeftOut]:
    """`cd app` and `uv sync`, then "or" `pip install -e .` in a later block:
    that one is for the same folder, so the `cd` stays if nothing else goes
    there, and if it is a folder of the repo (not the repo by its name) or
    the clone, entered for the first time: `cloned` and `entered` are the
    first steps that make and go into a folder."""
    to = [re.sub(r"^(?:\.\.?/)+", "", words[1].rstrip("/")) for c in parsed[n] for words in c.parts
          if words[0] in ("cd", "pushd") and words[1:]]
    gone = {part.first for part in left}
    if _clones([c for c in parsed[n] if c.first in gone]):
        return left  # the clone goes, too
    if not to:
        return left  # what a `cd` adds is all this is about
    goes_to = {path.lower() for path in to}
    first_time = {f for f in goes_to if cloned.get(f, n) < n <= entered.get(f, n)}
    needed = first_time & goes_to and _needs_clone(parsed, n + 1) and not any(
        words[0] in _CD for c in parsed[n + 1] for words in c.parts)
    # A clone that stays in this block needs its `cd` whatever comes later.
    if not needed and not _clones(parsed[n]) & goes_to:
        if chosen.step <= n or chosen.command < 0:
            return left
        if any(words[0] in _CD for m in range(n + 1, chosen.step + 1)
               for c in parsed[m][:chosen.command + 1 if m == chosen.step else None] for words in c.parts):
            return left
        if not any(path.lower() in first_time or (
                path not in ("", ".", "..") and path.lower() not in names and exists(path)) for path in to):
            return left
    out = []
    for part in left:
        command = next(c for c in parsed[n] if c.first == part.first)
        cds = [words for words in command.parts if words[0] in _CD]
        if len(cds) < len(command.parts):
            out.append(replace(part, cd=" && ".join(map(shlex.join, cds)) or None))
    return out


def _folder(word: str) -> str:
    return word.removeprefix("./").split("/", 1)[0].lower()


def _made(cmds: list[_Command], installed: set[str]) -> set[str]:
    """The folders a block makes with mkdir or as a virtualenv."""
    found: set[str] = set()
    for bare in (_unwrap(words) for c in cmds for words in c.parts):
        args: tuple[str, ...] = ()
        if bare[:1] in (("mkdir",), ("venv",), ("virtualenv",)):
            args = bare[1:]
        elif bare[:2] == ("uv", "venv") and "uv" in installed:
            args = bare[2:] or (".venv",)
        elif bare[:2] == ("uv", "sync") and "uv" in installed:
            args = (".venv",)
        found |= {_folder(w) for w in args if not w.startswith("-")}
    return found - {"", ".", "..", "~"}


def _used_folders(parsed: list[list[_Command]]) -> dict[str, int]:
    """For each folder, the last block that goes into it, or names
    something in it, without making it itself."""
    last: dict[str, int] = {}
    for n, cmds in enumerate(parsed):
        parts = [words for c in cmds for words in c.parts]
        found = {_folder(w) for words in parts for w in words if "/" in w}
        found |= {_folder(words[1]) for words in parts if words[0] == "cd" and words[1:]}
        last.update(dict.fromkeys(found - _made(cmds, {"uv"}), n))
    return last


def _here(script: Candidate | None) -> set[int]:
    """The lines of a script that aren't for another OS."""
    if script is None:
        return set()
    lines = split_lines(script.text)
    return set(range(len(lines)) if script.forced else for_this_os(lines))


# What adds an apt repository, and what may do so: a script or a package from the web.
_SOURCE = re.compile(
    r"sources\.list|(?:add-apt|apt-add)-repository"
    r"(?! (?:-\w+ )*[\"']?(?:main|(?:uni|multi)verse|restricted)\b)|\bextrepo enable\b|\.deb\.sh\b")
_MAYBE_SOURCE = re.compile(rf"{_SOURCE.pattern}|\|\s*(?:sudo (?:-\w+ )*)?(?:ba)?sh\b|\.deb\b")


def _run_in_place(scripts: list[Candidate | None], parsed: list[list[_Command]], here: list[set[int]],
                  dropped: dict[int, list[tuple[_Option, _Option]]], out: dict[int, list[LeftOut]]) -> None:
    """Run the chosen install where another option was left out, if it only
    comes later in the README and is needed before: by the rest of the block
    (`brew install x`, then `x serve`), or by a block in between."""
    uses = [set() if s is None or (n in out and len(out[n]) == len(parsed[n])) else
            _uses(s, [c for c in parsed[n] if c.first in here[n]]) for n, s in enumerate(scripts)]
    uses_of: dict[str, list[int]] = {}
    for n, names in enumerate(uses):
        for name in names:
            uses_of.setdefault(name, []).append(n)
    numbered = [list(zip(split_lines(s.text), s.lines, strict=True)) if s else [] for s in scripts]
    sources = [n for n, s in enumerate(scripts) if s is not None and _SOURCE.search(s.text)]
    moved: set[_Option] = set()
    for n, pairs in dropped.items():
        script, left = scripts[n], out.get(n, [])
        assert script is not None
        lines = split_lines(script.text)
        gone = {i for part in left for i in range(part.first, part.last + 1)}
        rest = for_this_os([line for i, line in enumerate(lines)
                            if i not in gone and line.strip() and not line.lstrip().startswith("#")])
        runs: dict[int, list[tuple[str, int]]] = {}  # script line: what to run there
        line_of: dict[int, int] = {}  # and the README line of the install in that
        brought: set[tuple[int, int]] = set()
        placed: set[_Option] = set()
        for o, chosen in pairs:
            if (o.command < 0 or chosen.step <= n or chosen.command < 0 or chosen in moved or chosen in placed
                    or chosen.install.tool not in IN_IMAGE or parsed[n][o.command].first not in gone):
                continue
            if chosen.install.tool == "apt" and (_between(sources, n, chosen.step) or _MAYBE_SOURCE.search(
                    "\n".join(line for line, at in numbered[chosen.step] if at < chosen.line))):
                continue  # apt may not know the package before those lines
            names = {p.split("[", 1)[0] for p in chosen.install.packages}
            if not rest and not any(_between(uses_of.get(name, []), n, chosen.step) for name in names):
                continue
            install = parsed[chosen.step][chosen.command]
            cds = [any(w[0] in _CD for c in cmds for w in c.parts) for cmds in ([install], parsed[n])]
            if all(cds):
                continue  # `cd app && pip install .` where the shell is in app already
            with_it = _with_what_it_needs(parsed, here, out, n, chosen)
            if chosen.install.tool != "apt" and _between(sources, n, chosen.step + 1) and any(
                    not _exports(c) for m, c in with_it if (m, c) != (chosen.step, install)):
                continue  # nor what it needs
            first = parsed[n][o.command].first
            runs.setdefault(first, []).extend(
                line for m, c in with_it if (m, c.first) not in brought
                for line in numbered[m][c.first : c.last + 1])
            brought |= {(m, c.first) for m, c in with_it}
            line_of.setdefault(first, chosen.line)
            placed.add(chosen)
        new = [replace(part, run=tuple(runs[part.first]), instead=line_of[part.first])
               if part.first in runs else part for part in left]
        if new == left:
            continue
        text, numbers = without(script.text, script.lines, new)
        runs_here = {numbers[i] for i in for_this_os(split_lines(text))}
        if all(o.line in runs_here for o in placed):  # not under a "# Windows" comment
            out[n] = new
            moved |= placed


def _with_what_it_needs(parsed: list[list[_Command]], here: list[set[int]], out: dict[int, list[LeftOut]],
                        n: int, chosen: _Option) -> list[tuple[int, _Command]]:
    """An install that is to run in step n, and with their steps the `apt install libx-dev` and `export A=1`
    above it, in its block or in ones of their own right before that, and the `export PATH=...` right
    below it. Not `export KEY=your-key`, which step n would end at."""
    step, at = chosen.step, chosen.command
    above = [(step, c) for c in parsed[step][max(at - 20, 0):at]]  # all of them would be quadratic
    for m in range(step - 1, max(n, step - 4), -1):
        if not all(map(_gets_ready, parsed[m])):
            break
        above[:0] = [(m, c) for c in parsed[m][-20:]]
    ready = [(m, c) for m, c in above if _gets_ready(c) and c.first in here[m]
             and not any(part.first <= c.first <= part.last for part in out.get(m, []))
             and not any(map(_is_for_reader, c.parts))]
    below = [(step, c) for c in takewhile(_exports, parsed[step][at + 1:at + 5]) if c.first in here[step]
             and not any(map(_is_for_reader, c.parts))]
    return [*ready, (step, parsed[step][at]), *below]


def _exports(command: _Command) -> bool:
    return bool(command.parts) and all(words[0] == "export" or not _unwrap(words) for words in command.parts)


def _is_for_reader(words: tuple[str, ...]) -> bool:
    """`export KEY=your-key`, or another command that a step can't go beyond."""
    line = shlex.join(words)
    return Rules([], line).check(line, (1,)) is not None


def _gets_ready(command: _Command) -> bool:
    """`export A=1`, or an `apt install`, for which unrot runs the `apt update` itself. Not of a
    `./x.deb`, which something else has to get."""
    tools = [(_tool(bare), bare) for words in command.parts if (bare := _unwrap(words))]
    return _exports(command) or any("install" in bare[1:3] for _, bare in tools) and all(
        tool == "apt" and not any(w.endswith(".deb") for w in bare) for tool, bare in tools)


def _between(numbers: list[int], low: int, high: int) -> bool:
    """Whether one of these sorted numbers is between the two."""
    i = bisect_right(numbers, low)
    return i < len(numbers) and numbers[i] < high


_IMPORT = re.compile(r"\b(?:import|from)\s{1,9}([A-Za-z_]\w*)")


def _uses(script: Candidate, cmds: list[_Command]) -> set[str]:
    """The packages a block may use: the commands it runs (also with
    `python -m`) and the modules it imports."""
    lines = split_lines(script.text)
    text = "\n".join(line for c in cmds for line in lines[c.first : c.last + 1])
    commands = {_name(bare[0]) for c in cmds for words in c.parts if (bare := _unwrap(words))}
    return commands | {_name(m) for m in _IMPORT.findall(text)}


def _activates(words: tuple[str, ...]) -> str:
    """The folder of `source .venv/bin/activate`."""
    if words[0] in ("source", ".") and words[1:] and words[1].endswith("/activate"):
        return _folder(words[1])
    return ""


def _left_out(cmds: list[_Command], dropped: list[tuple[_Option, _Option]], keep: set[int],
              folder_used: bool) -> list[LeftOut]:
    chosen = dropped[0][1]
    if dropped[0][0].command == -1:  # from source: the whole block
        return [LeftOut(cmds[0].first, cmds[-1].last, chosen.line)]
    by_command = {o.command: c.line for o, c in reversed(dropped)}
    # A tool the README never installs can't run its other commands either
    # (`uv add x`, then `uv run x`): they belong to the option left out.
    missing = {o.install.tool for o, _ in dropped if not o.available}
    left: list[LeftOut] = []
    rest: list[_Command] = []
    unmade: set[str] = set()  # virtualenvs of a tool left out
    for i, command in enumerate(cmds):
        found = [parse_install(words) for words in command.parts]
        optional = all(f is not None or _is_setup(w) for f, w in zip(found, command.parts, strict=True))
        if i in by_command and i not in keep and optional:
            left.append(LeftOut(command.first, command.last, by_command[i]))
            unmade |= _made([command], {"uv"})
        elif i not in keep and command.parts and all(
                _tool(_unwrap(w)) in missing or (_tool(_unwrap(w)) == "uvx" and "uv" in missing)
                or (at and w[0] == "cd" and w[-1] in command.parts[at - 1])  # `uv init app && cd app`
                for at, w in enumerate(command.parts)):
            left.append(LeftOut(command.first, command.last, chosen.line))
            unmade |= _made([command], {"uv"})
        elif len(command.parts) == 1 and _activates(command.parts[0]) in unmade:
            left.append(LeftOut(command.first, command.last, chosen.line))
        else:
            rest.append(command)
            unmade -= _made([command], {"uv"})  # `python -m venv .venv`, after an `uv venv`
    if left and not folder_used and all(
            c.parts and all(_is_setup(w) and not _writes(w) for w in c.parts) for c in rest):
        left += [LeftOut(c.first, c.last, chosen.line) for c in rest]  # nothing left to set up for
    return sorted(left, key=lambda x: x.first)


# -- installs in prose -------------------------------------------------------------

_OTHER_OS = re.compile(r"\b(?:mac ?os|os ?x|windows|powershell|fedora|centos|rhel|arch|termux|android)\b",
                       re.IGNORECASE)
# Among a line's first words: an install, also of something we can't name
# (`make install`, `python setup.py install`, `docker compose up`).
_INSTALLS = {"install", "setup.py", "bootstrap", "./install.sh", "install.sh"}
# These two are common words in code too, so only after a tool that has them.
_UP = {"up", "sync"}
_UP_TOOLS = {"docker", "docker-compose", "podman", "podman-compose", "compose", "vagrant", "make", "just",
             "task", "uv", "pipenv", "pdm", "poetry", "rye"}


_FILES = {"yaml", "yml", "toml", "json", "jsonc", "ini", "cfg", "dockerfile", "makefile",
          "xml", "html", "diff", "tree", "nix"}
_TO_WORK_ON_IT = re.compile(r"\binstall\b.* (?:-e|--editable) ?[\"']?\.\[[^\]]*\b(?:dev|tests?|docs|lint)\b")
_NOTEBOOK = re.compile(r"\s*(?:[!%$]|pip3? |python3? -m pip )")  # also a mistagged `pip install x`
_PYTHONS = {"python", "py", "python3", "ipython", "pycon"}


def only_pip_installs(block: Block) -> bool:
    """Whether a block is nothing but `pip install x` and the like, or starts with
    `$ pip install x`: commands, even if its fence says "python" or "text"."""
    if language(block.info) in _FILES:
        return False
    lines = split_lines(block.text)
    first = prompt(next((ln for ln in lines if ln.strip()), ""))
    if first and is_installer((first["cmd"] or "").strip()) and (
            language(block.info) not in WINDOWS_LANGS | OTHER_SHELL_LANGS):
        return True
    parts = [words for c in commands(block.text) for words in c.parts or [("?",)]]
    found = [parse_install(words) for words in parts]
    return bool(found) and all(i is not None and i.tool in ("pip", "pipx", "uv") and _unwrap(w)[0] != "uvx"
                               for w, i in zip(parts, found, strict=True))


def gets_only_others(script: str, names: Collection[str]) -> bool:
    """Whether what a script installs with pip or uv is other projects, by their
    address or with nothing else in it: not `pip install maturin` and `maturin develop`."""
    parts = [words for c in commands(script) for words in c.parts or [("?",)]]
    every = [i for i in map(parse_install, parts) if i is not None and i.tool in ("pip", "pipx", "uv")]
    found = {p.split("[", 1)[0] for i in every for p in i.packages}
    return bool(found) and not any(p in names or p.startswith((".", "-")) for p in found) and (
        len(every) == len(parts) or any(i.origin == "git" for i in every))


# Their `install` is for git hooks or a browser, not for a package.
_SETS_UP = re.compile(r"(?:\S*/)?(?:pre-commit|playwright|lefthook) install\b|git lfs install\b")
_RUN_BY = re.compile(r"(?:(?:uv|poetry|pdm|hatch|pipenv) run|npx|uvx) ")


# `poetry install --with tests`, "Install test dependencies": `pip install -e '.[test]'`.
_WITH_TESTS = re.compile(r"(?:poetry|pdm) install\b.* --?(?:with|G|group)[ =](?:dev|tests?|lint|docs)\b")


def _gets_only_others(text: str, own: Collection[str]) -> bool:
    """Whether a line installs other packages, all by name, and none that is
    called anything like the project: `sudo apt install libdemo-dev` may be it."""
    parts = _words(text)
    installs = [(w, i) for w in parts if (i := parse_install(w)) or not _INSTALLS.isdisjoint(w)]
    ours = [name.replace("-", "") for name in own]

    def another(words: tuple[str, ...], install: Install | None) -> bool:
        if _SETS_UP.match(_RUN_BY.sub("", " ".join(_unwrap(words)), count=1)):
            return True
        return (install is not None and bool(install.packages) and not install.origin
                and install.tool not in ("docker", "script") and not any(
                    _LOCAL.match(p) or name in (q := _name(p.split("[")[0]).replace("-", "")) or q in name
                    for p in install.packages for name in ours))

    return bool(installs) and all(another(w, i) for w, i in installs)


def install_in_blocks(blocks: list[Block], own: Collection[str] = (), stays: bool = False,
                      others: bool = True) -> bool:
    """Whether any code block for this OS shows how to install something,
    run or not. A file of its own (YAML, a Dockerfile) or a tree of files
    doesn't, and Python does only in a notebook's `!pip install`. With the
    names of the project: other than for those who work on it, what its own
    command installs (`demo install x`), and a container it starts. If it has
    to stay, `uvx x` isn't one: no later command finds x. Without `others`, nor
    is what surely gets something else: `apt install ffmpeg`, `pre-commit install`."""
    for block in blocks:
        lang = language(block.info)
        if lang in _FILES or for_other_os(block) or own and block_for_contributors(block):
            continue
        for line in split_lines(block.text):
            text = line.strip().lstrip("$%!> ")
            if lang in _PYTHONS and not _NOTEBOOK.match(line):
                continue
            if len(text) > _MAX_COMMAND or text.startswith(("#", "//", "├", "└", "│", "|")):
                continue
            words = text.split(maxsplit=5)[:5]
            if own and _TO_WORK_ON_IT.search(text) and "install" not in " ".join(block.headings[-1:]).lower():
                continue
            if own and not others and (_gets_only_others(text, own) or _WITH_TESTS.match(text) or (
                    _TO_WORK_ON_IT.search(text) and _NO_STEP.search(" ".join(block.headings[-1:])))):
                continue
            if own and words and (_name(words[0]) in own or words[:2] == ["docker", "run"]):
                continue
            if words == ["setup.py"] or words[:2] == ["setup.py", "#"]:
                continue  # in a list of files
            if not _INSTALLS.isdisjoint(words) or any(
                    w in _UP and not _UP_TOOLS.isdisjoint(words[:i]) for i, w in enumerate(words)):
                return True
            if any((i := parse_install(part)) and not (stays and i.runs)
                   or ("|" in part and part[-1] in ("sh", "bash"))
                   for part in _words(text)):
                return True
    return False


_INSTALL_WORD = re.compile(r"\s(?:install|add|get|i)\s")


def slug(text: str) -> str:
    """Prose as a package name would be written: "Silero VAD" -> "silero-vad"."""
    return _name(re.sub(r"[^\w.-]+", "-", text))


def _under_other_os(headings: tuple[str, ...]) -> bool:
    """By the innermost heading that names any OS."""
    for heading in reversed(headings):
        if names_ours(heading):
            return False
        if _OTHER_OS.search(heading):
            return True
    return False


# "- [x](https://...): ...", one of the projects in a long list of them.
_ENTRY = re.compile(r"\s*(?:[-*+|]|\d+[.)])\s*[*_]*\[[^\]]{1,100}\]\(https?:")


_NOT_FOR_US = re.compile(r"\b(?:not|never|instead of|coming soon|planned)\b|n't\b", re.IGNORECASE)
_OTHER_WAYS = {"conda", "mamba", "micromamba", "pixi", "brew", "nix"}


# The words that may stand before the command: "Install the latest version from PyPI with:", "pip:".
_LABEL = {"pip", "pip3", "pipx", "uv", "pypi", "python", "with", "using", "via", "from", "by", "the",
          "latest", "stable", "release", "released", "published", "version", "package"}
_TELLING = _LABEL | {"to", "install", "installation", "it", "this", "library", "running", "run", "on"}
# And after it: nothing, another sentence, or "or `pip install demo[y]`".
_AND_THATS_IT = re.compile(r"[`*_]*(?:\s*(?:$|\|)|\.(?:\s|$)| or `| should work for\b)")
# Around it: not published, not anymore, not this one, or not for users.
_DOUBT = re.compile(
    r"\bnot\b|n['\u2019]t\b|\b(?:never|no longer|cannot|unsupported|unpublished|deprecated|avoid|instead"
    r"|soon|once [\w ]{0,30}(?:publish|releas|available)|until|will be|planned|used to|legacy|broken|"
    r"fails?|(?:an)?other project|different (?:project|package)"
    r"|develop(?:ers?|ment)|contribut\w*)\b", re.IGNORECASE)
_NO_STEP = re.compile(
    r"change ?log|release notes|history|\bnews\b|roadmap|to-?do\b|status|faq|question|trouble|problem|issue"
    r"|develop|contribut|hacking|\btest|upgrad|updat|uninstall|legacy|\bold|previous|planned|future|\d\.\d",
    re.IGNORECASE)
_DEV_EXTRA = re.compile(r"\[[^\]]*\b(?:dev\w*|tests?|testing|docs?|lint)\b")


_USUAL = {"-U", "--upgrade", "--user", "--break-system-packages", "-g", "--locked"}


def _tells_to(before: str, names: Collection[str]) -> bool | None:
    """Whether the text before a command is "Install it with" or the like. None if it says
    more: a condition, a question, a date, an unticked box."""
    words = re.findall(r"[^\W_]+", re.sub(r"\W*\w[.)]\s", "", before[:300], count=1).lower())
    if len(before) > 300 or re.search(r"[]\[~?!'\u2019]", before):
        return None
    says = not {"install", "installation"}.isdisjoint(words[:2])
    known = _TELLING.union(*(name.split("-") for name in names)) if says else _LABEL
    return says if known.issuperset(words) else None


def _is_exactly(code: InlineCode, install: Install, names: Collection[str], lines: list[str],
                title: str) -> bool:
    """Whether a sentence has every reader install the project by its own name: it says
    "Install" at most, in a section on that, and nothing near it casts doubt on it.
    With an extra only in "Install with `pip install demo[x]`"."""
    package = next(iter(install.packages), "")
    options = {w for w in code.text.split() if w.startswith("-") and w != "-m"}
    before, _, after = code.prose.partition(code.text)
    tells = _tells_to(before, names)
    if (len(install.packages) != 1 or package.split("[", 1)[0] not in names or install.origin
            or tells is None or "[" in package and not tells or _DEV_EXTRA.search(package)
            or not _AND_THATS_IT.match(after) or not options <= _USUAL):
        return False
    sections = code.headings[code.headings[:1] == (title,):]
    if any(map(_NO_STEP.search, sections)) or sections and not any(map(_INSTALLING.search, sections)):
        return False
    near: list[str] = [code.prose]
    for beside in (lines[max(0, code.line - 21):code.line - 1][::-1], lines[code.line:code.line + 20]):
        blank = 0  # up to the end of the paragraph next to it, or the heading
        for i, line in enumerate(beside):
            blank += not line.strip() and (i == 0 or bool(beside[i - 1].strip()))
            if blank == 2 or re.match(r"\s*(?:#|```|~~~|=+\s*$|-{3,}\s*$)", line):
                break
            near.append(line[:1000])
    return not any(map(_DOUBT.search, near))


# What a sentence says of a command that nobody is to run, or not yet: "don't run `x`", "`x` won't work".
# Only where it can be about nothing else, so the words stand right at the command, or start the sentence
# that leads up to it. Not "Homebrew is planned; `x` works" or "`x` doesn't work on ARM". In it, `it` stands
# for the package's name, too.
_IT = r"(?:it|this|that|(?:the|this) (?:package|project|release|library|tool)|(?:version )?v?\d[\w.]*)"
_INDEX = r"(?:the )?(?:public )?(?:pypi|npm|crates\.io)\b"
_ONCE_OUT = (rf"(?:(?:once|when|after|as soon as) {_IT}(?: is|'s| gets| has been) (?:\w+ )?"
             rf"(?:published|released|out|on {_INDEX})|once (?:published|released)"
             r"|after (?:(?:the|its|our) )?"
             r"(?:publication|publishing|(?:(?:first|initial|public|official|stable) )+release))\b")
# Nothing else follows, or only why, or what to do instead.
_STOPS = r"(?=\W*$| ?[,;:.()\[\]\u2013\u2014]| -| (?:yet|because|since|so)\b)"
_DO_NOT = re.compile(
    r"(?:(?<!\byou )(?<!\bwe )(?<!\bthey )\bdo(?: not|n't)|\bnever|\b(?:must|should)(?: not|n't)"
    r"|\b(?:you|we) (?:cannot|can't)|(?:[,(\u2013\u2014-] ?|\band )not)"
    r"(?: (?:yet|us(?:e|ing)|run|try|do|execute|install|with|via|by|a|the|plain|command))* ?$", re.IGNORECASE)
_LATER = re.compile(
    rf"\W*(?:coming soon|planned|(?:{_IT}(?: is|'s| has)? ?)?(?:not|n't) (?:yet )?(?:been )?"
    r"(?:published|released|available)(?: yet)?|once (?:it|this|that) (?:is|has been))[\s:(]*$"
    # "Once it's published, you can install it with"
    rf"|\W*{_ONCE_OUT}(?:[\s,:]+(?:then|you|we|users|can|will|may|be|able|to|it|install|get|run|use|just|simply"
    r"|with|via|by|using|running))*[\s:]*$", re.IGNORECASE)
_NOT_NOW = re.compile(
    r"\W{0,6}(?:(?:currently|still|unfortunately|now|which|this|it|that|would) ){0,3}(?:"
    r"(?:(?:wo|does|do|ca|is|are)n't|(?:will|does|do|is|are) not|cannot|not) "
    r"(?:(?:yet|be|currently|actually|been) )*(?>(?:work|available|possible|published|released|supported)"
    rf"(?: (?:yet|properly|correctly|reliably))?){_STOPS}"
    rf"|(?:(?:is|are) )?no longer (?:works?|available|possible|published|supported){_STOPS}"
    r"|(?:(?:will be )?(?:coming|available) )?(?:soon|planned)(?=\W*$|[,;)])"
    r"|will (?:(?:then|only|also|soon) )?be (?:available|possible|published)"
    rf"(?=\W*$|[,;)]| (?:soon|later|shortly)\b| {_ONCE_OUT})"
    rf"|(?:(?:will )?(?:(?:then|only) )?work )?{_ONCE_OUT}"
    r"|(?:is|gets?|gives?|installs?) (?:you )?(?:another project|some(?:one|body) else's \w+"
    rf"|(?:an? )?(?:different|unrelated)(?: \w+)? (?:project|package|tool|library|program)){_STOPS})",
    re.IGNORECASE)
_IF = re.compile(r"\b(?:if|unless|until|why)\b", re.IGNORECASE)


def _told_not_to(code: InlineCode, install: Install) -> bool:
    """Whether the sentence that an inline command stands in says that nobody is to run it, or not yet:
    each one that has the command, if the paragraph has it more than once."""
    prose = code.prose
    parts = re.split(rf"`\s*(?:\$ )?{re.escape(code.text)}\s*`", prose)
    names = "|".join(re.escape(p.partition("[")[0]) for p in sorted(install.packages)[:20])
    named = re.compile(rf"`?(?<![\w./-])(?:{names})(?![\w/-]|\.\w)`?", re.IGNORECASE)
    around = [(_plainly(a[-400:], named), _plainly(b[:400], named)) for a, b in pairwise(parts)]
    return bool(around) and all(_says_not_to(before, after) for before, after in around)


def _plainly(prose: str, named: re.Pattern[str]) -> str:
    """Without emphasis and line breaks, and with "it" for the package."""
    return re.sub(r"\s+", " ", named.sub("it", re.sub(r"[*_]+", "", prose.replace("\u2019", "'"))))


def _says_not_to(before: str, after: str) -> bool:
    if before.rstrip().endswith("~~") and after.lstrip().startswith("~~"):
        return True
    before = re.split(r"[.!?] ", before)[-1]
    end = re.search(r"[.!?](?: |$)", after)
    if end and end[0][0] == "?" or _IF.search(before):
        return False  # "Why not `x`?", "If you can't clone it, `x`"
    after = after[:end.start()] if end else after
    return bool(_NOT_NOW.match(after) or _LATER.match(before)
                or _DO_NOT.search(before) and re.match(_STOPS, after))


def install_in_prose(codes: list[InlineCode], markdown: str, only_own: bool = False,
                     names: Collection[str] = (), exactly: bool = False) -> InlineCode | None:
    """The install command to run when no code block has one: a plain one
    for a package its paragraph is about. Of several, the project's own
    first: the one named in the title, or one of its `names`, else the name
    the README uses most; and a tool the image has before one it lacks. `exactly`:
    only what _is_exactly() takes."""
    found: list[tuple[bool, bool, int, int, InlineCode]] = []
    name = slug(first_heading(markdown))
    title = name.replace("-", "")
    text = markdown.lower()
    lines = split_lines(markdown)
    is_list = sum(_ENTRY.match(line) is not None for line in lines) >= 20
    # The first ones are enough, and looking at every one would be quadratic.
    for i, code in enumerate([c for c in codes if _INSTALL_WORD.search(c.text)][:50]):
        parts = _words(code.text)
        install = parse_install(parts[0]) if len(parts) == 1 else None
        if (install is None or install.runs or install.tool in {"script", "docker", "apt"} | OTHER_OS_TOOLS
                or any("[" in p and not exactly or _LOCAL.match(p) for p in install.packages)):
            continue
        if exactly and not _is_exactly(code, install, names, lines, first_heading(markdown)):
            continue
        if _under_other_os(code.headings) or _told_not_to(code, install):
            continue
        packages = sorted(install.packages)[:20]  # each is looked for in the whole README
        own = exactly or any(p in names or p.replace("-", "") in title for p in packages)
        named = exactly or any(p in names or (name + "-").startswith(p + "-") or p.replace("-", "") == title
                    for p in packages)
        if only_own and (install.tool in _OTHER_WAYS or not named or _NOT_FOR_US.search(code.prose)
                or _OTHER_OS.search(code.prose) and "linux" not in code.prose.lower()
                or re.search(r"[=<~]=|<", code.text)):
            continue
        about = slug(code.prose.replace(code.text, ""))
        mentions = max(text.count(p) for p in packages)
        if not own and mentions < 5 and (not any(p in about for p in packages)
                                         or (is_list and _ENTRY.match(lines[code.line - 1]))):
            continue  # a dependency, a tip or another project, not "Black can be installed by running ..."
        second = install.tool != "pip" if only_own else install.tool not in IN_IMAGE
        found.append((not own, second, -mentions, i, code))
    return min(found, key=lambda f: f[:4])[4] if found else None


def prose_block(code: InlineCode, index: int) -> Block:
    """An inline command as a block of its own. It isn't a code block, so it
    has no language, and takes the first index no code block has."""
    return Block(index=index, lang=None, info="", text=code.text + "\n", start_line=code.line,
                 end_line=code.line, prose_before=code.prose, headings=code.headings,
                 heading_levels=code.heading_levels, directive=None, indented=False)


def without(text: str, lines: tuple[int, ...], left: list[LeftOut]) -> tuple[str, tuple[int, ...]]:
    """A script and its line map, without the commands left out and with
    what runs in their place."""
    gone = {i for part in left for i in range(part.first, part.last + 1)}
    kept: list[tuple[str, int]] = []
    cds = {part.first: part.cd for part in left if part.cd is not None}
    instead = {part.first: part.run for part in left if part.run is not None}
    for i, (line, number) in enumerate(zip(split_lines(text), lines, strict=True)):
        if i in cds:
            kept.append((cds[i], number))
        if i in instead:
            kept += instead[i]
        elif i not in gone:
            kept.append((line, number))
    return "".join(f"{line}\n" for line, _ in kept), tuple(number for _, number in kept)


# -- what a command asks its index for (registry.py) ------------------------------

PYPI, NPM = "PyPI", "npm"
_INDEX_OF = {"pip": PYPI, "easy_install": PYPI, "uv": PYPI, "pipx": PYPI, "poetry": PYPI, "pdm": PYPI,
             "pipenv": PYPI, "npm": NPM, "yarn": NPM, "pnpm": NPM, "bun": NPM}
# npm's programs that run a package's command: `npx x`.
_BY_NODE: tuple[tuple[str, ...], ...] = (
    ("npx",), ("npm", "exec"), ("npm", "x"), ("pnpm", "dlx"), ("pnpx",), ("bunx",), ("bun", "x"),
    ("yarn", "dlx"))
# Another place than the usual index, or not all that it has.
_NOT_ITS_INDEX = re.compile(
    r"-i|-f|--(?:[a-z-]*index[a-z-]*|registry|workspace|find-links|source|git|path|pypi-mirror)")
# Options without a value. After any other that isn't known, the next word may be one.
_ALONE = {
    "-U", "--upgrade", "-q", "--quiet", "-y", "--yes", "--user", "--pre", "--force", "--no-deps", "-D",
    "--dev", "--save-dev", "--save", "-S", "-g", "--global", "--system", "--break-system-packages",
    "--no-cache-dir", "--no-cache", "--force-reinstall", "--include-deps", "-v", "--verbose", "--reinstall",
    "-E", "--exact", "--save-exact", "--no-build-isolation", "--ignore-installed", "--no-install",
    "--locked", "--isolated", "--legacy-peer-deps", "--native-tls", "-I"}


def asked_for(words: tuple[str, ...]) -> tuple[str, list[str], bool]:
    """The index that a command gets packages from ("" if it doesn't), them as it names them, and
    whether npm would first look for a program of that name nearby."""
    words = _unwrap(words)
    if any(_NOT_ITS_INDEX.fullmatch(w.partition("=")[0]) for w in words[1:]):
        return "", [], False
    if run := next((r for r in _BY_NODE if words[:len(r)] == r), None):
        args = list(words[len(run):])
        while args and args[0].startswith("-"):
            option, _, value = args.pop(0).partition("=")
            if option in ("-p", "--package"):
                return NPM, [value or "".join(args[:1])], False
            if option not in ("-y", "--yes", "-q", "--quiet"):
                return "", [], False
        return NPM, args[:1], run != ("yarn", "dlx")
    tool, args = _tool(words), list(words[1:])
    if tool == "uvx":
        tool, args = "uv", ["tool", "run", *args]
    verb = next((v for v in _VERBS.get(tool, ()) if tuple(args[:len(v)]) == v), None)
    if verb is None or tool not in _INDEX_OF:
        return "", [], False
    runs, found = verb[-1:] == ("run",), []
    args = args[len(verb):]
    while args:
        word = args.pop(0)
        if not word.startswith("-"):
            found.append(word)
            if runs:
                break
        elif word.partition("=")[0] in ("--from", "--spec"):  # where x is, also for `uv tool install x`
            return _INDEX_OF[tool], [word.partition("=")[2] or "".join(args[:1])], False
        elif "=" not in word and word not in _ALONE or word in _VALUES.get(tool, ()):
            if runs and word not in _VALUES.get(tool, ()):
                return "", [], False  # `uvx --offline x y`: nobody knows whether x is its value
            del args[:1]
    return _INDEX_OF[tool], found, False


def without_prefix(words: tuple[str, ...]) -> tuple[str, ...]:
    """A command without `sudo`, `A=1` and `python -m`."""
    return _unwrap(words)


# A package that isn't for everyone or not out yet, or that the reader writes; or an old or a wrong name, such
# as one that the project keeps an agent from installing.
_NOT_FOR_ALL = re.compile(
    r"\b(?:private|internal|proprietary|enterprise|beta|customers?|subscribers?|licen[cs]ed?|coming in"
    r"|(?:when|after) [\w ]{0,30}(?:publish|releas)\w*|made[- ]up|hallucinat\w*|malicious|fake"
    r"|blocked|your (?:own )?(?:package(?! manager)|plugin|extension|module"
    r"|library|adapter)|old|renamed|former(?:ly)?|previously|wrong|was called|typo\w*)\b", re.IGNORECASE)


def told_to_users(prose: str, headings: tuple[str, ...]) -> bool:
    """Whether a command is for every user now, as far as the text at it says: not for contributors,
    another OS or a later release, and nothing casts doubt on it."""
    return not (for_contributors(headings) or _under_other_os(headings) or _DOUBT.search(prose)
                or _NOT_FOR_ALL.search(prose) or any(map(_NO_STEP.search, headings[1:])))
