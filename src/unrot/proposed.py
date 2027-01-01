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
from unrot.files import REMOVED, ProjectFiles, redact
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

    # Prose names other people's packages, too: "faster than x".
    _SAYS_IT_NEEDS = re.compile(r"install|\badd\b|requir|\bneed|depend|uvx|npx|--with|\bfrom\b.*\bimport\b",
                                re.IGNORECASE)

    # Where a project says what it needs. An `import` elsewhere has the module's name, not the package's.
    _DECLARES = re.compile(
        r"(?:.*\.(?:toml|txt|cfg|json|ya?ml|lock|md|rst|in|mod|gemspec|sh)|.*Dockerfile.*|Gemfile|Makefile"
        r"|(?:.*/)?setup\.py)", re.IGNORECASE)

    def __init__(self, markdown: str, files: ProjectFiles) -> None:
        self._readme, self._files = markdown, files
        self._all: str | None = None
        self._declared = self._said = ""

    def _read(self) -> str:
        if self._all is None:
            until, size = time.monotonic() + _READ_SECONDS, 0
            texts, declared, needs = [self._readme], [self._readme], self._needs(self._readme)
            for name in sorted(self._files.names, key=lambda n: self._DECLARES.fullmatch(n) is None):
                if time.monotonic() > until or size > _MOST_TEXT:
                    break
                text = self._files.text(name) or ""
                size += len(text)
                texts.append(text)
                if self._DECLARES.fullmatch(name):
                    declared.append(text)
                    needs += self._needs(text) if re.search(r"(?i)\.(?:md|rst|txt)$", name) and (
                        "requirements" not in name) else [self._ITS_NAME.sub("", text)]
            self._all = re.sub(r"\.git(?!\w)", "", "\n".join(texts).casefold())
            self._said = re.sub(r"\.git(?!\w)", "", "\n".join(declared).casefold())
            self._declared = re.sub(r"[-_.]+", "-", "\n".join(needs).casefold())
        return self._all

    def _needs(self, text: str) -> list[str]:
        """Its lines that do, also those of a list or a code block below such a line."""
        found, near = list[str](), False
        for line in text.split("\n"):
            if self._SAYS_IT_NEEDS.search(line):
                near = True
            elif line.strip() and not re.match(r"\s*(?:[-*+] |\d+\. |```|~~~)|\s{2,}\S", line):
                near = near and found[-1:] != [] and found[-1].endswith("\\")
            if near:
                found.append(line)
        return found

    # A name of its own says nothing: PyPI may have someone else's package of that name.
    _ITS_NAME = re.compile(r"""^\s*["']?name["']?\s*[=:].*$""", re.MULTILINE)

    def address(self, host: str, path: str, anywhere: bool = True) -> bool:
        """Whether a file has it, or only what a project says to its readers: a test's address is no one's."""
        address, text = f"{host}/{path}".rstrip("/").casefold(), self._read()
        return re.search(rf"(?<![\w.-]){re.escape(address)}(?![\w-]|\.\w)",
                         text if anywhere else self._said) is not None

    def value(self, name: str, value: str) -> bool:
        """Whether a file has this value for a variable: `NAME: value`, `getenv("NAME", "value")`."""
        return bool(value) and re.search(
            rf"(?<!\w){re.escape(name.casefold())}(?!\w)[^\w\n]{{1,6}}{re.escape(value.casefold())}(?!\w)",
            self._read()) is not None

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
            noted: Collection[int] = ()) -> tuple[Corrected, tuple[str, ...], tuple[str, ...]]:
    """The correction, with the place of the command in it, the commands that are new, and what to say of
    them to the reader, going by what unrot would run of the copy: `new`, the steps, instead of the README's
    `old` ones. `noted`: README lines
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
    ran = {n for s in old if s.script for n in s.line_map}
    for n, line in enumerate(corrected.removed, corrected.start):
        if n not in ran and line.strip(" \t>") and line not in corrected.added and (
                not line.lstrip(" \t>").startswith("#")):
            raise Refused(f"it takes out what the README shows or says: {short(redact(line.strip()), 200)}")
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
    # Each stands for one old command, in their order, and the last one that can: `demo sync`, `demo now` for
    # `demo now` has something more above it. Two installs may become one.
    notes = list[str]()
    left = [(words, line, end) for text, line, end in added for words in _split(text)[0]]
    installs = [c for c in left if _installs(c[0])]
    for text, _, end in reversed(gone):
        for i, words in enumerate(reversed(_split(text)[0])):
            if _installs(words):
                now = installs[-1] if installs else None
            else:
                n = max((n for n, c in enumerate(left) if _kin(words, c[0])), default=-1)
                now, left = (left[n], left[:n]) if n >= 0 else (None, left)
                notes += _differs(words, now[0]) if now else ()
            if now is None:
                raise Refused(f"the command `{short(redact(text), 200)}` is gone. If your lines go above it, "
                              "last_line is first_line minus 1")
            if differ[0] == at and end == failed.end and i == 0:
                corrected = corrected._replace(line=now[1], end=now[2])
    commands = tuple(c[0] for c in added)
    return corrected, commands, tuple(dict.fromkeys((
        *notes, *_lost([c[0] for c in gone], commands), *_reaches([c[0] for c in gone], commands, named),
        *strangers(commands, named, failed.own))))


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
_DELETES = frozenset("rm rmdir shred dd truncate unlink mv wipefs killall pkill kill dropdb".split())
# What they do besides what a new user wants: `git stash` takes the reader's own changes away.
_HARMS = re.compile(
    r"git (?:-[Cc] \S+ |-\S+ )*(?:restore|stash|reset|clean|push|rebase|commit|config"
    r"|checkout (?:\S+ )*(?:\.|--|-f)(?: |$))"
    r"|(?:npm|pip3?|yarn|pnpm|conda) (?:config (?:set|--)|set )"
    r"|poetry config (?!.*--local)|find .*-(?:delete|exec)|chmod .*777")
_STARTS_SHELL = re.compile(r"(?:~|/|\$HOME|\$\{HOME\})(?:.*/)?\.(?:bashrc|bash_profile|profile|zshrc|zprofile"
                           r"|ssh(?:/.*)?|gitconfig|npmrc|netrc|pypirc)")
# With these a program only looks, or does nothing.
_LOOKS = frozenset("--if-present --no-run --collect-only".split())
_LOOKS_IN_MAKE = ("--just-print", "--recon", "--question", "--touch")
_ONLY_LOOKS = frozenset(
    "ls list status check info view log show outdated root prefix bin env help version".split())
_HAVE_COMMANDS = frozenset("npm yarn pnpm bun git cargo go docker pip pip3 uv poetry make conda gem".split())
_SHELLS = frozenset("sh bash zsh dash ksh fish".split())
_OPTION = re.compile(
    r"--(?:help|version|dry-run|insecure|trusted-host|force|exit-zero|keep-going|break-system-packages"
    r"|no-(?:check|verify|strict|gpg|ssl)\S*|dangerously-\S+"
    r"|(?:skip|ignore|disable|suppress)-(?:\S+-)?(?:errors?|checks?|verif\w*|ssl|tls|cert\w*|security"
    r"|signatures?|failures?)|(?:ignore|skip|suppress)(?:-errors?)?|allow-(?:unauthenticated|insecure\S*|untrusted\S*))"
    r"|strict-ssl|\S*sslverify\S*", re.IGNORECASE)
_SECRET = re.compile(r"(?!(?:pad|eos|bos|unk|mask|sep|cls|stop)[-_])(?:.*[-_])?"
                     r"(?:(?:api|access|secret|private)[-_]?key|token|secret|(?:pg|db)?pass(?:w(?:or)?d)?"
                     r"|passphrase|credentials?|pat|auth)"
                     r"|(?!(?:.*[-_])?(?:sort|primary|foreign|partition|group|index|cache|row)_)[a-z][a-z_]*_key",
                     re.IGNORECASE)
_NO_SECRET = re.compile(r"none|true|false|yes|no|on|off|basic|\d|", re.IGNORECASE)
_SWITCH = frozenset(
    "SSL TLS VERIFY INSECURE UNSAFE BREAK UNAUTHORIZED SKIP IGNORE DISABLE TRUSTED".split())
_OTHERS_OPTIONS = frozenset("MAKEFLAGS GNUMAKEFLAGS PYTEST_ADDOPTS BASH_ENV ENV LD_PRELOAD PYTHONSTARTUP "
                            "GIT_CONFIG_GLOBAL GIT_CONFIG_PARAMETERS".split())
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
            _value(word, known, named)
            if re.search(r"://[^/@\s:]+:[^/@\s$<{]+@", word) and word not in known:
                raise Refused("it makes up a key or a password")
            if _STARTS_SHELL.fullmatch(word) and word not in known and words[0] not in ("source", "."):
                raise Refused(f"it changes {word}, which is the reader's own")
        for option, value in pairwise(words):
            if option.startswith("-") and _SECRET.fullmatch(option.lstrip("-")) and (
                    not value.startswith(("-", "$", "<"))) and value not in known and (
                        not _NO_SECRET.fullmatch(value)):
                raise Refused("it makes up a key or a password")
        program, *args = without_prefix(words) or ("",)
        line = " ".join([program.rpartition("/")[2], *args])
        if _HARMS.match(line) and not any(" ".join(without_prefix(w)).startswith(
                " ".join(line.split()[:2])) for w in was):
            raise Refused("it changes the reader's own work or settings")
        names = {program.rpartition("/")[2] for program in (words[0], program)}
        before = {c[0].rpartition("/")[2] for c in was}
        if words[0] == "sudo" and any(re.fullmatch(r"-\w*b\w*|--background", w) for w in words[1:2]):
            raise Refused("it sends the command to the background, where nobody sees its error")
        if new := names & (_CONTROL | _DELETES | _SHELLS) - before:
            if new & _DELETES:
                raise Refused("it deletes or moves something, or ends a program")
            if new & _CONTROL or any(re.fullmatch(r"-\w*c", a) for a in args):
                raise Refused(f"`{min(new)}` can keep a command from running, or hide its error")
        looks = _LOOKS | ({*_LOOKS_IN_MAKE} if program == "make" else {"--co"} if "pytest" in line else set())
        if any((_OPTION.fullmatch(w.partition("=")[0]) or w in looks) and w not in known for w in args) or (
                program == "make" and any(re.fullmatch(r"-\w*[nitqk]\w*", a) and a not in known
                                          for a in args)) or (
                program in _HAVE_COMMANDS - {"make"} and before and args[:1]
                and args[0] in _ONLY_LOOKS - known and not (args[0] == "env" and args[1:])) or (
                args[-1:] in (["-h"], ["-V"]) and args[-1] not in known) or (
                args in (["-v"], ["version"], ["help"]) and args[-1] not in known) or (
                _CODE.match(program) and {"-c", "-e", "-p"} & {*args[:1]} - known) or (
                program == "curl" and any(re.fullmatch(r"-\w*k\w*", a) for a in args)):
            raise Refused("it has an option that switches a check off, or does something else than the "
                          "README says")
        if asked_for(words)[0] == "" and any(
                grave(w) and not re.search(r"[=/]|\bprod(?:uction)?$", w) and w not in known
                and not any(grave(o) for o in known) for w in args[:3]):
            raise Refused("it deletes, resets or publishes something")
        for host, path in _addresses(words):
            if not _may_load(host, path, named):
                raise Refused("neither the README nor the project's files name the address "
                              f"{short(f'{host}/{path}', 200)}")


_CODE = re.compile(r"(?:python|node|ruby|perl|php|deno|bun)[\d.]*$")


def _value(word: str, known: Collection[str], named: Named) -> None:
    """Of `NAME=value`, also as an option."""
    m = _SET.fullmatch(word.lstrip("-"))
    if m is None or word in known or m[2].startswith(("$", "<", "=")):
        return
    if _SECRET.fullmatch(m[1]) and not _NO_SECRET.fullmatch(m[2]) and not named.value(m[1], m[2]):
        raise Refused("it makes up a key or a password")
    if not word.startswith("-") and (m[1] in _OTHERS_OPTIONS
                                     or not _SWITCH.isdisjoint(m[1].upper().split("_"))):
        raise Refused("it sets a variable that switches a check off")


# What starts a program of another name.
_RUNNERS = [("uvx",), ("npx",), ("bunx",), ("yarn",), ("npm", "exec"), ("pnpm", "exec"), ("pnpm", "dlx"),
            ("bundle", "exec"), *((tool, "run") for tool in (
                "uv", "poetry", "pipenv", "pdm", "hatch", "rye", "pipx", "conda", "npm", "yarn"))]
_SAME = {"yarn": "npm", "pnpm": "npm", "bun": "npm", "source": ".", "virtualenv": "venv", "tsnode": "node",
         "tsx": "node", "bash": "sh", "zsh": "sh"}
# They take a file, or a program's name, and don't run it.
_IDLE = frozenset("echo printf ls cat which whereis type file head tail test [ wc stat man less more touch "
                  "sleep open xdg-open code vim nano cp grep chmod chown du diff".split())


def _installs(words: Words) -> bool:
    command = " ".join(without_prefix(words))
    return is_installer(" ".join(words)) or re.match(
        r"(?:python[\d.]* )?setup\.py (?:install|develop)\b|easy_install ", command) is not None


def _kin(old: Words, new: Words) -> bool:
    """Whether one can be the other, corrected: `demo x` and `python -m demo run x`."""
    was, now = without_prefix(old), without_prefix(new)
    if _installs(new):
        return False
    if not was or not now:  # `A=1`
        return was == now
    if _program(was[0]) == _program(now[0]):
        return True
    if now[0] in _IDLE:
        return False
    # `python app/main.py` and `python -m app.main` or `streamlit run app/main.py`
    files = {re.split(r"[/.]", w)[-2] for w in was[:3] if re.fullmatch(r"[\w./-]*\w\.(?:py|js|ts|mjs|sh)", w)}
    if files & {re.split(r"[/.]", re.sub(r"\.(?:py|js|ts|mjs|sh)$", "", w))[-1] for w in now[:5]}:
        return True
    runner = max((r for r in _RUNNERS if now[:len(r)] == r), key=len, default=())
    # The first word after its options, one of which may have a value.
    words = [] if runner else [now[0]]
    for a, w in pairwise(now[len(runner) - 1:] if runner else ()):
        if not w.startswith("-") and a not in ("--with", "--python", "-p"):
            words.append(w)
            if not a.startswith("-") or "=" in a:
                break
    if now[0] == "docker" and now[1:2] == ("compose",):
        words = ["docker-compose"]
    return any(_alike_names(was[0], w) for w in words)


def _runs(words: Words) -> tuple[str, str]:
    """What it starts, `npm run build` or `python tools/x.py`, and the part of it that says which."""
    program, *args = without_prefix(words) or ("",)
    name, some = program.rpartition("/")[2], [program]
    for word in args:
        if word.startswith("-") and word != "-m":
            continue
        some.append(word)
        if word not in ("run", "-m", "exec", "compose", "tool"):
            break
    known = name in _HAVE_COMMANDS | _SHELLS | {"streamlit", "uvicorn", "npx", "uvx"} or _CODE.match(name)
    return (" ".join(some), some[-1]) if known and len(some) > 1 else ("", "")


def _differs(old: Words, new: Words) -> Iterator[str]:
    """Notes on a command that isn't quite the README's. It may well be right."""
    (was, what), (now, other) = _runs(old), _runs(new)
    a, b = (_program(re.sub(r"\.\w+$", "", w)) for w in (what, other))
    if what and other and a not in b and not _alike_names(what, other):
        yield f"it runs `{short(now, 100)}` where the README has `{short(was, 100)}`."
    had, has = _options(old), _options(new)
    if len(has) < len(had):  # else it may have another name now
        for option in had:
            if option not in has and not difflib.get_close_matches(option, has, 1):
                yield f"it no longer has the option {short(option, 100)}."


def _options(words: Words) -> list[str]:
    """Each by itself: `-sf` is `-s` and `-f`."""
    return [o for w in words if w.startswith("-") and w != "-m" for o in (
        [f"-{c}" for c in w[1:]] if re.fullmatch(r"-[A-Za-z]{2,4}", w) else [w.partition("=")[0]])]


_WRITES = frozenset("cp tee ln install touch mkdir".split())


def _reaches(gone: Iterable[str], added: Iterable[str], named: Named) -> Iterator[str]:
    """Notes on what goes further than the project's folder, and on values that nothing in it gives."""
    had = {w for text in gone for words in _split(text)[0] for w in words}
    for text in added:
        for words in _split(text)[0]:
            bare = without_prefix(words)
            if "sudo" in words[:1] and "sudo" not in had and bare and bare[0] not in ("apt", "apt-get"):
                yield f"it runs `{short(bare[0], 100)}` as root."
            places = [w for w in words if re.match(r"~|/(?!tmp/)|\$HOME|\$\{HOME", w) and w not in had]
            if places and (bare[:1] and bare[0] in _WRITES or re.search(r">\s*['\"]?(?:[~/]|\$)", text)):
                yield f"it writes to {short(places[-1], 200)}, outside the project."
            for word in words if bare[:1] and bare[0] not in ("conda", "mamba") else ():
                m = _SET.fullmatch(word)
                if m and word not in had and not m[2].startswith(("$", "<", "/", "~", ".", "=")) and (
                        m[1] != "PYTHONPATH") and not named.value(m[1], m[2]):
                    yield f"nothing in the project says that {m[1]} is {short(m[2], 100)}: is it, for you?"
            for host, path in _addresses(words):
                if host not in _LOCAL | {*_KNOWN} and named.address(host, path) and not _may_load(
                        host, path, named, anywhere=False):
                    yield (f"only a file of the project's code or tests names the address "
                           f"{short(f'{host}/{path}', 200)}.")


def _program(word: str) -> str:
    name = re.sub(r"[-_]|[\d.]+$", "", word.rpartition("/")[2].casefold())
    return _SAME.get(name, name) if word != "." else "."


def _alike_names(a: str, b: str) -> bool:
    x, y = _program(a), _program(b)
    return x == y or x in b.casefold().split(".") or difflib.SequenceMatcher(None, x, y).ratio() > 0.7


def _lost(gone: Iterable[str], added: Iterable[str]) -> Iterator[str]:
    """Notes on packages that the README's lines installed and the new ones don't, by any name like it."""
    now = " ".join(added)
    for words in (w for text in gone for w in _split(text)[0]):
        for name in _packages(words):
            plain = re.split(r"[\[<>=~!;@\s]", name.lstrip("@"), maxsplit=1)[0].rpartition("/")[2]
            if plain and not any(_alike_names(plain, w) or _program(plain) in _program(w)
                                 for w in re.split(r"[\s/\[\]<>=~!'\"]+", now) if w):
                yield f"it no longer installs {short(plain, 100)}."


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
    for whole in (*words[:len(words) - len(args)], *args):  # also `PIP_INDEX_URL=https://... pip install x`
        after = "" if whole.startswith("@") else whole.partition("@")[2]  # not `@types/node`
        for word in {whole, whole.partition("=")[2], whole.rpartition(" @ ")[2], after}:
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


def _may_load(host: str, path: str, named: Named, anywhere: bool = True) -> bool:
    if host in _LOCAL or host in _KNOWN and re.match(rf"{_KNOWN[host]}(?:/|$)" if _KNOWN[host] else "", path):
        return True
    host = _RAW.get(host, host)
    if host in _FORGES:
        path = "/".join(path.split("/")[:2])
        path = path.removesuffix(".git")
    return named.address(host, path, anywhere)


_OTHER_TOOLS = {("cargo", "install"), ("gem", "install"), ("conda", "install"), ("mamba", "install"),
                ("go", "install"), ("go", "get"), ("brew", "install"), ("npm", "create"), ("npm", "init"),
                ("docker", "run"), ("docker", "pull"), ("composer", "require"), ("bundle", "add"),
                ("cargo", "add"), ("snap", "install"), ("apt", "install"), ("apt-get", "install")}


def _others(words: Words) -> list[str] | None:
    """What a command gets that is neither PyPI's nor npm's. None if it gets nothing."""
    words = without_prefix(words)
    if words[:2] not in _OTHER_TOOLS:
        return None
    # Ubuntu's own packages: nobody can take a name there.
    return [] if words[0] in ("apt", "apt-get") else [
        w for a, w in pairwise(words[1:])
        if not w.startswith("-") and not (a.startswith("-") and len(a) == 2)][:1]


def _packages(words: Words) -> list[str]:
    """What a command names of PyPI, npm or another such place."""
    _, names, _ = asked_for(words)
    bare = without_prefix(words)
    if not names and re.match(r"(?:uv )?pip[\d.]* install ", " ".join(bare)):  # with an index of its own, say
        names = [w for a, w in pairwise(bare[bare.index("install"):])
                 if not w.startswith("-") and a not in ("-r", "-c", "-e", "--index-url", "--extra-index-url",
                                                        "-i", "-f", "--find-links")]
    names += [b for a, b in pairwise(words) if a in ("--with", "--preinstall")]
    names += [w.partition("=")[2] for w in words if w.startswith(("--with=", "--preinstall="))]
    if words[:2] == ("pipx", "inject"):
        names += [w for w in words[3:] if not w.startswith("-")]
    return [*names, *(_others(words) or [])]


def strangers(commands: Iterable[str], named: Named, own: Collection[str] = ()) -> Iterator[str]:
    """Notes on packages that nothing in the project says it needs. Claude can be wrong about a name, and
    someone may have taken just that one."""
    seen = set[str]()
    for command in commands:
        for words in _split(command)[0]:
            names = _packages(words)
            for name in names:
                plain = re.split(r"[\[<>=~!;\s]|(?<=.)@", name, maxsplit=1)[0]
                if not plain or name in seen or re.match(r"[./~]|[a-z+]+://", name) or (
                        re.search(r"\.(?:whl|zip|gz|txt|toml)$", plain)):
                    continue
                seen.add(name)
                if _program(plain) in {_program(n) for n in own} and not named.package(plain):
                    yield (f"make sure that {short(plain, 100)} is this project's own package, and not "
                           "someone else's of that name.")
                    continue
                if "$" in name or not named.package(plain):
                    yield (f"nothing in the project says that it needs {short(plain, 100)}: make sure that "
                           "it's the right package before you install it.")
            if not names and re.match(r"(?:uvx|npx|bunx|pipx|uv tool|pnpm dlx)\s", " ".join(words)):
                yield f"unrot can't tell what `{short(' '.join(words), 200)}` installs."
