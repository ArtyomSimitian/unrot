"""Which commands a new user on the fresh Linux machine can't run: ones for
another OS (dropped), and ones that need something unrot doesn't have (a
value of the reader's own, an account, a GPU, Docker, a file the reader
writes), which make the block couldn't-verify from there on.

Both mistakes cost something: a wrong couldn't-verify hides a broken step, a
wrong run accuses a working README. So every rule looks at parsed commands
(quotes, comments, heredocs and redirections known), not at raw text, and
keeps to patterns that real READMEs use (docs/design.md, 3.2).

Everything here is linear in the README's size.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field, replace
from itertools import pairwise

from unrot.check import is_installer
from unrot.checkout import COPY
from unrot.commands import looks_like_commands
from unrot.parser import Block
from unrot.script import NO_ARGUMENTS, SHELL_LANGS, Scanner, language, split_lines
from unrot.shown import ShownFile, ShownFiles

PLACEHOLDER, SECRET, GPU, DOCKER, YOUR_FILE = (
    "placeholder", "secret", "GPU", "needs Docker", "needs your file")
OTHER_OS = "other OS"
OTHER_SHELL = "other shell"
EDITOR = "opens an editor"
# A fence with one of these languages is shell code, but not for bash on Linux.
WINDOWS_LANGS = {"powershell", "pwsh", "ps1", "posh", "bat", "batch", "batchfile", "cmd", "dos", "dosbatch",
                 "winbatch"}
OTHER_SHELL_LANGS = {"fish", "nu", "nushell", "elvish", "xonsh", "csh", "tcsh"}

Exists = Callable[[str], bool]
"""Whether the repo has this path, relative to its root."""


# -- reading commands -----------------------------------------------------------


@dataclass
class Word:
    text: str = ""
    """Without its quotes."""
    quoted: bool = False
    """Part of it was in quotes."""
    angle: bool = False
    """It has an unquoted <placeholder>, which bash would read as redirections."""
    variables: list[str] = field(default_factory=list)
    windows: bool = False
    """It has folders that are separated as on Windows, `a\\b`: bash drops the backslash."""


@dataclass
class Simple:
    """One simple command: `A=1 sudo docker run x >log` has the assignment
    A=1, the words docker, run and x, and writes log."""
    assigns: list[tuple[str, Word]] = field(default_factory=list)
    words: list[Word] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)
    """`<file`."""
    subshell: bool = False
    """In `(...)`, `$(...)` or backquotes: its `cd` ends there."""
    piped: bool = False
    """Its output goes to the next command."""

    @property
    def name(self) -> str:
        return self.words[0].text if self.words else ""

    def args(self) -> list[str]:
        return [w.text for w in self.words[1:]]


# What an unquoted <...> must look like to be a placeholder and not two
# redirections: `sort <in >out` has a space before the ">", and
# `x </dev/null 2>&1` or `x <in.txt 2>&1` isn't one either. With a "|", a ")"
# or a quote in it (`<en|de>`, `<language (optional)>`) it must end the word,
# and not start with a file: `x <in.txt|y>`. An apostrophe in a word is no
# quote: `<your server's name>`.
_ANGLE = re.compile(
    r"<(?!/dev/null\s)(?![\s<(&=-])(?:[^<>\n|;&()`\"']|(?<=\w)'(?=\w)){0,59}[^<>\n|;&()`\"'\s](?!(?<=\s\d)>[&/])>(?!\w)"
    r"|<(?![\w./-]*\.\w+[ |])[A-Za-z](?:[^<>\n;&|`$\s]{0,60}\|[^<>\n;&`$\s]{1,60}|[^<>\n;&|`$]{0,80}[)\"'])"
    r">(?=\s|$)")
# The backslash of `.\run`, `a\b` or `C:\a`, not `a\ b` or `small\_x`.
_WINDOWS_FOLDER = re.compile(r"[\w.:%-]\\[.]?[A-Za-z0-9]")
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^']*)'|\"([^\"]*)\"|\\?([^\s;&|<>()'\"]+))")
_REDIRECT = re.compile(r"&?(?:<<<|>>|>\||>&|<&|<>|<|>)&?")
_VARIABLE = re.compile(r"\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
_ASSIGN = re.compile(r"([A-Za-z_]\w*)\+?=")
# Words before the command itself.
_PREFIXES = {"sudo", "if", "then", "else", "elif", "do", "while", "until", "!", "{", "time", "exec",
             "command", "env", "nohup"}
# Their options that are followed by a value: `sudo -iu postgres x`.
_OPTIONS = {
    "sudo": re.compile(r"-[AbEeHiKklnPSsVv]*[CDghpRrTtUu]|--(?:user|group|chdir|host|prompt|chroot)"),
    "env": re.compile(r"-i?[uC]|--(?:unset|chdir)"),
    "time": re.compile(r"-[fo]"),
    "exec": re.compile(r"-[cl]*a"),
}


@dataclass
class _Level:
    """The command being read at one depth of `(`, `$(`, `((`, `=(` (an array)
    or backquotes."""
    kind: str = ""
    arithmetic: bool = False
    """Where << is a shift, not a heredoc."""
    quoted: bool = False
    """Inside "...", which goes on after a `$(...)` in it."""
    pattern: bool = False
    """At a pattern of a `case`: its words aren't commands."""
    words: list[Word] = field(default_factory=list)
    writes: list[str] = field(default_factory=list)
    reads: list[str] = field(default_factory=list)
    word: Word | None = None
    pieces: list[str] = field(default_factory=list)
    """The word's text so far."""
    redirect: str = ""
    """The operator whose target the next word is."""

    def add(self, piece: str) -> Word:
        self.word = self.word or Word()
        self.pieces.append(piece)
        return self.word

    def drop_word(self) -> str:
        text = "".join(self.pieces)
        self.word = None
        self.pieces.clear()
        return text

    def end_word(self, out: list[Simple]) -> None:
        word = self.word
        if word is None:
            return
        word.text = self.drop_word()
        if self.redirect:
            if ">" in self.redirect:
                self.writes.append(word.text)
            elif self.redirect == "<":
                self.reads.append(word.text)
            self.redirect = ""
            return
        words = self.words
        words.append(word)
        if self.pattern and word.text == "esac":
            self.pattern = False
        elif word.text == "in" and len(words) > 2 and words[-3].text == "case" and all(
                words[j].text in _PREFIXES for j in range(len(words) - 3)):
            self.end_command(out)
            self.pattern = True

    def end_command(self, out: list[Simple]) -> None:
        self.end_word(out)
        self.redirect = ""
        if self.words or self.writes or self.reads:
            out.append(_simple(self.words, self.writes, self.reads, subshell=bool(self.kind)))
        self.words, self.writes, self.reads = [], [], []


_PLAIN_QUOTED = re.compile(r"[^\"\\$`]+")


def simple_commands(text: str) -> tuple[list[Simple], str]:
    """The simple commands in a script, in the order they run, and its last
    trailing comment. Heredoc bodies are dropped; the inside of `$(...)`
    counts as commands, and as the text "$()" in the word it is in."""
    out: list[Simple] = []
    levels = [_Level()]
    at = levels[0]
    backquoted = False
    heredocs: list[tuple[str, bool]] = []
    comment = ""
    i, n = 0, len(text)

    def enter(kind: str, arithmetic: bool = False) -> None:
        nonlocal at
        at = _Level(kind, arithmetic)
        levels.append(at)

    def enter_paren(kind: str, i: int) -> int:
        """At the "(" text[i]; returns where to go on."""
        inside = kind == "(" and at.arithmetic
        double = not inside and text.startswith("((", i)
        enter(kind, inside or double)
        if double:
            enter("((", True)
        return i + 2 if double else i + 1

    def leave() -> str:
        nonlocal at
        inner = levels.pop()
        at = levels[-1]
        if inner.kind == "=(":  # X=(a b) is read as X=a X=b
            inner.end_word(out)
            name = at.drop_word()[-300:]  # each word gets a copy
            at.words += [Word(name + w.text, w.quoted, w.angle, w.variables) for w in inner.words]
        else:
            inner.end_command(out)
        return inner.kind

    while i < n:
        c = text[i]
        if c == "`":
            if backquoted:
                while leave() != "`":
                    pass
            else:
                at.add("$()")
                enter("`")
            backquoted = not backquoted
            i += 1
            continue
        if c == "$" and not (not at.quoted and text.startswith(("$'", '$"'), i)):
            if m := _VARIABLE.match(text, i):
                at.add(m.group()).variables.append(m.group(1) or m.group(2))
                i = m.end()
            elif text.startswith("$(", i):
                at.add("$()")
                i = enter_paren("$(", i + 1)
            else:
                at.add(c)
                i += 1
            continue
        if at.quoted:
            if c == '"':
                at.quoted = False
                i += 1
            elif c == "\\":
                escaped = text[i + 1 : i + 2]
                at.add("" if escaped == "\n" else escaped if escaped in '$`"\\' else c + escaped)
                i += 2
            else:
                m = _PLAIN_QUOTED.match(text, i)
                assert m is not None
                at.add(m.group())
                i = m.end()
            continue
        if c == "\n":
            if at.kind == "=(":
                at.end_word(out)
            else:
                at.end_command(out)
            i += 1
            for delim, tabs in heredocs:
                while i < n:
                    end = text.find("\n", i)
                    end = n if end < 0 else end
                    line = text[i:end]
                    i = end + 1
                    if (line.lstrip("\t") if tabs else line) == delim:
                        break
            heredocs = []
            continue
        if c in " \t\r":
            at.end_word(out)
            i += 1
            continue
        if c == "#" and at.word is None:
            end = text.find("\n", i)
            end = n if end < 0 else end
            if backquoted and (tick := text.find("`", i, end)) >= 0:
                end = tick
            comment = text[i:end]
            i = end
            continue
        if c == "\\":
            if text.startswith("\\\n", i):
                i += 2
                continue
            if _ANGLE.match(text, i + 1):
                i += 1  # C:\Users\<user>
                continue
            word = at.add(text[i + 1 : i + 2])
            word.windows |= at.pieces[0] != "" and bool(_WINDOWS_FOLDER.match(text, max(i - 1, 0)))
            i += 2
            continue
        if c in "'\"$":
            i += 1 if c != "$" else 2
            at.add("").quoted = True
            if text[i - 1] == '"':
                at.quoted = True
                continue
            start = i
            while i < n and text[i] != "'":
                i += 2 if text[i] == "\\" and c == "$" else 1
            at.add(text[start:min(i, n)])
            i += 1
            continue
        if text.startswith("<<", i) and text[i + 2 : i + 3] != "<" and not at.arithmetic and (
                m := _HEREDOC.match(text, i)):
            at.end_word(out)
            heredocs.append((m.group(2) if m.group(2) is not None else m.group(3) or m.group(4) or "",
                             m.group(1) == "-"))
            i = m.end()
            continue
        if c == "<" and (m := _ANGLE.match(text, i)):
            at.add(m.group()).angle = True
            i = m.end()
            continue
        if text.startswith(("<(", ">("), i) and not at.arithmetic:
            at.add("<()")
            i = enter_paren("$(", i + 1)
            continue
        if c in "<>" or text.startswith("&>", i):
            if at.word is not None and not at.word.quoted and "".join(at.pieces).isdigit():
                at.drop_word()  # 2>file: the file descriptor
            at.end_word(out)
            m = _REDIRECT.match(text, i)
            assert m is not None
            at.redirect = m.group()
            i = m.end()
            continue
        if at.pattern and c in "|)" and not at.words and at.pieces == ["esac"]:
            at.end_word(out)  # $(case $x in a) b;; esac)
        if at.pattern and (c in "|)" or c == "(" and at.word is None):
            at.drop_word()
            at.words.clear()
            at.pattern = c != ")"
            i += 1
            continue
        if c in ";&|":
            before = len(out)
            at.end_command(out)
            if c == "|" and len(out) > before and text[i + 1 : i + 2] != "|":
                out[-1].piped = True
            if text.startswith((";;", ";&"), i):
                at.pattern = True
                i += 1
            i += 1
            continue
        if c == "(":
            if at.kind == "=(":  # not in bash: arrays don't nest
                at.end_word(out)
                i += 1
            elif at.word is not None and _ASSIGN.fullmatch("".join(at.pieces)):
                enter("=(")
                i += 1
            elif not at.arithmetic and (at.word or at.words) and (m := NO_ARGUMENTS.match(text, i)):
                at.drop_word()  # the name of a function, not a command
                at.words.clear()
                i = m.end()
            else:
                at.end_command(out)
                i = enter_paren("(", i)
            continue
        if c == ")":
            i += 1
            if at.kind in ("", "`"):
                at.end_command(out)
            elif leave() == "((" and not text.startswith(")", i):
                at.arithmetic = False  # ((a); b): subshells after all
            continue
        start = i
        while i < n and text[i] not in " \t\r\n\\'\"<>;&|()`$":
            i += 1
        at.add(text[start:i])
    while len(levels) > 1:
        leave()
    at.end_command(out)
    return out, comment


def _simple(words: list[Word], writes: list[str], reads: list[str], subshell: bool) -> Simple:
    s = Simple(writes=writes, reads=reads, subshell=subshell)
    i = 0
    while i < len(words):
        w = words[i]
        if m := _ASSIGN.match(w.text):
            s.assigns.append((m.group(1), Word(w.text[m.end():], w.quoted, w.angle, w.variables)))
        elif w.text in _PREFIXES and not w.quoted:
            options = _OPTIONS.get(w.text)
            while options and i + 1 < len(words) and words[i + 1].text.startswith("-"):
                i += 2 if options.fullmatch(words[i + 1].text) else 1
        elif w.text == "function" and not w.quoted:
            i += 1  # its name
        else:
            break
        i += 1
    s.words = words[i:]
    if s.name in ("export", "set", "setx"):
        for w in s.words[1:]:
            if m := _ASSIGN.match(w.text):
                s.assigns.append((m.group(1), Word(w.text[m.end():], w.quoted, w.angle, w.variables)))
    return s


# -- another OS -----------------------------------------------------------------

_OS = (r"(?:mac ?os(?: ?x)?|os ?x|mac|macbook|apple silicon|homebrew|windows"
       r"|win(?:32|64|1[01])|powershell|freebsd|fedora|centos|rhel|red ?hat|rocky(?: linux)?"
       r"|arch(?: ?linux)?|manjaro|alpine(?! based)|opensuse|gentoo|nixos|alma ?linux"
       r"|(?:alt|amazon|oracle|void) linux|slackware|mageia|guixos|openbsd|netbsd)(?![-\w])")
# The reader's own system, or everyone's.
_OURS = re.compile(r"\b(?:linux|ubuntu|debian|unix|wsl2?|posix|any (?:os|platform)|all platforms)\b", re.I)
_NOT_OURS = re.compile(
    r"\b(?:arch|alpine|rocky|void|calculate|alma|alt|amazon|gentoo|opensuse|oracle|slackware) linux\b", re.I)
# A label: "macOS", "On Windows:", "For Mac users", "macOS (Homebrew)",
# "If you're on a Mac, run".
_LABEL = re.compile(
    r"[^\w<]*(?:\d+[.)]\s*)?(?:(?:on|for|in|via|using|with|if (?:you are|you're) (?:on|using|running))"
    r"\s+)?"
    rf"(?:an?\s+|the\s+|your\s+)?{_OS}", re.I)
_LABEL_END = re.compile(
    r"\s*(?:$|[(:,/&|+–—.-]|\d|(?:only(?! has\b)|users?|or|and|with|via|setup|install\w*"
    r"|powershell|cmd|terminal)\b)", re.I)
# In a heading it may also come last: "Installation (macOS)", "Install on Windows",
# "Running on a Mac".
_IN_HEADING = re.compile(
    rf"(?:\b(?:on|for|in|under)\s+(?:an?\s+)?|[(:/|–—]\s*){_OS}|\b(?:mac ?os(?: x)?|osx|freebsd)\W*$", re.I)

_OTHER_OS_COMMANDS = {
    "brew", "choco", "winget", "scoop", "port", "pacman", "yay", "paru", "dnf", "yum", "zypper", "apk",
    "pacman-key", "makepkg", "urpmi", "emerge", "eopkg", "nix", "nix-env", "nix-shell", "xbps-install", "pkg",
    "rpm", "xcode-select",
    "softwareupdate", "launchctl", "defaults", "powershell", "pwsh",
    "irm", "iwr", "invoke-webrequest",
    "invoke-restmethod", "set-executionpolicy", "new-item", "remove-item", "copy-item", "setx",
}
# "On Windows: .venv\\Scripts\\activate": a note that gives the other system's command itself.
_OWN_COMMAND = re.compile(
    r"(?i)scripts[\\/]|\.(?:ps1|bat|exe|cmd)\b|\b(?:brew|choco|winget|scoop) install\b")
_WINDOWS = re.compile(r"(?i)\$env:|\.(?:exe|bat|cmd|ps1)$|scripts\\?activate|^[a-z]:\\"
                      r"|/(?-i:Scripts)/(?:activate|python|pip)$|env/(?-i:Scripts)/[\w.-]+$")
_ACTIVATES = re.compile(r"(?i)scripts[\\/]?activate(?:\.\w+)?$")
# What is given a file or a folder that the block can't go on without.
_TAKES_A_PATH = re.compile(r"cd|pushd|mkdir|(?:python|pip)[\d.]*")
_COPIES = {"copy", "xcopy", "robocopy"}


# "Apple Silicon / CPU", "Apple Silicon or NVIDIA": which chip, and ours is there, too.
_CHIPS = re.compile(r"(?=.*\bapple silicon\b)(?=.*\b(?:cpu|nvidia|cuda|x86|intel)\b)"
                    r"(?!.*\b(?:mac|macos|windows)\b)", re.I | re.S)


def _names_linux(text: str) -> bool:
    return bool(_OURS.search(_NOT_OURS.sub("", text)))


def names_ours(text: str) -> bool:
    return _names_linux(text) or _CHIPS.match(text) is not None


def _labels_other_os(text: str) -> bool:
    """Whether a comment or a lead-in says its commands are only for
    another OS."""
    m = _LABEL.match(text)
    # "# macOS needs 3.12 or later" is a note, not a label.
    if m is None or not _LABEL_END.match(text, m.end()) or names_ours(text):
        return False
    after = re.search(r"[:,]\s", text)
    if after is None:
        return True
    # "# Fedora: sudo dnf install x" is all there is to do there, "# macOS: use brew" isn't. Only a
    # command that we don't have is surely one: "# Windows: git bash", "# macOS: open Terminal".
    said = text[after.end():].strip("` ")
    theirs = _OTHER_OS_COMMANDS | {"py"}
    return not (_OWN_COMMAND.search(said) or after[0][0] == ":" and " " in said
                and said.removeprefix("sudo ").split()[0] in theirs and looks_like_commands([said], theirs))


def _is_only_for_other_os(comment: str) -> bool:
    """The same for a comment at the end of a command. In `x  # Windows: y`
    y is for Windows, not x."""
    return _labels_other_os(comment) and not re.search(r":\s+\S", comment)


# How a project's first sentence says it is only for one system: "a package
# for X on Apple silicon", "Arch Linux installer", "the Windows operating
# system". Case matters: "sliding windows", "a new arch".
_ONLY_OS = r"(?:macOS|Mac OS X|OS X|Apple [Ss]ilicon|Windows|Arch Linux|Fedora|NixOS|FreeBSD)"
_ONLY = re.compile(
    rf"\b(?:on|for|under) (?:the )?{_ONLY_OS}\b|\b{_ONLY_OS} (?:operating system|installer|desktop|apps?\b)")
# But not "optimized for Apple Silicon with a CPU fallback", "styled after a design for Windows",
# "for Windows PCs and Raspberry Pi 4", "a CLI, a library, and a Windows desktop studio", and "turns
# a script into macOS apps and Windows installers".
_NOT_ONLY = re.compile(
    rf"\bApple [Ss]ilicon(?: \([^()]*\))?,? with (?:an? )?CPU fallback\b(?! (?:for|on)\b)"
    rf"|\bstyled (?:after|like) [^,;]*\bfor {_ONLY_OS}\b"
    rf"|\b{_ONLY_OS}\b[\w ./]{{0,20}}(?:,|/|&|\band|\bor) (?:the |an? )?Raspberry Pi\b"
    rf"|\b[Ll]ibrary, and (?:an? )?{_ONLY_OS} (?:desktop|apps?\b)"
    rf"|\binto (?:an? )?(?P<one>{_ONLY_OS}) (?:apps?|installers?) and (?:an? )?"
    rf"(?!(?P=one)){_ONLY_OS} (?:apps?|installers?)\b")
_MARKUP = re.compile(r"!?\[([^\[\]\n]{0,300})\]\([^()\n]{0,500}\)|<[^<>\n]{1,500}>")


def project_for_other_os(markdown: str) -> bool:
    """Whether the README's first sentence of prose says the project itself is
    for another OS: then none of its commands are for this machine."""
    headings = 0
    for paragraph in re.split(r"\n[ \t]*\n", markdown[:20_000].replace("\r\n", "\n")):
        lines = [ln.strip() for ln in paragraph.split("\n")]
        prose = []
        for line in lines:
            headings += line.startswith("#")
            if headings > 1 or line.startswith(("```", "~~~")):
                return False
            # Badges and logos have no words of their own; "English | Deutsch"
            # and "Docs · Blog" are links, not prose.
            text = line[:2000]
            for _ in range(2):  # a badge is an image inside a link
                text = _MARKUP.sub(lambda m: "" if m[0].startswith(("!", "<")) else m[1], text)
            if not line.startswith(("#", "- ", "* ")) and not re.search(r"[|·•]", text):
                prose.append(text)
        sentence = re.split(r"[.!?](?:\s|$)", " ".join(prose))[0]
        if len(re.findall(r"[^\W\d_]{2,}", sentence)) >= 6:
            # Several systems is a list of what works, not a limit.
            return bool(_ONLY.search(_NOT_ONLY.sub("", sentence))) and not _names_linux(sentence)
    return False


# "Windows is not supported.", "Mac users may skip this": about the system, no label.
_ABOUT = re.compile(r"(?i)\s+(?:is|isn't|are|aren't|support\w*|users? (?:may|can) skip)\b")


# "Windows: download it from python.org.", which is all there is to do there.
_GET_IT = re.compile(
    r"(?i)(?: users?)?[^\w\n]{1,6}(?:please |you can )?(?:download|get|grab|install|visit|see|go to)\b"
    r"(?!.*\b(?:run|then|type|execute|open|use|in)\b)"
    r".*(?:https?://|\b[\w-]+\.(?:org|com|net|io|dev|sh)\b|\binstaller\b|\bMicrosoft Store\b)[^:\n]*$")


# What goes on after a label in the same sentence, up to the block.
_THEN_RUN = re.compile(
    r"[^\w\s]{0,3}:[^\w\s]{0,3}\s(?!.*(?:[.!?]\s|\b(?:not?|other|unless|else)\b|n['’]t\b))"
    r".*\sand (?:then )?run\W*$", re.I | re.S)


# "foo is built for macOS, and it needs Chrome.", "It requires macOS and approval:"
_REQUIRES_OS = re.compile(
    r"(?:^|[.!:]\s+)(?!If\b|When\b)(?:[\w`*-]+ ){1,3}(?:is (?:built|made|only) for"
    rf"|(?:runs|works) only on|only (?:runs|works) on|(?:currently )?(?:requires|needs))"
    rf" (?:a )?{_ONLY_OS}(?=[\s,.:]|$)(?! or\b)")


# "To install it from PyPI on Windows:"
_DO_IT_ON = re.compile(
    r"\W*(?:to |for )?(?:install|set|build|run|activate)\w*\b"
    r"(?![^\n]*(?:\b(?:also|and|or|as|not|unless|except)\b|n['’]t\b))"
    rf"[^\n]{{0,80}}\b(?:on|for|under) (?:an? )?{_OS}\W*$", re.I)


# "For Python 3.13 on Windows, you may need to install it yourself:"
_WHERE = re.compile(rf"\W*for [\w.+-]+(?: v?\d[\w.+-]*)? (?:on|under) {_OS},", re.I)


def _part_for_other_os(text: str) -> bool:
    """Whether a <summary> says that all in its <details> is for another OS."""
    m = _LABEL.match(text)
    return m is not None and not (_ABOUT.match(text, m.end()) or _GET_IT.match(text, m.end())) and (
        len(text) <= 60 or text.endswith((":", "：")) or _LABEL_END.match(text, m.end()) is not None)


# "# macOS and Linux", "# Linux/Mac:", and nothing else.
_SYSTEMS = {"linux", "ubuntu", "debian", "unix", "posix"}
_BESIDE_SYSTEMS = {"on", "for", "in", "the", "mac", "macos", "os", "x", "osx", "wsl", "bash", "zsh", "shell",
                   "terminal", "and", "or", "other", "others", "user", "users"}


def _begins_with_ours(block: Block) -> bool:
    """Whether the first line of a block is a comment that only says it is for Linux, too."""
    first = next(filter(str.strip, block.text.split("\n", 5)[:5]), "")[:200].strip()
    words = {*re.findall(r"[^\W\d_]+", first.lower())}
    return first.startswith("#") and bool(words & _SYSTEMS) and words <= _SYSTEMS | _BESIDE_SYSTEMS


def for_other_os(block: Block) -> bool:
    """Whether the text around a block says so: the paragraph before it, the <details> that it is
    in, or the innermost heading that names any OS ("Windows" > "Option 2: WSL" is ours). The
    block's own "# macOS and Linux" beats a heading ("Windows, or by hand")."""
    prose = (block.prose_before or "").strip()
    if names_ours(prose):
        return False
    if _REQUIRES_OS.search(re.split(r"[.!]\s+(?=\S)", prose)[-1]):
        return True
    # Only text that introduces the block: a label ("**macOS**"), or a
    # paragraph that ends in a colon and starts, or whose last sentence
    # starts, with the OS. "On macOS, MPS was tested with 2.3." isn't one.
    if len(prose) <= 60 or prose.endswith((":", "：")):
        last = re.split(r"[.!?]\s+", prose)[-1]
        if any((m := _LABEL.match(p)) and not _ABOUT.match(p, m.end()) and not _GET_IT.match(p, m.end())
               for p in (prose, last)):
            return True
        if _DO_IT_ON.match(last) or _WHERE.match(last):
            return True
    # "**On macOS**: Download `x-mac` from the releases page and run"
    if (m := _LABEL.match(prose)) and _THEN_RUN.match(prose, m.end()):
        return True
    # One that names ours, too, leaves it to a heading in it: "Linux and macOS" > "macOS".
    if any(not names_ours(text) and _part_for_other_os(text) for text in block.summary[:1]):
        return True
    for h in reversed(block.headings[1:] or block.headings):
        if names_ours(h) or _begins_with_ours(block):
            return False
        if _LABEL.match(h) or _IN_HEADING.search(h):
            return True
    return False


_SHELL = r"(?:fish|elvish|nushell|nu shell|xonsh|powershell|pwsh|t?csh|zsh)"
# "Fish", "**For zsh users**, add", "Zsh (`~/.zshrc`):", but not "zsh: no matches found".
_SHELL_LABEL = re.compile(
    r"[^\w<]*(?:\d+[.)]\s*)?(?:or\s+)?"
    r"(?:(?:for|in|on|with|using|(?:if|when) you(?: are|'re)? us(?:e|ing))\s+(?:the\s+)?)?"
    rf"[^\w<\s]*{_SHELL}(?![-\w./])[^\w\s:]*(?:\s+(?:shell|users?|(?:tab[- ])?completions?|setup))?[^\w\s:]*"
    r"(?:[\s:]*[^\w\s]*$|\s*[(,—–]|\s+(?:add|run|use|put)\b)", re.I)
_SHELL_LAST = re.compile(
    rf"\b(?:for|in|on|with)\s+[^\w\s]*{_SHELL}[^\w\s]*(?:\s+shell)?\W*$|\({_SHELL}\)\W*$", re.I)
_SHELL_FILE = re.compile(
    r"\bconfig\.fish\b|\brc\.elv\b|\b(?:config|env)\.nu\b|\$nu\.|\.xonshrc\b|\.t?cshrc\b")
# What only zsh reads: most of what is for "zsh users" works in bash too, which may need it.
_ZSH_ONLY = re.compile(r"\b(?:compinit|autoload|setopt|bindkey|zstyle)\b|\bfpath\+?=")
_ZSH_OWN = re.compile(r"\.z(?:shrc|shenv|profile|func)\b|\.zsh\b|\bfpath\b"
                      r"|\bcompletions?\b|_COMPLETE=|\bargcomplete\b", re.I)
_SHELL_NAME = re.compile(rf"\b{_SHELL}\b", re.I)
_EXPORTS = re.compile(r"^\s*(?:\$ )?export\b")
_BASH = re.compile(r"\b(?:ba|da)?sh\b(?!\.)|\bposix\b|\bbashrc\b|\bany shell\b", re.I)


def _is_for(shell: str, block: Block) -> bool:
    """Whether a block that is said to be for a shell is no use in bash: all of
    them, but of zsh's only its settings and completions."""
    if "zsh" not in shell.lower() or _ZSH_ONLY.search(block.text):
        return True
    own = _ZSH_OWN.search(shell) or _ZSH_OWN.search(block.text) or _SHELL_NAME.search(block.text)
    return own is not None and not any(
        _EXPORTS.match(line) or is_installer(line) for line in split_lines(block.text))


def for_other_shell(block: Block, above: Block | None = None, title: str = "") -> bool:
    """Whether a block is for readers of fish, zsh, Nushell and the like: the
    paragraph over it, the summary it is under, or the innermost heading that
    names any shell says so. bash can't run most of it. A heading speaks for the
    first block under it (`above` is the block before this one), and for others
    that have no text of their own or name a shell; the README's `title` for none."""
    prose = (block.prose_before or "").strip()
    if _BASH.search(prose) or names_ours(prose):
        return False
    if len(prose) <= 300 and (_SHELL_FILE.search(prose) or _SHELL_LABEL.match(prose) and (
            len(prose) <= 60 or prose.endswith((":", "：")))):
        return _is_for(prose, block)
    places = [(text, True) for text in block.summary]
    alone = not prose or _SHELL_NAME.search(block.text) or _ZSH_OWN.search(block.text)
    for n in range(len(block.headings), 0, -1):
        if block.heading_levels[n - 1] > 1 or block.headings[n - 1] != title:
            first = above is None or above.headings[:n] != block.headings[:n]
            places.append((block.headings[n - 1], first or bool(alone)))
    for text, speaks in places:
        if _BASH.search(text) or names_ours(text):
            return False
        if speaks and len(text) <= 60 and (_SHELL_LABEL.match(text) or _SHELL_LAST.search(text)):
            return _is_for(text, block)
    return False


# Neither bash nor a program has these.
_ZSH_COMMANDS = {"autoload", "bindkey", "compdef", "compinit", "setopt", "unsetopt", "zle", "zmodload",
                 "zstyle"}
_INTO_SOURCE = re.compile(r"\s*(?:#.*\n\s*)*[^\s|;&#][^\n|;&]*\|\s*source\s*(?:$|[;&#])", re.MULTILINE)
_FISH = re.compile(r"\bfish(?:er)?\b", re.IGNORECASE)
_OTHER_SHELLS = re.compile(r"(?<![\w./-])(?:ba|z)?sh\b(?!\.)", re.IGNORECASE)


def in_other_shell(script: str, around: str = "") -> bool:
    """Whether bash can't run a script: it does nothing but set up zsh, or begins with a pipe into a
    bare `source`, as only fish can, it or the text around it names fish, and it has no lines for
    other shells below that. Without fish it's a mistake: bash's `source` needs a file."""
    if _INTO_SOURCE.match(script):
        return bool(_FISH.search(f"{script}\n{around}")) and not _OTHER_SHELLS.search(script)
    names = {c.name for _, line in commands_by_line(split_lines(script)) for c in line} - {""}
    return bool(names) and names <= _ZSH_COMMANDS


# `eval "$(demo completion zsh)"`, `source <(demo completion zsh)`, fish's `eval (demo ...)`, and
# `demo completion fish | source`. The shell is an argument there: not `eval "$(zsh -c x)"`.
_LOADS = re.compile(r"(?:(?:eval|source|\.)\s+[\"']?[$<]?\(|eval\s+[\"']?`)(?P<code>.*)[)`][\"']?"
                    r"[ \t]*(?:#[^\n]*)?$"
                    r"|(?P<piped>[^\n|;&]*)\|\s*source\s*(?:#.*)?$", re.DOTALL)
_THEN_MORE = re.compile(r"[)`][\"']?[ \t]*(?:;|&&|\|)")  # `eval "$(demo init zsh)" && demo run`
_FOR_SHELL = re.compile(r"\S[^|;&]*[\s=](?:fish|elvish|nushell|xonsh|powershell|pwsh|t?csh|zsh)(?:_source)?"
                        r"(?=[\s)\"'`]|$)")


def sets_up_other_shell(command: str) -> bool:
    """Whether a command loads what a program prints for another shell than bash, or does nothing but
    set up zsh. Its readers use that shell; bash can't read it."""
    m = _LOADS.match(command.strip())
    code = re.sub(r"(?m)(?:^|\s)#.*", "", m["code"] or m["piped"] or "").strip() if m else ""
    if _FOR_SHELL.match(code) and not _THEN_MORE.search(code):
        return True
    names = {c.name for c in simple_commands(command)[0]} - {""}
    return bool(names) and names <= _ZSH_COMMANDS


def brings_function(script: str, name: str) -> bool:
    """Whether a script loads a function of this name into fish: `curl ... | source && fisher install x`, or
    `curl https://x.dev/nvm.fish | source`. Not `demo completion fish | source`, which needs `demo` itself."""
    m, name = _INTO_SOURCE.match(script), re.escape(name)
    return m is not None and (re.match(rf"[;&\s]*{name}(?![\w.-])", script[m.end():]) is not None
                              or re.search(rf"/{name}\.fish\b", m[0]) is not None)


def _needs_other_os(command: Simple) -> bool:
    name = command.name.lower()
    if name in _OTHER_OS_COMMANDS:
        # `port`, `pkg`, `defaults`, `nix` are also plausible names of the README's own tool.
        return name != "port" or "install" in command.args()
    # Python's launcher, `py -m pip` and `py -3.12`, and what reads the clipboard of a Mac.
    if name == "pbpaste" or name == "py" and re.match(r"-(?:m$|\d)", "".join(command.args()[:1])):
        return True
    if bool(command.words) and command.words[0].windows or _WINDOWS.search(command.name):
        return True
    return name in _COPIES or _takes_windows_path(command) or bool(
        name in ("source", ".") and command.args() and (
            command.words[1].windows or _WINDOWS.search(command.args()[0])))


def _takes_windows_path(command: Simple) -> bool:
    """`cd a\\b`, `python tests\\x.py`, `pip install -r .\\requirements.txt`."""
    return bool(_TAKES_A_PATH.fullmatch(command.name)) and any(
        w.windows and not w.text.startswith("-") for w in command.words[1:])


_ONLY_WINDOWS = re.compile(r"^(?:[a-z]:|\.\w)|\.(?:exe|bat|cmd|ps1)$", re.IGNORECASE)


def _goes_on(command: Simple) -> bool:
    """Whether what comes after a command for Windows can't do without it: it
    goes to a folder, copies a file, or uses the venv by its path."""
    return command.name in _COPIES or _takes_windows_path(command) or bool(
        # `scripts\setup`, which the README's other steps may need, not `C:\x`, `.\run` or `x.bat`
        command.words and command.words[0].windows and not _ONLY_WINDOWS.search(command.name) or
        re.search(r"(?:^|[\w./])Scripts[\\/]?\w", command.name)) and not _ACTIVATES.search(command.name)


# `.venv\Scripts\python x.py`, also after `&&`.
_IN_VENV = re.compile(
    r"(?P<before>^\s*|&&\s*)(?:\.[\\/])?(?P<venv>(?:~[\\/])?[\w.-]+(?:[\\/][\w.-]+){0,9})"
    r"[\\/]Scripts[\\/](?P<program>\w[\w.-]*?)(?:\.(?:exe|bat|ps1))?(?=\s|$)", re.IGNORECASE)
_NAMES_UNIX = re.compile(r"(?i)\b(?:mac(?: ?os)?|os ?x|linux|unix|posix)\b")


def unix_venvs(blocks: list[Block]) -> dict[str, int]:
    """The venvs that commands use as on Windows, and beside one of them a
    comment says how it is called elsewhere: `.venv\\Scripts\\python x.py  #
    macOS: .venv/bin/python`. With the README line that says so."""
    found: dict[str, int] = {}
    for b in blocks:
        if b.info.strip() and language(b.info) not in SHELL_LANGS:
            continue
        for i, line in enumerate(split_lines(b.text)):
            command, hash_, comment = line[:1000].partition(" #")
            if hash_ and (m := _IN_VENV.search(command)) and _NAMES_UNIX.search(comment):
                venv = m["venv"].replace("\\", "/")
                there = re.escape(f"{venv}/bin/{m['program'].lower()}")
                if re.search(rf"(?<![\w./~-]){there}(?![\w./-])", comment):
                    found.setdefault(venv, b.start_line + i)
    return found


def as_on_unix(line: str, venvs: dict[str, int]) -> tuple[str, int | None]:
    """The line with the programs of those venvs called as on Linux, and the
    README line that says how; None if there is nothing to change."""
    said: int | None = None

    def path(m: re.Match[str]) -> str:
        nonlocal said
        venv, program = m["venv"].replace("\\", "/"), m["program"]
        if venv not in venvs:
            return m[0]
        said = venvs[venv]
        activate = program.lower() == "activate"
        return f"{m['before']}{'source ' * activate}{venv}/bin/{'activate' if activate else program}"

    command, hash_, comment = line.partition(" #")
    return _IN_VENV.sub(path, command) + hash_ + comment, said


# -- what this machine doesn't have -----------------------------------------------

_DOCKER = {"docker", "docker-compose", "podman", "podman-compose", "nvidia-docker", "nerdctl"}

_SECRET_NAME = re.compile(r"(?i)(?:api_?key|token|secret|passw(?:or)?d|credential|_pat|_key)s?$")
_SECRET_FLAG = re.compile(r"(?i)^--?(?!(?:eos|bos|pad|unk|sep)[-_])"  # not a tokenizer's
                          r"(?:[a-z]+[-_])*(?:api[-_]?key|key|token|secret|password)$")
# NAME=value inside a longer word: echo "OPENAI_API_KEY=sk-..." >> .env
_SECRET_PAIR = re.compile(r"(?i)(?<![\w-])([a-z]\w{0,60})\s?=\s?[\"']?([^\s\"']{0,200})")
# curl -H "Authorization: Bearer YOUR_TOKEN"
_SECRET_HEADER = re.compile(
    r"(?i)(?:authorization|(?:[a-z]+-)*(?:api-?key|token)):\s*(?:(?:bearer|token|basic)\s+)?(\S+)$")
# What a README writes where a key goes.
_FAKE = re.compile(
    r"(?i)\.\.\.|…|\*\*\*|^<|x{3,}|(?<![a-z])your|here$|^\[|^\{|你的|您的|替换|填")
# The same for a key or token, but not for a password: PASSWORD=password works on a database of one's own.
_FAKE_KEY = re.compile(
    r"(?i)^\W*$|^my[-_]?(?:api|key|token|secret)"
    r"|^(?:sk|pk|ghp|gho|hf|key|token|api[-_]?key|secret|password|github_pat|nvapi|gsk)[-_]?\w{0,12}$")
_MADE_UP = re.compile(r"(?i)my[-_]?secret")
# Commands that need an account, besides `x login` and `x auth login`.
_LOGINS: dict[str, tuple[str, ...]] = {
    "aws": ("configure", "sso"), "gcloud": ("init", "auth"), "gh": ("auth",), "git": ("push",),
    "npm": ("adduser", "publish"), "yarn": ("publish",), "pnpm": ("publish",), "cargo": ("publish",),
    "poetry": ("publish",), "uv": ("publish",), "twine": ("upload",), "modal": ("setup", "token"),
}

_RUN_A_TOOL = {"uvx", "npx", "pipx", "bunx", "uv", "poetry", "pdm", "pipenv", "hatch", "rye",
               "python", "python3"}
_BUILDS = {"make", "just", "task", "npm", "yarn", "pnpm", "mvn", "gradle", "ansible-playbook", *_RUN_A_TOOL}
# "# Edit config.py and fill in your LLM API key": a step between two
# commands that only the reader can do.
_KEY_STEP = re.compile(
    r"(?i)(?<!\w)(?:(?:add|set|fill in|paste|enter|put|edit|insert|replace)\b|填入|填写|设置).{0,60}"
    r"(?:api[ _-]?keys?|access token|auth token|api token)(?![\w-])")
_NOT_NEEDED = re.compile(r"(?i)\b(?:optional\w*|no|without|if|not)\b|可选")

# Only uses of a GPU. Installing CUDA builds of packages works without one.
_GPU_COMMANDS = {"nvidia-smi", "nvcc", "rocm-smi", "nvidia-ctk"}
_GPU_WORD = re.compile(r"(?i)^--(?:gpus?|multi[-_]gpu|gpu[-_](?:ids?|devices?))(?:=|$)|^--(?:use[-_])?cuda$"
                       r"|^(?:--?(?=[\w-]*device)[\w-]+=)?cuda(?::\d+)?$"
                       r"|-D\w{0,40}CUDA\w{0,20}=(?:on|1|true)\b")

# What a missing install takes nothing from: the image has these (docs/design.md, 5).
_IN_IMAGE = {"apt", "apt-get", "bash", "c++", "cargo", "cc", "corepack", "curl", "g++", "gcc", "git", "go",
             "gofmt", "make", "node", "npm", "npx", "perl", "pip", "pip3", "python", "python3", "rustc",
             "rustup", "sh", "ssh", "sudo", "tar", "unzip", "xz"}

# -- placeholders

_HTML = {"a", "b", "body", "br", "button", "code", "div", "em", "form", "h1", "h2", "h3", "head", "html", "i",
         "img", "input", "li", "link", "meta", "p", "pre", "script", "span", "strong", "style", "svg",
         "table", "title", "ul"}
# Not a tokenizer's "<|end|>".
_QUOTED_ANGLE = re.compile(r"(?<![A-Za-z<])<(?![\s<(&=/!?|])([^<>\n]{1,60})>")
_ASKS = re.compile(r"(?i)your|key|token|secret|password|path|name|url|\bid\b|[_-]")
_YOURS = re.compile(
    r"(?i)(?<![a-z])your(?:[-_.]?[a-z]\w*|$)|(?<![\w.])(?<!--)/?path(?:[/\\](?:to|of)\b|[_-]to[_-])"
    r"|^/some/(?:file|path|folder|dir(?:ectory)?)(?![\w-])"
    r"|^some-(?:[a-z]+-){0,3}(?:server|package|tool|app|project|repo|command|model|plugin|library)$"
    r"|(?<![a-z0-9])x{3,}(?![a-z0-9])|(?<=[a-wyz0-9])x{4,}(?![a-z0-9])"
    r"|^(?:--[\w-]+=)?/abs(?:olute)?[/_-]path/"
    r"|^(?:--[\w-]+=)?/(?:desired|full|absolute|actual|correct|real|any)/(?:path|folder|dir(?:ectory)?)(?![\w-])"
    # "path/to" in Portuguese, Spanish, French and German
    r"|(?<![\w.-])(?:caminho/para|ruta/(?:a|al)|chemin/(?:vers|du|de)|pfad/zu[mr]?)/"
    # 192.168.x.x, python3.x: not "1.2.x", which npm knows
    r"|(?<![\w.])\d{1,3}\.(?:\d{1,3}\.\d{1,3}\.x|\d{1,3}\.x\.x|x\.x\.x)(?![\w.])"
    r"|(?<![\w.-])(?:lib)?(?:python|pip)[@=]{0,2}3\.x{1,2}(?![a-z0-9])"
    r"|(?<![\w.])path\.to\.\w|://(?:user|username):\w+@(?:host|hostname)\b"
    r"|(?<![\w-])(?:user|username|me|root)@(?:host|hostname|server|remote|ip|your)\b"
    r"|(?<![\w-])(?:user|username|owner|org|organization)/(?:repo|repository|project|private-repo)\b"
    # Not `src/user/dataset.py`, but `hf://datasets/owner/dataset`
    r"|(?:(?<![\w./-])|(?<=://datasets/))(?:user|username|owner|org|organization)/(?:dataset|my-\w+)\b(?!\.\w)"
    # "your user", "your name" in Spanish, Portuguese, French, German and Italian
    r"|(?<![a-z])(?:tu|su|seu|votre|ton|dein|ihr|tuo)[-_]?"
    r"(?:usu[a\u00e1]rio|utilisateur|benutzer(?:name)?|utente|(?<=[-_])(?:nombre|nome|nom|name))(?![a-z])"
    r"|github\.com/(?:username|user|owner|author)/|(?<![\w.])@(?:some|scope|username|my-?org)/|你的|您的|替换|填入")
# https://x.dev/USERNAME/, https://x.dev/v/VIDEO_ID, but not https://github.com/NVIDIA/x
_IN_URL = re.compile(r"(?:-[\w-]+=)?https?://[^\s/]+/(?:[^\s?#]*/)?@?"
                     r"(?:USERNAME|CHANNEL|PAGE|SHORTCODE|(?:[A-Z]+_)+ID)(?![\w.-])")
# "git+https://x.dev/demo@v<release-version>": right behind a letter, where "List<String>" is none
_BLANK_IN_URL = re.compile(r"[A-Za-z][\w.-]{0,40}>")
# git clone --branch vX.Y.Z
_VERSION = re.compile(r"(?<![A-Za-z0-9])[vV]?X\.[XY]\.[XZ](?![A-Za-z0-9])")
# The same as a word: v[VERSION], v{version}, {{VERSION}}, VERSION. Only in an address or where a version
# goes, as a tool may have a use for "{version}", and a repo a file called VERSION.
_A_VERSION = (r"(?:(?:latest|new|release|your)[-_ ]?)?(?:version|tag)(?:[-_ ]?(?:number|name|tag))?"
              r"|latest|release")
_VERSION_BLANK = rf"(?:\[(?:{_A_VERSION})\]|(?<![$%{{])\{{{{1,2}}(?:{_A_VERSION})\}}{{1,2}})"
_IN_CAPITALS = r"(?-i:(?:LATEST_|RELEASE_)?VERSION)"
_VERSION_IN_URL = re.compile(
    rf"{_VERSION_BLANK}|(?<=/)v?{_IN_CAPITALS}(?=/)|(?<=/)v{_IN_CAPITALS}(?!\w)"
    rf"|(?-i:(?<=[a-z\d][-_])v?{_IN_CAPITALS}(?=[-_./]|$))", re.I)
# demo==VERSION, demo@v[version]
_VERSION_OF = re.compile(rf"(?<=[\w\]])(?:[=~>]=|@)v?(?:{_VERSION_BLANK}|{_IN_CAPITALS})$", re.I)
_A_BRANCH = re.compile(rf"(?:--branch=)?v?(?:{_VERSION_BLANK}|{_IN_CAPITALS})", re.I)
_CLOSING_TAG = re.compile(r"</([\w-]+)>")
_YOUR_WORDS = re.compile(
    r"(?i)^(?:your|enter) (?:\w+ ){0,3}(?:key|token|secret|password|path|url|name|id|email|username)\b")
# IP="the IP address of the other machine", but not TITLE="The Lord of the Rings"
_IN_WORDS = re.compile(r"^(?:the|your) (?:[\w-]+ ){0,3}(?:address|name|path|key|token|password|url|URL|id|ID)"
                       r" (?:of|for) (?:the|your) [\w-]+(?: [\w-]+){0,4}$")
_DOTS = re.compile(r"(?:^|[\w=:?&-])(?:\.\.\.|…)$"
                   r"|\w{4}(?:\[(?:\.\.\.|…)\]|…)\w*$")  # a key cut short: "age1pq167[...]", "sk-ab12…9f"
# pnpm's and turbo's `--filter web...`
_WITH_WHAT_IT_NEEDS = re.compile(r"(?:--filter(?:-prod)?|-F)=.*\w")
_BRACKETS = re.compile(
    r"(?i)^\[(?:--?[\w-]+|(?:[-\w]{1,40}[-_ ])?(?:options?|args?|arguments?|flags?|commands?|files?|paths?"
    r"|file_name\.\w+)(?:\.\.\.)?)\]")
_BRACKETED = re.compile(r"\[[A-Z]{2,}(?:_[A-Z]+)*\]")  # [RUN_ID]
# {name}, but not the brace expansions {a,b} and {1..5}, nor curl's %{http_code}.
_CURLY = re.compile(r"(?<![$%\w{])\{(?!\w+\.\.\w+\})[A-Za-z_][\w./-]{0,80}\}")
# FILE, MODEL_PATH, SCRIPT.py, IP_ADDRESS:PORT, --data=DIR
_CAPS = re.compile(
    r"(?:^|^--?[\w-]+=)(?:(?:[A-Z0-9]+_){0,5}(?:APIKEY|KEY|SECRET|TOKEN|PASSWORD|FILENAME|FILE|NAME|SCRIPT"
    r"|DIRECTORY|DIR|PATH|USERNAME|URL|IP|ADDRESS|DEVICE)|(?!PCI_BUS_ID$)(?:[A-Z0-9]+_){1,5}ID"
    r"|HOST(?=:))(?=$|[/:]|\.[a-z]{1,5}$)"
    r"|^(?:PATH_TO|MY|YOUR)_[A-Z_]+$")
_IN_CAPS = re.compile(r"[A-Z]{2,}")
# A file in a top folder that Linux doesn't have: /user/tf/example.tf,
# /voices/me.wav. From `app` on: folders that Colab and Docker images do have.
_SOMEWHERE = re.compile(
    r"/(?!(?:bin|boot|dev|etc|home|lib\w*|media|mnt|opt|proc|root|run|s?bin|srv|sys|tmp|usr|var|app|code|content"
    r"|data|kaggle|src|work|workspaces?)/)[A-Za-z][\w-]*/(?:[\w.-]+/)*[\w-]+\.[a-z]\w{0,5}$")
# Commands whose arguments are free text, or that make what they name.
_SAYS = {"echo", "printf"}
_MAKES = {"mkdir", "touch", "startproject", "startapp", "init", "new", "create"}

_STANDARD = {
    "HOME", "PATH", "USER", "LOGNAME", "PWD", "OLDPWD", "SHELL", "HOSTNAME", "LANG", "TERM", "TMPDIR", "UID",
    "EUID", "RANDOM", "SECONDS", "BASH", "BASH_VERSION", "BASH_SOURCE", "OSTYPE", "HOSTTYPE", "MACHTYPE",
    "IFS", "PPID",
    "LINENO", "EDITOR", "VISUAL", "PAGER", "DISPLAY", "SHLVL", "PYTHONPATH", "LD_LIBRARY_PATH",
    "PKG_CONFIG_PATH", "CPATH", "LIBRARY_PATH", "MANPATH", "VIRTUAL_ENV", "CONDA_PREFIX", "GOPATH", "GOROOT",
    "GOBIN", "CARGO_HOME", "RUSTUP_HOME", "NVM_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME",
    "XDG_RUNTIME_DIR", "SUDO_USER", "SSH_AUTH_SOCK", "PYENV_ROOT", "_",
}


def _is_placeholder(w: Word, command: Simple, makes: bool, flag: str,
                    set_here: Collection[str] = ()) -> bool:
    """`set_here`: the variables that the block has set by then."""
    if w.angle:
        return True
    text = w.text
    if makes:
        # `mkdir your-app` works as it is, but nobody has a /path or may make one.
        return text in ("...", "…") or re.match(r"/path/to/", text) is not None
    says = command.name in _SAYS
    markup = _HTML.union(t.lower() for t in _CLOSING_TAG.findall(text))  # "<lvl>{message}</lvl>"
    for inner in _QUOTED_ANGLE.findall(text):
        tag = inner.split()[0].strip("/").lower()
        if tag not in markup and (not says or _ASKS.search(inner)):
            return True
    address, _, rest = text.partition("<")
    if "://" in address and address[-1:].isalpha() and _BLANK_IN_URL.match(rest) and not says and not (
            re.search(r"\s", address)):
        return True
    if " " in text.strip():
        # Prose in quotes: `git commit -m "your message"` works as it is.
        return bool(_YOUR_WORDS.match(text)) and not says
    if _YOURS.search(text) or _VERSION.search(text) or _IN_URL.match(text):
        return True
    if says:
        return False
    if _DOTS.search(text) and command.name != "go" and not _WITH_WHAT_IT_NEEDS.match(
            text if text.startswith("-") else f"{flag}={text}"):
        return True
    if _has_version_blank(w, command, flag, set_here):
        return True
    if w.quoted:
        return False
    if flag == "--pid" and text.isdecimal():
        return True  # whichever process the reader means
    if flag in ("-e", "--env") or command.name in ("export", "unset", "read", "for", "make"):
        return False
    name, eq, value = text.partition("=")
    if (_IN_CAPS.fullmatch(value if eq else text)
            and (name if eq else flag).startswith("--")
            and re.split("[-_]", name if eq else flag)[-1].upper() == (value if eq else text)):
        return True  # --model MODEL
    if _SOMEWHERE.match(text) and not _OUTPUT_FLAG.match(flag):
        return True
    if _BRACKETED.fullmatch(text) and text != command.name:
        return True
    return bool(_BRACKETS.match(text) or _CURLY.search(text) or _CAPS.match(text))


def _has_version_blank(w: Word, command: Simple, flag: str, set_here: Collection[str]) -> bool:
    """Whether the reader is to put a version in: `curl -LO https://x.dev/v[VERSION]/demo.zip`. Not below
    `VERSION=1.2`: there the README has forgotten the `$`, and nobody fills that in."""
    def blank(m: re.Match[str] | None) -> bool:
        return m is not None and not any(
            name in set_here for word in re.findall(r"\w+", m[0]) for name in (word, word[1:]))

    if command.name == "git" and (flag in ("-b", "--branch") or w.text.startswith("--branch=")) and (
            blank(_A_BRANCH.fullmatch(w.text))):
        return True
    # `cargo binstall --pkg-url "https://x.dev/v{version}/x"`: the tool puts it in.
    if w.quoted and command.name not in ("curl", "wget") and "{" in w.text:
        return False
    text = _VARIABLE.sub("$", w.text)  # $PY3_VERSION has its value
    return blank(_VERSION_OF.search(text)) or any(
        map(blank, _VERSION_IN_URL.finditer(text.partition("://")[2])))


def is_blank(text: str) -> bool:
    """Whether a word of a command is one for the reader to fill in."""
    return _is_placeholder(Word(text), Simple(), False, "")


_LOCAL = re.compile(r"(?:^|//|=)(?:localhost|127\.0\.0\.1)(?![\w.])")


# `cd deploy`, `mkdir login`, `grep login x`: a name there, no order.
_ON_FILES = {".", "cat", "cd", "chmod", "cp", "echo", "find", "grep", "head", "less", "ln", "ls", "man",
             "mkdir", "more", "mv", "printf", "pushd", "rg", "rm", "rmdir", "source", "tail", "touch", "tree",
             "wc", "which"}


def _deploys(c: Simple) -> bool:
    """Whether it puts something on somebody's cloud, and not only on this
    machine, or as a trial: `demo deploy --dry-run`."""
    args = c.args()
    if c.name in _ON_FILES or args[:1] != ["deploy"] or (
            args[1:2] in (["init"], ["doctor"], ["status"], ["list"])):
        return False
    return not any(a in ("--help", "--dry-run", "--mock", "--local") or _LOCAL.search(a) for a in args)


def _no_host(args: list[str]) -> bool:
    """`curl -X POST /api/users`: the reader is to put the address in front."""
    urls = [a for flag, a in zip(["", *args], args, strict=False)
            if not a.startswith("-") and (not flag.startswith("-") or flag in ("-X", "-s", "-i", "-v", "-L"))]
    urls = [a for a in urls if not a.isupper()]
    return len(urls) == 1 and re.match(r"/\w", urls[0]) is not None


_EDITORS = {"nano", "pico", "vi", "vim", "nvim", "emacs", "micro", "gedit", "kate", "code", "subl", "mate",
            "notepad", "notepad.exe"}


def _opens_editor(c: Simple) -> bool:
    """`nano .env`, `code .`, `$EDITOR config.py`, which a reader works in and
    closes. Not with an option: `code --install-extension x`, `vim -es`."""
    args = c.args()
    if c.name == "crontab":
        return args[:1] == ["-e"]
    return ((c.name in _EDITORS or re.fullmatch(r"\$\{?(?:EDITOR|VISUAL)\b.*", c.name) is not None)
            and not any(re.match(r"-(?!nw$|w$)|\+(?!\d*$)", a) for a in args) and not c.reads and not c.piped)


# -- files the reader writes

_FILE_NAME = re.compile(r"[\w./-]+")
_BARE = re.compile(r"\w[\w.-]*")
_SCRIPTS = {"py", "js", "mjs", "ts", "sh", "rb"}
_CONFIGS = {"yaml", "yml", "json", "toml", "ini", "cfg", "conf", "env"}
_BROUGHT = {"pdf", "docx", "pptx", "xlsx", "mp3", "mp4", "wav", "png", "jpg", "jpeg", "gif", "webp", "mov",
            "mkv", "csv"}
_EXTENSIONS = _SCRIPTS | _CONFIGS | _BROUGHT | {"jsonl", "txt", "ipynb", "html", "xml", "sql", "md", "zip"}
_RUNS_A_FILE = {"python", "python3", "py", "node", "bash", "sh", "ruby", "deno", "bun", "tsx", "ts-node",
                "ipython", "pytest", "streamlit", "chainlit", "gradio", "manim", "locust"}
# What a tool may be given to work on, besides those.
_DATA = _BROUGHT | _CONFIGS | {
    "adoc", "apk", "avi", "bin", "db", "dcm", "epub", "feature", "flac", "htm", "html", "in", "ipynb",
    "jsonl", "log", "m4a", "md", "ogg", "parquet", "plan", "pickle", "pkl", "ppt", "py", "rss", "rst",
    "rtf", "sql", "sqlite", "srt", "svg", "tex", "tf", "tif", "tiff", "tsv", "txt", "webm", "xls", "xml",
    "zip"}
# `demo -i input.v`, whatever kind of file the tool is for
_ANY_INPUT = re.compile(r"input\.[a-z][a-z0-9]{0,7}")
# Not tools that work on a file of the reader's: they copy, show, edit or
# unpack one, which is often the repo's, or install from it.
_PLAIN = {
    ".", "apt", "apt-get", "awk", "brew", "bun", "bunx", "bzip2", "cat", "cd", "chmod", "chown", "code",
    "conda", "cp", "curl", "cut", "diff", "docker", "echo", "emacs", "export", "find", "gh", "git", "grep",
    "gunzip", "gzip", "head", "jq", "less", "ln", "ls", "make", "mamba", "md5sum", "micromamba", "mkdir",
    "more", "mv", "nano", "npm", "npx", "open", "perl", "pip", "pip3", "pipenv", "pipx", "pixi", "pnpm",
    "poetry", "printf", "rm", "rsync", "scp", "sed", "sha256sum", "sort", "source", "ssh", "tail", "tar",
    "tee", "test", "touch", "tree", "unzip", "uv", "uvx", "vi", "vim", "wc", "wget", "xdg-open", "yarn",
    "zip"}
_CONFIG_FLAGS = {"-c", "--config", "--config-file", "--config_file", "--file", "-f", "--env-file"}
_RUNNERS = {"uv", "poetry", "pipenv", "pdm", "hatch", "rye", "pixi"}
_APPS = {"uvicorn", "gunicorn", "hypercorn", "daphne", "granian"}
_APP = re.compile(r"^([A-Za-z_][\w.]*):[A-Za-z_]\w*(?:\(\))?$")
_OUTPUT_FLAG = re.compile(
    r"(?i)^(?:-o|--?(?=[\w-]*(?:out|write|save|export|dest|log|download[-_]archive))[\w-]+"
    r"|--(?:json|html|csv|xml|report))$")
# A name that stands for "the one you have".
_BRING = re.compile(
    r"(?i)^(?:my|your|input|in|file|document|doc|audio|video|image|photo|picture|recording|speech|song|movie|report"
    r"|book|paper|resume|invoice|manual)(?:[-_ ]?\w*)?$")
_MINE = re.compile(r"(?i)^(?:my|your)[-_]?\w+$")
# Commands that only show a file, and names of one that the reader brings.
_SHOWS = {"cat", "head", "tail", "less", "more", "wc", "ls"}
_INPUT = re.compile(r"(?i)^(?:my|your|input)(?![a-z])")
_WRITE_IT = re.compile(
    r"(?i)\b(?:creat(?:e|ing)|sav(?:e|ed|ing)|writ(?:e|ing)|past(?:e|ing)|put|named|called|following|contents?)\b")
# After one of these a name is that of a file it writes: `demo export a.json`.
_WRITES = _MAKES | {"export", "screenshot", "backup", "dump"}
# After one of these the folder may hold files the README didn't mention.
_GENERATES = {"init", "new", "create", "startproject", "startapp", "generate", "scaffold", "quickstart",
              "download", "setup", "bootstrap"}
_UNPACKS = {"tar", "unzip", "cookiecutter", "copier", "7z", "gunzip"}


_NODE = {"npm", "yarn", "pnpm", "bun"}
# Python's `import demo`, `from demo import x`, JavaScript's `from "demo"`, `require("demo")`.
_IMPORTS = re.compile(r"^[ \t]*(?:from|import)[ \t]+(\w[\w.]*)"
                      r"|\b(?:from|import|require)\b[ (]*[\"']([^\"'\n]+)[\"']", re.MULTILINE)


# What starts something else: `python main.py` after installing a node for ComfyUI is ComfyUI's own.
_ADDS_TO = re.compile(r"\b(?:plug-?ins?|extensions?|add-?ons?|custom[ _]nodes?)\b", re.IGNORECASE)
# A folder that isn't named: "Each folder is an example", "go to the folder of a chapter".
_SOME_FOLDER = re.compile(r"\b(?:each|every|its|their) (?:[\w-]+ ){0,2}(?:sub)?(?:folder|directory)\b"
                          r"|\b(?:folder|directory) of (?:an?|the|each|every|your)\b", re.IGNORECASE)
_FOLDER = re.compile(r"\w[\w.-]*(?:/[\w.-]+)*")
# Written as one: `demo`, demo/, the demo folder.
_AS_FOLDER = re.compile(r"(\w[\w.-]*)(?:`|/(?![\w.])| (?:folder|directory|subfolder|subdirectory)\b)")


def _plain_name(name: str) -> str:
    return re.sub(r"[-_.]+", "", name).lower()  # `mytool` is what my-tool installs


# `cd my-app`, `cd ~/code/your-project`
_MY_FOLDER = re.compile(r"(?:~/|\./)?(?:[\w.-]+/)*(?:my|your)[-_][\w.-]+/?")
_CD = re.compile(r"""(\s*cd\s+)("[^"]*"|'[^']*'|<[^<>]*>[^\s;&|]*|[^\s;&|#]+)""")
READERS_FOLDER = "~/my-project"
"""Where unrot has the reader's own project: ShellSession.enter_project."""
_NEW_FOLDER = re.compile(r"(?:^|[\s/@])(?:new|create(?:-[\w-]+)?(?:@\S+)?|startproject|scaffold|cookiecutter"
                         r"|copier|degit|unzip|tar)(?=\s|$)")
_STARTS = {"init", "new", "create", "setup", "bootstrap", "scaffold", "quickstart", "onboard", "startproject"}


def _starts_a_project(c: Simple, own: Collection[str]) -> bool:
    """Whether a command makes something in the folder it runs in and needs nothing there:
    `git init`, `python -m venv .venv`, `uv add x`, `demo init`. `own`: the project's names."""
    words = [w.text for w in c.words]
    if words[:2] in (["uv", "run"], ["poetry", "run"], ["python", "-m"], ["python3", "-m"]):
        words = words[2:]
    elif words[:1] in (["uvx"], ["npx"]):
        words = words[3:] if words[1:2] == ["--from"] else words[1:]
        words = words[1:] if words[:1] == ["-y"] else words
    if not words:
        return False
    name, args = words[0], words[1:]
    if name in ("venv", "virtualenv") or [name, *args[:1]] in (["git", "clone"], ["uv", "venv"]):
        return True
    if name in ("pip", "pip3", "uv", "poetry", "pdm", "npm", "pnpm", "yarn", "bun"):
        args = args[1:] if [name, *args[:1]] == ["uv", "pip"] else args
        what = [a for a in args[1:] if not a.startswith("-")]
        return args[:1] in (["install"], ["add"]) and bool(what) and not {"-r", "-e", "-c", "--editable"} & {
            *args} and all(re.match(r"(?:@[\w.-]+/)?[A-Za-z][\w-]*(?![\w-]*/)", a) for a in what) or (
            args[:1] in (["init"], ["create"], ["new"]))
    if name == "git" or name not in _PLAIN | _RUNS_A_FILE:
        return args[:1] == ["init"] or name != "git" and bool(args) and (
            args[0] in _STARTS or args[0] == "install" and _plain_name(name) in own)
    return False


def _makes_nothing(c: Simple) -> bool:
    """Whether a command makes no file but those that it names: it shows
    something, or installs a package."""
    args = c.args()
    return (c.name in _SHOWS | {"", ".", "cd", "cp", "echo", "export", "mkdir", "mv", "source", "touch",
                                "which"}
            or any(a in ("install", "add", "sync", "ci", "i", "venv") for a in args[:2])
            or bool(args) and all(a in ("--help", "--version", "-h", "-V") for a in args))


def _stands_for_yours(name: str) -> bool:
    stem, ext = posixpath.splitext(name)[0], _extension(name)
    if ext in _BROUGHT and _BRING.match(stem):
        return True
    return ext in _SCRIPTS | _CONFIGS | _BROUGHT and bool(_MINE.match(stem))


def _extension(name: str) -> str:
    base = posixpath.basename(name)
    return base.rsplit(".", 1)[1].lower() if "." in base else ""


class Rules:
    """The rules for one README. Call `check` on its blocks in order: what
    earlier blocks set, write and download decides about later ones."""

    def __init__(self, blocks: list[Block], markdown: str, exists: Exists | None = None,
                 in_repo: bool = True, own: Collection[str] = (), has_go: Exists | None = None,
                 sets_up_repo: Callable[[str], bool] | None = None) -> None:
        """`in_repo`: the README has its reader work in a copy of the repo. `own`:
        what the repo's package is called. `has_go`: whether a folder of the repo
        may hold a Go program. `sets_up_repo`: verdict.sets_up_repo, which this
        module can't import, or None if the repo publishes a package: its README may
        well go on to a script of the reader's own."""
        self._exists = exists
        self._has_go = has_go
        self._in_repo = in_repo
        self._own = {_plain_name(name) for name in own}
        self._own_words = [f"-{re.sub(r'[-_.]+', '-', name).lower()}-" for name in own if name]
        self._sets_up_repo = sets_up_repo
        self._set_up = False
        """Whether a command so far set up the repo itself, as in an app's README."""
        self._may_make = False
        """Whether a command ran that may have written any file."""
        self._set_at: dict[str, int] = {}
        for b in blocks:
            for j, line in enumerate(split_lines(b.text)):
                for name in _sets(line):
                    self._set_at.setdefault(name, b.start_line + j)
        self._sourced = False
        self._known: set[str] = set()
        """File names an earlier command wrote or used without trouble."""
        self._yours: set[str] = set()
        self._made: set[str] = set()
        """`/some/file` and the like that a command made."""
        self._unmade: set[str] = set()
        """What a command that didn't run would have written."""
        # What makes a missing file less surprising: the README cloned a
        # repo, or went to a folder (or made one) we can't look into.
        self._cloned: set[str] = set()
        self._copies: set[str] = set()
        self._elsewhere = False
        self._folder = ""
        self._changes: list[tuple[set[str], set[str], bool]] = []
        """What `ran` added to a set (True) or took out, to undo it."""
        self._asked = self._asked_for(blocks, markdown)
        self._shown = ShownFiles(blocks, markdown.replace("\r\n", "\n"))
        in_blocks = {i for b in blocks for i in range(b.start_line, b.end_line + 1)}
        self._text = [line for i, line in enumerate(split_lines(markdown.replace("\r\n", "\n")), 1)
                      if i not in in_blocks]
        self._wrote: set[str] = set()
        self._env_lines: set[int] = set()  # of what is in the `.env` by now
        self._went = False  # to another folder, in this block
        self._set_here: set[str] = set()  # variables, in this block
        self.files: dict[str, ShownFile] = {}
        """What the block that `check` looked at last needs written first."""
        self.readers_folder: tuple[int, str, str] | None = None
        """The first `cd` of that block to a project of the reader's that can as well be a
        new one: its 0-based script line, what it says, and with READERS_FOLDER instead."""
        self._blocks = blocks
        self._names: dict[str, int] | None = None
        self._checked: set[str] = set()
        self.misspelt: set[str] = set()
        """Missing files whose names are one typo away from those of files that are there."""
        self._makes_one = False  # a command that made a folder, by whatever name

    @staticmethod
    def _asked_for(blocks: list[Block], markdown: str) -> dict[str, int]:
        """File names the README tells the reader to write, with the line
        that says so: "create a file `main.py`", or a non-shell block titled
        or introduced with the name."""
        found: dict[str, int] = {}

        def add(text: str, at: int) -> None:
            for token in _FILE_NAME.findall(text):
                name = posixpath.basename(token.rstrip("."))
                if _extension(name) in _EXTENSIONS:
                    found.setdefault(name, at)

        inside: set[int] = set()
        for b in blocks:
            inside.update(range(b.start_line - 1, b.end_line + 2))
            if b.indented or language(b.info) in SHELL_LANGS | {""}:
                continue
            add(b.info, b.start_line)
            first = split_lines(b.text)[0].strip()
            if first.startswith(("#", "//", "<!--", "/*")) and len(first) < 80:
                add(first, b.start_line)
            prose = b.prose_before or ""
            if len(prose) <= 200 and (_WRITE_IT.search(prose) or prose.rstrip().endswith(":")):
                add(prose, b.start_line)
        for i, line in enumerate(split_lines(markdown.replace("\r\n", "\n")), 1):
            if i not in inside and re.search(r"(?i)\b(?:creat|sav|writ|past)(?:e|ing|ed)\b", line):
                add(line[:2000], i)
        return found

    # -- one command ----------------------------------------------------------

    def missing(self, commands: list[Simple], line: int) -> str | None:
        """What this machine lacks for a command line that ends at README line
        `line`; if nothing, its commands are remembered as run. One at a time:
        `cd x && python y.py` finds y.py in x."""
        before = self._sourced, self._elsewhere, self._folder
        yours = self._yours
        self._changes = []
        for c, after in zip(commands, [*commands[1:], None], strict=False):
            if reason := self._missing(c, line, after if c.piped else None):
                self._sourced, self._elsewhere, self._folder = before
                for group, names, added in reversed(self._changes):
                    (group.difference_update if added else group.update)(names)
                self._yours = yours
                return reason
            if not c.words or c.name == "export":
                self._set_here.update(name for name, _ in c.assigns)
            self._moved(c)
            self._left(c)
        if any(c.subshell for c in commands):
            self._sourced, self._elsewhere, self._folder = before
            for c in commands:
                if not c.subshell:
                    self._moved(c)
                self._elsewhere |= self._makes_files(c)
        return None

    def _change(self, group: set[str], names: set[str], add: bool) -> None:
        names = names - group if add else names & group
        (group.update if add else group.difference_update)(names)
        self._changes.append((group, names, add))

    def _missing(self, c: Simple, line: int, into: Simple | None = None) -> str | None:
        """`into`: the command that its output goes to."""
        if c.name in _DOCKER:
            return DOCKER
        if _opens_editor(c) and _plain_name(c.name) not in self._own:
            return EDITOR
        if self._secret(c, line):
            return SECRET
        makes = any(w in _MAKES for w in [c.name, *c.args()[:2]])
        flag = ""
        for w in [*(w for _, w in c.assigns), *c.words]:
            if w.text.rstrip("/") not in self._made and _is_placeholder(w, c, makes, flag, self._set_here):
                return PLACEHOLDER
            flag = w.text
        if any(re.match(r"/path/(?:to|of)/", path) for path in c.writes):
            return PLACEHOLDER
        if any(_IN_WORDS.match(w.text) for _, w in c.assigns) or c.name == "curl" and _no_host(c.args()):
            return PLACEHOLDER
        own = {name for name, _ in c.assigns}
        for w in [*(w for _, w in c.assigns), *c.words]:
            if any(self._unset(v, line) and v not in own for v in w.variables):
                return PLACEHOLDER
        # `uv sync --extra cuda`: a build of a package, which needs no GPU.
        installs = any(a in ("install", "sync", "add") for a in c.args()[:2])
        if c.name in _GPU_COMMANDS or any(
                _GPU_WORD.search(w.text) and not (installs and w.text == "cuda") for w in c.words) or any(
                _GPU_WORD.search(w.text) or (name == "CUDA_VISIBLE_DEVICES" and w.text not in ("", "-1"))
                for name, w in c.assigns):
            return GPU
        if c.name not in _BUILDS and _deploys(c):
            return SECRET
        if any(self._is_yours(name, line) and not self._write(name, line) for name in _files(c)) or any(
                self._not_there(name) and not self._write(name, line) for name in self._inputs(c, into)):
            return YOUR_FILE
        self._go_program(c, line)
        return YOUR_FILE if self._needs_unmade(c) else None

    def _go_program(self, c: Simple, line: int) -> None:
        """Have the program that the README shows written for `go run main.go`,
        or for `go run .` if the README isn't about working in the repo, and
        that has no program of its own there."""
        args = c.args()
        target = next((a for a in args[1:] if not a.startswith("-")), "")
        if c.name != "go" or args[:1] != ["run"] or self._in_repo and target == ".":
            return
        if target == "." and (self._has_go is None or self._has_go(self._folder)):
            return
        name = "main.go" if target == "." else target.removeprefix("./")
        if not name.endswith(".go"):
            return
        shown = self._shown.file(name, line)
        if shown is None or not re.search(r"^package main\b", shown.text, re.MULTILINE):
            return
        if self._is_there(name) and (self._in_repo or shown.guessed or not shown.made):
            return  # the repo's own
        self._write(name, line)

    def _write(self, path: str, line: int) -> bool:
        """Whether the README shows that file, so that unrot can write it
        where the block starts."""
        name = path.removeprefix("./")
        if self._give_env(line, name) or name in self._wrote and name.startswith(".env"):
            return True
        if "/" in name or self._went or (shown := self._shown.file(name, line)) is None:
            return False
        beside = [f for f in self._shown.beside(line) if f is None or f.name != name]
        if None in beside:  # it may read one that has a key to fill in
            shown = replace(shown, guessed=True)
        for f in [*beside, shown]:
            if f is not None and (f is shown or not self._is_there(f.name)):
                self.files[f.name] = f
                self._wrote.add(f.name)
        return True

    def _give(self, commands: list[Simple], line: int) -> None:
        """What the README had its reader make for a tool that finds it by
        itself: `demo.yml`, then `demo generate`. Any program may read a `.env`."""
        if any(c.name in _SHOWS or c.name != "git" and not _makes_nothing(c)
               or c.name in (".", "source") and _extension("".join(c.args()[:1])) == "env" for c in commands):
            self._give_env(line)
        if self._went or self._cloned or not any(
                _installed_tool([w.text for w in c.words if w.text != "generate"]) for c in commands):
            return
        for f in self._shown.made_before(line):
            if f.name not in self.files and f.name not in self._wrote and not self._is_there(f.name):
                self.files[f.name] = f
                self._wrote.add(f.name)

    def _give_env(self, line: int, name: str | None = None) -> bool:
        """Whether there is something for the `.env` that isn't in it yet."""
        if self._went:
            return False
        given = [f for f in self._shown.env(line) if f.line not in self._env_lines and name in (None, f.name)]
        for f in given:
            self.files[f"{f.name}:{f.line}"] = f
            self._env_lines.add(f.line)
            self._wrote.add(f.name)
        return bool(given)

    def _unset(self, name: str, line: int) -> bool:
        return not (self._sourced or name in _STANDARD or name.startswith(("XDG_", "BASH_", "LC_"))
                    or self._set_at.get(name, line + 1) <= line)

    def _secret(self, c: Simple, line: int) -> bool:
        args = c.args()
        if c.name in _RUN_A_TOOL:  # `uvx tool login`, `uv run tool deploy`
            words = list(c.words)
            verbs = ("tool", "run") if c.name == "uv" else ("run", "exec")
            del words[0]
            while words and (words[0].text in verbs or words[0].text.startswith("-")):
                del words[0]
            inner = Simple(words=words)
            if inner.words and inner.name not in _RUN_A_TOOL and (
                    _deploys(inner) or self._secret(inner, line)):
                return True
        if args and args[0] in _LOGINS.get(c.name, ()):
            return "--dry-run" not in args and "--help" not in args
        login = args[1:2] if args[:1] in (["auth"], ["account"], ["user"], ["cloud"]) else args[:1]
        if login == ["login"] and c.name not in _ON_FILES:
            return "--help" not in args
        # `demo serve --token mysecret`: the reader makes it up, for a server of their own.
        own = bool(c.words) and c.name != "export" and not any(
            "://" in a and not _LOCAL.search(a) for a in args)

        def fake(name: str, value: str) -> bool:
            return _is_fake(name, value) and not (own and _MADE_UP.fullmatch(value))

        if any(_SECRET_NAME.search(name) and fake(name, w.text) for name, w in c.assigns):
            return True
        flag = ""
        for w in c.words:
            key, eq, value = w.text.partition("=")
            # `--api-key ""` says there is none, as for a server of one's own.
            if _SECRET_FLAG.match(flag) and w.text and fake(flag, w.text):
                return True
            if eq and _SECRET_FLAG.match(key) and (value or not w.quoted) and fake(key, value):
                return True
            if w.quoted and (m := _SECRET_HEADER.match(w.text)) and fake("token", m[1]):
                return True
            if w.quoted and any(_SECRET_NAME.search(k) and fake(k, v)
                                for k, v in _SECRET_PAIR.findall(w.text)):
                return True
            if any(_SECRET_NAME.search(v) and self._unset(v, line) for v in w.variables):
                return True
            flag = w.text
        return False

    def _inputs(self, c: Simple, into: Simple | None) -> Iterator[str]:
        yield from _inputs(c)
        # `cat x.html | demo` is `demo < x.html`, for the project's own tool. A script
        # that ran before it may be what makes the file.
        if c.name == "cat" and into is not None and not self._may_make:
            tool = _installed_tool([w.text for w in into.words])
            if tool and _plain_name(tool[0]) in self._own:
                yield from (a for a in c.args() if _extension(a) in _DATA and _BARE.fullmatch(a))

    def _is_yours(self, path: str, line: int) -> bool:
        name = posixpath.basename(path)
        if name in self._yours or name in self._wrote:
            return True
        if name in self._known:
            return False
        if self._is_there(path):
            if self._in_repo or _extension(name) not in _SCRIPTS:
                return False
            # "Create a `main.py`", in a README that only installs the
            # package: not the one that the repo happens to have.
            shown = self._shown.file(name, line)
            return (shown is not None and shown.made and not shown.guessed
                    and "/" not in path.removeprefix("./"))
        asked = self._asked.get(name, line + 1) <= line
        misspelt = self._is_misspelt(name)
        # Without the README saying so, only a bare name: a missing
        # `tools/demo.py` is more likely a file the repo has moved. In a
        # cloned repo or a generated folder, only a name like my_script.py.
        bare = "/" not in path.removeprefix("./")
        if _stands_for_yours(name):
            guess = bare and (self._exists is not None or not self._elsewhere)
        else:
            guess = bare and self._exists is not None and not self._elsewhere and not self._cloned and not (
                self._set_up and _extension(name) in _SCRIPTS and not self._shows_theirs(name, line)
                and not self._text_explains(name) and not self._in_a_named_folder(name))
        if asked or guess and not misspelt:
            self._yours.add(name)
            return True
        return False

    def _shows_theirs(self, name: str, line: int) -> bool:
        """Whether a script of that name may be the reader's own although the README
        set up the repo: it shows code to put in one, or how to use the project's
        package, as a library's README does after installing it from source."""
        if self._shown.file(name, line) is not None or self._shown.says_yours(line):
            return True
        code = list(self._shown.code_above(name, line))
        return bool(code) and (any(self._imports_own(b.text) for b in code)
                               or self._shown.shares_part(code[-1], line))

    def _text_explains(self, name: str) -> bool:
        """Whether the README's text may say where a script comes from: it names it ("Copy
        `bot.example.py` to `bot.py`", "where `demo.py` is:"), speaks of some folder to go
        to, or the project is only an addition to the program that is started."""
        named = re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w-])")
        return any(p.search(line[:2000]) for line in self._text for p in (named, _SOME_FOLDER, _ADDS_TO))

    def _in_a_named_folder(self, name: str) -> bool:
        """Whether the README's text names a folder of the repo that has this file: "In the
        `backend` folder, run:" tells the reader where to go, if not in a command. The
        project's own name is in every README, so that has to look like a folder."""
        text = "\n".join(line[:2000] for line in self._text)
        words = {w.rstrip(".") for w in _FOLDER.findall(text)}
        words |= {w.lower() for w in words}
        words = {w for w in words if _plain_name(w) not in self._own} | {*_AS_FOLDER.findall(text)}
        # Also of a bigger repo that the README's own folder is in, three folders up at most.
        return any(self._is_there(f"{up}{w}/{name}") for w in words
                   for up in ("", "../", "../../", "../../../"))

    def _imports_own(self, code: str) -> bool:
        for m in _IMPORTS.finditer(code):
            module = (m[1] or m[2]).removeprefix("@").rstrip("/")
            top = module.partition(".")[0]
            if any(f"-{word}-" in own for own in self._own_words
                   for word in re.sub(r"[_.]+", "-", module.lower()).split("/") if word.strip("-")):
                return True
            if any(self._is_there(f"{folder}{top}{end}") for folder in ("", "src/", "lib/")
                   for end in ("", ".py") if top):
                return True
        return False

    def _is_there(self, path: str) -> bool:
        """Whether the repo has it, seen from its root or the current folder."""
        return self._exists is not None and (
            self._exists(path) or self._exists(posixpath.join(self._folder, path)))

    def _not_there(self, name: str) -> bool:
        """Whether nothing in the README or the repo brings a file that a
        tool is given."""
        if name in self._yours:
            return True
        if name in self._known or self._is_there(name) or self._is_misspelt(name):
            return False
        if self._cloned or self._elsewhere:
            return False
        self._yours.add(name)
        return True

    def _is_misspelt(self, name: str) -> bool:
        """Whether the repo has, or a command above wrote or read, a file whose name is one typo
        away: `pipelnie.yaml` for `pipeline.yaml`. That is the README's mistake, unless it has its
        reader write that file."""
        if name not in self._asked and name not in self._checked and (
                len(name) <= _LONG_NAME and len(self._checked) < _MOST_NAMES):
            self._checked.add(name)
            if any(other in self._known or self._is_there(other) for other in _typos(name)):
                self.misspelt.add(name)
        return name in self.misspelt

    def _needs_unmade(self, c: Simple) -> bool:
        """Whether a command reads what only a command that didn't run makes."""
        flag = ""
        for a in [*c.args(), *c.reads]:
            if posixpath.basename(a) in self._unmade and not _OUTPUT_FLAG.match(flag) and c.name != "rm":
                return not self._is_there(a)
            flag = a
        return False

    def ran(self, commands: list[Simple], stopped: bool = False) -> None:
        """Remember what a command leaves behind, whether unrot runs it or
        the reader would."""
        for c in commands:
            if not c.subshell:
                self._moved(c)
            self._left(c, stopped)

    def _moved(self, c: Simple) -> None:
        """What a command changes in the shell: its variables and folder."""
        args = c.args()
        # A virtualenv's `activate` sets nothing the README could mean.
        if c.name in ("source", ".", "eval") and posixpath.basename("".join(args[:1])) != "activate" or (
                c.name == "set" and args[:1] == ["-a"]):
            self._sourced = True
        self._went |= c.name in ("cd", "pushd")
        if c.name == "cd" and args and args[0].rstrip("/") not in self._cloned | self._copies:
            folder = posixpath.normpath(posixpath.join(self._folder, args[0]))
            if self._exists is not None and len(folder) <= 4096 and self._exists(folder):
                self._folder = folder
            else:
                self._elsewhere = True

    @staticmethod
    def _makes_files(c: Simple) -> bool:
        """Whether there may now be files the README doesn't name."""
        args = c.args()
        return not (c.name == "git" and "clone" in args) and (
            c.name in _UNPACKS or any(a in _GENERATES for a in [c.name, *args[:3]]))

    def _sets_up(self, c: Simple) -> bool:
        """Whether a command installs what the repo in this folder needs, if that is an app."""
        if self._sets_up_repo is None:
            return False
        if c.name in _NODE:
            named = [a for a in c.args() if not a.startswith("-")]
            return named in ([], ["install"], ["i"], ["ci"]) and self._is_there("package.json")
        return self._sets_up_repo(" ".join(w.text for w in c.words))

    def _left(self, c: Simple, stopped: bool = False) -> None:
        """The files a command makes and uses."""
        args = c.args()
        self._may_make |= not _makes_nothing(c)
        self._set_up |= not stopped and self._sets_up(c)
        if c.name == "git" and "clone" in args:
            names = {posixpath.basename(a.rstrip("/")).removesuffix(".git") for a in args}
            # Of the project itself, there is no need to guess what is in it.
            own = any(f"/{COPY}/" in a for a in args)
            self._change(self._copies if own else self._cloned, names, add=True)
        elif self._makes_files(c):
            self._elsewhere = True
            if not stopped:
                self._yours = set()  # it may make them
        written = list(c.writes)
        for i, a in enumerate(args):
            flag, eq, value = a.partition("=")
            if _OUTPUT_FLAG.match(flag):
                written += [value] if eq else args[i + 1:i + 2]
        made = {name for w in written if _is_data(name := posixpath.basename(w))}
        if stopped:
            self._change(self._unmade, made - self._known, add=True)
            return
        self._change(self._unmade, made, add=False)
        paths = [*(args if c.name in ("mkdir", "touch") else ()), *c.writes]
        self._change(self._made, {p.rstrip("/") for p in paths if p.startswith("/some/")}, add=True)
        if c.name in _SHOWS:  # `cat input.html | tool` may well have failed
            args = [a for a in args if self._is_there(a) or not _INPUT.match(posixpath.basename(a))]
        names = {posixpath.basename(text) for text in [*args, *written]} - self._yours
        self._change(self._known, {n for n in names if _extension(n) in _EXTENSIONS or _is_data(n)}, add=True)

    # -- one block --------------------------------------------------------------

    def _named(self, name: str) -> int | None:
        """The README line of a block that names a folder other than to go there, and so may make it."""
        if self._names is None:
            self._names = {word: b.start_line + i for b in reversed(self._blocks)
                           for i, line in reversed([*enumerate(split_lines(b.text))])
                           for word in map(
                               _plain_name, re.findall(r"[\w.-]+", re.sub(r"\bcd \S+", "", line)))}
        return self._names.get(_plain_name(name))

    def _to_readers_folder(self, line: str, at: int, commands: list[Simple],
                           then: list[Simple]) -> re.Match[str] | None:
        """`cd your-project`, if what comes next starts something there (`demo init`), so that an
        empty folder will do. `at`: its README line; `then`: the commands of the next line."""
        c = commands[0]
        m = _CD.match(line)
        if m is None or c.name != "cd" or c.subshell or len(c.words) != 2 or c.assigns:
            return None
        word, after = c.words[1], [*commands[1:], *then][:1]
        name = posixpath.basename(word.text.rstrip("/"))
        if _plain_name(name) in self._own or not after or not _starts_a_project(after[0], self._own):
            return None
        named = self._named(name)
        if self._is_there(word.text) or not (
                named is None and _MY_FOLDER.fullmatch(word.text) and not self._makes_one
                or _is_placeholder(word, c, False, "") and (  # nothing makes /path/to/project
                    named is None or named > at or word.text.startswith("/"))):
            return None
        return m

    def check(self, script: str, line_map: tuple[int, ...], forced: bool = False) -> tuple[int, str] | None:
        """The 0-based script line of the first command that needs something
        this machine doesn't have, and what; None if all can run. A `forced`
        script runs to its end whatever is found."""
        lines = split_lines(script)
        stop: tuple[int, str] | None = None
        needs_key = copied = False
        self._went, self.files, self.readers_folder = False, {}, None
        self._set_here = set()
        needs: int | None = None  # the line that what the folder is for ends at
        spans = list(_spans(lines))
        for n, (first, last) in enumerate(spans):
            if last == first:
                text = lines[first][:300]
                if _KEY_STEP.search(text) and not _NOT_NEEDED.search(text):
                    needs_key, copied = True, False
                continue
            commands, _ = simple_commands("\n".join(lines[first:last]))
            if stop is None and self.readers_folder is None and commands and commands[0].name == "cd":
                after = n + 1
                while after < len(spans) and spans[after][0] == spans[after][1]:  # comments
                    after += 1
                then = spans[after] if after < len(spans) else (0, 0)
                if m := self._to_readers_folder(lines[first], line_map[first], commands,
                                                simple_commands("\n".join(lines[slice(*then)]))[0]):
                    self.readers_folder = first, m[2], f"{m[1]}{READERS_FOLDER}{lines[first][m.end():]}"
                    needs = first if len(commands) > 1 else then[0]
                    commands[0].words[1] = Word(READERS_FOLDER)
            self._makes_one |= any(_NEW_FOLDER.search(" ".join(w.text for w in c.words)) for c in commands)
            # Under "# Add your API keys", `cp .env.example .env` is the step
            # itself; it and the installs after it need no key yet.
            copies = needs_key and _copies_env(commands)
            copied |= copies
            installs = copied and len(commands) == 1 and is_installer(lines[first])
            if stop is None and needs_key and not (copies or installs):
                stop = first, SECRET
            if stop is None:
                # The last line, as the command may set a variable on the way.
                reason = self.missing(commands, line_map[last - 1])
                if reason is None:
                    self._give(commands, line_map[last - 1])
                    continue
                stop = first, reason
            self.ran(commands, stopped=not forced)
        if self.readers_folder is not None and stop is not None and needs is not None and stop[0] <= needs:
            at, self.readers_folder = self.readers_folder[0], None
            return at, PLACEHOLDER
        return stop


_LONG_NAME, _MOST_NAMES = 40, 50  # to look for the 2,000 others of a long one takes 70 ms


def _typos(name: str) -> Iterator[str]:
    """The names that are one letter away from a file's, or have two swapped. Not `run2.csv` for
    `run1.csv`, nor `team-b.csv` for `team-a.csv`."""
    if len(name.partition(".")[0]) < 5:
        stem, _, ending = name.partition(".")
        yield from (f"{stem}.{other}" for other in {"yml": ["yaml"], "yaml": ["yml"]}.get(ending, ()))
        return
    for i in range(len(name) + 1):
        head, tail = name[:i], name[i:]
        if len(tail) > 1 and tail[0] != tail[1] and not tail[:2].isdigit():
            yield f"{head}{tail[1]}{tail[0]}{tail[2:]}"
        yield from (f"{head}{letter}{tail}" for letter in _LETTERS)
        if tail and not tail[0].isdigit():
            yield f"{head}{tail[1:]}"
            if head[-1:].isalnum() or tail[1:2].isalnum():
                yield from (f"{head}{letter}{tail[1:]}" for letter in _LETTERS if letter != tail[0])


_LETTERS = "abcdefghijklmnopqrstuvwxyz-_"


def _copies_env(commands: list[Simple]) -> bool:
    """`cp .env.example .env`."""
    return all(c.name in ("cp", "mv") and posixpath.basename("".join(c.args()[-1:])) == ".env"
               for c in commands)


def for_this_os(lines: list[str]) -> list[int]:
    """The 0-based script lines that are left without the commands for
    another OS; empty if nothing is left to run."""
    return split_by_os(lines)[0]


def split_by_os(lines: list[str]) -> tuple[list[int], int | None]:
    """for_this_os, which ends before the first command that uses what only
    a dropped one installs, and that command's line: `cmake ..` after `brew
    install cmake`. What follows it may need what it makes. Or it ends at the
    first command that is only for Windows and that the rest needs (`_goes_on`).
    None if there is no such command, or if nothing but the dropped ones is left."""
    kept: list[tuple[int, int, set[str]]] = []  # first and end line, and the commands it can't do without
    brings: list[set[str]] = []  # the programs that each of those puts there without `x install`
    sources: set[str] = set()  # what they got the source of, up to there
    dropped: set[str] = set()  # what the dropped commands install
    installed: set[str] = set()  # words of the kept installs
    label = False  # under a "# Windows" comment, up to a blank line or the next comment
    gap: tuple[int, int] | None = None  # how many were kept before a command that the rest needs, its line
    # Whether it has the other system's way too.
    both = any(re.search(r"env/bin/|/bin/activate", line.partition("#")[0]) for line in lines)
    for first, last in _spans(lines):
        if last == first:  # a blank line or a comment, not a command
            label = _labels_other_os(lines[first].strip())
            if not label:
                kept.append((first, first + 1, set()))
                brings.append(set())
            continue
        commands, comment = simple_commands("\n".join(lines[first:last]))
        # With an `if`, a function or a `||`, it may handle both systems, but
        # not in `dnf install x || yum install x`.
        either = bool(_COMPOUND.match(lines[first])) or (
            "||" in "".join(lines[first:last]) and not all(_needs_other_os(c) for c in commands))
        said = label or _is_only_for_other_os(comment)
        if said or (
                not either and any(_needs_other_os(c) for c in commands)):
            if gap is None and not said and not both and any(map(_goes_on, commands)):
                gap = len(kept), first
            for c in commands:
                args = c.args()
                if "install" in args:
                    names = args[args.index("install") + 1:]
                    # `brew install python@3.14` brings python3.14.
                    dropped.update(names, (w.replace("@", "") for w in names))
                elif c.name in ("pacman", "yay", "paru", "apk"):
                    dropped.update(args)
            continue
        kept.append((first, last, set() if either else {c.name for c in commands}))
        brings.append(_programs_put(commands, sources))
        installed.update(w for c in commands if "install" in c.args() for w in c.args())
    # What only the dropped commands install isn't there for the others.
    # php8.3-cli has php.
    names_installed = {part for w in installed for token in re.split(r"[^\w-]+", w)
                       for word in (token, *re.split("[-_]", token))
                       for part in (word, word.rstrip("0123456789"))}
    missing = dropped - _IN_IMAGE - names_installed - {"."}  # `pip install .` isn't what `. x/activate` needs
    uses = []
    for (_, _, needed), put in zip(kept, brings, strict=True):
        uses.append(bool(needed & missing))
        missing -= put

    def commands_in(spans: list[tuple[int, int, set[str]]]) -> bool:
        return any(lines[i].strip() and not lines[i].lstrip().startswith("#")
                   for first, end, _ in spans for i in range(first, end))

    stop = None
    if gap is not None and not any(uses[:gap[0]]):
        kept = kept[:gap[0]]
        return [i for first, end, _ in kept for i in range(first, end)] if commands_in(kept) else [], gap[1]
    if any(uses):
        if commands_in([k for k, user in zip(kept, uses, strict=True) if not user]):
            stop = kept[uses.index(True)][0]
        kept = kept[:uses.index(True)]
    keep = [i for first, end, _ in kept for i in range(first, end)]
    return (keep if len(keep) == len(lines) or commands_in(kept) else []), stop


# demo of demo-1.6.tgz, demo_1.0_amd64.deb, demo-linux-amd64, demo.git
_NAME_OF_FILE = re.compile(
    r"[a-z][\w+-]*?(?=$|\.|[-_]v?\d|[-_](?:linux|amd64|x86|arm|aarch64|static)(?![a-z]))")
_BIN = re.compile(r"(?:^|/)s?bin(?:/|$)")


def _fills_bin(c: Simple) -> bool:
    """Whether a command puts a program into a folder `bin`, or installs a `.deb` file. Not if it only
    names one, as `export X=/opt/homebrew/bin/x` does."""
    args = c.args()
    if c.name == "dpkg":
        return not {"-i", "--install"}.isdisjoint(args)
    into = args[-1:] if c.name in ("cp", "mv", "install") else (
        [a for a in args if "://" not in a] if c.name in ("curl", "wget", "tar", "unzip", "tee") else [])
    return any(map(_BIN.search, [*into, *c.writes]))


def _programs_put(commands: list[Simple], sources: set[str]) -> set[str]:
    """The programs that a line puts there without a package manager: into a folder `bin`, from a `.deb`
    file, with the script of its site (`curl https://x.dev/demo/install.sh | sh`), or from its `sources`
    with `make install`. To those it adds what the line gets."""
    words = [a.lower() for c in commands for a in [*c.args(), *c.writes]]
    named = {m[0] for w in words if (m := _NAME_OF_FILE.match(posixpath.basename(w.rstrip("/"))))}
    found = set(named) if any(map(_fills_bin, commands)) else set()
    for c, into in pairwise(commands):
        if c.piped and c.name in ("curl", "wget") and into.name in ("sh", "bash"):
            found |= {part for w in words if "://" in w for part in re.split(r"[/.]", w)}
    if any(c.name in ("git", "curl", "wget", "tar", "unzip") for c in commands):
        sources |= named
    if any(c.name in ("make", "ninja", "cmake") and {"install", "--install"} & {*c.args()} for c in commands):
        found |= sources
    return found


_COMPOUND = re.compile(r"\s*(?:(?:if|for|while|until|select|case|function)(?!\S)|[\w-]+[ \t]*\([ \t]*\))")
# X=1, for X in, printf -v X, ${X:=1}
_SETS = re.compile(
    r"(?<![\w$-])(?:([A-Za-z_]\w{0,80})\+?=|(?:for|select|printf -v) +([A-Za-z_]\w{0,80})\b)"
    r"|\$\{([A-Za-z_]\w{0,80}):?=")
# export X Y=1, read -r X Y, mapfile -t X
_SETS_ALL = re.compile(
    r"(?<![\w$./-])(?:export|read|local|declare|typeset|readonly|mapfile|readarray|getopts)"
    r"[ \t]([^;|&<>()#`\n]{0,300})")
_NAME = re.compile(r"[A-Za-z_]\w{0,80}(?=\+?=|$)")
_QUOTES = re.compile(r"\"[^\"]*\"?|'[^']*'?")


def _sets(line: str) -> Iterator[str]:
    """The variables a line may set."""
    for m in _SETS.finditer(line):
        yield m[1] or m[2] or m[3]
    for m in _SETS_ALL.finditer(line):
        for word in _QUOTES.sub("", m[1]).split():
            if name := _NAME.match(word):
                yield name[0]


def _is_fake(name: str, value: str) -> bool:
    """Whether a key's value only stands for a real one. Not $OTHER_KEY or
    $(openssl rand -hex 32)."""
    if value.startswith("$"):
        return False
    password = "passw" in name.lower()
    return bool(_FAKE.search(value) or (not password and _FAKE_KEY.search(value)))


def _spans(lines: list[str]) -> Iterator[tuple[int, int]]:
    """(first, end) of each command, end exclusive; a blank or comment line
    between commands is (i, i)."""
    i = 0
    while i < len(lines):
        if not lines[i].strip() or lines[i].lstrip().startswith("#"):
            yield i, i
            i += 1
            continue
        first = i
        scan = Scanner()
        scan.feed(lines[i])
        i += 1
        while i < len(lines) and scan.needs_more():
            scan.feed(lines[i])
            i += 1
        yield first, i


def commands_by_line(lines: list[str]) -> Iterator[tuple[int, list[Simple]]]:
    """The simple commands of a script, with the 0-based line they start at."""
    for first, last in _spans(lines):
        if last > first:
            yield first, simple_commands("\n".join(lines[first:last]))[0]


_PYTHON_PROJECT = ("pyproject.toml", "setup.py")
# Commands about the project in the current folder, and the file that makes it one.
_PROJECT_FILES = {
    ("make",): ("Makefile",), ("uv", "sync"): _PYTHON_PROJECT, ("poetry", "install"): _PYTHON_PROJECT,
    ("npm", "ci"): ("package.json",), ("npm", "run"): ("package.json",),
    ("npm", "install"): ("package.json",),
}
_HERE = re.compile(r"(?:\./)?[\w-][\w.-]*(?:/[\w.-]+)*/?")


def paths_here(script: str, after_cd: bool = False) -> list[str]:
    """What a script's commands may need to find in the folder it starts in:
    the files and folders they name, up to the first `cd`. Generous, as the
    caller looks whether they are there. `after_cd`: in the folder that its
    first command, a `cd`, goes to, but not what the script writes there, and nothing
    if it says what is above that folder (`cp ../a.toml .`)."""
    found: list[str] = []
    commands = [c for _, line in commands_by_line(split_lines(script)) for c in line][after_cd:]
    if after_cd and any(re.search(r"(?:^|=)\.\.(?:/|$)", p) for c in commands
                        for p in [c.name, *c.args(), *c.reads, *c.writes]):
        return []
    written = {p.removeprefix("./") for c in commands for p in written_by(c)} if after_cd else set()
    for c in commands:
        args = c.args()
        if c.name in ("cd", "pushd"):
            found += [a for a in args[:1] if _HERE.fullmatch(a)]
            break
        if c.name.startswith("./"):
            found.append(c.name)
        alone = all(a.startswith("-") for a in args[1:]) or c.name == "make" or args[:1] == ["run"]
        if alone:
            found += _PROJECT_FILES.get((c.name, *args[:1]), _PROJECT_FILES.get((c.name,), ()))
        if "install" in args and any(re.fullmatch(r"\.(?:\[[\w,. -]+\])?", a) for a in args):
            found += _PYTHON_PROJECT
        for a in args:
            name = a.partition("=")[2] if a.startswith("--") else a
            if _HERE.fullmatch(name) and ("/" in name or _extension(name) in _EXTENSIONS):
                found.append(name)
    return [p for p in found if p.removeprefix("./") not in written]


def written_by(c: Simple) -> set[str]:
    """The files that a command says it writes."""
    args = c.args()
    found = {*c.writes, *(args if c.name in ("touch", "mkdir", "tee") else ()),
             *(args[-1:] if c.name in ("cp", "mv", "ln") else ())}
    if c.name in ("curl", "wget"):
        found.update(posixpath.basename(a) for a in args if "://" in a)
    for flag, a in pairwise([c.name, *args]):
        name, eq, value = a.partition("=")
        if eq and _OUTPUT_FLAG.match(name):
            found.add(value)
        elif _OUTPUT_FLAG.match(flag) or c.name == "wget" and flag == "-O":
            found.add(a)
    return found


def _files(c: Simple) -> Iterator[str]:
    """The files a command reads that a reader could be the one to write."""
    yield from (r for r in c.reads if _FILE_NAME.fullmatch(r) and _extension(r) in _EXTENSIONS)
    words = c.words
    if c.name in ("cp", "mv") and len(words) > 2:
        words = words[:-1]  # what it makes
    if c.name in _RUNNERS and len(words) > 2 and words[1].text == "run":
        words = words[2:]
        if words[0].text.endswith(".py"):
            yield words[0].text
            return
    if not words:
        return
    name, args = words[0].text, [w.text for w in words[1:]]
    if name in ("python", "python3") and len(args) > 1 and args[0] == "-m" and args[1] in _APPS:
        name, args = args[1], args[2:]
    if name in _APPS:
        for a in args:
            if m := _APP.match(a):
                yield m.group(1).replace(".", "/") + ".py"
        return
    if name in ("./manage.py", "manage.py"):
        yield name  # Django makes it for each project
    if name in ("source", ".") and args[:1] and posixpath.basename(args[0]) == ".env":
        yield args[0]
    writes = name not in _PLAIN | _RUNS_A_FILE and any(a in _WRITES for a in args[:2])
    runs = name in _RUNS_A_FILE and not any(a in ("-m", "-c", "-e") for a in args[:2])
    flag = ""
    for a in args:
        ext = _extension(a)
        if not a.startswith("-") and "://" not in a and _FILE_NAME.fullmatch(a):
            if flag in _CONFIG_FLAGS and ext in _CONFIGS:
                yield a
            elif runs and ext in _SCRIPTS:
                yield a
                runs = False
            elif not writes and not _OUTPUT_FLAG.match(flag) and _stands_for_yours(posixpath.basename(a)):
                yield a
        flag = a


def _installed_tool(words: list[str]) -> list[str]:
    """The command without what runs it (`uv run`), if it is a tool that may
    work on a file of the reader's and doesn't make one; else nothing."""
    if len(words) > 2 and words[0] in _RUNNERS and words[1] == "run":
        words = words[2:]
    elif len(words) > 1 and words[0] in ("uvx", "npx"):
        words = words[3:] if words[1] == "--from" else words[1:]
    elif len(words) > 2 and words[0] in ("python", "python3") and words[1] == "-m":
        words = words[2:]
    if not words or not re.fullmatch(r"[A-Za-z][\w.-]*", words[0]) or words[0] in _PLAIN | _RUNS_A_FILE:
        return []
    return [] if any(w in _WRITES or w in _GENERATES for w in words[1:3]) else words


def is_tool(c: Simple) -> bool:
    """Whether it runs an installed program by its name, not a standard one,
    nor one that `uvx` would bring."""
    return _installed_tool([w.text for w in c.words])[:1] == [c.name]


def _is_data(name: str) -> bool:
    """Whether a tool may be given a file of this name to work on."""
    return _extension(name) in _DATA or _ANY_INPUT.fullmatch(name) is not None


def _inputs(c: Simple) -> Iterator[str]:
    """The files in the current folder that an installed tool is given to work
    on: `labelme photo.jpg`, `ludwig train --dataset reviews.csv`."""
    yield from (r for r in c.reads if _extension(r) in _DATA and _BARE.fullmatch(r))
    words = _installed_tool([w.text for w in c.words])
    flag, first = "", True
    for w in words[1:]:
        name = w.removeprefix("./")
        if _is_data(name) and _BARE.fullmatch(name) and not _OUTPUT_FLAG.match(flag):
            if first or flag.startswith("-"):  # `x in.csv out.html` may make the second
                yield name
            first = first and flag.startswith("-")
        elif "://" in w:  # `x get https://x.dev out.md`
            first = first and flag.startswith("-")
        flag = w


def writes_to(flag: str, word: str) -> bool:
    """Whether a command makes what `word` names, by the option it has or comes after."""
    name, eq, _ = word.partition("=")
    return _OUTPUT_FLAG.match(name if eq and word.startswith("-") else flag) is not None


def given_to_tool(c: Simple, generates: bool = False) -> Iterator[str]:
    """What an installed tool is given that may be a file or a folder, at
    most one folder down: `demo build talk.md`, `demo check ./site`. What
    lies deeper is likely the project's own, or what an earlier step wrote.
    `generates`: also `demo generate api.json`, which may be what it makes."""
    words = _installed_tool([w.text for w in c.words if not generates or w.text != "generate"])
    if c.name == "go":  # `go run ./cmd/demo` names the project's own program, and may give that a file
        words = words[next((i for i, w in enumerate(words) if re.match(r"[^-].*[./]|\.", w)), len(words)):]
        if c.args()[:1] != ["run"]:
            return
    for flag, a in pairwise(words):
        flag, _, value = a.partition("=") if a.startswith("-") else (flag, "", a)
        if (m := re.fullmatch(r"@?((?:\./)?(\w[\w.-]*)(?:/[\w.-]+)?/?)", value)) and (
                m[2] != words[0] and not _OUTPUT_FLAG.match(flag)):
            yield m[1]
