"""Which README lines that Claude proposes unrot tries (`unrot fix --ai`, docs/design.md, section 3.8).

Claude reads a stranger's files, which may talk it into something, and it can be wrong. A step can pass
because its command doesn't run any more, or because its error is hidden, so what the lines may do is
narrow: plain commands, one per line, in the step that failed or one above it, with the command that failed
still among them. The rest is refused, and Claude hears why. What can't be judged here, such as whether a
package is the right one, is a note for the reader."""

from __future__ import annotations

import difflib
import re
import shlex
import time
from collections import Counter
from collections.abc import Collection, Iterable, Iterator, Sequence
from itertools import pairwise
from urllib.parse import urlsplit

from unrot.check import is_installer
from unrot.files import REMOVED, ProjectFiles
from unrot.fix import QUOTED, Corrected, Failure, grave, same_script
from unrot.installs import NPM, asked_for, without_prefix
from unrot.planner import Step
from unrot.report import short
from unrot.script import statements

MOST_LINES = 12  # that a correction takes out, or puts in
_READ_SECONDS = 20.0
_MOST_TEXT = 30_000_000  # characters of the project's files

Words = tuple[str, ...]


class Refused(Exception):
    """A correction that unrot doesn't try, and why, as it is told to Claude."""


class Named:
    """What the README and the project's files name. They are read once, and only when that is asked for."""

    # Where a project says what it needs. An `import` elsewhere has the module's name, not the package's.
    _DECLARES = re.compile(
        r"(?:.*\.(?:toml|txt|cfg|json|ya?ml|lock|md|rst|in|mod|gemspec|sh)|.*Dockerfile.*|Gemfile|Makefile"
        r"|(?:.*/)?setup\.py)", re.IGNORECASE)

    def __init__(self, markdown: str, files: ProjectFiles) -> None:
        self._readme, self._files = markdown, files
        self._all: str | None = None
        self._declared = ""

    def _read(self) -> str:
        if self._all is None:
            until, size = time.monotonic() + _READ_SECONDS, 0
            texts, declared = [self._readme], [self._readme]
            for name in sorted(self._files.names, key=lambda n: self._DECLARES.fullmatch(n) is None):
                if time.monotonic() > until or size > _MOST_TEXT:
                    break
                text = self._files.text(name) or ""
                size += len(text)
                texts.append(text)
                if self._DECLARES.fullmatch(name):
                    declared.append(text)
            self._all = re.sub(r"\.git(?!\w)", "", "\n".join(texts).casefold())
            self._declared = re.sub(r"[-_.]+", "-", "\n".join(declared).casefold())
        return self._all

    def address(self, host: str, path: str) -> bool:
        address = f"{host}/{path}".rstrip("/").casefold()
        return re.search(rf"(?<![\w.-]){re.escape(address)}(?![\w-]|\.\w)", self._read()) is not None

    def package(self, name: str) -> bool:
        self._read()
        plain = re.sub(r"[-_.]+", "-", name.casefold())
        return re.search(rf"(?<![\w-]){re.escape(plain)}(?![\w-])", self._declared) is not None


# -- where they stand ------------------------------------------------------------------------------


def edited(markdown: str, failed: Failure, first: int, last: int, lines: Sequence[str]) -> Corrected:
    """The README with these lines in place of `first` to `last`."""
    readme = markdown.split("\n")
    if not (1 <= first <= len(readme) and first - 1 <= last <= len(readme)):
        raise Refused(f"the README has no lines {first} to {last}")
    if last > max(failed.end, failed.block.end_line):
        raise Refused("it goes on below the code block of the command that fails")
    old, new = readme[first - 1:last], [line.rstrip("\r\n") for line in lines]
    if any(re.search(r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u200b-\u200f\u2028-\u202e\u2060-\u206f\ufeff]", line)
           for line in new):
        raise Refused("a line has a line break or a character in it that nobody sees")
    while old and new and old[0] == new[0]:
        old, new, first = old[1:], new[1:], first + 1
    while old and new and old[-1] == new[-1]:
        old, new = old[:-1], new[:-1]
    if not old and not new:
        raise Refused("it changes nothing")
    if first > failed.end:
        raise Refused(f"it has to change line {failed.end}, or one above it")
    if max(len(old), len(new)) > MOST_LINES or any(len(line) > 500 for line in new):
        raise Refused(f"it is too long: at most {MOST_LINES} lines of 500 characters")
    if REMOVED in "\n".join(new):
        raise Refused(f"{REMOVED} stands for a key that you weren't shown")
    moved = len(new) - len(old)
    above = first + len(old) <= failed.line
    return Corrected("\n".join([*readme[:first - 1], *new, *readme[first - 1 + len(old):]]),
                     failed.line + moved if above else min(first, failed.line), failed.end + moved,
                     tuple(old), tuple(new), first, len(old), len(new))


def _commands(step: Step) -> list[tuple[str, int, int]]:
    """Its commands, each with the README lines from and to which it goes."""
    script = step.script or ""
    lines = script.split("\n")
    return [("\n".join(lines[a:z]), step.line_map[a], step.line_map[min(z, len(step.line_map)) - 1])
            for a, z in statements(script) if a < len(step.line_map)]


def checked(corrected: Corrected, failed: Failure, old: Sequence[Step], new: Sequence[Step], named: Named,
            noted: Collection[int] = ()) -> tuple[Corrected, tuple[str, ...]]:
    """The correction, with the place of the command in it, and the commands that are new, going by what
    unrot would run of the copy: `new`, the steps, instead of the README's `old` ones. `noted`: README lines
    that the reader told unrot to skip or to stop at."""
    if any(corrected.start <= n < corrected.start + corrected.was for n in noted):
        raise Refused("it changes a line that the reader has told unrot to skip or to stop at")
    if [corrected.before(s.block.start_line) for s in new] != [s.block.start_line for s in old]:
        raise Refused("it makes a new code block, or ends one: stay inside one that is there")
    at = next(i for i, s in enumerate(old) if s.block.index == failed.block.index)
    differ = [i for i, (a, b) in enumerate(zip(old, new, strict=True))
              if not same_script(a.script or "", b.script or "")]
    copy, runs = corrected.markdown.split("\n"), {n for s in new[:at + 1] if s.script for n in s.line_map}
    for n in range(corrected.start, corrected.start + corrected.now):
        line = copy[n - 1]
        if n not in runs and line.strip() and line not in corrected.removed and (
                not line.lstrip(" \t>").startswith("#")):
            raise Refused(f"unrot doesn't run this line of it: {short(line.strip(), 200)}")
    if len(differ) != 1 or differ[0] > at:
        raise Refused("it changes no command" if not differ else
                      "it also changes which other commands of the README unrot runs")
    before, after = _commands(old[differ[0]]), _commands(new[differ[0]])
    head = _alike([c[0] for c in before], [c[0] for c in after])
    tail = _alike([c[0] for c in reversed(before[head:])], [c[0] for c in reversed(after[head:])])
    gone, added = before[head:len(before) - tail], after[head:len(after) - tail]
    if not added:
        raise Refused("it only takes a command out")
    for text, _, _ in added:
        _plain(text, [c[0] for c in gone], named)
    for text, _, end in gone:
        for words in _split(text)[0]:
            kin = [c for c in added if any(_kin(words, w) for w in _split(c[0])[0])]
            if not kin:
                raise Refused(f"the command `{short(text, 200)}` is gone. If your lines go above it, "
                              "last_line is first_line minus 1")
            if differ[0] == at and end == failed.end:  # what comes before it is no part of it
                corrected = corrected._replace(line=kin[-1][1], end=kin[-1][2])
    return corrected, tuple(c[0] for c in added)


def _alike(a: Sequence[str], b: Sequence[str]) -> int:
    """How many are the same from the start."""
    n = 0
    for x, y in zip(a, b, strict=False):
        if x != y:
            break
        n += 1
    return n


# -- what they may do ------------------------------------------------------------------------------


def _split(command: str) -> tuple[list[Words], Counter[str]]:
    """The simple commands in it, each in words, and what stands between them, as bash has it."""
    text = "\n".join(_without_comment(line) for line in re.sub(r"\\\n", " ", command).split("\n"))
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split, lexer.commenters = True, ""
    commands, operators, words = list[Words](), Counter[str](), list[str]()
    try:
        tokens = list(lexer)
    except ValueError:
        raise Refused("a quote in it isn't closed") from None
    for token in tokens:
        if token and set(token) <= set("();<>|&"):
            operators[token] += 1
            if set(token) & set(";|&()") and not set(token) & set("<>"):
                commands, words = [*commands, tuple(words)], []
        else:
            words.append(token)
    return [c for c in (*commands, tuple(words)) if c], operators


def _without_comment(line: str) -> str:
    return next((line[:m.start()] for m in QUOTED.finditer(line) if m[1] is not None), line)


# What decides whether the next command runs, or whether its error counts.
_CONTROL = frozenset("if then else elif fi while until for do done case esac select function ! { } [[ "
                     "return exit exec trap set eval alias unalias unset builtin command shopt enable disown "
                     "nohup : true false".split())
_DELETES = frozenset("rm rmdir shred dd truncate unlink mv wipefs killall pkill kill".split())
_SHELLS = frozenset("sh bash zsh dash ksh fish".split())
_OPTION = re.compile(
    r"--(?:help|version|dry-run|insecure|trusted-host|force|exit-zero|keep-going|break-system-packages"
    r"|no-(?:check|verify|strict|gpg|ssl)\S*|dangerously-\S+"
    r"|(?:skip|ignore|disable|suppress)-(?:\S+-)?(?:errors?|checks?|verif\w*|ssl|tls|cert\w*|security"
    r"|signatures?|failures?)|(?:ignore|skip|suppress)(?:-errors?)?|allow-(?:unauthenticated|insecure\S*|untrusted\S*))"
    r"|strict-ssl|\S*sslverify\S*", re.IGNORECASE)
_SECRET = re.compile(r"(?:.*[-_])?(?:(?:api|access|secret|private)[-_]?key|token|secret|passw(?:or)?d"
                     r"|passphrase|credentials?|pat)", re.IGNORECASE)
_SWITCH = frozenset(
    "SSL TLS VERIFY INSECURE UNSAFE BREAK UNAUTHORIZED SKIP IGNORE DISABLE FORCE TRUSTED".split())
_SET = re.compile(r"([A-Za-z_]\w*)\+?=(.*)", re.DOTALL)


def _plain(command: str, gone: Sequence[str], named: Named) -> None:
    """Raises `Refused` for a command that does more than one of a README has to. What the lines had that
    it replaces may stay."""
    commands, operators = _split(command)
    was, had = list[Words](), Counter[str]()
    for old in gone:
        there, marks = _split(old)
        was, had = [*was, *there], had + marks
    for mark in operators - had:
        if mark not in (">", ">>", "<"):
            raise Refused(f"`{mark}` can hide an error, or keep a command from running: write each command "
                          "on a line of its own")
    known = {w for words in was for w in words}
    for words in commands:
        if words in was:
            continue
        if any(re.search(r"\$\(|`", w) and w not in known for w in words):
            raise Refused("it has a command inside a command")
        if any(w.startswith("/dev/") and w not in known for w in words):
            raise Refused("it throws output away: leave it for the reader to see")
        for word in words:
            _value(word, known)
        for option, value in pairwise(words):
            if option.startswith("-") and _SECRET.fullmatch(option.lstrip("-")) and (
                    not value.startswith(("-", "$", "<"))) and value not in known:
                raise Refused("it makes up a key or a password")
        program, *args = without_prefix(words) or ("",)
        names = {program.rpartition("/")[2] for program in (words[0], program)}
        before = {c[0].rpartition("/")[2] for c in was}
        if new := names & (_CONTROL | _DELETES | _SHELLS) - before:
            if new & _DELETES:
                raise Refused("it deletes or moves something, or ends a program")
            if new & _CONTROL or any(re.fullmatch(r"-\w*c", a) for a in args):
                raise Refused(f"`{min(new)}` can keep a command from running, or hide its error")
        if any(_OPTION.fullmatch(w.partition("=")[0]) and w not in known for w in args) or (
                args[-1:] in (["-h"], ["-V"]) and args[-1] not in known) or (
                program == "curl" and any(re.fullmatch(r"-\w*k\w*", a) for a in args)):
            raise Refused("it has an option that switches a check off, or does something else than the "
                          "README says")
        if asked_for(words)[0] == "" and any(
                grave(w) and w not in known and not any(grave(o) for o in known) for w in args[:3]):
            raise Refused("it deletes, resets or publishes something")
        for host, path in _addresses(words):
            if not _may_load(host, path, named):
                raise Refused("neither the README nor the project's files name the address "
                              f"{short(f'{host}/{path}', 200)}")


def _value(word: str, known: Collection[str]) -> None:
    """Of `NAME=value`, also as an option."""
    m = _SET.fullmatch(word.lstrip("-"))
    if m is None or word in known or m[2].startswith(("$", "<", "=")):
        return
    if _SECRET.fullmatch(m[1]):
        raise Refused("it makes up a key or a password")
    if not word.startswith("-") and not _SWITCH.isdisjoint(m[1].upper().split("_")):
        raise Refused("it sets a variable that switches a check off")


def _kin(old: Words, new: Words) -> bool:
    """Whether one can be the other, corrected: `demo x` and `python -m demo run x`, or two installs."""
    installs = is_installer(" ".join(old)), is_installer(" ".join(new))
    if any(installs):
        return all(installs)
    was, now = without_prefix(old), without_prefix(new)
    if not was or not now:  # `A=1`
        return was == now
    name = was[0].rpartition("/")[2]
    return any(difflib.SequenceMatcher(None, _bare(name), _bare(w.rpartition("/")[2])).ratio() > 0.7
               for w in now[:3])


def _bare(name: str) -> str:
    return re.sub(r"[-_.]", "", name.casefold())


# -- what they load --------------------------------------------------------------------------------

_LOCAL = {"localhost", "127.0.0.1", "0.0.0.0", "::1"}
# Where the tools themselves say that they are to be had.
_KNOWN = {"download.pytorch.org": "whl", "astral.sh": "uv", "sh.rustup.rs": "", "pypi.org": "simple",
          "bun.sh": "install", "deb.nodesource.com": "", "install.python-poetry.org": ""}
_FORGES = {"github.com", "gitlab.com", "bitbucket.org", "codeberg.org"}
_RAW = {"raw.githubusercontent.com": "github.com", "codeload.github.com": "github.com"}
_HOST = re.compile(r"(?:[\w-]+\.)+[A-Za-z]{2,}(?::\d+)?(?:/.*)?")


def _addresses(words: Words) -> Iterator[tuple[str, str]]:
    """Host and path of all that a command may load."""
    program, *args = without_prefix(words) or ("",)
    index, names, _ = asked_for(words)
    fetches = program in ("curl", "wget", "aria2c")
    loads = fetches or program in ("git", "go", "docker", "podman", "gh", "svn")
    for whole in args:
        for word in {whole, whole.partition("=")[2], whole.rpartition(" @ ")[2], whole.partition("@")[2]}:
            word = re.sub(r"(?i)^(?:git|hg|svn)\+(?=[a-z]+:)", "", word.strip("'\" "))
            if re.match(r"(?i)[a-z][a-z+.-]*://", word):
                try:
                    url = urlsplit(word)
                    host = (url.hostname or "").rstrip(".")
                except ValueError:
                    host = ""
                if not re.fullmatch(r"[\w.-]+|::1", host) or "\\" in word:
                    raise Refused("it has an address that can't be read")
                path = url.path
            elif m := re.fullmatch(r"[\w.-]+@([\w.-]+):(.+)", word):
                host, path = m[1], m[2]
            elif index == NPM and whole in names and (
                    m := re.fullmatch(r"(?:github:)?([\w-]+/[\w.-]+)(?:#.*)?", word)):
                host, path = "github.com", m[1]
            elif loads and _HOST.fullmatch(word) and (word == whole or "=" in whole) and (
                    fetches or "/" in word):
                host, _, path = word.partition("/")
                host = host.partition(":")[0]
                if "/" not in word and re.search(
                        r"\.(?:json|ya?ml|sh|txt|gz|zip|py|toml|csv|bin|whl|tar|html|md)$", word):
                    continue  # the file to save it in
            else:
                continue
            yield host.casefold(), re.sub(r"(?:\.git)?(?:@.*)?$", "", path.strip("/"))


def _may_load(host: str, path: str, named: Named) -> bool:
    if host in _LOCAL or host in _KNOWN and re.match(rf"{_KNOWN[host]}(?:/|$)" if _KNOWN[host] else "", path):
        return True
    host = _RAW.get(host, host)
    if host in _FORGES:
        path = "/".join(path.split("/")[:2])
        path = path.removesuffix(".git")
    return named.address(host, path)


_OTHER_TOOLS = {("cargo", "install"), ("gem", "install"), ("conda", "install"), ("mamba", "install"),
                ("go", "install"), ("go", "get"), ("brew", "install"), ("npm", "create"), ("npm", "init"),
                ("docker", "run"), ("docker", "pull"), ("composer", "require"), ("bundle", "add"),
                ("cargo", "add"), ("snap", "install"), ("apt", "install"), ("apt-get", "install")}


# Such a command with an option that unrot doesn't know, or with another index.
_RUNS = re.compile(r"(?:uvx|npx|bunx|pipx|uv tool|pnpm dlx)\s"
                   r"|(?:uv )?pip3? install .*(?:index|find-links|\$)")


def _others(words: Words) -> list[str] | None:
    """What a command gets that is neither PyPI's nor npm's. None if it gets nothing."""
    words = without_prefix(words)
    if words[:2] not in _OTHER_TOOLS:
        return None
    # Ubuntu's own packages: nobody can take a name there.
    return [] if words[0] in ("apt", "apt-get") else [
        w for a, w in pairwise(words[1:])
        if not w.startswith("-") and not (a.startswith("-") and len(a) == 2)][:1]


def strangers(commands: Iterable[str], named: Named) -> Iterator[str]:
    """Notes on packages that nothing in the project says it needs. Claude can be wrong about a name, and
    someone may have taken just that one."""
    seen = set[str]()
    for command in commands:
        for words in _split(command)[0]:
            index, names, _ = asked_for(words)
            beside = [b for a, b in pairwise(words) if a in ("--with", "--preinstall")]
            beside += [w.partition("=")[2] for w in words if w.startswith(("--with=", "--preinstall="))]
            if words[:2] == ("pipx", "inject"):
                beside += [w for w in words[3:] if not w.startswith("-")]
            others = _others(words) or []
            for name in (*names, *beside, *others):
                plain = re.split(r"[\[<>=~!;\s]|(?<=.)@", name, maxsplit=1)[0]
                if not plain or name in seen or re.match(r"[./~]|[a-z+]+://", name) or (
                        re.search(r"\.(?:whl|zip|gz|txt|toml)$", plain)):
                    continue
                seen.add(name)
                if "$" in name or not named.package(plain):
                    yield (f"nothing in the project says that it needs {short(plain, 100)}: make sure that "
                           "it's the right package before you install it.")
            if not names and not beside and not others and words[:1] and (
                    index or _RUNS.match(" ".join(words))):
                yield f"unrot can't tell what `{short(' '.join(words), 200)}` installs."
