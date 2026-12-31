"""`unrot fix`: tries the corrections that fix.py proposes, and says which ones work."""

from __future__ import annotations

import re
import textwrap
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from unrot import report
from unrot.fix import (EXTRA_TIME, MOST_TRIES, Corrected, Failure, Outcome, Proposal, asks, both, correct,
                       outcome, what_it_says)
from unrot.report import BlockReport, RunReport, clean, in_words, quoted, short
from unrot.second_look import MODEL_NAME
from unrot.verdict import COULDNT_VERIFY

LEAST_TIME = 60  # seconds that a try needs, or it says nothing
READ_IT = "Read it before you use it: running isn't proof that it's what you meant."


class BrokeOff(Exception):
    """A try that says nothing of the proposal: Docker's trouble, say."""


class Try(NamedTuple):
    proposal: Proposal
    corrected: Corrected
    outcome: Outcome | None
    notes: tuple[str, ...] = ()
    """What unrot had to do to make the line work, such as `sudo` in front."""
    error: str = ""
    """What went wrong with it, if it didn't help."""


@dataclass
class Search:
    tries: list[Try] = field(default_factory=list)
    left: int = 0
    """How many proposals there was no try or no time left for."""
    broke: str = ""
    """Why a try broke off, if one did."""
    runs: int = 0
    """Tries, with those that broke off."""
    most: int = MOST_TRIES
    """How many there could be."""

    @property
    def helped(self) -> list[Try]:
        """Of corrections that are no guess the best one: nothing goes wrong after it."""
        found = [t for t in self.tries if t.outcome is not None]
        if any(not t.proposal.guess for t in found):
            best = (t for t in found if t.outcome and t.outcome.works and not t.outcome.then)
            return [next(best, found[0])]
        return found


Again = Callable[[Failure, Corrected], tuple[RunReport, Sequence[Proposal]] | None]


def search(before: RunReport, failed: Failure, markdown: str, found: Sequence[Proposal], again: Again,
           time_left: Callable[[], float], say: Callable[[str], None], most: int = MOST_TRIES,
           done: int = 0) -> Search:
    """Run the README `again` with one proposal after another in it, until one helps. Of guesses all that
    there is a try for, as more than one of them may run. `again` gives None if there is nothing to try:
    the plan leaves out what the proposal adds. Else also what may repair the error that the same command has
    then, if it's another one: the next try has both. `done`: tries before this search."""
    result, seen, left = Search(most=done + most), set[tuple[str, ...]](), deque(found)
    while left:
        proposal = left.popleft()
        if any(not t.proposal.guess and (t.outcome is None or t.outcome.then is None or not (
                   _moves(proposal) or _moves(t.proposal)))
               or t.proposal.guess != proposal.guess for t in result.helped):
            break
        corrected = correct(markdown, failed, proposal)
        # `a b` is the same as `b a` if both are needed.
        if corrected is None or (words := tuple(sorted(" ".join(corrected.added).split()))) in seen:
            continue
        seen.add(words)
        if result.runs == most or time_left() < LEAST_TIME:
            result.left += 1
            continue
        result.runs += 1
        say(f"try {done + result.runs} of at most {done + most}: "
            + " / ".join(short(line.strip(), 100) for line in corrected.added))
        try:
            after = again(failed, corrected)
        except BrokeOff as e:
            result.broke = short(str(e), 300)
            say(f"that try broke off: {result.broke}")
            continue
        if after is None:
            result.runs -= 1
        else:
            r, more = after
            if (cut := next((b for b in r.blocks if b.limit == report.TOTAL_LIMIT), None)) and (
                    cut.line or cut.start_line) <= corrected.end and time_left() < 5:
                result.broke = f"the {EXTRA_TIME // 60} minutes for all tries were over"
                say(f"that try broke off: {result.broke}")
                continue
            became = outcome(before, r, failed, corrected)
            result.tries.append(Try(proposal, corrected, became, with_help(before, r, corrected),
                                    _error_of(r, failed) if became is None else ""))
            if became is None and not proposal.guess:
                more = [p for p in more if not p.guess]
                left.extendleft(filter(None, (both(proposal, p) for p in reversed(more) if p not in found)))
                # What was proposed before may help alone, so that has its own try first.
                left.extend(filter(None, (both(proposal, p) for p in more if p in found)))
    return result


def _error_of(r: RunReport, failed: Failure) -> str:
    here = next((b for b in r.blocks if b.index == failed.block.index), None)
    return "" if here is None else report.says_most(here)


def _moves(p: Proposal) -> bool:
    """Whether it only goes to a folder. That always works, so what comes next has to tell whether it's the
    right one."""
    return bool(p.swaps or p.above) and not p.more and all(
        text.startswith("cd ") for text in (*p.above, *(new for _, new in p.swaps)))


def with_help(before: RunReport, after: RunReport, corrected: Corrected) -> tuple[str, ...]:
    lines = "|".join(str(n) for n in (*range(corrected.start, corrected.start + corrected.now),
                                      *range(corrected.line, corrected.end + 1)))
    # Also "the README doesn't say how to get uv, which line 4 needs".
    return tuple(n for n in after.notes if n not in before.notes and re.search(
        rf"(?:^|\bwhich )lines? (?:\d+, )*(?:{lines})\b", n))


def in_readme(text: str, t: Try) -> str:
    """What is said of the copy's lines, with the README's numbers."""
    def number(m: re.Match[str]) -> str:
        return str(t.corrected.before(int(m[0])))

    return re.sub(r"(?:^|\b(?:at|which) )lines? \d+(?:(?:, | and )\d+)*",
                  lambda m: re.sub(r"\d+", number, m[0]), text)


def _error(failed: Failure) -> str:
    return short(what_it_says(failed), 300)


def _edit(t: Try, below: str = "") -> list[str]:
    """The lines as a diff. What only goes in between is shown with the line `below`."""
    old, new = t.corrected.removed, t.corrected.added
    after = (below,) if below and not old else ()
    plain = textwrap.dedent("\n".join(clean(line) for line in (*old, *new, *after))).split("\n")
    signs = "-" * len(old) + "+" * len(new) + " " * len(after)
    return [f"{sign} {short(line, 500)}" for sign, line in zip(signs, plain, strict=True)]


def _place(t: Try, failed: Failure) -> list[str]:
    """Where the lines go, if that isn't at the command."""
    return [] if t.corrected.start == failed.line else [f"At line {t.corrected.start}:"]


def _then(t: Try, failed: Failure) -> str:
    """What became of the line, and of what comes after it."""
    assert t.outcome is not None
    then = t.outcome.then
    if then is not None and then.timed_out and not t.outcome.works:
        return (f"Line {failed.line} gets past the error, but unrot stopped it: "
                f"{in_readme(clean(then.detail), t)}. So whether it works isn't checked. "
                "--block-timeout gives it more time.")
    if then is not None and asks(then) and not t.outcome.works:
        return (f"Line {failed.line} gets past the error, and then asks for something that only the reader "
                "can answer. So whether it works isn't checked.")
    if not t.outcome.works:
        needs = f": {in_readme(in_words(clean(then.detail)), t)}" if then else ""
        return (f"Line {failed.line} gets past the error, and then needs what unrot doesn't have{needs}. So "
                "whether it works isn't checked.")
    text = f"Line {failed.line} {'then runs without an error' if t.proposal.guess else 'now works'}."
    if then is not None and then.diff and then.index == failed.block.index:
        text += (f" But it prints something else than the README shows ({short(then.diff[0], 200)}): check "
                 "that too.")
    elif then is not None and then.line is not None:
        text += (f" After it, line {t.corrected.before(then.line)} goes wrong: {short(_said(then, t), 200)}. "
                 "Correct this one first, then run `unrot fix` again.")
    return text


def _said(b: BlockReport, t: Try) -> str:
    said = report.says_most(b)
    ended = in_readme(in_words(b.detail), t)
    return said if report.has_error(b) else f"{ended}, after it printed: {said}"


_MOST_LISTED = 5
_APT = r"(?:sudo )?apt(?:-get)? "


def _unchecked(r: RunReport) -> Iterator[str]:
    """The steps that nobody has seen work."""
    left = [b for b in r.blocks if b.status in ("fail", COULDNT_VERIFY) and not b.for_contributors]

    def one(b: BlockReport) -> str:
        return f"  line {b.line or b.start_line}: {in_words(clean(b.detail))}"

    if left:
        yield "Not every step works, or could be checked:"
        yield from map(one, left[:_MOST_LISTED])
        if len(left) > _MOST_LISTED:
            yield f"  and {len(left) - _MOST_LISTED} more"
        yield "`unrot run` shows more."


def text(r: RunReport, failed: Failure | None, found: Search, markdown: str = "") -> Iterator[str]:
    """What `unrot fix` prints."""
    # Such a line that begins with "::" would be a command to GitHub.
    yield from map(quoted, _lines(r, failed, found, markdown))


def _lines(r: RunReport, failed: Failure | None, found: Search, markdown: str) -> Iterator[str]:
    rel = clean(r.readme)
    if failed is None:
        if r.verdict == "pass":
            yield f"Nothing in {rel} fails, so there is nothing to correct."
        elif r.verdict == "none":
            yield f"Nothing in {rel} was run, so there is nothing to correct."
        else:
            yield f"unrot has no line of {rel} to correct."
        if found.tries:
            yield "It tried this for a file that isn't there, but it doesn't work:"
            for t in found.tries:
                yield from (f"  {line}" for line in _edit(t))
        if found.broke:
            yield f"A try broke off: {clean(found.broke)}"
        yield from _unchecked(r)
        return
    yield f"In {rel}, line {failed.line} {'fails' if r.failed else 'may be wrong'}: {_error(failed)}"
    command = failed.block.command if failed.line == failed.block.line else ""
    yield f"The command: {short(command or failed.command, 300)}"
    yield ""
    helped = found.helped
    if not helped and found.broke and not found.tries:
        yield "unrot has a line to try, but couldn't."
    elif not helped:
        yield ("No correction that unrot tried works:" if found.tries else
               "unrot found no line to suggest for it. There may be one all the same: `unrot run` shows the "
               "whole error.")
        for t in found.tries:
            yield from (f"  {line}" for line in (*_place(t, failed), *_edit(t)))
    elif helped[0].proposal.by_ai:
        yield f"{MODEL_NAME} suggests this. It ran in a fresh container:"
    elif helped[0].proposal.guess:
        yield ("Did you mean this? It ran in a fresh container:" if len(helped) == 1 else
               "Did you mean one of these? Each ran in a fresh container:")
    else:
        yield "Suggestion, tested in a fresh container:"
    for t in helped:
        if t is not helped[0]:
            yield ""
        yield from _place(t, failed)
        yield from _edit(t, (markdown.split("\n") + [""] * t.corrected.start)[t.corrected.start - 1])
        yield f"Why: {clean(t.proposal.why)}."
        yield _then(t, failed)
        yield from (f"Note: {in_readme(clean(note), t)}" for note in t.notes)
        if any(re.match(_APT, line.lstrip(" \t$>")) for line in t.corrected.added):
            yield ("Note: `apt-get` is only for Ubuntu and Debian. If these lines are also for a Mac or "
                   "another Linux, say so beside it.")
    if helped:
        yield ""
        yield READ_IT if len(helped) == 1 else (
            READ_IT.replace("it before you use it", "them before you use one"))
    if found.broke:
        yield f"A try broke off: {clean(found.broke)}"
    if report.can_skip(r, failed.block) and all(t.proposal.guess for t in helped):
        yield (f"If line {failed.line} is right as it is, say so in a line above its block: "
               f"{report.SKIP_COMMENT}")
    if found.left:
        own = " of its own" if any(t.proposal.by_ai for t in found.tries) else ""
        yield (f"{found.left} more {'was' if found.left == 1 else 'were'} not tried: unrot stops after "
               f"{found.most} tries{own} or {EXTRA_TIME // 60} minutes.")


def as_json(r: RunReport, failed: Failure | None, found: Search) -> dict[str, Any]:
    """The --json object: that of `unrot run`, and what came of the search in `fix`."""
    def one(t: Try) -> dict[str, Any]:
        o = t.outcome
        return {"line": t.corrected.start, "remove": [clean(x) for x in t.corrected.removed],
                "add": [clean(x) for x in t.corrected.added], "why": clean(t.proposal.why),
                "guess": t.proposal.guess, "by_ai": t.proposal.by_ai,
                "notes": [in_readme(clean(n), t) for n in t.notes],
                "result": "still fails" if o is None else "works" if o.works else "past the error",
                "then": None if o is None or o.then is None else {
                    "line": o.then.line and t.corrected.before(o.then.line),
                    "detail": in_readme(clean(o.then.detail), t)}}

    return {**report.to_json(r), "fix": None if failed is None else {
        "line": failed.line, "command": clean(failed.command), "error": _error(failed),
        "tries": [one(t) for t in found.tries], "not_tried": found.left,
        "broke_off": clean(found.broke) or None}}
