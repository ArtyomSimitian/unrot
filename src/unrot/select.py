"""Which blocks run, and as what script. A stand-in for the planner.

Until the rule-based planner exists (week 3), this runs only fences whose
language says "shell", honors <!-- unrot: skip --> and turns prompt-style
blocks into scripts. Everything else is skipped with a reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from unrot.parser import Block

SHELL_LANGS = {"bash", "sh", "shell", "zsh", "console", "shell-session", "shellsession", "sh-session"}
_PROMPT_LANGS = {"console", "shell-session", "shellsession", "sh-session"}

# The language is the info string's first word, up to a space or comma:
# "bash,no_run" (Rust style) names bash with a modifier, "shell.nix" or
# "sh.py" are file names and not shell. Pandoc's "{.bash}", "{ .bash }"
# and "{#id .bash}" name it as a class.
_LANG = re.compile(r"^([\w+#-]+)(?=$|[\s,])")
_PANDOC = re.compile(r"^\{[ \t]*(?:[#\w=-]+[ \t]+)*\.([\w+#-]+)(?=[\s}])")
# Info-string modifiers that mean "don't run this".
_NO_RUN = re.compile(r"(?:^|[\s,{])\.?(?:no[_-]?run|ignore)(?=$|[\s,}])", re.IGNORECASE)

# <!-- unrot: skip -->, "SKIP", "skip: needs db", 'skip "needs db"', "no-run".
# "skip" must be the whole first word: "skip-output" is another directive.
_SKIP = re.compile(r"^(?:skip|no-?run)(?=$|[\s:])[\s:]*(.*)$", re.IGNORECASE | re.DOTALL)

# A prompt, at the start of a line: "$ cmd" or "% cmd" (zsh), optionally
# after "(venv) " groups and "user@host:~/dir". The space (or tab) after the
# symbol is required, so "$HOME/bin" is not a prompt.
_PROMPT = re.compile(
    r"^(?P<indent>[ \t]*)(?:\([\w.-]+\)[ \t]*)*(?:[\w.-]+@[\w.-]+(?::[^\s$%]*)?[ \t]?)?"
    r"(?P<sym>[$%])(?:[ \t](?P<cmd>.*))?$"
)
# PS2, how a terminal shows the rest of an unfinished command: "> " in bash,
# "quote> ", "pipe> " and the like in zsh. Only at the start of the line.
_PS2 = re.compile(
    r"^(?:(?:quote|dquote|bquote|pipe|cmdand|cmdor|heredoc|for|while|until|if|then|else|elif|"
    r"case|function|subsh|cursh|cmdsubst|braceparam)[ \t]?)*>(?: (?P<rest>.*)|$)"
)


@dataclass(frozen=True)
class Step:
    block: Block
    script: str | None
    """What the runner sources; None if the block is skipped."""

    line_map: tuple[int, ...]
    """README line of each script line: line_map[i] is script line i + 1."""

    skip_reason: str | None = None

    def readme_line(self, script_line: int | None) -> int:
        """README line for a 1-based script line. Past the end (bash reports
        a missing `fi` on the line after the last) means the last line; no
        line at all means the block's first line."""
        if script_line is None or not self.line_map:
            return self.block.start_line
        if script_line > len(self.line_map):
            return self.line_map[-1]
        if script_line >= 1:
            return self.line_map[script_line - 1]
        return self.block.start_line


def _lines(text: str) -> list[str]:
    """Lines as bash sees them: split on "\n" only (splitlines() also splits
    on \f, \u2028 and others, which would shift the line map)."""
    return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")


def _language(info: str) -> tuple[str, bool]:
    """(lowercase language, has a no-run modifier) for a fence info string."""
    m = _PANDOC.match(info) if info.startswith("{") else _LANG.match(info)
    return (m.group(1).lower() if m else ""), bool(_NO_RUN.search(info))


def _unquote(text: str) -> str:
    text = " ".join(text.split())
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1]
    return text


def prepare(block: Block) -> Step:
    if block.directive is not None:
        m = _SKIP.match(block.directive)
        if m:
            reason = _unquote(m.group(1))
            return Step(block, None, (), f"directive: skip{f' ({reason})' if reason else ''}")
        # Known later (background, expect output, ...): skipping says so,
        # where running it the wrong way would give a wrong verdict.
        return Step(block, None, (), f"unsupported directive: {' '.join(block.directive.split())}")
    if block.indented:
        return Step(block, None, (), "indented block")
    lang, no_run = _language(block.info)
    if not lang:
        if block.info:
            return Step(block, None, (), f"not shell ({block.info.split()[0]})")
        return Step(block, None, (), "no language tag")
    if lang not in SHELL_LANGS:
        return Step(block, None, (), f"not shell ({lang})")
    if no_run:
        return Step(block, None, (), f"marked not to run ({block.info})")
    if not block.text.strip():
        return Step(block, None, (), "empty block")

    lines = _lines(block.text)
    # Prompt style only for console blocks, or when the block's first command
    # line (comments aside) is a prompt with a command. A `$ ` line further
    # down a plain bash block is more likely a heredoc or output.
    first = next((ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")), "")
    m = _PROMPT.match(first)
    if lang in _PROMPT_LANGS or (m and (m.group("cmd") or "").strip()):
        return _from_prompts(block, lines)
    numbers = tuple(block.start_line + i for i in range(len(lines)))
    return Step(block, block.text, numbers)


def _from_prompts(block: Block, lines: list[str]) -> Step:
    """Keep prompt lines (minus the prompt) and the lines that continue
    them: after a trailing backslash, inside an open quote, heredoc, `if`,
    loop or `$(`, or after a trailing pipe or && / ||, with any PS2 prompt
    removed. Other lines are the output the README shows.

    Prompts must match the first one: same indentation and symbol, so
    indented output such as curl's "  % Total" or "  $ 100.00" isn't run."""
    script: list[str] = []
    numbers: list[int] = []
    indent: str | None = None
    symbol: str | None = None
    scan: _Scanner | None = None
    for i, line in enumerate(lines):
        readme_line = block.start_line + i
        if scan is not None and scan.needs_more():
            m2 = _PS2.match(line)
            text = m2.group("rest") or "" if m2 else line
            scan.feed(text)
            script.append(text)
            numbers.append(readme_line)
            continue
        m = _PROMPT.match(line)
        if m and indent is None:
            indent, symbol = m.group("indent"), m.group("sym")
        if not m or m.group("indent") != indent or m.group("sym") != symbol:
            scan = None
            continue  # shown output
        command = m.group("cmd") or ""
        if not command.strip():
            scan = None
            continue  # a bare prompt
        scan = _Scanner()
        scan.feed(command)
        script.append(command)
        numbers.append(readme_line)
    if not script:
        return Step(block, None, (), "no commands after prompts")
    return Step(block, "\n".join(script) + "\n", tuple(numbers))


_OPENERS = {"if": "fi", "case": "esac", "do": "done", "{": "}"}
_CLOSERS = set(_OPENERS.values())
# After these, the next word is again in command position.
_RESETS = {"then", "else", "elif", "do", "if", "while", "until", "!", "{", "time"}
_HEREDOC = re.compile(r"<<(-?)[ \t]*(?:'([^']*)'|\"([^\"]*)\"|\\?([^\s;&|<>()]+))")


@dataclass
class _Scanner:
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
            if c == "<" and not line.startswith("<<<", i) and (m := _HEREDOC.match(line, i)):
                delim = m.group(2) if m.group(2) is not None else (m.group(3) or m.group(4) or "")
                self.heredocs.append((delim, m.group(1) == "-"))
                i = m.end()
                continue
            if c in ";&|":
                op = line[i : i + 2] if line[i : i + 2] in ("&&", "||", "|&", ";;") else c
                i += len(op)
                rest = line[i:].strip()
                if op in ("|", "&&", "||", "|&") and (not rest or rest.startswith("#")):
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
