"""Which blocks run, and as what script. A stand-in for the planner.

Until the rule-based planner exists (week 3), this runs only fences whose
language says "shell", honors <!-- unrot: skip --> and turns prompt-style
blocks into scripts. Everything else is skipped with a reason.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from unrot.check import is_installer
from unrot.parser import Block

SHELL_LANGS = {"bash", "sh", "shell", "zsh", "console", "shell-session", "shellsession", "sh-session"}
_PROMPT_LANGS = {"console", "shell-session", "shellsession", "sh-session"}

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

# <!-- unrot: skip -->, "SKIP", "skip: needs db", 'skip "needs db"', "no-run".
# "skip" must be the whole first word: "skip-output" is another directive.
_SKIP = re.compile(r"^(?:skip|no[-_]?run)(?=$|[\s:])[\s:]*(.*)$", re.IGNORECASE | re.DOTALL)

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


def _prompt(line: str) -> re.Match[str] | None:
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


@dataclass(frozen=True)
class Step:
    block: Block
    script: str | None
    """What the runner sources; None if the block is skipped."""

    line_map: tuple[int, ...]
    """README line of each script line: line_map[i] is script line i + 1."""

    skip_reason: str | None = None

    server_line: int | None = None
    """0-based script line where a dev server's command starts, if the
    block's last command is one (see SERVERS): the runner starts it in the
    background and waits for it to listen."""

    @property
    def background(self) -> bool:
        return self.server_line is not None

    expected: tuple[tuple[int, str], ...] = ()
    """Output the README shows for this block, as (README line, text), in
    order: the non-prompt lines of a prompt-style block, or an output fence
    right after the block (see prepare_all). Empty: nothing to compare."""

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
    return _language(info)[0]


def _unquote(text: str) -> str:
    """'"needs db"' -> 'needs db'; 'skip "a" and "b"' stays as it is."""
    text = " ".join(text.split())
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'" and text[0] not in text[1:-1]:
        return text[1:-1]
    return text


# Fences that hold output, not code: no language, or one that says so. A
# console block without prompts is shown output too.
_OUTPUT_LANGS = {"", "text", "txt", "output", "plaintext", "plain", "stdout"} | _PROMPT_LANGS
# What may sit between a block and its output fence: nothing but blank
# lines, or one short lead-in sentence ending in a colon ("Output:",
# "You should see:"). Anything longer is prose about something else.
_LEAD_IN = re.compile(r"^[^\n]{1,80}:[*_`\s]*$")
# A line that starts something other than a paragraph: heading (its setext
# underline too), list item, quote, table, thematic break, HTML.
_LIST_ITEM = re.compile(r"(?:[-*+]|\d+[.)])(?:\s|$)")
_NOT_PROSE = re.compile(rf"#|>|\||<|=+$|-+$|([-*_])(?:\s*\1){{2,}}\s*$|{_LIST_ITEM.pattern}")


def prepare_all(blocks: list[Block], markdown: str) -> list[Step]:
    """prepare() for every block, then attach output fences: a block with
    no shown output of its own, followed directly by an output fence, gets
    that fence's lines as its expected output, and the fence is skipped as
    output. Installer and server blocks keep the fence as output but aren't
    compared (a server's output goes to its log)."""
    steps = [prepare(b) for b in blocks]
    lines_md = _lines(markdown.replace("\r\n", "\n"))
    for i in range(len(steps) - 1):
        step, nxt = steps[i], steps[i + 1]
        if step.script is None or step.expected or not _is_output_fence(step.block, nxt.block, lines_md):
            continue
        shown_from = f"output shown for line {step.block.start_line}"
        if step.background:
            steps[i + 1] = replace(nxt, skip_reason=f"{shown_from} (server output, not compared)")
            continue
        if any(is_installer(line) for line in step.script.split("\n")):
            steps[i + 1] = replace(nxt, skip_reason=f"{shown_from} (installer output, not compared)")
            continue
        lines = _lines(nxt.block.text.replace("\r\n", "\n"))
        steps[i] = replace(step, expected=tuple((nxt.block.start_line + j, ln) for j, ln in enumerate(lines)))
        steps[i + 1] = replace(nxt, skip_reason=shown_from)
    return steps


def _is_output_fence(block: Block, nxt: Block, markdown: list[str]) -> bool:
    if block.indented or nxt.indented or nxt.directive is not None or block.headings != nxt.headings:
        return False
    lang = language(nxt.info)
    if lang not in _OUTPUT_LANGS or not nxt.text.strip():
        return False
    # A console fence with prompts in it is code, not output.
    if lang in _PROMPT_LANGS and any(_prompt(ln) for ln in _lines(nxt.text)):
        return False
    # The lines between the first block's closing fence and the second's
    # opening fence (README lines are 1-based).
    start = block.end_line + 1
    between = [ln.strip() for ln in markdown[start : max(start, nxt.start_line - 2)]]
    if any(_NOT_PROSE.match(ln) for ln in between) or _LIST_ITEM.match(markdown[nxt.start_line - 2].strip()):
        return False  # another section, list item, ...: not about this block
    text = "\n".join(between).strip()
    return not text or ("\n\n" not in text and bool(_LEAD_IN.match(text.replace("\n", " "))))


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
        if block.info.strip():
            return Step(block, None, (), f"not shell ({block.info.split()[0]})")
        return Step(block, None, (), "no language tag")
    if lang not in SHELL_LANGS:
        return Step(block, None, (), f"not shell ({lang})")
    if no_run:
        return Step(block, None, (), f"marked not to run ({block.info})")
    if not block.text.strip():
        return Step(block, None, (), "empty block")

    text = block.text.replace("\r\n", "\n")
    lines = _lines(text)
    if all(not ln.strip() or ln.lstrip().startswith("#") for ln in lines) and lang not in _PROMPT_LANGS:
        return Step(block, None, (), "only comments")
    # Prompt style only for console blocks, or when the block's first command
    # line (comments aside) is a prompt with a command. A `$ ` line further
    # down a plain bash block is more likely a heredoc or output.
    first = next((ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")), "")
    m = _prompt(first)
    if lang in _PROMPT_LANGS or (m and (m.group("cmd") or "").strip()):
        return _from_prompts(block, lines)
    numbers = tuple(block.start_line + i for i in range(len(lines)))
    return _with_server(Step(block, text, numbers))


def _from_prompts(block: Block, lines: list[str]) -> Step:
    """Keep prompt lines (minus the prompt) and the lines that continue
    them: after a trailing backslash, inside an open quote, heredoc, `if`,
    loop or `$(`, or after a trailing pipe or && / ||, with any PS2 prompt
    removed. Other lines are the output the README shows.

    Prompts must match the block's prompt: the least indented prompt with a
    command, and its symbol, so indented output such as curl's "  % Total"
    or "  $ 100.00" isn't run, even when it comes first. PS2 prompts are
    removed at that same indentation.

    Shown output lines after a command become the step's expected output,
    except after an installer (its output is illustrative) and lines that
    look like comments ("# ..."), which READMEs use to annotate."""
    script: list[str] = []
    numbers: list[int] = []
    expected: list[tuple[int, str]] = []
    compare = False  # whether output lines here belong to a compared command
    prompts = [m for m in map(_prompt, lines) if m and (m.group("cmd") or "").strip()]
    if not prompts:
        return Step(block, None, (), "no commands after prompts")
    top = min(prompts, key=lambda m: len(m.group("indent")))
    indent, symbol = top.group("indent"), top.group("sym")
    scan: _Scanner | None = None
    for i, line in enumerate(lines):
        readme_line = block.start_line + i
        if scan is not None and scan.needs_more():
            m2 = _PS2.match(line[len(indent):]) if line.startswith(indent) else None
            text = m2.group("rest") or "" if m2 else line
            scan.feed(text)
            compare = compare and not is_installer(text)
            script.append(text)
            numbers.append(readme_line)
            continue
        m = _prompt(line)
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
        scan = _Scanner()
        scan.feed(command)
        script.append(command)
        numbers.append(readme_line)
    if not script:
        return Step(block, None, (), "no commands after prompts")
    return _with_server(Step(block, "\n".join(script) + "\n", tuple(numbers), expected=tuple(expected)))


# Dev servers: commands that run until stopped, which a new user starts and
# leaves running in another terminal (design doc, 3.2 rule 8). Matched
# against the block's last command, after env assignments and a runner
# prefix (`uv run`, `poetry run`, `npx`, ...). Kept short on purpose: grow
# it from what the study finds.
SERVERS: tuple[str, ...] = (
    r"(?:uvicorn|gunicorn|hypercorn|daphne)\b",
    r"(?:python3?\s+-m\s+)?flask\s+run\b",
    r"python3?\s+-m\s+http\.server\b",
    r"python3?\s+(?:\./)?manage\.py\s+runserver\b",
    r"(?:npm|yarn|pnpm)\s+(?:run\s+)?(?:dev|serve)\b",
    r"(?:npm|yarn|pnpm)\s+start\b",
    r"(?:docker\s+compose|docker-compose)\s+up\b(?!.*\s(?:-d|--detach)\b)",
    r"jekyll\s+serve\b",
    r"hugo\s+serv(?:er|e)\b",
    r"mkdocs\s+serve\b",
    r"streamlit\s+run\b",
)
_SERVER = re.compile(
    r"(?:[A-Za-z_]\w*=\S*\s+)*"  # FLASK_APP=app PORT=8000
    r"(?:(?:uv|poetry|pipenv|pdm|hatch|rye)\s+run\s+|bundle\s+exec\s+|npx\s+|exec\s+)?"
    r"(?:" + "|".join(SERVERS) + r")"
)

# A list or pipeline (`cd app && uvicorn`, `uvicorn | tee`), or a server the
# README already sends to the background with `&`.
_NOT_ALONE = re.compile(r"[;|]|&&|(?<![>&])&(?!>)")
# What the two patterns above must not look into: escaped characters,
# quoted strings and comments (`uvicorn app:app  # http://localhost/?a=1&b=2`).
_OPAQUE = re.compile(
    r"""\\\n|(?P<word>\\.|'[^']*'|"(?:\\.|[^"\\])*")|(?<![^\s;|&(])#[^\n]*""", re.DOTALL)


def _with_server(step: Step) -> Step:
    """Mark the step as starting a dev server if its last command is one.
    Only the last: a server in the middle of a block would leave the rest
    of the block waiting on it, as it would in a terminal, and a block that
    starts its server with `&` already runs it in the background."""
    assert step.script is not None
    lines = _lines(step.script)
    start: int | None = None
    scan: _Scanner | None = None
    for i, line in enumerate(lines):
        if scan is not None and scan.needs_more():
            scan.feed(line)
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        start = i
        scan = _Scanner()
        scan.feed(line)
    if start is None:
        return step
    bare = _OPAQUE.sub(lambda m: "_" if m["word"] else " ", "\n".join(lines[start:]))
    command = " ".join(bare.split())
    if not _SERVER.match(command) or _NOT_ALONE.search(command):
        return step
    # Its output goes to the server's log: nothing to compare.
    return replace(step, server_line=start, expected=())


_COMMENT = re.compile(r"^\s*#(?:\s|$)")

_OPENERS = {"if": "fi", "case": "esac", "do": "done", "{": "}"}
_CLOSERS = set(_OPENERS.values())
# After these, the next word is again in command position.
_RESETS = {"then", "else", "elif", "do", "if", "while", "until", "!", "{", "time"}
_LINE_END = re.compile(r"\s*(?:#.*)?\Z")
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
