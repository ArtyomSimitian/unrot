"""Install commands that can't work for anyone, whatever ran before them: PyPI or npm has no package of
that name, or uv never takes such a command. No step has to be reached for that, so it is asked
for every one that didn't run to its end (docs/design.md, section 4)."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise
from functools import lru_cache

from unrot.check import package_name
from unrot.evidence import CLEAR, OPTION, clear_error, expects_no_extra, is_readers_package
from unrot.installs import NPM, PYPI, asked_for, block_for_contributors, without_prefix, told_to_users
from unrot.parser import InlineCode
from unrot.planner import OTHER_WAY, Step
from unrot.published import Published
from unrot.report import CLOSED, NEVER_WORKS, NO_PACKAGE, RunReport, commands_of, place_in, shown_below
from unrot.rules import for_other_os, is_blank, simple_commands
from unrot.script import split_lines
from unrot.usage import for_another_version

MOST_NAMES = 40  # to ask for, for one README


@dataclass(frozen=True)
class Package:
    index: str
    name: str
    extras: tuple[str, ...] = ()
    ours: bool = False
    """The project's own, which may not be out yet: only its extras are asked for."""

    @property
    def question(self) -> str:
        """As ShellSession.ask_registries takes it."""
        return f"{'npm' if self.index == NPM else 'pypi+' if self.extras else 'pypi'}:{self.name}"


@dataclass(frozen=True)
class Asked:
    """An install command of the README for its users, that nobody saw work."""
    line: int
    words: tuple[str, ...]
    packages: tuple[Package, ...]
    step: int | None = None
    """Which step it is in. None: it stands in a sentence or a table."""
    other_way: bool = False
    """unrot left it out for another way to install the same."""
    code: InlineCode | None = None


# -- what a command asks for -----------------------------------------------------

_PYTHON_NAME = re.compile(
    r"([A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?)\s*(?:\[([\w.\s,-]*)\]\s*)?(?:$|[<>=~!].*|@latest$)")
_NODE_NAME = re.compile(r"((?:@[a-z0-9][\w.-]*/)?[a-z0-9][\w.-]*)(?:@[\w.^~-]+)?$")
_A_FILE = re.compile(r"\.(?:whl|zip|tgz|gz|bz2|txt|toml|py|js|ts|json|cfg)$", re.IGNORECASE)
# Names that stand for one of the reader's.
_SAMPLE = re.compile(
    r"@?(?:(?:my|your|some|any|other|another|example|sample|dummy|acme|(?:my|your)?(?:company|org|team)|user"
    r"|scope|private|internal|hello|abc|foo|bar|baz|xxx+)(?![a-z0-9])"
    r"|(?:package|module|library|plugin|project|server|name|x|y)$)|(?:.*[-_./])?(?:example|name)$",
    re.IGNORECASE)


def packages(words: tuple[str, ...]) -> Iterator[tuple[Package, bool]]:
    """What a command gets from PyPI or npm by name, each with whether npm may find it nearby. Not a
    file, an address, a blank for the reader or a sample name."""
    # `demo check --stdio "npx -y x"`
    inner = [(c.name, *c.args()) for w in words[1:]
             if re.match(r"(?:npx|uvx|bunx) \S", w) for c in simple_commands(w)[0]]
    for command in (words, *inner):
        index, names, nearby = asked_for(command)
        for name in names:
            m = (_NODE_NAME if index == NPM else _PYTHON_NAME).match(name)
            if (m is None or not re.search(r"[A-Za-z]", m[1]) or _A_FILE.search(m[1]) or _SAMPLE.match(m[1])
                    or is_readers_package(m[1]) or is_blank(name) or name.isupper() or m[1] == "python"):
                continue
            extras = [e.strip() for e in (m[2] or "").split(",")] if index == PYPI else []
            pinned = re.search(r"[<>=~!]", name)  # another release may have other ones
            yield Package(index, package_name(m[1]) if index == PYPI else m[1], () if pinned else tuple(
                e for e in extras if e and not e.isupper())), nearby


def refused(words: tuple[str, ...]) -> str | None:
    """Why a command never works, whatever is in the folder."""
    words = without_prefix(words)
    if words[:1] in (("git",), ("pip",), ("uv",)) and any(map(CLOSED.match, words)):
        return "GitHub no longer answers `git://` addresses"
    if words[:2] == ("uv", "install"):
        return "uv has no command `install`"
    given = [b if a == "--extra" else a[8:] for a, b in pairwise((*words, ""))
             if a == "--extra" or a.startswith("--extra=")]
    if words[:2] == ("uv", "add") and any(re.fullmatch(r"[\w.-]+(?:,[\w.-]+)+", e) for e in given):
        return "`uv add` takes one name for each `--extra`"
    if words[:3] == ("uv", "pip", "install") and (given or "--all-extras" in words) and not any(
            re.match(r"-r|--requirements?\b|.*\.(?:toml|cfg|py)$", w) for w in words[3:]):
        return ("`uv pip install` takes `--extra` only with `-r pyproject.toml`, and else `[extra]` after "
                "the name")
    return None


# -- which commands to ask about ---------------------------------------------------

# Whoever has set up another index may find there what PyPI or npm lacks.
_OTHER_INDEX = re.compile(
    r"index[-_]url|--(?:default-)?index\b|tool\.uv\.index|--registry\b|:registry\b|config set registry"
    r"|\bnpm (?:login|adduser)\b|\bprivate (?:package )?(?:registry|index|PyPI)\b|CodeArtifact|Artifactory"
    r"|devpi|\.npmrc\b|\bpip\.conf\b|GitHub Packages|--find-links", re.IGNORECASE)
_GOES_WRONG = re.compile(r"\berror\b|\bnot found\b|\b(?:block(?:s|ed)|refus\w+|reject\w+|denied)\b|\bE404\b",
                         re.IGNORECASE)
_GETS_NODE = re.compile(r"\b(?:npm (?:install|i|ci|add|link)|yarn|pnpm|bun)\b")


def to_ask(report: RunReport, steps: Sequence[Step], inline: Collection[InlineCode], markdown: str,
           ours: Published, own: Collection[str], elsewhere: bool = False) -> list[Asked]:
    """The install commands for users that didn't run to their end, or at all: held back, not reached,
    left out for another way, undone by an earlier step, or in a sentence. `elsewhere`: the repo sets
    another index than the usual one."""
    public = not elsewhere and _OTHER_INDEX.search(markdown) is None
    has_node = _GETS_NODE.search(markdown) is not None or bool(ours.node)
    mine = {*map(package_name, (*own, *ours.packages, *ours.node))}
    has = {package_name(e) for extras in ours.python.values() for e in extras}
    starts = tuple(n[:4] for n in own if len(n) > 2)
    found: list[Asked] = []

    def add(line: int, words: tuple[str, ...], step: int | None, other_way: bool, told: bool,
            code: InlineCode | None = None) -> None:
        asked: list[Package] = []
        for p, nearby in packages(words) if public and told else ():
            if package_name(p.name) in mine:
                if p.extras and not {*map(package_name, p.extras)} & has:
                    asked.append(replace(p, ours=True))
                continue
            like_ours = p.name.lstrip("@").startswith(starts)
            if nearby and "/" not in p.name:
                if has_node or not like_ours:
                    continue  # `npx x` may run what npm has put there
            elif code is not None and not like_ours:
                continue  # a sentence may be about any package, say one that the project warns of
            asked.append(p)
        if asked or code is None and told and refused(words):
            found.append(Asked(line, words, tuple(asked), step, other_way, code))

    for i, (s, b) in enumerate(zip(steps, report.blocks, strict=True)):
        whole = (s.skip_reason or "").startswith(OTHER_WAY)
        part = {at for at, why in s.left_out if why.startswith(OTHER_WAY)}
        others = {at for at, _ in s.left_out} - part
        if (s.script is None and s.unverified is None and not whole or b.for_contributors
                or block_for_contributors(s.block) or for_other_os(s.block) or for_another_version(s.block)):
            continue
        # Up to here it ran. A step that prints an error ran to its end, too.
        done = 0 if b.status == "not reached" or whole else (
            s.block.end_line + 1 if b.status in ("pass", "fail") or b.line is None and b.exit_code == 0
            else place_in(s, b.line or 0))
        text = split_lines(s.block.text)
        told = told_to_users(s.block.prose_before or "", s.block.headings)
        for line, _, words in commands_of(s.block):
            at = line - s.block.start_line
            if _GOES_WRONG.search("\n".join(shown_below(s, line))):
                continue  # as the README shows
            if "||" in re.split(r"(?<!\\)\n", "\n".join(text[at:at + 20]), maxsplit=1)[0]:
                continue  # it copes with a failure itself
            if line not in others and (line >= done or line in part):
                add(line, words, i, whole or line in part,
                    told and told_to_users("\n".join(text[max(0, at - 1):at + 1]), ()))
    lines = split_lines(markdown)
    ask = lru_cache(maxsize=1)(told_to_users)  # a long paragraph may have thousands
    for code in inline:
        if not lines[code.line - 1:code.line]:
            continue
        for c in simple_commands(code.text)[0]:
            add(code.line, (c.name, *c.args()), None, True, ask(code.prose, code.headings), code)
    return found


# -- what the answers mean -----------------------------------------------------------

def answers(printed: str) -> tuple[set[str], dict[str, set[str]]]:
    """What they said: the questions about packages that aren't there, and the extras of others."""
    gone: set[str] = set()
    extras: dict[str, set[str]] = {}
    for line in printed.split("\n"):
        what, *rest = line.split() or [""]
        if what == "gone" and rest:
            gone.add(rest[0])
        elif what == "has" and rest:
            extras[rest[0]] = {package_name(e) for e in rest[1:]}
    return gone, extras


def no_extras(line: int, package: str, extras: Collection[str]) -> str:
    return (f"line {line} asks for {' and '.join(f'`{e}`' for e in extras)} of {package}, which has no such "
            f"extra{'s' * (len(extras) > 1)} on PyPI: nothing more is installed for it")


def cant_work(report: RunReport, steps: Sequence[Step], asked: Collection[Asked], printed: str, markdown: str,
              own: Collection[str]) -> None:
    """Take in what the registries said. A command in a block for users that can't work for anyone
    is a failure of the README. One that is only another way, or in a sentence, is a note, and no pass."""
    gone, extras = answers(printed)
    lines = split_lines(markdown)
    for a in asked:
        command, step = " ".join(a.words), None if a.step is None else steps[a.step]
        lead_in = a.code.prose if a.code is not None else "\n".join(
            [*step.block.headings[-1:], step.block.prose_before or ""]) if step is not None else ""
        above = "" if step is None else "\n".join(
            split_lines(step.block.text)[:a.line - step.block.start_line])
        # In the installer's own words, so that all counts that excuses it when it runs.
        kind = missing = None
        for p in a.packages:
            says = (f"ERROR: No matching distribution found for {p.name}" if p.index == PYPI
                    else "npm error code E404")
            if p.question in gone and not p.ours and (kind := clear_error(
                    [says], f"{command}\n{lines[a.line - 1]}", above, markdown, own, lead_in)):
                missing = p
                break
        why = f"{missing.index} has no package `{missing.name}`" if missing is not None else refused(a.words)
        if why is None:
            for p in a.packages:
                known = extras.get(p.question)
                lacks = [e for e in p.extras if known is not None and package_name(e) not in known]
                if lacks and not any(expects_no_extra(e, f"{lead_in}\n{above}", "", "") for e in lacks):
                    report.notes.append(no_extras(a.line, p.name, lacks))
            continue
        if a.step is None or a.other_way:
            if a.line not in dict(report.broken_ways):
                report.broken_ways = sorted([*report.broken_ways, (a.line, why)])
            continue
        b = report.blocks[a.step]
        if b.status == "fail":
            continue
        ran = b.line == a.line and b.exit_code
        report.blocks[a.step] = replace(
            b, status="fail", line=a.line, reason=NO_PACKAGE if missing else NEVER_WORKS, evidence=CLEAR,
            evidence_reason=kind.what if kind else OPTION.what, sure=kind is not None and kind.sure,
            detail=f"line {a.line} can't work: {why}", command=command, waits_for=None, supplied=None,
            missing_tool=None, also_supplied=(), partly=False, timed_out=False, diff=None,
            exit_code=b.exit_code if ran else None, output=b.output if ran else f"{why}\n")
        report.only_installs = False
