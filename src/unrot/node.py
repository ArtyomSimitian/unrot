"""What a README leaves out of a project for Node.js, and its reader knows: the project's own packages
have to be installed before its scripts run, and a Node.js that is too new for them makes place for an
older one. unrot sees to that, says so in a note, and goes on (docs/design.md, section 4)."""

from __future__ import annotations

import json
import re
import shlex
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Protocol, TypeVar

from unrot import report
from unrot.commands import KNOWN
from unrot.evidence import NAMES_NODE
from unrot.libraries import Libraries, lacking
from unrot.needs import commands_in
from unrot.planner import Step, to_background
from unrot.published import fits
from unrot.rules import Simple
from unrot.runner import BG_DIR, BLOCK_DIR, BlockResult
from unrot.script import statements
from unrot.verdict import COMMON_TOOLS

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

IMAGE_NODE = 26  # its major version in the Dockerfile
_SUPPORTED = (24, 22)  # and older than that one, the newest first
_OPENSSL_3 = 17  # the first with it: what fails for that needs an older one
_MANAGERS = ("npm", "yarn", "pnpm", "bun")
_INSTALL_TIME = 280  # seconds
_MOST_TRIES = 4  # of another Node.js in one README: each installs the packages again


class Shell(Protocol):
    """What this needs of a ShellSession."""

    def look(self, command: str, timeout: float = ...) -> str: ...
    def supply(self, tool: str) -> bool: ...
    def use_node(self, major: int | None) -> bool: ...


class Time(Protocol):
    """And of a Budget."""

    def paused(self) -> AbstractContextManager[None]: ...
    def step(self) -> tuple[float, float | None]: ...


_S = TypeVar("_S", bound=Shell)
_T = TypeVar("_T", bound=Time)
Rest = tuple[str, int]
"""What is left of a script, and its first line, from 0."""
RestOf = Callable[[Step, BlockResult, str | None], Rest | None]
"""retry.from_failure"""


# -- Which versions ---------------------------------------------------------
# The patterns in this file read what strangers wrote: none has a run without a limit next to another one,
# or a long README or log would take minutes.

_MAJORS = frozenset(range(4, 41))
_COMPARES = re.compile(r"(>=|<=|[<>=^~])?\s{0,8}v?(\d{1,9}|[xX*])(?:\.(\d{1,9}|[xX*]))?"
                       r"(?:\.(?:\d{1,9}|[xX*]))?(?:-[\w.-]{1,80})?(?=[\s,]|$)")
_FROM_TO = re.compile(r"v?(\d{1,9})[\w.]{0,80}\s{1,8}-\s{1,8}v?(\d{1,9})[\w.]{0,80}")


def majors(versions: str) -> frozenset[int] | None:
    """The major versions of Node.js whose newest release will do, going by an npm range (`engines`,
    `.nvmrc`); None if it can't be read. Of a range inside one major version (`~22.3`), that one."""
    allowed: set[int] = set()
    if len(versions) > 300:
        return None
    for either in versions.split("||"):
        either = either.strip()
        if m := _FROM_TO.fullmatch(either):
            allowed |= {n for n in _MAJORS if int(m[1]) <= n <= int(m[2])}
            continue
        if _COMPARES.sub("", either).strip(" ,"):
            return None
        clauses = [(op, int(major), minor.isdigit()) for op, major, minor in _COMPARES.findall(either)
                   if major.isdigit()]
        allowed |= {n for n in _MAJORS if all(_will_do(n, *clause) for clause in clauses)}
    return frozenset(allowed)


def _will_do(major: int, op: str, asked: int, exact: bool) -> bool:
    """Whether the newest release of a major version is `>=22`, say. `exact`: or `>=22.3`."""
    if op in (">", ">="):
        return major > asked or major == asked and (exact or op == ">=")
    if op in ("<", "<="):
        return major < asked or major == asked and not exact and op == "<="
    return major == asked


_NUMBER = r"v?(\d{1,2})(?![\d])((?:\.(?:\d{1,5}|x)){0,3})"
_SAYS = re.compile(
    r"(?<![\w@/.-])node(?:\.?js)?(?![\w/@])(?:\]\([^)\s]{0,300}\))?[\s:|(*_`–—\]]{0,8}"
    r"(?:(?:versions?|runtime|lts|is|must be|required|requires|needs)\b[\s:|(*_`]{0,6}){0,3}"
    r"(>=|≥|<=|≤|[<>^~=]|(?:at least|minimum|newer than|up to|below|lower than|older than)\b)?\s{0,8}"
    + _NUMBER + r"(?:\s{0,8}(\+|(?:(?:and|or),?\s{1,8})?"
    r"(?:higher|later|newer|above|greater|up|lower|older|below|earlier)\b)"
    r"|\s{0,8}(-|–|—|to\b|through\b|and\b|,)?\s{0,8}(<=?)?\s{0,8}" + _NUMBER + r")?", re.IGNORECASE)


# What comes next in a list: "18.x / 20.x / 22.x", "^20 || ^22".
_MORE = re.compile(r"\s{0,8}(?:,|/|\|\|?|&|\b(?:or|and)\b)\s{0,8}(?:(?:or|and)\s{1,8})?"
                   r"(?:[\^~=]\s{0,8}v?(\d{1,2})(?!\d)[\d.]{0,20}|v?(\d{1,2})\.x)(?!\w)", re.IGNORECASE)
_OR_LATER = re.compile(r"\s{0,8}(?:\+|(?:(?:and|or),?\s{1,8})?(?:higher|later|newer|above|greater|up)\b)",
                       re.IGNORECASE)
# "Does not work with Node.js 18 or older", "Node.js 16 or lower is not supported".
_NOT_BEFORE = re.compile(r"(?:\bnot|n['’]t|\bno longer|\bdrop(?:s|ped)?|\bunsupported|\bincompatible)\b"
                         r"[^.\n();:,\d]{0,50}$", re.IGNORECASE)
_NOT_AFTER = re.compile(r"[^.\n();:,\d]{0,30}?(?:\b(?:not|no longer|never)|n['’]t)\b[^.\n();:,\d]{0,15}?"
                        r"\b(?:support\w{0,9}|work\w{0,9}|compatible|enough|possible)\b"
                        r"|[^.\n();:,\d]{0,30}?\b(?:unsupported|incompatible|too old|too new)\b",
                        re.IGNORECASE)


def _listed(readme: str, first: int, at: int) -> set[int]:
    """The major versions in a list that goes on there, or all from the first on: "18.x, 20.x or later"."""
    good = {first}
    while m := _MORE.match(readme, at):
        good.add(int(m[1] or m[2]))
        at = m.end()
    return {n for n in _MAJORS if n >= min(good)} if _OR_LATER.match(readme, at) else good


def readme_majors(readme: str) -> frozenset[int] | None:
    """The major versions of Node.js that the README's text allows; None if it names none. "Node.js 18"
    is the oldest that will do, as most mean it, but "not Node.js 18" is only about that one."""
    allowed = None
    for m in _SAYS.finditer(readme):
        op, first, rest, after, between, less, last = (m[i] or "" for i in range(1, 8))
        a, b, op, after = int(first), int(last or 0), op.lower(), after.lower()
        if not 4 <= a <= 40:
            continue
        if b > a and (less or between in ("-", "–", "—", "to", "through")):
            good = {n for n in _MAJORS if a <= n < b or n == b and less != "<"}
        elif after.endswith(("lower", "older", "below", "earlier")) or op in ("<=", "≤", "up to"):
            good = {n for n in _MAJORS if n <= a}
        elif op in ("<", "below", "lower than", "older than"):
            good = {n for n in _MAJORS if n < a}
        elif not after and not less and (op in ("^", "~", "=") or not op and rest.lower() == ".x"):
            good = _listed(readme, a, m.end(3))
        else:
            good = {n for n in _MAJORS if n >= a}
        if _NOT_BEFORE.search(readme[max(0, m.start() - 80):m.start()]) or _NOT_AFTER.match(readme, m.end()):
            good = {*_MAJORS} - (good if after or op or b else {a})
        allowed = good if allowed is None else allowed & good
    return frozenset(allowed) if allowed else None


def node_for(readme: str, engines: str) -> int | None:
    """The major version of the Node.js that a reader gets first, if not the image's: the README says
    that it isn't for that one, and so do the `engines` of its package.json. The newest that both allow."""
    says, asks = readme_majors(readme), majors(engines) if engines else None
    if says is None or asks is None or IMAGE_NODE in says | asks:
        return None
    return _newest(says & asks)


def _newest(allowed: Iterable[int]) -> int | None:
    """The one to take if the image's won't do: still supported if possible, and a release that lasts."""
    good = {n for n in allowed if n < IMAGE_NODE}
    return next((n for n in _SUPPORTED if n in good), max((n for n in good if n % 2 == 0), default=None))


# -- What the folder says ---------------------------------------------------

_MARK = "unrot-node "
# The package.json files from the shell's folder up to the home, with what counts of each, and the files
# around them. Run by the project's own Node.js, without what the README put into NODE_OPTIONS.
_PROBE = """
const fs = require("fs"), path = require("path");
const read = f => { try { return fs.readFileSync(f, "utf8").slice(0, 4e6) } catch { return "" } };
const found = [];
for (let d = process.cwd(); ; d = path.dirname(d)) {
  let p = null;
  try { p = JSON.parse(read(d + "/package.json").replace(/^\\uFEFF/, "")) } catch {}
  if (p && typeof p === "object") {
    const lists = ["dependencies", "devDependencies", "optionalDependencies", "peerDependencies"];
    found.push({folder: d,
      has: fs.readdirSync(d).filter(f => /^(node_modules|\\.pnp\\.cjs|.*lock.*)$/.test(f)),
      deps: lists.flatMap(k => Object.keys(p[k] || {})).slice(0, 5000), engines: (p.engines || {}).node,
      volta: (p.volta || {}).node, manager: p.packageManager, workspaces: p.workspaces,
      pnpm: read(d + "/pnpm-workspace.yaml").slice(0, 1e5), nvmrc: read(d + "/.nvmrc").slice(0, 100),
      version: read(d + "/.node-version").slice(0, 100), tools: read(d + "/.tool-versions").slice(0, 5000)});
  }
  if (d === process.env.HOME || d === path.dirname(d)) break;
}
console.log("\\n%s" + JSON.stringify({node: process.version, path: process.execPath, found}));
""".replace("%s", _MARK)
PROBE = f"env -u NODE_OPTIONS node -e {shlex.quote(_PROBE)}"


@dataclass(frozen=True)
class Package:
    """A package.json, as the project has it: untrusted, so each part is checked."""
    folder: str
    has: frozenset[str] = frozenset()
    """The files next to it that tell of an install."""
    deps: frozenset[str] = frozenset()
    engines: str = ""
    pinned: int | None = None
    """The major version in `.nvmrc`, `.node-version`, `.tool-versions` or Volta's settings."""
    manager: str = ""
    """`pnpm@10.1.0`."""
    workspaces: tuple[str, ...] | None = None

    @property
    def installed(self) -> bool:
        return not self.has.isdisjoint(("node_modules", ".pnp.cjs"))


@dataclass(frozen=True)
class Folder:
    """What is around the shell: its package, and the one at the top of its workspace (or the same)."""
    node: int
    """The major version that runs there."""
    ours: bool
    """Whether that is the image's own, in its place."""
    package: Package
    top: Package

    @property
    def deps(self) -> frozenset[str]:
        return self.package.deps | self.top.deps


_MOST_PATTERNS = 200
_DEEPEST = 20  # a package below the top of its workspace


def _text(value: object) -> str:
    return value if isinstance(value, str) and len(value) <= 300 else ""


def _pinned(found: dict[str, object]) -> int | None:
    tools = re.search(r"^nodejs[ \t]+(\S+)", str(found.get("tools") or ""), re.MULTILINE)
    for says in (_text(found.get("nvmrc")), _text(found.get("version")), tools[1] if tools else "",
                 _text(found.get("volta"))):
        if m := re.match(r"\s*v?(\d{1,2})(?![\d])", says):
            return int(m[1])
    return None


def _package(found: dict[str, object]) -> Package:
    def texts(value: object) -> list[str]:
        return [x for x in value if isinstance(x, str)] if isinstance(value, list) else []
    spaces = found.get("workspaces")
    spaces = spaces.get("packages") if isinstance(spaces, dict) else spaces
    patterns = texts(spaces) if isinstance(spaces, list) else None
    if pnpm := str(found.get("pnpm") or ""):
        listed = re.search(r"^packages:[ \t]*\n((?:[ \t]*(?:-.*|#.*)?\n?)*)", pnpm, re.MULTILINE)
        patterns = re.findall(r"-\s*['\"]?([^'\"\s#]+)", listed[1]) if listed else []
    return Package(str(found["folder"]), frozenset(texts(found.get("has"))),
                   frozenset(texts(found.get("deps"))), _text(found.get("engines")),
                   _pinned(found), _text(found.get("manager")), None if patterns is None else
                   tuple(x for x in patterns[:_MOST_PATTERNS] if len(x) <= 200))


def _is_member(folder: str, top: Package) -> bool:
    inside = PurePosixPath(folder.removeprefix(top.folder + "/")).parts
    said = False
    for pattern in (top.workspaces or ()) if len(inside) <= _DEEPEST else ():
        if fits(inside, pattern.removeprefix("!").strip("/")):
            said = not pattern.startswith("!")
    return said


def look_around(shell: Shell) -> Folder | None:
    """What is around the shell, None if there is no package.json or no Node.js."""
    _, mark, said = shell.look(PROBE).rpartition(f"\n{_MARK}")
    try:
        told = json.loads(said.split("\n", 1)[0]) if mark else {}
        packages = [_package(x) for x in told["found"][:20]]
        version = int(told["node"].removeprefix("v").split(".")[0])
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        # The README's own `node` may print anything.
        return None
    if not packages:
        return None
    package = packages[0]
    top = next((p for p in packages[1:] if _is_member(package.folder, p)), package)
    return Folder(version, told.get("path") == "/opt/node/bin/node", package, top)


# -- Packages that aren't installed -----------------------------------------

# Not the block's own `x: command not found`, which bash prefixes with the script's name: these come from
# a script of the project that npm, yarn, pnpm or bun runs, with node_modules/.bin on the PATH.
_NO_COMMAND = re.compile(
    r"^(?:\S{0,200}:dev: |\S{1,200} \S{1,200}: )?(?:"
    r"(?:/bin/)?(?:sh|dash): (?:line )?\d{1,9}: (?:exec: )?([\w@.-]{1,200}): (?:command )?not found"
    r"|(?:/usr)?/bin/(?:ba|da)?sh: line \d{1,9}: ([\w@.-]{1,200}): command not found"
    r"|(?:bun: )?command not found: ([\w@.-]{1,200})"
    r"|\S{0,300}?\bnode_modules/\.bin/([\w@.-]{1,200}): No such file or directory)$", re.MULTILINE)
_NO_MODULE = re.compile(r"\bCannot find (?:module|package) '([^'./][^'\n]{0,300})'")
# They say it themselves. `npx tsc` gets a stranger's package of that name if the project's isn't there.
_SAYS_SO = re.compile(
    r"Couldn't find the node_modules state file|doesn't seem to have been installed"
    r"|Local package\.json exists, but node_modules missing"
    r"|This is not the tsc command you are looking for")
# `npm install`, `yarn`, `pnpm i --frozen-lockfile`: without a package's name.
_INSTALLS = {"npm": {"install", "i", "ci", "clean-install"}, "yarn": {"install", ""},
             "pnpm": {"install", "i"}, "bun": {"install", "i"}}
_SPEAKS_OF_INSTALL = re.compile(
    r"\b(?:(?:npm|pnpm|bun) (?:install|i|ci)|yarn(?: install)?)[ \t]{0,8}(?:[`*\n,.;)&]|$)"
    r"|\binstall\w{0,9}[ \t]{1,8}"
    r"(?:(?:the|all|its|your|npm|node|js|project|required|necessary|of)[ \t]{1,8}){0,4}"
    r"(?:dependencies|packages|modules|deps)\b|\brun (?:install|setup|bootstrap)\b", re.IGNORECASE)


def installs_all(command: Simple) -> bool:
    """Whether this installs the packages of the project that it runs in."""
    plain = [a for a in command.args() if not a.startswith("-")]
    return command.name in _INSTALLS and len(plain) < 2 and (plain or [""])[0] in _INSTALLS[command.name]


@dataclass(frozen=True)
class Lack:
    """What a command says isn't there, and the project's packages may bring."""
    programs: tuple[str, ...] = ()
    modules: tuple[str, ...] = ()


def _lacks(output: str, folder: Folder) -> Lack | None:
    """None if an install of the project's packages surely isn't what is missing."""
    if folder.package.installed or folder.top.installed or not folder.deps:
        return None
    names = ["".join(found) for found in _NO_COMMAND.findall(output)]
    modules = [_module(name) for name in _NO_MODULE.findall(output)]
    lack = Lack(tuple(dict.fromkeys(x for x in names if x not in COMMON_TOOLS | KNOWN)),
                tuple(dict.fromkeys(x for x in modules if x in folder.deps)))
    return lack if lack != Lack() or _SAYS_SO.search(output) else None


def _module(name: str) -> str:
    """The package of `@a/b/c` or `b/c`."""
    return "/".join(name.split("/")[:2 if name.startswith("@") else 1])


def _manager(folder: Folder, command: str) -> str:
    """What installs the project's packages: what it names, or has a lock file of;
    else what the README uses."""
    named = re.match(r"(npm|yarn|pnpm|bun)@", folder.top.manager)
    if named:
        return named[1]
    locks = {"pnpm-lock.yaml": "pnpm", "yarn.lock": "yarn", "bun.lock": "bun", "bun.lockb": "bun",
             "package-lock.json": "npm"}
    have = [tool for lock, tool in locks.items() if lock in folder.top.has]
    uses = next((c.name for c in commands_in(command) if c.name in _MANAGERS), "npm")
    return uses if uses in have or not have else have[0]


# -- A Node.js that is too new ----------------------------------------------

_ENGINE = re.compile(
    r"\bgyp ERR! |Your Node version is incompatible|The engine \"node\" is incompatible"
    r"|npm (?:error|ERR!) code EBADENGINE"
    r"|^(?=.*\bnode\b)(?=.*(?<![\d.])v?26\.\d{1,5}\.\d{1,5})(?=.*\b(?:unsupported|not supported|incompatible"
    r"|requires?|required|must|expected|satisfy|use|need)\b).*$", re.MULTILINE | re.IGNORECASE)
# node-gyp didn't get what it compiles with. Another try may just have more luck.
_NETWORK = re.compile(r"\bgyp ERR! [^\n]{0,300}\b(?:ECONN\w{1,20}|ETIMEDOUT"
                      r"|ENOTFOUND|EAI_AGAIN|socket hang up)\b")
_OPENSSL = re.compile(r"\bERR_OSSL_EVP_UNSUPPORTED\b")
# A crash in a package, for what isn't in Node.js any more: not one of its own errors, like ECONNREFUSED.
_CRASHES = re.compile(r"^\S{0,80}[ \t]{0,40}(?:Uncaught )?(?:Type|Reference|Syntax)Error\b[^\n]*\n"
                      r"(?:[^\n]*\n){0,3}?\S{0,80}[ \t]{0,40}at [^\n]{0,500}/node_modules/", re.MULTILINE)
_EXPECTS = re.compile(r"Expected version:? \"?([^\"\n]{1,200}?)\"?(?:\. Got|$)", re.MULTILINE)


def too_new(output: str) -> bool:
    """Whether a command may have failed because Node.js is newer than what it needs."""
    return _says_so(output) or _CRASHES.search("\n".join(output.rstrip().split("\n")[-60:])) is not None


def _says_so(output: str) -> bool:
    """Whether it is about Node.js by what it says itself: a crash may have any other reason."""
    return not _NETWORK.search(output) and (_ENGINE.search(output) or _OPENSSL.search(output)) is not None


def older(folder: Folder, output: str, readme: str) -> list[int]:
    """The major versions of Node.js to try, by what the project says of them; at most two."""
    allowed = _MAJORS
    for says in (folder.package.engines, folder.top.engines, *_EXPECTS.findall(output)):
        if (good := majors(says) if says else None) and allowed & good:
            allowed &= good
    by_readme = readme_majors(readme)
    if by_readme and allowed & by_readme:
        allowed &= by_readme
    pinned = [n for p in (folder.package, folder.top) if (n := p.pinned) is not None and n in allowed]
    if _OPENSSL.search(output):
        # No supported one will do. Where the README names none, that is its mistake (evidence.py).
        named = [*pinned, *([max(allowed)] if max(allowed) < _OPENSSL_3 else [])]
        return [n for n in named if n < _OPENSSL_3][:1] if NAMES_NODE.search(readme) else []
    newest = _newest(allowed)
    return [n for n in dict.fromkeys([*pinned, *(n for n in _SUPPORTED if n in allowed),
                                      *([newest] if newest else [])]) if n < folder.node][:2]


# -- Both, for a step that failed -------------------------------------------

# `rm` of a big node_modules takes its time, and the README may still need it: it only makes place.
# In all of these `${d:?}` ends the script rather than remove anything at the top, if it ever is empty.
_SET_ASIDE = """for d in {folders}; do rm -rf "${d:?}/.unrot-node_modules"
  [ ! -d "$d/node_modules" ] || mv "$d/node_modules" "$d/.unrot-node_modules" || exit; done; echo ready"""
_PUT_BACK = """for d in {folders}; do rm -rf "${d:?}/node_modules"
  [ -d "$d/.unrot-node_modules" ] && mv "$d/.unrot-node_modules" "$d/node_modules"; done; :"""
# The install may have put nothing in its place.
_KEEP_NEW = """for d in {folders}; do if [ -d "$d/node_modules" ]; then rm -rf "${d:?}/.unrot-node_modules"
  elif [ -d "$d/.unrot-node_modules" ]; then mv "$d/.unrot-node_modules" "$d/node_modules"; fi; done; :"""
# Which of them were there before the step: a `npm run generate` above it may have put something in.
# If the machine doesn't keep when a folder was made, all were.
_FROM_BEFORE = f"""b=$(stat -c %.9Y {BLOCK_DIR}/block_*.sh | sort -n | tail -n 1); for d in {{folders}}; do
  if [ -d "$d/node_modules" ]; then a=$(stat -c %.9W "$d/node_modules")
    [ "${{a/./}}" -gt "${{b/./}}" ] || echo older; fi; done"""
# What was compiled for one version doesn't load in another. If this is cut off, `ready` isn't there.
_REBUILD = """cd {top} && a=.unrot-node_modules && rm -rf $a $a.part || exit
if [ -n "$(find node_modules -path '*/build/Release/*.node' -print -quit)" ]; then
  timeout -k 5 60 cp -a node_modules $a.part && mv $a.part $a || { rm -rf $a.part; exit; }
  timeout -k 5 110 npm rebuild >/dev/null 2>&1; [ $? -lt 124 ] || exit
fi; echo ready"""
_AS_BUILT = """cd {top} && [ -d .unrot-node_modules ] && rm -rf node_modules &&
  mv .unrot-node_modules node_modules; :"""

# What an install of unrot's own may write, next to the packages: a README whose `npm ci` lacks the lock file
# is to fail for that.
_WRITES = ("package.json .yarnrc.yml npm-shrinkwrap.json package-lock.json yarn.lock pnpm-lock.yaml bun.lock "
           "bun.lockb")
_REMEMBER = """k=/tmp/unrot-kept; rm -rf /tmp/unrot-kept; mkdir $k || exit; n=0
for d in {folders}; do n=$((n+1)); mkdir $k/$n; ls -A "$d" >$k/$n.names
  for f in {writes}; do [ -f "$d/$f" ] && cp -p "$d/$f" $k/$n/; done; done
find {top} -maxdepth 7 -name node_modules -prune >$k/modules; echo kept"""
_FILES_BACK = """k=/tmp/unrot-kept; [ -f $k/modules ] || exit; n=0
for d in {folders}; do n=$((n+1)); for f in {writes}; do
  if [ -f "$k/$n/$f" ]; then cmp -s "$k/$n/$f" "$d/$f" || cp -p "$k/$n/$f" "$d/$f"
  else rm -f "${d:?}/${f:?}"; fi; done; done"""
# Whatever is new, if what `ls` and `find` said before is known.
_AS_BEFORE = _FILES_BACK + """; n=0
for d in {folders}; do n=$((n+1)); [ -s $k/$n.names ] && ls -A "$d" | grep -vxFf $k/$n.names |
  while IFS= read -r f; do rm -rf -- "${d:?}/${f:?}"; done; done
find {top} -maxdepth 7 -name node_modules -prune | grep -vxFf $k/modules |
  while IFS= read -r f; do rm -rf -- "${f:?}"; done; echo ready"""

_SERVER_LOG = re.compile(rf"^--- server log \(({re.escape(BG_DIR)}/\d+\.log)\) ---$", re.MULTILINE)


@dataclass(frozen=True)
class _Around:
    """The shell scripts around a try with another Node.js: before it, which prints `ready` at its end, if it
    helped, and if it didn't."""
    before: str
    worked: str
    failed: str


class Repairs:
    """What unrot did for one README, for its notes, and what it has tried."""

    def __init__(self, readme: str) -> None:
        self._readme = readme
        self._libraries = Libraries(readme)
        self.notes: list[str] = []
        self.before: dict[int, BlockResult] = {}
        """How a step failed, by its block's index, before the repair after which it came to another error.
        That one may come from the repair, so it can't tell that the README is wrong."""
        self.unmended: dict[int, int] = {}
        """The blocks that are reported like that, and the first line of each."""
        self._tries = 0
        self._node: int | None = None  # the one that is there instead of the image's
        says = readme_majors(readme)
        self._asked = says if says is not None and IMAGE_NODE not in says else frozenset()
        self._installed: set[str] = set()  # the folders

    def marked(self, step: Step, result: BlockResult) -> BlockResult:
        """The result of a step, with the older Node.js that it may have failed for, and for which the README
        didn't ask."""
        if self._node is None or self._node in self._asked or not any(
                map(_may_run_node, commands_in(step.script or ""))):
            return result
        return replace(result, older_node=self._node)

    def mend(self, shell: _S, step: Step, steps: list[Step], result: BlockResult, budget: _T, rest_of: RestOf,
             run: Callable[[_S, Step, Rest, _T, BlockResult], BlockResult]) -> tuple[BlockResult, int] | None:
        """The result of a step that failed for want of the project's packages or of an older Node.js, run
        again with that, and the README line from which on it ran; None if that isn't why, or no help."""
        result = self.marked(step, result)
        output = _printed(shell, result)
        if lacking(output) and (found := _failed(step, result, rest_of)):
            (script, at), command = found
            with budget.paused():
                note = self._libraries.install(shell, output, command, step.readme_line(at + 1))
            if note is not None:
                self.notes.append(note)
                return self._told(step, result, run(shell, step, (script, at), budget, result),
                                  step.readme_line(at + 1))
        new = too_new(output)
        if not new and not any(x.search(output) for x in (_NO_COMMAND, _NO_MODULE, _SAYS_SO)):
            return None
        if (found := _failed(step, result, rest_of)) is None:
            return None
        rest, command = found
        line = step.readme_line(rest[1] + 1)

        def again() -> BlockResult:
            return run(shell, step, rest, budget, result)

        with budget.paused():  # not the README's time
            if (folder := look_around(shell)) is None:
                return None
            if (lack := _lacks(output, folder)) is None or _was_to_install(step, steps, rest[1]):
                # Cut off by its limit, it would look as if it hung.
                if not new or not folder.ours or folder.node != IMAGE_NODE or (
                        result.duration * 1.2 >= max(x or 0 for x in budget.step())):
                    return None
                if installs_here(command) and _keeps_something(shell, folder, step, rest[1]):
                    return None
                after = self._older_for_step(shell, folder, output, command, line, again, result)
                return None if after is None else self._told(step, result, after, line)
            if folder.top.folder in self._installed:
                return None
            self._installed.add(folder.top.folder)
            notes, swapped = [*self.notes], self._node
            if (manager := self._install(shell, folder, _manager(folder, command), line)) is None:
                return None
            if not _brought(shell, folder, lack):
                # It was for something else: a program that has nothing to do with Node.js, say.
                shell.look(_for(_AS_BEFORE, folder), 120)
                if self._node != swapped and shell.use_node(None):
                    self._node = swapped
                self.notes = notes
                return None
            # Before the step goes on, as that may write them, too. Yarn since its second version runs
            # nothing in a project that isn't in a lock file.
            if manager != "yarn" or not re.match(r"yarn@(?!1\.)", folder.top.manager):
                shell.look(_for(_FILES_BACK, folder))
        return self._told(step, result, again(), line)

    def _told(self, step: Step, before: BlockResult, after: BlockResult,
              line: int) -> tuple[BlockResult, int]:
        self.before.setdefault(step.block.index, before)
        return after, line

    def _install(self, shell: Shell, folder: Folder, manager: str, line: int) -> str | None:
        """Installs the project's packages, with an older Node.js if they need one; with what, or None if
        that didn't work. Then all is as it was."""
        command = f"{manager} install"
        print(f"unrot: line {line} needs the project's packages; running `{command}` ...", file=sys.stderr)
        there = "yes" in shell.look(f"command -v {manager} >/dev/null && echo yes")
        if not there and not shell.supply(manager) or "kept" not in shell.look(_for(_REMEMBER, folder)):
            return None

        def install() -> BlockResult:
            out = shell.look(f"cd {shlex.quote(folder.top.folder)} && log=$(mktemp) && "
                             f"timeout -k 5 {_INSTALL_TIME} {command} >\"$log\" 2>&1; code=$?; "
                             'tail -c 40000 "$log"; rm -f "${log:?}"; printf "\\nunrot-exit %s\\n" "$code"',
                             _INSTALL_TIME + 15)
            code = re.search(r"\nunrot-exit (\d+)\n?\Z", out)
            return BlockResult(int(code[1]) if code else 1, out, None, 0)

        done: BlockResult | None = install()
        assert done is not None
        output = "\n".join(report.screen_lines(done.output))
        undo = _for(_AS_BEFORE, folder)
        if not done.ok and folder.ours and folder.node == IMAGE_NODE and _says_so(output):
            done = self._with_older(shell, folder, output, line, install, lambda then: then.ok,
                                    _Around(undo, "", undo))
        if done is None or not done.ok:
            shell.look(undo, 120)
            return None
        says = ("the README never says to install them" if not _SPEAKS_OF_INSTALL.search(self._readme)
                else "no command above it in the README installs them")
        self.notes.append(f"line {line} needs the project's own packages, and {says}: unrot ran `{command}` "
                          "first")
        return manager

    def _older_for_step(self, shell: Shell, folder: Folder, output: str, command: str, line: int,
                        again: Callable[[], BlockResult], before: BlockResult) -> BlockResult | None:
        """What is left of a step, with an older Node.js."""
        if not older(folder, output, self._readme) or self._tries >= _MOST_TRIES:
            return None
        if not _says_so(output):
            # A crash may come from what the command found the first time, and not the second. Then it
            # isn't Node.js, and the first result stays: that is what a reader gets.
            print("unrot: it crashed in a package; again, to see whether it always does ...", file=sys.stderr)
            second = again()
            if _gone(second):
                return second
            if second.ok or second.kept_terminal or not too_new(_printed(shell, second)):
                return None
        around = _Around(*(_for(x, folder) for x in (_SET_ASIDE, _KEEP_NEW, _PUT_BACK))) if (
            installs_here(command)) else _Around(*(_for(x, folder) for x in (_REBUILD, _KEEP_NEW, _AS_BUILT)))
        return self._with_older(shell, folder, output, line, again, lambda after: further(before, after),
                                around)

    def _with_older(self, shell: Shell, folder: Folder, output: str, line: int,
                    again: Callable[[], BlockResult], helps: Callable[[BlockResult], bool],
                    around: _Around) -> BlockResult | None:
        """What a command does with a Node.js that is older than the image's. If none helps, all is as it
        was before, and None."""
        for major in older(folder, output, self._readme):
            if self._tries >= _MOST_TRIES:
                break
            self._tries += 1
            print(f"unrot: that may need an older Node.js than {folder.node}; again, with {major} ...",
                  file=sys.stderr)
            if not shell.use_node(major):
                continue
            after = again() if "ready" in shell.look(around.before, 200) else None
            if after is not None and _gone(after):
                return after  # nothing can be put back
            if after is not None and helps(after):
                if around.worked:
                    shell.look(around.worked, 60)
                self._node = major
                self.notes.append(f"line {line} fails with Node.js {folder.node}, and not with {major}, so "
                                  f"unrot went on with that: {_who_says(folder, major, self._readme)}")
                return after
            self._node = None if shell.use_node(None) else major
            shell.look(around.failed, 120)
        return None


def _for(script: str, folder: Folder) -> str:
    places = {"writes": _WRITES, "top": shlex.quote(folder.top.folder), "folders": " ".join(
        shlex.quote(f) for f in dict.fromkeys((folder.package.folder, folder.top.folder)))}
    # In one go: the folders' names may have anything in them.
    return re.sub(r"\{(writes|top|folders)\}", lambda m: places[m[1]], script)


def _printed(shell: Shell, result: BlockResult) -> str:
    output = result.output
    if log := _SERVER_LOG.search(output):  # of which the result only has the last lines
        output = f"{shell.look(f'tail -c 40000 {log[1]}')}\n{output}"
    return "\n".join(report.screen_lines(output))


def _gone(result: BlockResult) -> bool:
    """Whether the shell is."""
    return result.shell_exited or result.timed_out and not result.went_on


def _brought(shell: Shell, folder: Folder, lack: Lack) -> bool:
    """Whether what was missing came with the packages, for any project in the workspace. Yarn's Plug'n'Play
    has them in no folder."""
    names = " ".join(shlex.quote(f"/{x}") for x in (*(f".bin/{x}" for x in lack.programs), *lack.modules))
    return "yes" in shell.look(_for(
        "[ -e {top}/.pnp.cjs ] && echo yes; find {folders} -maxdepth 7 -name node_modules -prune | "
        "while IFS= read -r d; do for f in ", folder) + (names or "''")
        + '; do [ -e "$d$f" ] && echo yes && exit; done; done')


def _keeps_something(shell: Shell, folder: Folder, step: Step, at: int) -> bool:
    """Whether a `node_modules` may have more in it than what the install at this script line put there."""
    above = "\n".join((step.script or "").split("\n")[:at])
    return any(map(_may_run_node, commands_in(above))) or "older" in shell.look(_for(_FROM_BEFORE, folder))


# All else may be a script of the project, or a program from npm. `curl` may ask a server that is one.
_NO_NODE = (KNOWN | COMMON_TOOLS | {""}) - {*_MANAGERS, *"""
    bunx node npx corepack make just sh bash zsh source . curl wget""".split()}


def _may_run_node(command: Simple) -> bool:
    return command.name not in _NO_NODE


_ADDS = {"install", "i", "ci", "add"}
_ELSEWHERE = re.compile(r"(?:-g|--global|--location|--prefix|-C|--cwd|--dir)(?:=.*)?")


def installs_here(command: str) -> bool:
    """Whether a command installs packages into the folder where the shell is, so that the `node_modules`
    there may be in its way: not if it is for all projects, or for another folder."""
    commands = commands_in(command)
    return not any(c.name in ("cd", "pushd") for c in commands) and any(
        not c.subshell and c.name in _MANAGERS and not any(map(_ELSEWHERE.fullmatch, c.args()))
        and (installs_all(c) or next((a for a in c.args() if not a.startswith("-")), "") in _ADDS)
        for c in commands)


def _failed(step: Step, result: BlockResult, rest_of: RestOf) -> tuple[Rest, str] | None:
    """What is left of the step from the command that failed, and that command."""
    script, tool = step.script or "", None
    if result.failed_line is None and result.server_error is None:
        # bash names no line for `npm install && npm link`, if the first part fails at the end.
        if result.earlier_error is not None or not (spans := statements(script)):
            return None
        last = "\n".join(script.split("\n")[slice(*spans[-1])])
        tool = next((c.name for c in commands_in(last) if c.name in _MANAGERS), None)
        if tool is None:
            return None
        result = replace(result, failed_line=spans[-1][1])
    if result.failed_line is not None and result.server_error is None:
        if (at := _server_of(script, result.failed_line)) is None:
            return None
        result = replace(result, failed_line=at)
    if (rest := rest_of(step, result, tool)) is None:
        return None
    lines = rest[0].split("\n")
    end = next((b for a, b in statements(rest[0]) if a >= rest[1]), len(lines))
    return rest, "\n".join(lines[rest[1]:end])


def _server_of(script: str, line: int) -> int | None:
    """The script line, from 1, from which to run it again after a failure at this one: that one, or that of
    the server to which the `curl` there speaks (`npm start &`). None if something else runs in the
    background: the error may be from that, and to start it twice may do harm."""
    lines, spans = script.split("\n"), [s for s in statements(script) if s[0] < line]
    texts = ["\n".join(lines[a:b]) for a, b in spans]
    sent = [n for n, text in enumerate(texts) if to_background([text])]
    if not sent:
        return line
    names = [{c.name for c in commands_in(text)} for text in texts[sent[0]:]]
    simple = len(sent) == 1 and len(names) > 1 and not names[0].isdisjoint((*_MANAGERS, "npx", "node")) and (
        names[-1] <= {"curl", "wget"} and all(x <= {"sleep"} for x in names[1:-1]))
    return spans[sent[0]][1] if simple else None


def _was_to_install(step: Step, steps: list[Step], at: int) -> bool:
    """Whether a command above this script line was to install them. If they still aren't there, it
    failed or ran elsewhere: that is the README's to answer for."""
    above = [s.script or "" for s in steps if s.block.index < step.block.index]
    above.append("\n".join((step.script or "").split("\n")[:at]))
    return any(installs_all(c) for script in above for c in commands_in(script))


def further(before: BlockResult, after: BlockResult) -> bool:
    """Whether a step works now, or its server answers, or it came to a later command than before."""
    if after.ok or after.kept_terminal:
        return True
    if after.failed_line is None or after.timed_out or after.shell_exited or before.server_error is not None:
        return False
    return before.failed_line is None or after.failed_line > before.failed_line


def _who_says(folder: Folder, major: int, readme: str) -> str:
    says = readme_majors(readme)
    if says is not None:
        return ("the README asks for an older one" if folder.node not in says else
                f"by what the README says, {folder.node} would do")
    if any(p.pinned == major or p.engines and folder.node not in (majors(p.engines) or _MAJORS)
           for p in (folder.package, folder.top)):
        return "the project's settings ask for that, but the README doesn't say so"
    return "the README doesn't say which version it needs"

