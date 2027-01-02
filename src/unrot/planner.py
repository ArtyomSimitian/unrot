"""What to do with each code block of a README: run it, start it in the
background, or skip it, always with a reason (docs/design.md, 3.2).

Rules are deterministic and look only at the README's text, so `unrot plan`
needs no Docker and gives the same answer every time.
"""

from __future__ import annotations

import re
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, replace

from unrot.check import is_installer, package_name as _plain
from unrot.checkout import without_blank
from unrot.commands import (cannot_be_commands, is_folder_tree, is_menu, is_shown_output, is_table,
                            looks_like_commands, printed_lines, readme_commands, typed_lines, usage_syntax,
                            without_env_name)
from unrot.installs import (Candidate, LeftOut, alternatives, block_for_contributors, install_in_blocks,
                            install_in_prose, only_pip_installs, prose_block, slug, without)
from unrot.parser import Block, first_heading, inline_code
from unrot.rules import (OTHER_OS, OTHER_SHELL, OTHER_SHELL_LANGS, WINDOWS_LANGS, Exists, Rules, Simple,
                         as_on_unix, commands_by_line, for_other_os, for_other_shell, for_this_os,
                         in_other_shell, project_for_other_os, sets_up_other_shell, split_by_os, unix_venvs)
from unrot.script import (PROMPT_LANGS, SHELL_LANGS, Scanner, asks_for_input, fence_language, from_prompts,
                          language, prompt, shows_a_session, split_lines, statements, with_dollars)
from unrot.shown import ShownFile
from unrot.verdict import sets_up_repo, uses_repo

IN_PROSE = "install command in prose"
USAGE = "usage syntax"
OTHER_WAY = "alternative to line "
CHAT = "typed in an AI assistant"
PRINTED = "not a command"
TYPED = "typed in the program above"
BY_HAND = "noted by hand"
UNKNOWN_COMMENT = "unsupported directive"
RUN, BACKGROUND, SKIP, COULDNT_VERIFY = "run", "background", "skip", "couldn't-verify"

# <!-- unrot: skip -->, "SKIP", "skip: needs db", 'skip "needs db"', "no-run".
# "skip" must be the whole first word: "skip-output" is another directive.
_SKIP = re.compile(r"^(?:skip|no[-_]?run)(?=$|[\s:])[\s:]*(.*)$", re.IGNORECASE | re.DOTALL)
# <!-- unrot: run --> and <!-- unrot: background -->: a maintainer who
# disagrees with a rule.
_FORCE = re.compile(r"^(run|background)$", re.IGNORECASE)


@dataclass(frozen=True)
class Step:
    block: Block
    script: str | None
    """What the runner sources; None if nothing in the block runs."""

    line_map: tuple[int, ...]
    """README line of each script line: line_map[i] is script line i + 1."""

    skip_reason: str | None = None

    server_line: int | None = None
    """0-based script line where a dev server's command starts, if the
    block's last command is one (see SERVERS): the runner starts it in the
    background and waits for it to listen."""

    server_guessed: bool = False
    """Only a --port, a comment's address or the text below says that it is
    a server: `python seed.py --port 5432` isn't one. If it exits with 0
    without listening, it was an ordinary command, and passes as one."""

    server_detached: bool = False
    """The README itself sends that server to the background: `uvicorn app:app &`."""

    server_may_end: bool = False
    """It is a script of package.json (`npm start`), and the README says nothing of a server: it may
    be a program that finishes, or a watcher."""

    unverified: str | None = None
    """Why the block can't be checked here: `placeholder`, `secret`, `GPU`,
    `needs Docker`, `needs your file`, `other OS`. `script` then holds only the commands
    before the one that can't run (None if it is the first)."""

    stop_line: int | None = None
    """With `unverified`: README line of the first command that isn't run."""

    forced: bool = False
    """<!-- unrot: run --> or background: no rule may skip the block or mark
    it `unverified`."""
    left_out: tuple[tuple[int, str], ...] = ()
    """Commands of a block that runs which aren't in `script`, as (README
    line, why): `alternative to line N`, `other OS` or `typed in an AI
    assistant`."""

    brought: tuple[tuple[int, int, str], ...] = ()
    """Lines of a later block that run here, where `left_out` says so: the README
    line of the command they stand in for, their own, and their text."""

    files: tuple[ShownFile, ...] = ()
    """Files the README shows and tells the reader to make, which the block
    needs: written where it starts."""

    readers_folder: tuple[int, str] | None = None
    """The README line of a `cd your-project`, and that name, where `script` has a folder
    of unrot's: what comes next starts something there (rules.READERS_FOLDER)."""

    misspelt: frozenset[str] = frozenset()
    """Files that the README's commands so far name and that aren't there, but one whose name is
    a typo away is: they aren't the reader's own."""

    blank_clone: tuple[int, str] | None = None
    """The README line of a `git clone https://github.com/your-username/demo` in demo's own
    README, and that blank, where `script` has checkout.COPY: it gets the project itself."""

    unix_venv: tuple[tuple[int, int], ...] = ()
    """README lines whose `.venv\\Scripts\\python` is `.venv/bin/python` in
    `script`, each with the line whose comment says so."""

    in_prose: bool = False
    """Not a code block, but an install command in the README's prose:
    `block` is made up around it (installs.prose_block)."""

    @property
    def background(self) -> bool:
        return self.server_line is not None

    expected: tuple[tuple[int, str], ...] = ()
    """Output the README shows for this block, as (README line, text), in
    order: the non-prompt lines of a prompt-style block, or an output fence
    right after the block (see prepare_all). Empty: nothing to compare. With
    `server_guessed`, only for a command that turns out not to be a server."""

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

    @property
    def action(self) -> str:
        if self.unverified is not None:
            return COULDNT_VERIFY
        if self.script is None:
            return SKIP
        return BACKGROUND if self.background else RUN

    @property
    def reason(self) -> str:
        """Why the block gets this action, for `unrot plan`."""
        if self.unverified is not None:
            return f"{self.unverified} at line {self.stop_line}"
        if self.script is None:
            return self.skip_reason or ""
        lang = language(self.block.info)
        if self.in_prose:
            why = IN_PROSE
        elif self.forced:
            why = f"directive: {(self.block.directive or '').lower()}"
        elif self.block.indented:
            why = "looks like commands (indented block)"
        elif not lang:
            why = "looks like commands (no language tag)"
        elif lang in PROMPT_LANGS and not any(map(prompt, split_lines(self.block.text))):
            why = "looks like commands (console, no prompts)"
        else:
            why = f"shell block ({lang})" if lang in SHELL_LANGS else f"an install command (tagged {lang})"
        if self.files:
            why += ", writes " + ", ".join(f"{f.name} from line {f.line}" for f in self.files)
        if self.readers_folder:
            line, name = self.readers_folder
            why += f", in a new folder instead of {name} at line {line}"
        if self.blank_clone:
            why += f", with unrot's copy of the project for the blank address at line {self.blank_clone[0]}"
        why += "".join(f", {lines} left out ({instead})" for lines, instead in in_a_row(self.left_out))
        if self.server_line is not None:
            return f"{why}, starts a server at line {self.readme_line(self.server_line + 1)}"
        if self.expected:
            return f"{why}, output compared with line {self.expected[0][0]}"
        return why


def in_a_row(left_out: Iterable[tuple[int, str]]) -> list[tuple[str, str]]:
    """Lines left out for one reason, as "line 3" or "lines 3-7"."""
    runs: list[tuple[int, int, str]] = []
    for line, why in left_out:
        first = line
        if runs and runs[-1][1:] == (line - 1, why):
            first = runs.pop()[0]
        runs.append((first, line, why))
    return [(f"line {a}" if a == b else f"lines {a}-{b}", why) for a, b, why in runs]


def _unquote(text: str) -> str:
    """'"needs db"' -> 'needs db'; 'skip "a" and "b"' stays as it is."""
    text = " ".join(text.split())
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'" and text[0] not in text[1:-1]:
        return text[1:-1]
    return text


# Fences that hold output, not code: no language, or one that says so. A
# console block without prompts is shown output too.
_OUTPUT_LANGS = {"", "text", "txt", "output", "plaintext", "plain", "stdout"} | PROMPT_LANGS
# What may sit between a block and its output fence: nothing but blank
# lines, or one short lead-in sentence ending in a colon ("Output:",
# "You should see:"). Anything longer is prose about something else.
_LEAD_IN = re.compile(r"^[^\n]{1,80}:[*_`\s]*$")
# A line that starts something other than a paragraph: heading (its setext
# underline too), list item, quote, table, thematic break, HTML.
_LIST_ITEM = re.compile(r"(?:[-*+]|\d+[.)])(?:\s|$)")
_NOT_PROSE = re.compile(rf"#|>|\||<|=+$|-+$|([-*_])(?:\s*\1){{2,}}\s*$|{_LIST_ITEM.pattern}")


# A lead-in that announces output, not a next command ("Then run:") or
# something to type or put in a file ("Tell it what you want:", "Add:").
_SHOWS_OUTPUT = re.compile(r"\b(?:output|outputs|results?|see|prints?|shows?|returns?|displays?|looks? like|"
                           r"responds?|response|get|gives?|yields?|produces?|expected)\b", re.IGNORECASE)
# "To see all options:", but not "To see:" or "Get this output:".
_TO_DO = re.compile(r"(?:then,? )?(?:to|get)\b(?!.*\b(?:outputs?|results?|response|this|following)\b)"
                    r" +\S+ +\S", re.IGNORECASE)


def opens(block: Block, readme: list[str]) -> int:
    """The README line that a block starts at: its ``` or <pre>, if that is above its text."""
    at = block.start_line
    above = "" if at == 1 else readme[at - 2] if at <= len(readme) else "```"
    return at - (not block.indented and re.search(r"```|~~~|<pre", above, re.IGNORECASE) is not None)


def prepare_all(blocks: list[Block], markdown: str, exists: Exists | None = None,
                skip_lines: Collection[int] = (), stop_lines: Collection[int] = (),
                own: Collection[str] = (), has_go: Exists | None = None,
                programs: Collection[str] = (), publishes: bool = True) -> list[Step]:
    """prepare() for every block, then the rules that need more than one
    block, each on what the one before it left. `skip_lines` and `stop_lines`
    are README lines that a person said more about than these rules can tell:
    the block with such a line is skipped, as with a directive, or its script
    ends before the command there, `unverified`. `own` is what the repo's
    package is called, `has_go` whether a folder of it may hold a Go program, `programs`
    the commands that it has, `publishes` whether it has a package that others install.

    1. blocks for another OS are skipped, or all of them if the project
       itself is for another OS (rules.py), and blocks for another shell;
    2. of several ways to install a package, one is kept (installs.py);
       before 3 and 4, so that `brew install x` can give way to a later
       `pip install x` where the block needs x, and `docker run x` can be
       an alternative, not a block that needs Docker;
    3. commands for another OS are dropped (rules.py);
    4. a script ends before the first command that needs something this
       machine doesn't have (rules.py; `exists` says which files the repo
       has);
    5. output fences are attached: a block with no shown output of its own,
       followed directly by an output fence, gets that fence's lines as its
       expected output, and the fence is skipped as output. Installer and
       server blocks keep the fence as output but aren't compared (a
       server's output goes to its log), unless the server is only a guess;
    6. an install command that is only in prose becomes a step, unless the
       project is for another OS."""
    markdown = markdown.replace("\r\n", "\n").replace("\r", "\n")  # the parser's line ends
    if skip_lines:  # the line with the ``` will do: it is the one that the report names
        lines = split_lines(markdown)
        starts = {opens(b, lines): b.start_line for b in blocks}
        skip_lines = [starts.get(line, line) for line in skip_lines]
    blocks = [replace(b, directive=f"skip: {BY_HAND}")
              if any(b.start_line <= line <= b.end_line for line in skip_lines) else b for b in blocks]
    programs = {p.lower() for name in (*own, *programs) for p in (name, name.replace("-", "_"))}
    # What the shell-tagged blocks run tells which untagged ones are commands.
    tagged = [s.script for b in blocks if language(b.info)
              and (s := prepare(b, programs=programs)).script is not None]
    names = readme_commands(tagged, markdown)
    steps = [prepare(b, names, programs) for b in blocks]
    if venvs := unix_venvs(blocks):
        steps = [_as_on_unix(s, venvs) for s in steps]
    not_for_us = project_for_other_os(markdown)
    steps = [Step(s.block, None, (), OTHER_OS) if s.script is not None and not s.forced
             and (not_for_us or for_other_os(s.block)) else s for s in steps]
    title = first_heading(markdown, "h1")
    steps = [Step(s.block, None, (), OTHER_SHELL) if s.script is not None and not s.forced
             and (for_other_shell(s.block, above, title) or in_other_shell(
                 s.script, "\n".join([title, *s.block.headings, s.block.prose_before or ""]))) else s
             for above, s in zip([None, *blocks], steps, strict=False)]
    steps = [_for_this_shell(s) for s in steps]
    steps = [_for_this_os(s) for s in _without_uninstalls(
        _without_alternatives(steps, exists, programs), own, programs)]
    lines_md = split_lines(markdown)
    steps = [_with_told_server(s, lines_md) for s in steps]  # server patterns are in prepare()
    has_address = any(_ADDRESSES.search(line[:2000]) for line in lines_md)
    steps = [_with_npm_script(s, lines_md, has_address) for s in steps]
    rules = Rules(blocks, markdown, exists, uses_repo(markdown), own, has_go,
                  None if publishes else sets_up_repo)
    steps = _not_after_another(
        [_until_unverified(rules, _with_own_copy(s, own), stop_lines) for s in steps])
    steps = _with_shown_output(steps, lines_md)
    if not not_for_us:
        steps = _with_prose_install(steps, markdown, own)
    noted = {*skip_lines, *stop_lines}
    for line in noted:
        if not any(s.block.start_line <= line <= s.block.end_line for s in steps):
            raise ValueError(f"line {line} isn't in a code block")
    return [Step(s.block, None, (), f"directive: skip ({BY_HAND})")
            if s.in_prose and s.block.start_line in noted else s for s in steps]


def _with_shown_output(steps: list[Step], lines_md: list[str]) -> list[Step]:
    """Attach output fences: see prepare_all."""
    steps = list(steps)
    for i in range(len(steps) - 1):
        step, nxt = steps[i], steps[i + 1]
        if (step.script is None and step.unverified is None) or step.expected or _prints_nothing(step) or (
                step.unverified is None and shows_a_session(split_lines(step.block.text))):
            continue  # what the block prints is in it already, compared or not
        lead_in = _output_fence_lead_in(step.block, nxt.block, lines_md)
        if lead_in is None or _is_other_option(step, nxt, lead_in) or (
                nxt.action != SKIP and _is_next_command(step, nxt, lead_in)):
            continue
        if lead_in and not _SHOWS_OUTPUT.search(lead_in):
            continue  # "Then tell it what you want:", "Add to the file:"
        if not lead_in and is_folder_tree(split_lines(nxt.block.text)) and not (
                _TREE.search(step.block.text)):
            steps[i + 1] = Step(nxt.block, None, (), FOLDER_TREE)
            continue  # what the command leaves behind, more often than what it prints
        nxt = Step(nxt.block, None, ())
        shown_from = f"output shown for line {step.block.start_line}"
        if step.unverified is not None or step.script is None:
            steps[i + 1] = replace(nxt, skip_reason=f"{shown_from} (not run to the end, not compared)")
            continue
        if step.background and not step.server_guessed and not step.server_may_end:
            steps[i + 1] = replace(nxt, skip_reason=f"{shown_from} (server output, not compared)")
            continue
        lines = step.script.split("\n")
        ends = "\n".join("\n".join(lines[a:b]) for a, b in statements(step.script)[-1:])
        # `pip install x`, then `x --version`: it is x's. Of tests, only how many there are changes.
        if any(map(is_installer, ends.split("\n"))) or (
                _RUNS_TESTS.search(ends) and any(map(is_installer, lines))):
            steps[i + 1] = replace(nxt, skip_reason=f"{shown_from} (installer output, not compared)")
            continue
        lines = split_lines(nxt.block.text.replace("\r\n", "\n"))
        if any(map(asks_for_input, lines)):
            steps[i + 1] = replace(nxt, skip_reason=f"{shown_from} (with input, not compared)")
            continue
        steps[i] = replace(step, expected=tuple((nxt.block.start_line + j, ln) for j, ln in enumerate(lines)))
        steps[i + 1] = replace(nxt, skip_reason=shown_from)
    return steps


_SILENT = {"", "cd", "chmod", "cp", "export", "ln", "mkdir", "mv", "touch"}


def _prints_nothing(step: Step) -> bool:
    """`cp .env.example .env`: a fence below it isn't what it prints, but what to
    put in the file, say."""
    commands = [c for _, line in commands_by_line(split_lines(step.script or "")) for c in line]
    return bool(commands) and all(c.name in _SILENT and not any(
        re.match(r"-\w*v|--verbose", a) for a in c.args()) for c in commands)


_RUNS_TESTS = re.compile(r"(?:^|[\s/])(?:py\.?test|tox|nox|unittest|test)(?=\s|$)", re.MULTILINE)
FOLDER_TREE = "a drawing of folders, not commands"
_TREE = re.compile(r"\b(?:tree|eza|exa|lsd)\b")


def _is_other_option(step: Step, nxt: Step, lead_in: str) -> bool:
    """Whether the next fence is skipped for what it is, or is the same step
    for another OS ("On Windows:"), and so isn't this one's output."""
    if _SHOWS_OUTPUT.search(lead_in):
        return False
    reason = nxt.skip_reason or ""
    return (reason in (OTHER_OS, OTHER_SHELL, USAGE) or reason.startswith(OTHER_WAY)
            or (for_other_os(nxt.block) and not for_other_os(step.block)))


def _without_alternatives(steps: list[Step], exists: Exists | None, programs: Collection[str]) -> list[Step]:
    """A README that offers one package through several installers: keep the
    first one the image can run (installs.alternatives)."""
    left_out = alternatives(
        [None if s.script is None else Candidate(s.script, s.line_map, s.block.headings,
                                                      s.block.prose_before or "", s.forced) for s in steps],
        [s.block.headings for s in steps], exists or (lambda _: False), programs)
    return [_leave_out(s, left_out[i]) if i in left_out and not s.forced else s for i, s in enumerate(steps)]


UNINSTALLS = "uninstalls what later steps use"
_UNINSTALL = re.compile(
    r"(?:sudo )?(?:(?:(?:python[\d.]* -m |uv )?pip3?|pipx|uv tool) uninstall"
    r"|(?P<tool>npm|pnpm|yarn|bun|cargo)(?: global)?(?: -g| --global)? (?:uninstall|remove|rm))"
    r"(?P<what>(?:\s+[^\s&|;<>()]+)+)")


def _without_uninstalls(steps: list[Step], own: Collection[str], programs: Collection[str]) -> list[Step]:
    """"Uninstall: `pip uninstall demo`", above steps that run `demo`: nobody
    does that in the order of the README, unless they install it again. Nor is the
    project uninstalled as the last step: what the README shows of it is checked after that."""
    out = list(steps)
    if not any(_UNINSTALL.search(s.script or "") for s in steps):
        return out
    ours = {*map(_plain, own)}
    runs = [[c for _, commands in commands_by_line(split_lines(s.script or "")) for c in commands]
            for s in steps]
    for i, s in reversed([*enumerate(steps)]):
        below = [c for step, run in zip(out[i + 1:], runs[i + 1:], strict=True) if step.script for c in run]
        out[i] = s = _without_last_uninstalls(s, below, ours, programs)
        lines = [ln.strip() for ln in (s.script or "").replace("\\\n", " ").split("\n")]
        lines = [re.sub(r"(?<!\s)\s+#.*", "", ln) for ln in lines if ln and not ln.startswith("#")]
        if s.forced or not lines or not all(map(_UNINSTALL.fullmatch, lines)):
            continue
        found = [m for ln in lines if (m := _UNINSTALL.fullmatch(ln))]
        names = _uninstalled(found)
        last = names and names <= ours and any(runs[:i]) and not below
        if names & ours:
            names |= {*map(_plain, programs)}  # HTTPie's is `http`
        if _runs_next(names, below, {m["tool"] for m in found}):
            out[i] = Step(s.block, None, (), UNINSTALLS)
        elif last:
            out[i] = Step(s.block, None, (), "uninstalls the project")
    return out


def _without_last_uninstalls(step: Step, later: list[Simple], ours: Collection[str],
                             programs: Collection[str]) -> Step:
    """"Upgrading and removing": `pip install -U demo`, then `pip uninstall demo`, above steps that run it.
    A reader does the first. Only the uninstalls that end a block: what comes after one may need it."""
    lines = split_lines(step.script or "")
    at = [n for n, line in enumerate(lines) if line.strip() and not line.lstrip().startswith("#")]
    gone: list[int] = []
    while at and not step.forced and (
            m := _UNINSTALL.fullmatch(re.sub(r"(?<!\s)\s+#.*", "", lines[at[-1]].strip()))) and (
            len(at) == 1 or not lines[at[-2]].rstrip().endswith(("\\", "&&", "|"))):
        names = _uninstalled([m])
        if names & {*ours}:
            names |= {*map(_plain, programs)}
        if not _runs_next(names, later, {m["tool"]}):
            return step
        gone.append(at.pop())
    if not at or not gone:
        return step  # all of it: _without_uninstalls sees to that
    rest = _only(step, [n for n in range(len(lines)) if n not in gone])
    return _with_server(replace(rest, left_out=step.left_out + tuple(
        (step.line_map[n], UNINSTALLS) for n in reversed(gone))))


def _uninstalled(found: list[re.Match[str]]) -> set[str]:
    return {_plain(w.rpartition("/")[2]) for m in found for w in m["what"].split()
            if w[0].isalnum() or w[0] == "@"}


def _runs_next(names: Collection[str], commands: Iterable[Simple], tools: Collection[str | None]) -> bool:
    """Whether one of the programs is run before it's installed. `tools`, npm and the like, don't
    install a program that another package has put there: after one of their installs, nobody knows."""
    for c in commands:
        words = [c.name, *c.args()]
        if words[:2] in (["uv", "run"], ["poetry", "run"]):
            words = words[2:]
        if words[:1] and words[0] in ("python", "python3") and words[1:2] == ["-m"]:
            words = words[2:]
        if words and _plain(words[0]) in names:
            return True
        if {"install", "add", "i"} & {*words[:4]} and (words[0] in tools or any(
                _plain(re.split(r"[\[<>=~!@]", w.rpartition("/")[2])[0]) in names for w in words)):
            return False
    return False


def _leave_out(step: Step, left: list[LeftOut]) -> Step:
    assert step.script is not None
    script, line_map = without(step.script, step.line_map, left)
    # A `brew install x` is no way to install x here, whatever comes later.
    here = for_this_os(split_lines(step.script))
    if all(not ln.strip() or ln.lstrip().startswith("#") for ln in script.split("\n")):
        return Step(step.block, None, (), f"{OTHER_WAY}{left[0].instead}" if here else OTHER_OS)
    if split_by_os(split_lines(script)) == ([], None) and (
            first := next((p for p in left if p.first in here), None)):
        # Its way for Linux is left out, and only the one for Windows is still there.
        return Step(step.block, None, (), f"{OTHER_WAY}{first.instead}")
    gone = {i for p in left for i in range(p.first, p.last + 1)}
    rest = _only(step, [i for i in range(len(step.line_map)) if i not in gone])
    out = replace(rest, script=script, line_map=line_map, left_out=step.left_out + tuple(
        (step.line_map[p.first], f"{OTHER_WAY}{p.instead}" + (", which runs here" if p.run else ""))
        for p in left), brought=tuple(
        (step.line_map[p.first], line, text) for p in left for text, line in p.run or ()))
    return _with_server(out)


def _with_prose_install(steps: list[Step], markdown: str, own: Collection[str]) -> list[Step]:
    """If no code block installs anything but a sentence does ("install it
    with `pip install x`"), a reader runs that: add it as a step of its own,
    where it stands in the README."""
    blocks = [s.block for s in steps]
    code = None
    if not install_in_blocks(blocks):
        code = install_in_prose(inline_code(markdown), markdown, names=own)
    if code is None and not install_in_blocks(blocks, {slug(first_heading(markdown)), *own} - {""},
                                              stays=_calls_what_uvx_runs(steps)):
        # Its own, though it is in a table, or beside a `docker run` of its image.
        code = (install_in_prose(inline_code(markdown), markdown, only_own=True, names=own)
                or install_in_prose(inline_code(markdown, tables=True), markdown, only_own=True, names=own))
    if code is None and own and not install_in_blocks(
            [s.block for s in steps if not (s.skip_reason or "").endswith("not commands")],
            {slug(first_heading(markdown)), *own} - {""}, stays=_calls_what_uvx_runs(steps), others=False):
        # Its own by its exact name, beside an `apt install ffmpeg`.
        code = (install_in_prose(inline_code(markdown, own=own), markdown, only_own=True, names=own,
                                 exactly=True)
                or install_in_prose(inline_code(markdown, tables=True), markdown, only_own=True, names=own,
                                    exactly=True))
    if code is None:
        return steps
    block = prose_block(code, index=len(steps))
    at = next((i for i, s in enumerate(steps) if s.block.start_line > code.line), len(steps))
    return [*steps[:at], Step(block, block.text, (code.line,), in_prose=True), *steps[at:]]


def _calls_what_uvx_runs(steps: list[Step]) -> bool:
    """Whether a README that shows `uvx demo init` also has a plain `demo run`,
    which only works once demo is installed."""
    # `uvx --from x demo` runs demo, `uvx demo@latest` too.
    scripts = "\n".join(s.script or s.block.text for s in steps if s.skip_reason is None)
    ran = {m[1].partition("@")[0] for m in _UVX.finditer(scripts) if m[1]}
    return any(c.name in ran for _, line in commands_by_line(split_lines(scripts)) for c in line)


_UVX = re.compile(r"\buvx (?:(?:--from|--with|--python|-p) \S+ |(?!--from |--with |--python |-p )-\S+ )*"
                  r"([A-Za-z][\w.-]*(?:@\S+)?|)")  # or nothing, so that no option is read twice


_A_FOLDER = r"(?:folder|directory|dir|root|repo(?:sitory)?|clone|checkout|project)\b"
# "Change into the new folder and install", "in the repository's root", "# cd demo"
_SAYS_TO_ENTER = re.compile(
    r"\b(?:chang(?:e|ing)|go(?:ing)?|switch(?:ing)?|mov(?:e|ing)|navigat(?:e|ing)|enter(?:ing)?)\b"
    rf"[^.\n]{{0,60}}\b{_A_FOLDER}"
    rf"|\b(?:in|inside|into|within)\b[^.\n]{{0,40}}\b{_A_FOLDER}"
    r"|\bfrom\b[^.\n]{0,40}\b(?:folder|directory|root)\b"
    r"|\bcd\b", re.IGNORECASE)


def outside_the_clone(step: Step) -> int | None:
    """README line of a `pip install .` right after a `git clone` in one block, with no `cd` in between.
    Not if the text or a comment says to go there, or the prompt shows another folder by then."""
    cloned = False
    prompts = [prompt(ln) for ln in split_lines(step.block.text)]
    lines = [m["cmd"] or "" if m else ln for m, ln in zip(prompts, split_lines(step.block.text), strict=True)]
    where = [m["who"] if m else None for m in prompts]
    comments = [ln for ln in lines if ln.lstrip().startswith("#")]
    if _SAYS_TO_ENTER.search("\n".join([step.block.prose_before or "", *comments])):
        return None
    at = 0
    for first, commands in commands_by_line(lines):
        for c in commands:
            args = [a for a in c.args() if not a.startswith("-")]
            if c.name == "git" and args[:1] == ["clone"]:
                cloned, at = len(args) == 2, first  # not into a folder that it names, which may be this one
            elif c.name in ("cd", "pushd", "chdir", "Set-Location") or where[first] != where[at]:
                cloned = False
            elif cloned and c.name in ("pip", "pip3") and args[:1] == ["install"] and (
                    len(args) == 2 and re.fullmatch(r"\.(?:\[[^\]]*\])?", args[1])):
                return step.block.start_line + first
    return None


def notes(steps: list[Step]) -> list[str]:
    """What the report says about the README as a whole."""
    found = [f"not copy-pasteable: the install command on line {s.block.start_line} is in prose, "
             "not in a code block" for s in steps if s.in_prose]
    found += [f"unrot doesn't know the comment above line {s.block.start_line}, only skip, run and "
              "background, so it left that block out"
              for s in steps if (s.skip_reason or "").startswith(f"{UNKNOWN_COMMENT}: ")]
    found += [f"the unrot comment on line {s.block.start_line + i} is inside the code block, where it does "
              "nothing: put it above the block" for s in steps if language(s.block.info) in ("", *SHELL_LANGS)
              for i, line in enumerate(split_lines(s.block.text)) if _COMMENT_INSIDE.match(line)]
    found += [f"the unrot comment on line {line} does nothing: put it on a line of its own right above the "
              "code block, with no text or heading in between" for s in steps for line in s.block.lost]
    found += [f"line {line} installs from the folder the reader is in, but the `git clone` above it makes a "
              "new one, and nothing enters it: a `cd` is missing"
              for s in steps if (s.skip_reason or "").startswith(OTHER_WAY)
              and (line := outside_the_clone(s)) is not None]
    found += [f"for `cd {name}` on line {line}, unrot has a new git repository without any code: what the "
              "commands after it do in a project with code isn't checked"
              for line, name in (s.readers_folder for s in steps if s.readers_folder and s.script)]
    blanks = [s.blank_clone for s in steps if s.blank_clone and s.blank_clone[0] in s.line_map]
    found += [f"`{blank}` in the address of the `git clone` on line {line} is a blank for the reader to fill "
              "in, and unrot took its own copy of the project: the README should have the real address"
              for line, blank in blanks]
    windows = [pair for s in steps for pair in s.unix_venv if s.script and pair[0] in s.line_map]
    for said in dict.fromkeys(said for _, said in windows):
        at = [line for line, by in windows if by == said]
        found.append(f"line{'s' * (len(at) > 1)} {', '.join(map(str, at))} "
                     f"{'have' if len(at) > 1 else 'has'} the path of a program in a virtual environment on "
                     f"Windows: unrot takes the one for macOS and Linux, as the comment on line {said} says")
    if (line := apt_without_update(steps)) is not None:
        if (update := _update_not_run(steps, line)) is not None:
            found.append(f"the `apt update` on line {update} isn't run here: unrot runs one before "
                         f"the `apt install` on line {line}")
        else:
            found.append(f"no `apt update` before the `apt install` on line {line}: unrot runs one first, "
                         "but on a fresh server or container the install would fail")
    return found


_COMMENT_INSIDE = re.compile(r"\s*<!--[-\s]*unrot(?:\s*:|\s+(?:skip|run|background)\b)", re.IGNORECASE)
_APT_UPDATE = re.compile(r"\bapt(?:-get)?\s{1,9}(?:-\S{1,60}\s{1,9}){0,5}update\b")


def _update_not_run(steps: list[Step], before: int) -> int | None:
    """README line of an `apt update` above that one, in a shell block or a
    part of one that isn't run."""
    for step in steps:
        lang = language(step.block.info)
        if lang and lang not in SHELL_LANGS:
            continue
        for i, line in enumerate(split_lines(step.block.text), step.block.start_line):
            if (i < before and i not in step.line_map and not line.lstrip().startswith("#")
                    and _APT_UPDATE.search(line)):
                return i
    return None


_RUN_ANOTHER = {"xargs", "timeout", "nice"}
_APT = {"apt", "apt-get", "add-apt-repository"}


def _behind(command: Simple, depth: int = 0) -> Iterator[list[str]]:
    """The command's words, its name without a folder; or those of the
    command that it runs: `xargs sudo apt-get install`, `sh -c "..."`."""
    words = [w.text for w in command.words]
    names = [w.rsplit("/", 1)[-1] for w in words]
    at = 0
    if names[:1] and names[0] in _RUN_ANOTHER:  # past its options, which may have values
        at = next((i for i, n in enumerate(names) if n in _APT or n in ("sh", "bash")), 0)
    if names[at:at + 1] in (["sh"], ["bash"]) and depth < 3:
        script = next((i for i, w in enumerate(words) if i > at and re.match(r"-[a-z]*c$", w)), len(words))
        for text in words[script + 1:script + 2]:
            for _, commands in commands_by_line(split_lines(text)):
                for c in commands:
                    yield from _behind(c, depth + 1)
        return
    if words:
        yield [names[at], *words[at + 1:]]


def apt_without_update(steps: list[Step]) -> int | None:
    """README line of the first `apt install` that runs with no `apt update`
    before it. An Ubuntu desktop refreshes its package lists by itself; the
    image has none, so unrot has to (ShellSession.update_apt)."""
    for step in steps:
        for start, commands in commands_by_line(split_lines(step.script or "")):
            for name, *args in (words for c in commands for words in _behind(c)):
                if name in ("apt", "apt-get"):
                    if "update" in args:
                        return None
                    if "install" in args:
                        return step.line_map[start]
                # These two update by themselves.
                elif name == "add-apt-repository" or any("deb.nodesource.com/setup_" in a for a in args):
                    return None
    return None


def _as_on_unix(step: Step, venvs: dict[str, int]) -> Step:
    """With the programs of a venv called as the README says for macOS or Linux
    (rules.unix_venvs)."""
    if step.script is None:
        return step
    lines = [as_on_unix(line, venvs) for line in split_lines(step.script)]
    changed = tuple((at, said) for at, (_, said) in zip(step.line_map, lines, strict=True)
                    if said is not None)
    if not changed:
        return step
    return _with_server(replace(step, script="".join(f"{line}\n" for line, _ in lines), unix_venv=changed))


def _for_this_os(step: Step) -> Step:
    """Without the commands for another OS."""
    if step.script is None or step.forced:
        return step
    lines = split_lines(step.script)
    keep, stop = split_by_os(lines)
    if stop is not None:
        cut = _only(step, keep) if keep else Step(step.block, None, ())
        return replace(cut, unverified=OTHER_OS, stop_line=step.line_map[stop], left_out=step.left_out)
    if len(keep) == len(lines):
        return step
    if not keep:
        return Step(step.block, None, (), OTHER_OS)
    # The last command may have changed, so look for a server again.
    gone = {i for i, ln in enumerate(lines) if ln.strip() and not ln.lstrip().startswith("#")} - set(keep)
    left_out = tuple((step.line_map[i], OTHER_OS) for i in sorted(gone) if i - 1 not in gone)
    return _with_server(replace(_only(step, keep), left_out=step.left_out + left_out))


def _for_this_shell(step: Step) -> Step:
    """Without the commands that set up another shell, as in a block with a line for bash, zsh and fish."""
    if step.script is None or step.forced:
        return step
    lines = split_lines(step.script)
    spans = statements(step.script)
    gone = {at: end for at, end in spans if sets_up_other_shell("\n".join(lines[at:end]))}
    if not gone:
        return step
    if len(gone) == len(spans):
        return Step(step.block, None, (), OTHER_SHELL)
    without = {i for at, end in gone.items() for i in range(at, end)}
    left_out = tuple((step.line_map[at], OTHER_SHELL) for at in gone)
    return _with_server(replace(_only(step, [i for i in range(len(lines)) if i not in without]),
                                left_out=step.left_out + left_out))


# `/plugin install x`, `/claude-seo:audit`: typed in Claude Code and the
# like. No program sits right in the root folder.
_CHAT_COMMAND = re.compile(r"/[A-Za-z][\w-]*(?::[\w-]+)*")


def _without_chat_commands(step: Step) -> Step:
    """Without the commands for an AI assistant, which READMEs also put in
    shell blocks."""
    lines = split_lines(step.script or "")
    spans = list(commands_by_line(lines))
    chat = {first for first, commands in spans if commands and _CHAT_COMMAND.fullmatch(commands[0].name)}
    if not chat:
        return step
    if len(chat) == len(spans):
        return Step(step.block, None, (), CHAT)
    starts = [first for first, _ in spans]
    # A command goes on up to the next one; a comment in between stays.
    keep = [i for i, line in enumerate(lines) if line.lstrip().startswith("#") or not line.strip()
            or starts[max(bisect_right(starts, i) - 1, 0)] not in chat]
    left_out = tuple((step.line_map[i], CHAT) for i in sorted(chat))
    return replace(_only(step, keep), left_out=step.left_out + left_out)


def _with_own_copy(step: Step, own: Collection[str]) -> Step:
    """`git clone https://github.com/your-username/demo`, `cd demo`, in demo's own README:
    unrot has the project, so what comes next can run. Not for contributors, who have
    a fork of their own to name."""
    if step.script is None or step.forced or "git clone" not in step.script or (
            block_for_contributors(step.block)):
        return step
    lines = split_lines(step.script)
    for i, line in enumerate(lines):
        if found := without_blank(line, own):
            lines[i], blank = found
            return replace(step, script="".join(f"{ln}\n" for ln in lines),
                           blank_clone=(step.line_map[i], blank))
    return step


def _until_unverified(rules: Rules, step: Step, stop_lines: Collection[int] = ()) -> Step:
    """End the script before the first command that needs something this
    machine doesn't have, or that is on one of `stop_lines`."""
    if step.script is None:
        return step
    found = rules.check(step.script, step.line_map, forced=step.forced)
    if rules.files:
        step = replace(step, files=tuple(rules.files.values()))
    if rules.misspelt:
        step = replace(step, misspelt=frozenset(rules.misspelt))
    if rules.readers_folder and not step.forced:
        at, name, instead = rules.readers_folder
        lines = split_lines(step.script or "")
        lines[at] = instead
        step = replace(step, script="".join(f"{ln}\n" for ln in lines),
                       readers_folder=(step.line_map[at], name))
    if found is not None and step.forced:
        found = None
    # The command with that line in it, which may start above, or the next one below a comment.
    spans = statements(step.script or "") if stop_lines else []
    noted = []
    for i, line in enumerate(step.line_map):
        if spans and line in stop_lines:
            at = bisect_left(spans, i, key=lambda span: span[1] - 1)
            if at == len(spans):
                raise ValueError(f"no command is on line {line} or below it in its code block")
            noted.append(spans[at][0])
    if noted and (found is None or min(noted) <= found[0]):
        found = min(noted), BY_HAND
    if found is None:
        return step
    stop, reason = found
    cut = _only(step, list(range(stop)))
    if all(not ln.strip() or ln.lstrip().startswith("#") for ln in split_lines(cut.script or "")):
        cut = Step(step.block, None, ())
    # Not a server: the block's real last command isn't in the script.
    return replace(cut, unverified=reason, stop_line=step.line_map[stop], brought=step.brought)


def _only(step: Step, keep: list[int]) -> Step:
    """The step with only these script lines, and the output shown for
    them: shown output belongs to the command above it."""
    lines = split_lines(step.script or "")
    line_map = tuple(step.line_map[i] for i in keep)
    kept, starts = set(line_map), sorted(step.line_map)
    expected = tuple((at, text) for at, text in step.expected
                     if starts[bisect_right(starts, at) - 1] in kept)
    return replace(step, script="".join(f"{lines[i]}\n" for i in keep), line_map=line_map,
                   expected=expected, server_line=None, server_guessed=False, server_detached=False)


def _is_next_command(step: Step, nxt: Step, lead_in: str) -> bool:
    """Whether a fence that looks like commands is the next step, not the
    output of the one before it. Directly below a command that isn't an
    installer, "demo done" may be either: only a well-known command counts."""
    if lead_in:  # "To see all options, run:" announces a command too
        return bool(_TO_DO.match(lead_in))
    return (any(is_installer(line) for line in (step.script or "").split("\n"))
            or looks_like_commands(split_lines(nxt.block.text)))


def _output_fence_lead_in(block: Block, nxt: Block, markdown: list[str]) -> str | None:
    """The text between a block and the output fence right after it, usually
    "" or a sentence like "Output:"; None if `nxt` isn't such a fence."""
    if block.indented or nxt.indented or nxt.directive is not None or block.headings != nxt.headings:
        return None
    lang = language(nxt.info)
    if lang not in _OUTPUT_LANGS or not nxt.text.strip():
        return None
    # A console fence with prompts in it is code, not output.
    if lang in PROMPT_LANGS and any(prompt(ln) for ln in split_lines(nxt.text)):
        return None
    # The lines between the first block's closing fence and the second's
    # opening fence (README lines are 1-based).
    start = block.end_line + 1
    between = [ln.strip() for ln in markdown[start : max(start, nxt.start_line - 2)]]
    if any(_NOT_PROSE.match(ln) for ln in between) or _LIST_ITEM.match(markdown[nxt.start_line - 2].strip()):
        return None  # another section, list item, ...: not about this block
    text = "\n".join(between).strip()
    if text and ("\n\n" in text or not _LEAD_IN.match(text.replace("\n", " "))):
        return None
    return text


# In "demo run [--port PORT]", what the reader may add. Not a test without its space: `x && [-f y ]`.
_OPTIONAL = re.compile(r"(?<=[^\s;&|!({])(?<!\bif)(?<!\bwhile)[ \t]+"
                       r"\[--?[A-Za-z][^\[\]\n`]{0,80}\](?=[ \t]|$)")
# What is left when it wasn't all: "[-x [NAME]]", "--one | --two".
_MORE_USAGE = re.compile(r"\s\[+-|\|\s*-")


def without_optional(script: str) -> str:
    """Without its options in square brackets, which a shell takes for a
    pattern of file names, and passes on as they are."""
    if "<<" in script or re.search(r"(?im)^[^\S\n]*(?:usage:|\[[-<])", script):
        return script
    lines = []
    for line in script.split("\n"):
        found = _OPTIONAL.search(line)
        before = line[:found.start()] if found else ""
        # Not in a comment or in quotes, nor where the value of an option goes.
        if found and not re.search(r"(?:^|\s)#|(?:^|\s)-\S*$", before) and not (
                before.count('"') % 2 or before.count("'") % 2):
            line = _OPTIONAL.sub("", line)
            if _MORE_USAGE.search(line):
                return script
        lines.append(line)
    return "\n".join(lines)


# "OR" on a line of its own between two commands. Or a note there that lacks its "#": "or from a
# clone:", "// or with pip".
_ONLY_OR = re.compile(r"[\s*_-]*(?:or|或者?|または)[\s*_:：-]*$"
                      r"|\s*or [^\n\"'`$|&;=]{1,80}:\s*$|\s*//\s", re.IGNORECASE)


# "Or add it to your `requirements.txt`:", "requirements.txt:", above the package's bare name
_FOR_A_FILE = re.compile(
    r"(?:^\W*(?:(?:or|in|your|the),? ){0,3}|\b(?:(?<!\bto )(?:add|put|include|append|insert|list|paste|place)"
    r"|(?:add|put|include|insert) (?:it|them|this|these))\b[^.:;]*"
    r"\b(?:to|in|into) (?:\w+ ){0,3})[`*_\"'\[]*(?:requirements[\w-]*\.(?:txt|in)|pyproject\.toml|Pipfile"
    r"|setup\.(?:py|cfg))\b(?:\]\([^()\s]*\))?[`*_\"']*(?: file)?\W*$", re.IGNORECASE)
# "or by adding it to your `plugin_requirements.txt` (for Docker):"
_REST = r"(?:(?!\b(?:run|start|then|install)\b)(?:[^.\n]|\.(?=\w)))*"
_ONTO_A_LIST = re.compile(
    rf"(?<!\bto )\b(?:add|put|includ|append|insert|list|past|plac)(?:e|ing)?\b{_REST}"
    rf"\b(?:to|in|into)\b{_REST}\b\w*requirements(?:[\w-]*\.(?:txt|in)\b| file\b){_REST}$", re.IGNORECASE)
_FILE_NAME = re.compile(r"\s*#\s*(?:[\w./-]*/)?[\w-]*requirements[\w-]*\.(?:txt|in)\s*$")
_PACKAGE = re.compile(r"\s*(?:#.*|[A-Za-z][\w.-]*(?:\[[\w,.-]+\])?)?\s*")


def prepare(block: Block, names: frozenset[str] = frozenset(), programs: Collection[str] = ()) -> Step:
    """One block on its own. `names`: commands this README is known to use,
    for blocks with no language to go by (commands.readme_commands). `programs`:
    those of the repo, which are no output of another one."""
    forced = None
    if block.directive is not None:
        m = _SKIP.match(block.directive)
        if m:
            reason = _unquote(m.group(1))
            return Step(block, None, (), f"directive: skip{f' ({reason})' if reason else ''}")
        forced = _FORCE.match(block.directive.strip())
        if not forced:
            # Skipping says so, where running it the wrong way would give a
            # wrong verdict.
            return Step(block, None, (), f"{UNKNOWN_COMMENT}: {' '.join(block.directive.split())}")
    lang, no_run = fence_language(block.info)
    # A directive can't turn Python into shell.
    if lang not in SHELL_LANGS and not (forced and lang in _OUTPUT_LANGS) and block.info.strip() \
            and not only_pip_installs(block):
        what = (OTHER_OS if lang in WINDOWS_LANGS else
                OTHER_SHELL if lang in OTHER_SHELL_LANGS else "not shell")
        return Step(block, None, (), f"{what} ({lang or block.info.split()[0]})")
    if no_run and not forced:
        return Step(block, None, (), f"marked not to run ({block.info})")
    if not block.text.strip():
        return Step(block, None, (), "empty block")

    text = block.text.replace("\r\n", "\n")
    lines = split_lines(text)
    if lang in SHELL_LANGS:
        lines = without_env_name(with_dollars(lines), {*names, *programs})
        if any(map(_ONLY_OR.match, lines)):  # not in a text in quotes or a heredoc
            alone = {start for start, end in statements("\n".join(lines)) if end == start + 1}
            lines = [f"# {ln.strip()}" if i in alone and _ONLY_OR.match(ln) else ln
                     for i, ln in enumerate(lines)]
        text = "\n".join(lines) + "\n" * text.endswith("\n")
    # No shell language, or console without prompts: may be output or prose.
    prompts = lang in PROMPT_LANGS and any(map(prompt, lines))
    if not forced and not prompts and (not lang or lang in PROMPT_LANGS) \
            and (not looks_like_commands(lines, names, programs) or not lang and _FOR_A_FILE.search(
                (block.prose_before or "")[-300:]) and all(map(_PACKAGE.fullmatch, lines))):
        what = "indented block" if block.indented else "no prompts" if lang else "no language tag"
        return Step(block, None, (), f"{what}, not commands")
    if (lang and not forced and not prompts and all(map(_PACKAGE.fullmatch, lines))
            and any(ln.strip() and not ln.lstrip().startswith("#") for ln in lines)
            and (any(map(_FILE_NAME.match, lines[:1])) or _ONTO_A_LIST.search(
                (block.prose_before or "")[-300:].rstrip()))):
        return Step(block, None, (), f"tagged {lang}, not commands")
    if all(not ln.strip() or ln.lstrip().startswith("#") for ln in lines) and not prompts:
        return Step(block, None, (), "only comments")
    if not forced and is_folder_tree(lines):
        return Step(block, None, (), FOLDER_TREE)
    if not forced and not prompts and (
            cannot_be_commands(lines) or is_table(lines, {*names, *programs})
            or is_shown_output(lines, block.prose_before or "", {*names, *programs})):
        return Step(block, None, (), f"{f'tagged {lang}' if lang else 'no language tag'}, not commands")
    # Prompt style only for console blocks, or when the block's first command
    # line (comments aside) is a prompt with a command. A `$ ` line further
    # down a plain bash block is more likely a heredoc or output.
    first = next((ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")), "")
    m = prompt(first)
    if prompts or (m and (m.group("cmd") or "").strip()):
        found = from_prompts(lines, block.start_line)
        if found is None:
            return Step(block, None, (), "no commands after prompts")
        step = Step(block, found.text, found.line_map, expected=found.expected, forced=bool(forced))
    else:
        numbers = tuple(block.start_line + i for i in range(len(lines)))
        step = Step(block, text, numbers, forced=bool(forced))
        typed = range(0) if forced else typed_lines(lines)
        printed = printed_lines(lines, {*names, *programs}) - {*typed} if lang and not forced else set[int]()
        if typed or printed:
            keep = [i for i in range(len(lines)) if i not in printed and i not in typed]
            step = replace(_only(step, keep), left_out=tuple(
                (numbers[i], TYPED if i in typed else PRINTED) for i in sorted({*printed, *typed})))
    if not forced and (usage_syntax(step.script or "") or is_menu(lines)):
        return Step(block, None, (), USAGE)
    if not forced:
        step = replace(step, script=without_optional(step.script or ""))
        step = _without_chat_commands(step)
        if step.script is None:
            return step
    return _with_server(step, always=bool(forced) and (block.directive or "").strip().lower() == "background")


# Dev servers: commands that run until stopped, which a new user starts and
# leaves running in another terminal (design doc, 3.2 rule 6). Matched
# against the block's last command, after env assignments and a runner
# prefix (`uv run`, `poetry run`, `npx`, ...). Kept short on purpose: grow
# it from what the study finds.
SERVERS: tuple[str, ...] = (
    r"(?:python3?\s+-m\s+)?(?:uvicorn|gunicorn|hypercorn|daphne)\b",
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
    r"(?:vite|astro)\s+preview\b",
)
_SERVER = re.compile(
    r"(?:[A-Za-z_]\w*=\S*\s+)*"  # FLASK_APP=app PORT=8000
    r"(?:(?:uv|poetry|pipenv|pdm|hatch|rye)\s+run\s+|bundle\s+exec\s+|npx\s+|exec\s+)?"
    r"(?:" + "|".join(SERVERS) + r")"
)

# Any other command, if it also gives a port: `x serve --port 8000`. Without
# one it may be a server that talks over stdin, and never listens.
_SERVES = re.compile(
    r"(?:[A-Za-z_]\w*=\S*\s+)*(?:[\w./-]+[-_]server|(?:uvx\s+|uv\s+run\s+)?[\w./-]+\s+(?:serve|server|webserver))\s"
    r"(?=.*(?<=\s)--port[\s=]\d)")
# Or one whose own comment gives the address: `x.web  # UI on http://localhost:5000`.
_ADDRESS = re.compile(r"\shttps?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?/?[\s.)]*$", re.IGNORECASE)
_CLIENTS = re.compile(r"(?:curl|wget|http|open|xdg-open|echo|docker)\b|(?:export|cd|source)(?!\S)")
# Or one with a port, or below which the README gives the address: "Then open
# http://localhost:8000". Not a command that talks to a server, or that gets
# something ready for one.
_PORT = re.compile(r".*\s--port[\s=]\d")
# Or one that is called a server or an app, going by the study's READMEs:
# `fcc-server`, `python webui.py`, `sh start.sh`, `mpt webui`, `nanobot gateway`.
_NAMED = re.compile(
    r"(?:[A-Za-z_]\w*=\S*\s+)*(?:(?:uvx|uv\s+run|poetry\s+run|pipenv\s+run|npx)\s+)?(?:"
    r"(?:python3?\s+-m\s+)?(?:[\w./-]*[-_./])?(?:server|webui)"
    r"|(?:(?:python3?|sh|bash)\s+)?(?:[\w./-]*[-_./])?"
    r"(?:(?:server|web_?ui|web|app|api|demo|gradio)(?:[-_][\w-]*)?\.(?:py|sh)|(?:start|launch)(?:[-_][\w-]*)?\.sh)"
    # Vite's, most often, which serves what `npm run build` made.
    r"|(?:npm|yarn|pnpm|bun)\s+(?:run\s+)?preview"
    r"|[\w./-]+\s+(?:[\w-]+\s+)?(?:serve|server|web-?ui|web|ui|dashboard|studio|gateway)(?:\s+start)?"
    r")(?!\S)")
_TOLD = re.compile(r"(?i)\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0):\d|https?://localhost\b")
# The same, or only a port, anywhere in the README; and what may be said of a server next to its command.
# Not of a database, which a program that ends may need, too.
_ADDRESSES = re.compile(
    r"\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0):(?!(?:5432|3306|6379|27017)\b)\d|https?://localhost\b"
    r"|\bport\b\W{0,3}(?:is |to )?(?!(?:5432|3306|6379|27017)\b)\d{2,5}\b", re.IGNORECASE)
_SAYS_SERVER = re.compile(r"server|browser|localhost|\bports?\b|\bweb|\bsite\b|(?:front|back)-?end|\bAPI\b",
                          re.IGNORECASE)
_NPM_SCRIPT = re.compile(r"(?:[A-Za-z_]\w*=\S*\s+)*(?:npm|yarn|pnpm)\s+(?:run\s+)?(?:dev|start)\b")
_NO_SERVER = re.compile(
    r"(?:\S{0,60}client\S{0,60}|aws|gcloud|kubectl|ssh|scp|psql|mysql|redis-cli|nc|telnet|git|cd|cp|mv|mkdir"
    r"|ls|rm|touch|chmod|chown|tree|find|grep|du|man|which|code|vim|nano|kill|pkill|killall|tar|unzip|pytest"
    r"|export|source|cat|sudo|apt|apt-get|brew|conda|pip3?|pipx|npx|uv (?:sync|add|pip|venv|tool)"
    r"|poetry (?:install|add))(?:\s|$)"
    r"|(?:.*\s)?(?:(?:[\w./][\w./-]{0,60})?build[\w./-]{0,60}|install|init\w*|create\w*|setup|config|configure"
    r"|migrate|test|download|pull|login|client|connect|service|help|version"
    # `--config c.yml` is an option of a server too.
    r"|--(?:build|install|init\w*|create\w*|setup|migrate|download|help|version))(?:\s|$)", re.IGNORECASE)

# A list or pipeline: `cd app && uvicorn`, `uvicorn | tee`, `uvicorn & sleep 1`.
_NOT_ALONE = re.compile(r"[;|]|&&|(?<![>&])&(?!>)")
# A server that the README itself sends to the background: `nohup uvicorn app:app > app.log 2>&1 &`.
_DETACHED = re.compile(r"(?:nohup )?(.*[^\s&]) ?&")
# What the two patterns above must not look into: escaped characters,
# quoted strings and comments (`uvicorn app:app  # http://localhost/?a=1&b=2`).
_OPAQUE = re.compile(
    r"""\\\n|(?P<word>\\.|'[^']*'|"(?:\\.|[^"\\])*")|(?<![^\s;|&(])#[^\n]*""", re.DOTALL)


# An `&` that ends a command, not the one in `&&`, `2>&1`, `&>` or `|&`.
_TO_BACKGROUND = re.compile(r"(?<![<>&|])&(?![>&])")


def _to_background(lines: list[str]) -> bool:
    """Whether one of these commands goes to the background."""
    scan, commands = Scanner(), []
    for line in lines:
        if scan.body is None:  # not a heredoc's text
            commands.append(line)
        scan.feed(line)
    text = _OPAQUE.sub(lambda m: "_" if m["word"] else " ", "\n".join(commands))
    return _TO_BACKGROUND.search(text) is not None


def _not_after_another(steps: list[Step]) -> list[Step]:
    """Don't wait for a server with an `&` of its own after another command with
    one that unrot didn't wait for. That may be another way to start the same
    app, whose port is taken then, or an API that the server needs, which had
    more time to start where someone typed this."""
    out, unwatched = [], False
    for step in steps:
        lines = split_lines(step.script or "")
        unwatched = unwatched or _to_background(lines[:step.server_line] if step.server_detached else lines)
        told = step.forced and (step.block.directive or "").strip().lower() == "background"
        if unwatched and step.server_detached and not told:
            step = replace(step, server_line=None, server_detached=False)
        out.append(step)
    return out


def _with_told_server(step: Step, markdown: list[str]) -> Step:
    """The same for a server that only the text below the block shows to be
    one: the first paragraph, up to the next fence or heading."""
    if step.script is None or step.background or step.unverified is not None:
        return step
    return _with_server(step, told=bool(_TOLD.search(_text_below(step, markdown))))


def _with_npm_script(step: Step, markdown: list[str], has_address: bool) -> Step:
    """In a README without the address of a server: note one that may be none (Step.server_may_end).
    Of any other the output goes to its log: nothing to compare."""
    if step.script is None or step.server_line is None or step.server_guessed or (
            step.forced and (step.block.directive or "").strip().lower() == "background"):
        return step
    if not _NPM_SCRIPT.match(step.script.split("\n")[step.server_line].strip()):
        return step
    near = "\n".join([*step.block.headings[-1:], step.block.prose_before or "", step.block.text,
                      _text_below(step, markdown)])
    may_end = not has_address and _SAYS_SERVER.search(near) is None
    return replace(step, server_may_end=may_end, expected=step.expected if may_end else ())


def _text_below(step: Step, markdown: list[str]) -> str:
    start = step.block.end_line + (0 if step.block.indented else 1)  # past the closing fence
    after = markdown[start:start + 8]
    while after and not after[0].strip():
        del after[0]
    text: list[str] = []
    for line in after:
        if not line.strip() or line.lstrip().startswith(("```", "~~~", "#")):
            break
        text.append(line[:500])
    return " ".join(text)


def _with_server(step: Step, always: bool = False, told: bool = False) -> Step:
    """Mark the step as starting a dev server if its last command is one,
    or whatever it is if `always` (<!-- unrot: background -->).
    Only the last: a server in the middle of a block would leave the rest
    of the block waiting on it, as it would in a terminal. With an `&` of
    its own only one that is known: `./worker.sh &` may never listen."""
    assert step.script is not None
    lines = split_lines(step.script)
    start: int | None = None
    scan: Scanner | None = None
    for i, line in enumerate(lines):
        if scan is not None and scan.needs_more():
            scan.feed(line)
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        start = i
        scan = Scanner()
        scan.feed(line)
    if start is None:
        return step
    bare = _OPAQUE.sub(lambda m: "_" if m["word"] else " ", "\n".join(lines[start:]))
    command = " ".join(bare.split())
    detached = _DETACHED.fullmatch(command)
    if detached and not always:
        command = detached[1]
    comment = " " + lines[-1].rpartition(" #")[2] if " #" in lines[-1] else ""
    known = always or bool(_SERVER.match(command) or _SERVES.match(command))
    server = (known or (_ADDRESS.search(comment[:300]) and not _CLIENTS.match(command))
              or ((told or _PORT.match(command) or _NAMED.match(command))
                  and not _CLIENTS.match(command) and not _NO_SERVER.match(command)))
    if not always and (not server or detached and not known or _NOT_ALONE.search(command)):
        return step
    # A server's output goes to its log: nothing to compare. For npm's, see _with_npm_script().
    drop = known and (always or not _NPM_SCRIPT.match(command))
    return replace(step, server_line=start, server_guessed=not known, expected=() if drop else step.expected,
                   server_detached=detached is not None)
