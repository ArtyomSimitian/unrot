"""From a code block's text to a bash script: which language a fence names,
which lines of a prompt-style block are commands, and where a command that
spans several lines ends. No decisions about whether to run it: that is
planner.py."""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache
from typing import NamedTuple

from unrot.check import is_installer

SHELL_LANGS = {"bash", "sh", "shell", "zsh", "console", "shell-session", "shellsession", "sh-session"}
PROMPT_LANGS = {"console", "shell-session", "shellsession", "sh-session"}

# The language is the info string's first word, up to a space, comma or
# "{": "bash,no_run" (Rust style) names bash with a modifier, "bash{1,3}"
# (VitePress line highlights) names bash, "shell.nix" or "sh.py" are file
# names and not shell. In Pandoc's braces ("{.bash}", "{#id .numberLines
# .bash}") it is a class, the first shell one if any; R Markdown's "{bash}"
# writes it bare.
_LANG = re.compile(r"^([\w+#-]+)(?=$|[\s,{]|=\d*(?:$|\s))")
_BRACES = re.compile(r"^\{([^}]*)\}?")
_CLASS = re.compile(r"(?:^|\s)\.([\w+#-]+)(?=$|\s)")
_BARE = re.compile(r"^\s*([\w+#-]+)(?=$|[\s,])")
# Info-string modifiers that mean "don't run this", outside quoted values
# (title="Add to git ignore list" is not "ignore").
_NO_RUN = re.compile(r"(?:^|[\s,{])\.?(?:no[_-]?run|ignore)(?=$|[\s,}])", re.IGNORECASE)
_QUOTED = re.compile(r"\"[^\"]*\"?|'[^']*'?")

# A prompt, at the start of a line: "$ cmd" or "% cmd" (zsh), optionally
# after "(venv) " groups and who/where the shell is: "user@host:~/dir", "user@host~",
# macOS's "user@host ~", "[user@host ~]" (Fedora), "[folder]$", "bash-5.2". The space
# (or tab) after the symbol is required, so "$HOME/bin" is not a prompt.
# "#" (root) counts only after a user@host part: alone it is a comment.
_PROMPT = re.compile(
    r"^(?P<indent>[ \t]*)(?:\([\w.-]+\)[ \t]*)*"
    r"(?:(?P<who>\[[\w.-]+@[\w.-]+(?:[ \t:][^\]]*)?\]|\[[\w./~-]+\](?=\$ )"
    r"|[\w.-]+@[\w.-]+(?:[: \t~][^\s$%#]*)?|bash-\d+(?:\.\d+)*)"
    r"[ \t]?)?"
    r"(?P<sym>[$%#])(?:[ \t](?P<cmd>.*))?$"
)


def prompt(line: str) -> re.Match[str] | None:
    m = _PROMPT.match(line)
    if m and m.group("sym") == "#" and not m.group("who"):
        return None
    return m


# PS2, how a terminal shows the rest of an unfinished command: "> " in bash,
# "quote> ", "pipe> " and the like in zsh. Only at the start of the line.
_PS2 = re.compile(
    r"^(?:(?:quote|dquote|bquote|pipe|cmdand|cmdor|heredoc|for|while|until|if|then|else|elif|"
    r"case|function|subsh|cursh|cmdsubst|braceparam)[ \t]?)*>(?: (?P<rest>.*)|$)"
)


# "sub$ make" and "~/sub$ make", below `$ cd sub`.
_IN_FOLDER = re.compile(r"(?:\([\w.-]+\)[ \t]*)*(?P<where>[A-Za-z~/.][\w.~/-]*) ?\$ (?P<cmd>[A-Za-z~/.].*)")
_ENTERS = re.compile(r"(?:^|&&|;)\s*cd\s+(?:[\w.~-]*/)*([\w.~-]+)/?\s*$")
# What a program that waits for input asks with: "demo> list", "db[x]> ", ">>> 1+1" but not
# ">>> Building it", "127.0.0.1:6379> get x", "postgres=# ", "(gdb) ", "In [1]: ". Not a log's "info> ".
_ASKS = re.compile(
    r"\s*(?:>>>(?! [A-Z][a-z]+(?:ing|ed)\b)|(?!(?:info|warn|error|debug|std)\w*>)[a-z][\w./:@-]{0,40}"
    r"(?:[(\[][^\s()\[\]]{0,60}[)\]])?\*?>|\d[\d.]{0,20}:\d+>|MariaDB \[[^\s\]]{0,60}\]>"
    r"|[a-z]\w{0,60}[=-][#>]|\((?:gdb|lldb|i?pdb|Pdb)\)|In \[\d+\]:|irb\([^\s()]{0,40}\)[\d:]*>)(?:\s|$)")


# An interpreter on its own, which then takes what is typed: `node`, not `node app.js` or `node --version`.
_SESSION = re.compile(r"\s*(?:node(?:js)?|deno(?: repl)?|bun repl|R|lua(?:jit|[\d.]+)?|ghci|php -a|swipl"
                      r"|duckdb|sqlite3)"
                      r"(?:\s+-(?!-?(?:v|h|V|version|help)\b)[\w-]+)*\s*(?:#.*)?")


# `^D` on its own or right behind a text, not "Stop it with ^D".
_ENDS_INPUT = re.compile(r"(?:^\s*|\S)\^D\s*$")


def asks_for_input(line: str) -> bool:
    """Whether a line of shown output is a program's own prompt, or the end of what the reader types."""
    return _ASKS.match(line) is not None or ends_input(line)


def ends_input(line: str) -> bool:
    """Whether a line shows Ctrl+D: what stands above it was typed, as below `$ cat > hello.txt`."""
    return _ENDS_INPUT.search(line) is not None


class Script(NamedTuple):
    text: str
    """What the runner sources."""
    line_map: tuple[int, ...]
    """README line of each script line."""
    expected: tuple[tuple[int, str], ...]
    """Output shown between the commands, as (README line, text)."""


def split_lines(text: str) -> list[str]:
    """Lines as bash sees them: split on "\n" only (splitlines() also splits
    on \f, \u2028 and others, which would shift the line map)."""
    return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")


@lru_cache(maxsize=1000)  # asked of every block again for each file that a README names
def fence_language(info: str) -> tuple[str, bool]:
    """(lowercase language, has a no-run modifier) for a fence info string."""
    no_run = bool(_NO_RUN.search(_QUOTED.sub("", info)))
    if info.startswith("{"):
        inside = _BRACES.match(info)
        body = inside.group(1) if inside else ""
        classes = [c.lower() for c in _CLASS.findall(body)]
        if classes:
            return next((c for c in classes if c in SHELL_LANGS), classes[0]), no_run
        m = _BARE.match(body)
        return (m.group(1).lower() if m else ""), no_run
    m = _LANG.match(info)
    return (m.group(1).lower() if m else ""), no_run


def language(info: str) -> str:
    """The language a fence info string names, lowercase; "" if none."""
    return fence_language(info)[0]


# fish's `> `, `>> `, `$> `, themes' `❯ ` and `λ `, a folder before the `$`. After `➜` and
# two spaces zsh names the folder, of which only `~` can't be a command.
_OTHER_PROMPT = re.compile(
    r"[ \t]*(?:> (?=[A-Za-z#]\S* )|>> (?=[A-Za-z#][\w-]* )|\$> (?=[\w./~#])"
    r"|(?:(?:~ )?[➜❯λ] |➜  ~ |~ ?\$ )(?=[A-Za-z#]))")
# A prompt of two lines: "[user@host ~/dir]" or Git Bash's "user@host MINGW64 ~/dir (main)" above "$ make".
_ABOVE_PROMPT = re.compile(
    r"[ \t]*(?:\[[\w.-]+@[\w.-]+[ \t:][^\]]*\]"
    r"|[\w.-]+@[\w.-]+[ \t:]+(?:\w+ )?[~/]\S*(?: \([^\s()]+\))?)[ \t]*")


def with_dollars(lines: list[str]) -> list[str]:
    """`> pip install x`: some READMEs use another prompt, which bash would
    take for a command, or for writing to a file `pip`. Only if the first line
    that isn't a comment has it. The upper line of a prompt of two lines is made a comment."""
    lines = ["#" if _ABOVE_PROMPT.fullmatch(line) and re.match(r"[ \t]*[$%] \S", below) else line
             for line, below in zip(lines, [*lines[1:], ""], strict=True)]
    m = _OTHER_PROMPT.match(next((line for line in lines if line.strip() and not line.startswith("#")), ""))
    if m is None:
        return lines
    before = m[0]
    indent = before[:len(before) - len(before.lstrip())]
    return [f"{indent}$ {line[len(before):]}" if line.startswith(before) else line for line in lines]


def from_prompts(lines: list[str], start_line: int) -> Script | None:
    """The script in a prompt-style block, or None if no prompt has a
    command. Keep prompt lines (minus the prompt) and the lines that continue
    them: after a trailing backslash, inside an open quote, heredoc, `if`,
    loop or `$(`, or after a trailing pipe or && / ||, with any PS2 prompt
    removed. Other lines are the output the README shows.

    Prompts must match the block's prompt: the least indented prompt with a
    command, and its symbol, so indented output such as curl's "  % Total"
    or "  $ 100.00" isn't run, even when it comes first. PS2 prompts are
    removed at that same indentation. A prompt that names the folder that the last `cd` went
    into (`sub$ make`) counts, too.

    Shown output lines after a command become `expected`,
    except after an installer (its output is illustrative) and lines that
    look like comments ("# ..."), which READMEs use to annotate. None of a
    program that is shown with input, which it doesn't get here, or that is an
    interpreter on its own (`$ node`, `> 1 + 1`), and none below a prompt of another shell.
    Nor any below a `^D`: the file that was typed above it is empty here."""
    script: list[str] = []
    numbers: list[int] = []
    expected: list[tuple[int, str]] = []
    compare = False  # whether output lines here belong to a compared command
    typed = False  # whether a command above got input that it doesn't get here
    prompts = [m for m in map(prompt, lines) if m and (m.group("cmd") or "").strip()]
    if not prompts:
        return None
    top = min(prompts, key=lambda m: len(m.group("indent")))
    indent, symbol = top.group("indent"), top.group("sym")
    scan: Scanner | None = None
    since = 0  # how many lines of `expected` are older than the last command
    folder = ""  # that the last `cd` went into
    for i, line in enumerate(lines):
        readme_line = start_line + i
        if scan is not None and scan.needs_more():
            m2 = _PS2.match(line[len(indent):]) if line.startswith(indent) else None
            text = m2.group("rest") or "" if m2 else line
            scan.feed(text)
            compare = compare and not is_installer(text)
            script.append(text)
            numbers.append(readme_line)
            continue
        m = prompt(line)
        other = _IN_FOLDER.match(line, len(indent)) if not m and line.startswith(indent) else None
        if other and symbol == "$" and folder and other["where"].rpartition("/")[2] == folder:
            m = other
        elif not m or m.group("indent") != indent or m.group("sym") != symbol:
            scan = None
            if compare and asks_for_input(line):
                del expected[since:]
                compare = False
                typed = typed or ends_input(line)
            compare = compare and not other and not (m and m["who"] and m["cmd"])
            if compare and not _COMMENT.match(line):
                expected.append((readme_line, line))
            continue  # shown output
        command = m.group("cmd") or ""
        if not command.strip():
            scan = None
            compare = False
            continue  # a bare prompt
        compare = not (typed or is_installer(command) or _SESSION.fullmatch(command))
        since = len(expected)
        if re.search(r"\b(?:cd|pushd|popd)\b", command):
            folder = enters[1] if (enters := _ENTERS.search(command)) else ""
        scan = Scanner()
        scan.feed(command)
        script.append(command)
        numbers.append(readme_line)
    if not script:
        return None
    return Script("\n".join(script) + "\n", tuple(numbers), tuple(expected))


def shows_a_session(lines: list[str]) -> bool:
    """Whether a prompt-style block shows output that isn't compared, as it takes input or another shell."""
    if not any(asks_for_input(ln) or "$ " in ln or "# " in ln for ln in lines) or (
            found := from_prompts(with_dollars(lines), 0)) is None:
        return False
    shown = [ln for i, ln in enumerate(lines) if i not in found.line_map]
    typed = split_lines(found.text)
    return any(_SESSION.fullmatch(typed[first]) for first, _ in statements(found.text)) or any(
        asks_for_input(ln) or _IN_FOLDER.match(ln.lstrip())
               or (m := prompt(ln)) and m["who"] and m["cmd"] for ln in shown)


_COMMENT = re.compile(r"^\s*#(?:\s|$)")

_OPENERS = {"if": "fi", "case": "case", "for": "for", "select": "for", "while": "while", "until": "while",
            "do": "done", "{": "}"}
_CLOSERS = {"fi", "esac", "done", "}"}
# After these, the next word is again in command position.
_RESETS = {"then", "else", "elif", "do", "if", "while", "until", "!", "{", "time"}
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^']*)'|\"([^\"]*)\"|\\?([^\s;&|<>()]+))")
NO_ARGUMENTS = re.compile(r"\([ \t]*\)")  # of a function: `setup() {`
_FUNCTION_NAME = re.compile(r"[ \t]+[^\s;&|()<>'\"`]+[ \t]*(?:\([ \t]*\))?")


class _Paren(NamedTuple):
    """An open `(`, `$(`, `=(` (an array) or backquote. `((` opens two."""
    kind: str
    quote: str
    """The quote to resume after it."""
    blocks: int
    """How many blocks were open before it."""
    arithmetic: bool = False
    """Where << is a shift, not a heredoc."""


@dataclass
class Scanner:
    """Just enough of bash's lexer, one line at a time, to tell whether a
    command needs more lines: open quotes, a trailing backslash, a pending
    or open heredoc, an open if/case/loop/{ or $( / ( / backquote, a function
    without its body, or a trailing |, |&, && or ||. Linear in the input; no
    backtracking, no re-parsing."""

    quote: str = ""  # "'", '"' or "$'"
    heredocs: deque[tuple[str, bool]] = field(default_factory=deque)  # pending (delimiter, <<-)
    body: tuple[str, bool] | None = None  # heredoc whose body we're in
    # What each open block waits for: its last word, or before that "for" and
    # "while" (their `do`), "case" (its `in`) and "pattern" (a `)`).
    blocks: list[str] = field(default_factory=list)
    parens: list[_Paren] = field(default_factory=list)
    backquoted: bool = False
    continued: bool = False  # trailing backslash
    joined: bool = False  # after an operator or a function's name; blank and comment lines may follow
    command_position: bool = True  # whether the next word can be a command or a keyword
    event: str = ""  # the first `!x` in double quotes, see history_expansion()

    def needs_more(self) -> bool:
        return bool(self.quote or self.heredocs or self.body or self.blocks or self.parens
                    or self.continued or self.joined)

    def _in(self, *blocks: str) -> bool:
        """Whether the innermost open thing is one of these blocks."""
        return bool(self.blocks) and self.blocks[-1] in blocks and not (
            self.parens and self.parens[-1].blocks == len(self.blocks))

    def _arithmetic(self) -> bool:
        return bool(self.parens) and self.parens[-1].arithmetic

    def _open(self, line: str, i: int, kind: str) -> int:
        """Open the parenthesis at line[i]; returns where to go on."""
        inside = kind == "(" and self._arithmetic()
        double = kind in ("(", "$(") and not inside and line.startswith("((", i)
        self.parens.append(_Paren(kind, self.quote, len(self.blocks), inside or double))
        if double:
            self.parens.append(_Paren("((", "", len(self.blocks), True))
        self.quote = ""
        self.command_position = kind != "=("
        return i + 2 if double else i + 1

    def _close(self) -> _Paren:
        paren = self.parens.pop()
        del self.blocks[paren.blocks:]
        self.quote = paren.quote
        self.command_position = paren.kind == "("
        return paren

    def _backquote(self) -> None:
        if self.backquoted:
            while self._close().kind != "`":
                pass
        else:
            self.parens.append(_Paren("`", self.quote, len(self.blocks)))
            self.quote = ""
            self.command_position = True
        self.backquoted = not self.backquoted

    def _word(self, word: str) -> None:
        """Open and close blocks at a keyword."""
        start, self.command_position = self.command_position, False
        if self._in("case"):
            if word == "in":
                self.blocks[-1] = "pattern"
                self.command_position = True
        elif not start:
            pass
        elif self._in("pattern"):
            if word == "esac":
                self.blocks.pop()
                self.command_position = True
        elif word == "do" and self._in("for", "while"):
            self.blocks[-1] = "done"
            self.command_position = True
        elif word == "{" and self._in("for"):
            self.blocks[-1] = "}"
            self.command_position = True
        elif word in _CLOSERS:
            if self._in(word) or word == "done" and self._in("for", "while"):
                self.blocks.pop()
                self.command_position = True
        else:
            if word in _OPENERS:
                self.blocks.append(_OPENERS[word])
            self.command_position = word in _RESETS

    def feed(self, line: str) -> None:
        if self.body is not None:
            delim, tabs = self.body
            if (line.lstrip("\t") if tabs else line) == delim:
                self.body = self.heredocs.popleft() if self.heredocs else None
            return
        if not self.continued:
            self.command_position = not self.quote and not (self.parens and self.parens[-1].kind == "=(")
        self.continued = False
        i, n = 0, len(line)
        goes_on = bool(self.quote)  # a text in quotes that began further up
        word_end = -1  # where a word ended, if nothing came after it: a#b is no comment
        while i < n:
            c = line[i]
            if c == "`" and (self.backquoted or self.quote in ("", '"')):
                self.joined = False
                self._backquote()
                i += 1
                word_end = i if not self.backquoted else -1
                continue
            if self.quote == "'":
                i += 1
                if c == "'":
                    self.quote = ""
                    word_end = i
                continue
            if self.quote:  # '"' or "$'"
                if c == "\\":
                    if i == n - 1 and self.quote == '"':
                        self.continued = True
                    i += 2
                    continue
                if self.quote == '"' and line.startswith("$(", i):
                    i = self._open(line, i + 1, "$(")  # a new context: quotes inside are its own
                    continue
                if c == "!" and self.quote == '"' and not self.event and (m := _EVENT.match(line, i)):
                    # bash looks at each line on its own: there, a ' hides what comes after it.
                    self.event = "" if goes_on and "'" in line[:i] else m[0]
                i += 1
                if c == self.quote[-1]:
                    self.quote = ""
                    word_end = i
                continue
            if c in " \t":
                i += 1
                continue
            if c == "#" and i != word_end:
                end = line.find("`", i) if self.backquoted else -1
                if end < 0:
                    break
                i = end
                continue
            if c == "\\" and i == n - 1:
                self.continued = True
                break
            self.joined = False
            if c == "\\":
                i += 2
                word_end = i
                self.command_position = False
                continue
            if line.startswith("<<<", i):
                i += 3  # a here-string, not a heredoc: its word is on this line
                self.command_position = False
                continue
            if c == "<" and not self._arithmetic() and (m := _HEREDOC.match(line, i)):
                delim = m.group(2) if m.group(2) is not None else (m.group(3) or m.group(4) or "")
                self.heredocs.append((delim, m.group(1) == "-"))
                i = m.end()
                continue
            if line.startswith("&>", i):
                i += 2
                continue
            if c in ";&|":
                op = line[i : i + 2] if line[i : i + 2] in ("&&", "||", "|&", ";;", ";&") else c
                i += len(op)
                self.joined = op in ("|", "&&", "||", "|&")
                if op in (";;", ";&") and self._in("esac"):
                    self.blocks[-1] = "pattern"
                self.command_position = True
                continue
            if c == "(":
                before = line[i - 1] if i else ""
                if before == "=":
                    i = self._open(line, i, "=(")
                elif self.command_position and self._in("pattern"):
                    i += 1  # case x in (a) ...
                elif before not in "@?*+!" and not self._arithmetic() and (m := NO_ARGUMENTS.match(line, i)):
                    i = m.end()
                    self.command_position = self.joined = True  # its body may be on the next line
                else:
                    i = self._open(line, i, "(")
                continue
            if c == ")":
                i += 1
                if self._in("pattern"):
                    self.blocks[-1] = "esac"
                    self.command_position = True
                elif self.parens and self.parens[-1].kind != "`":
                    kind = self._close().kind
                    if kind == "((" and not line.startswith(")", i):  # ((a); b): subshells after all
                        self.parens[-1] = self.parens[-1]._replace(arithmetic=False)
                    if kind != "(":
                        word_end = i
                continue
            if c in "'\"" or line.startswith("$'", i):
                self.quote = c if c != "$" else "$'"
                i += len(self.quote)
                self.command_position = False
                continue
            if line.startswith("$(", i):
                i = self._open(line, i + 1, "$(")
                continue
            # A plain word, up to anything the cases above handle.
            start = i
            while i < n and line[i] not in " \t;&|()<>'\"\\`" and not line.startswith(("$'", "$("), i):
                i += 1
            word = line[start:i]
            if not word:
                i += 1  # a lone < or >
                continue
            word_end = i
            if i < n and line[i] in "'\"\\$`":
                self.command_position = False  # the word goes on with a quote or escape
            if word == "function" and self.command_position and (m := _FUNCTION_NAME.match(line, i)):
                i = m.end()
                self.joined = True
                continue
            self._word(word)
        if self.heredocs and not self.continued and not self.quote:
            self.body = self.heredocs.popleft()


# What bash at a terminal takes for an earlier command, also in double quotes: `!/bin/bash`, `!b`. Not a `!`
# before a blank, `=` or the closing quote, `$!`, `${!x}`, `[!a]` or `\\!`. Nor `!(`, which many shells there
# are set to leave alone, and `!!`, which always finds one: `echo "Done!!"` prints too much, but runs.
_EVENT = re.compile(r"""(?<!(?<!!)!)(?<![\\$])(?<!\$\{)(?!(?<=\[)![^\]]{0,200}\])"""
                    r"""!(?![\s=(!"]|$)[^\s:;"&|<>()=]*""")
# The words of an earlier command, or the command with a number: these it finds.
PUTS_WORDS = re.compile(r"![$*^%#]|!-?\d")
_SCRIPT_FILE = re.compile(r"\s*#!")


def history_expansion(script: str) -> tuple[int, str] | None:
    """The first `!` in double quotes that stops a command at a terminal: its 0-based line, and what bash
    there looks for among the earlier commands: `echo "#!/bin/bash" >run.sh` says "!/bin/bash: event not
    found", and doesn't run. A script does run it, and so does unrot. None for what is a script's text."""
    if "!" not in script or _SCRIPT_FILE.match(script):
        return None
    scanner = Scanner()
    for i, line in enumerate(script.split("\n")):
        scanner.feed(line)
        if scanner.event:
            return i, scanner.event
    return None


def statements(script: str) -> list[tuple[int, int]]:
    """The 0-based line range [first, end) of each command that starts on a
    line of its own, without blank and comment lines between them."""
    found: list[tuple[int, int]] = []
    scanner = Scanner()
    start: int | None = None
    for i, line in enumerate(script.split("\n")):
        if start is None and (not line.strip() or line.lstrip().startswith("#")):
            continue
        start = i if start is None else start
        scanner.feed(line)
        if not scanner.needs_more():
            found.append((start, i + 1))
            start = None
    if start is not None:
        found.append((start, len(script.split("\n"))))
    return found
