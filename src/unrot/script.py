"""From a code block's text to a bash script: which language a fence names,
which lines of a prompt-style block are commands, and where a command that
spans several lines ends. No decisions about whether to run it: that is
planner.py."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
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
_LANG = re.compile(r"^([\w+#-]+)(?=$|[\s,{])")
_BRACES = re.compile(r"^\{([^}]*)\}?")
_CLASS = re.compile(r"(?:^|\s)\.([\w+#-]+)(?=$|\s)")
_BARE = re.compile(r"^\s*([\w+#-]+)(?=$|[\s,])")
# Info-string modifiers that mean "don't run this", outside quoted values
# (title="Add to git ignore list" is not "ignore").
_NO_RUN = re.compile(r"(?:^|[\s,{])\.?(?:no[_-]?run|ignore)(?=$|[\s,}])", re.IGNORECASE)
_QUOTED = re.compile(r"\"[^\"]*\"?|'[^']*'?")

# A prompt, at the start of a line: "$ cmd" or "% cmd" (zsh), optionally
# after "(venv) " groups and who/where the shell is: "user@host:~/dir",
# macOS's "user@host ~", "[user@host ~]" (Fedora), "bash-5.2". The space
# (or tab) after the symbol is required, so "$HOME/bin" is not a prompt.
# "#" (root) counts only after a user@host part: alone it is a comment.
_PROMPT = re.compile(
    r"^(?P<indent>[ \t]*)(?:\([\w.-]+\)[ \t]*)*"
    r"(?:(?P<who>\[[\w.-]+@[\w.-]+(?:[ \t:][^\]]*)?\]|[\w.-]+@[\w.-]+(?:[: \t][^\s$%#]*)?|bash-\d+(?:\.\d+)*)"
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


def from_prompts(lines: list[str], start_line: int) -> Script | None:
    """The script in a prompt-style block, or None if no prompt has a
    command. Keep prompt lines (minus the prompt) and the lines that continue
    them: after a trailing backslash, inside an open quote, heredoc, `if`,
    loop or `$(`, or after a trailing pipe or && / ||, with any PS2 prompt
    removed. Other lines are the output the README shows.

    Prompts must match the block's prompt: the least indented prompt with a
    command, and its symbol, so indented output such as curl's "  % Total"
    or "  $ 100.00" isn't run, even when it comes first. PS2 prompts are
    removed at that same indentation.

    Shown output lines after a command become `expected`,
    except after an installer (its output is illustrative) and lines that
    look like comments ("# ..."), which READMEs use to annotate."""
    script: list[str] = []
    numbers: list[int] = []
    expected: list[tuple[int, str]] = []
    compare = False  # whether output lines here belong to a compared command
    prompts = [m for m in map(prompt, lines) if m and (m.group("cmd") or "").strip()]
    if not prompts:
        return None
    top = min(prompts, key=lambda m: len(m.group("indent")))
    indent, symbol = top.group("indent"), top.group("sym")
    scan: Scanner | None = None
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
        if not m or m.group("indent") != indent or m.group("sym") != symbol:
            scan = None
            if compare and not _COMMENT.match(line):
                expected.append((readme_line, line))
            continue  # shown output
        command = m.group("cmd") or ""
        if not command.strip():
            scan = None
            compare = False
            continue  # a bare prompt
        compare = not is_installer(command)
        scan = Scanner()
        scan.feed(command)
        script.append(command)
        numbers.append(readme_line)
    if not script:
        return None
    return Script("\n".join(script) + "\n", tuple(numbers), tuple(expected))


_COMMENT = re.compile(r"^\s*#(?:\s|$)")

_OPENERS = {"if": "fi", "case": "esac", "do": "done", "{": "}"}
_CLOSERS = set(_OPENERS.values())
# After these, the next word is again in command position.
_RESETS = {"then", "else", "elif", "do", "if", "while", "until", "!", "{", "time"}
_LINE_END = re.compile(r"\s*(?:#.*)?\Z")
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^']*)'|\"([^\"]*)\"|\\?([^\s;&|<>()]+))")


@dataclass
class Scanner:
    """Just enough of bash's lexer, one line at a time, to tell whether a
    command needs more lines: open quotes, a trailing backslash, a pending
    or open heredoc, an open if/case/loop/{ or $( / (, or a trailing |, |&,
    && or ||. Linear in the input; no backtracking, no re-parsing."""

    quote: str = ""  # "'", '"' or "$'"
    heredocs: list[tuple[str, bool]] = field(default_factory=list)  # pending (delimiter, <<-)
    body: tuple[str, bool] | None = None  # heredoc whose body we're in
    blocks: list[str] = field(default_factory=list)  # expected closers
    parens: list[str] = field(default_factory=list)  # open ( / $(, with the quote to resume after
    continued: bool = False  # trailing backslash or operator

    def needs_more(self) -> bool:
        return bool(
            self.quote or self.heredocs or self.body or self.blocks or self.parens or self.continued
        )

    def feed(self, line: str) -> None:
        if self.body is not None:
            delim, tabs = self.body
            if (line.lstrip("\t") if tabs else line) == delim:
                self.body = self.heredocs.pop(0) if self.heredocs else None
            return
        self.continued = False
        i, n = 0, len(line)
        command_position = not self.quote
        while i < n:
            c = line[i]
            if self.quote == "'":
                if c == "'":
                    self.quote = ""
                i += 1
                continue
            if self.quote:  # '"' or "$'"
                if c == "\\":
                    if i == n - 1 and self.quote == '"':
                        self.continued = True
                    i += 2
                    continue
                if (c == '"' and self.quote == '"') or (c == "'" and self.quote == "$'"):
                    self.quote = ""
                elif self.quote == '"' and line.startswith("$(", i):
                    self.parens.append('"')  # a new context: quotes inside are its own
                    self.quote = ""
                    command_position = True
                    i += 1
                i += 1
                continue
            if c in " \t":
                i += 1
                continue
            if c == "\\":
                if i == n - 1:
                    self.continued = True
                i += 2
                command_position = False
                continue
            if c == "#":
                break  # a comment: only reached at the start of a word
            if line.startswith("<<<", i):
                i += 3  # a here-string, not a heredoc: its word is on this line
                command_position = False
                continue
            if c == "<" and (m := _HEREDOC.match(line, i)):
                delim = m.group(2) if m.group(2) is not None else (m.group(3) or m.group(4) or "")
                self.heredocs.append((delim, m.group(1) == "-"))
                i = m.end()
                continue
            if c in ";&|":
                op = line[i : i + 2] if line[i : i + 2] in ("&&", "||", "|&", ";;") else c
                i += len(op)
                # Only these continue onto the next line; checked in place, as
                # slicing the rest of the line at every operator is quadratic.
                if op in ("|", "&&", "||", "|&") and _LINE_END.match(line, i):
                    self.continued = True
                command_position = True
                continue
            if c == "(":
                self.parens.append("")
                i += 1
                command_position = True
                continue
            if c == ")":
                if self.parens:
                    self.quote = self.parens.pop()
                i += 1
                continue
            if c in "'\"":
                self.quote = c
                i += 1
                command_position = False
                continue
            if line.startswith("$'", i):
                self.quote = "$'"
                i += 2
                command_position = False
                continue
            if line.startswith("$(", i):
                self.parens.append("")
                i += 2
                command_position = True
                continue
            # A plain word, up to anything the cases above handle.
            start = i
            while i < n and line[i] not in " \t;&|()<>'\"\\" and not line.startswith(("$'", "$("), i):
                i += 1
            word = line[start:i]
            if not word:
                i += 1  # a lone < or >
                continue
            if command_position:
                if word in _OPENERS:
                    self.blocks.append(_OPENERS[word])
                elif word in _CLOSERS and self.blocks and self.blocks[-1] == word:
                    self.blocks.pop()
            command_position = command_position and word in _RESETS
            if i < n and line[i] in "'\"\\$":
                command_position = False  # the word goes on with a quote or escape
        if self.heredocs and not self.continued and not self.quote:
            self.body = self.heredocs.pop(0)
