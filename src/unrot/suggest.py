"""`unrot fix`: tries the corrections that fix.py proposes, and says which ones work."""

from __future__ import annotations

import textwrap
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from unrot import report
from unrot.fix import EXTRA_TIME, MOST_TRIES, Corrected, Failure, Outcome, Proposal, correct, outcome
from unrot.report import RunReport, clean, in_words, short
from unrot.verdict import COULDNT_VERIFY

_LEAST_TIME = 60  # seconds that a try needs, or it says nothing
READ_IT = "Read it before you use it: running isn't proof that it's what you meant."


class Try(NamedTuple):
    proposal: Proposal
    corrected: Corrected
    outcome: Outcome | None


@dataclass
class Search:
    tries: list[Try] = field(default_factory=list)
    left: int = 0
    """How many proposals there was no try or no time left for."""

    @property
    def helped(self) -> list[Try]:
        return [t for t in self.tries if t.outcome is not None]


def search(before: RunReport, failed: Failure, markdown: str, found: Sequence[Proposal],
           again: Callable[[Proposal, Corrected], RunReport | None], time_left: Callable[[], float],
           say: Callable[[str], None]) -> Search:
    """Run the README `again` with one proposal after another in it, until one helps. Of guesses all that
    there is a try for, as more than one of them may run. `again` gives None if there is nothing to try:
    the plan leaves out what the proposal adds."""
    result, seen = Search(), {markdown}
    for proposal in found:
        if any(not t.proposal.guess or not proposal.guess for t in result.helped):
            break
        corrected = correct(markdown, failed, proposal)
        if corrected is None or corrected.markdown in seen:
            continue
        seen.add(corrected.markdown)
        if len(result.tries) == MOST_TRIES or time_left() < _LEAST_TIME:
            result.left += 1
            continue
        say(f"try {len(result.tries) + 1} of at most {MOST_TRIES}: "
            + " / ".join(short(line.strip(), 100) for line in corrected.added))
        after = again(proposal, corrected)
        if after is not None:
            result.tries.append(Try(proposal, corrected, outcome(before, after, failed, corrected)))
    return result


def _error(failed: Failure) -> str:
    return short(report.says_most(failed.block), 300)


def _edit(t: Try) -> list[str]:
    old, new = t.corrected.removed, t.corrected.added
    plain = textwrap.dedent("\n".join(clean(line) for line in (*old, *new))).split("\n")
    signs = "-" * len(old) + "+" * len(new)
    return [f"{sign} {short(line, 500)}" for sign, line in zip(signs, plain, strict=True)]


def _then(t: Try, failed: Failure) -> str:
    """What became of the line, and of what comes after it."""
    assert t.outcome is not None
    added, then = t.corrected.line - failed.line, t.outcome.then
    if not t.outcome.works:
        needs = f": {in_words(clean(then.detail))}" if then else ""
        return (f"Line {failed.line} gets past the error, and then needs what unrot doesn't have{needs}. So "
                "whether it works isn't checked.")
    said = f"Line {failed.line} now works."
    if then is not None and then.line is not None:
        said += (f" Then line {then.line - added} goes wrong: {short(report.says_most(then), 200)}. Correct "
                 "this one first, then run `unrot fix` again.")
    return said


def text(r: RunReport, failed: Failure | None, found: Search) -> Iterator[str]:
    """What `unrot fix` prints."""
    rel = clean(r.readme)
    if failed is None:
        if r.failed:
            yield f"In {rel} a step fails, but not with an error of a command that a line could correct."
        elif r.verdict == COULDNT_VERIFY:
            yield f"Nothing in {rel} fails for certain, so there is nothing to correct."
        else:
            yield f"Nothing in {rel} fails, so there is nothing to correct."
        if r.failed or r.verdict == COULDNT_VERIFY:
            yield "`unrot run` shows what every step came to."
        return
    # Behind "In", a file named "::error::x.md" is no command to GitHub.
    yield f"In {rel}, line {failed.line} {'fails' if r.failed else 'goes wrong'}: {_error(failed)}"
    yield f"The command: {short(failed.command, 300)}"
    yield ""
    helped = found.helped
    if not helped:
        yield ("No correction that unrot tried works:" if found.tries else
               "unrot's rules know no correction for it.")
        for t in found.tries:
            yield from (f"  {line}" for line in _edit(t))
    elif helped[0].proposal.guess:
        yield ("Did you mean this? It ran in a fresh container:" if len(helped) == 1 else
               "Did you mean one of these? Each ran in a fresh container:")
    else:
        yield "Suggestion, tested in a fresh container:"
    for t in helped:
        if t is not helped[0]:
            yield ""
        yield from _edit(t)
        yield f"Why: {clean(t.proposal.why)}."
        yield _then(t, failed)
    if helped:
        yield ""
        yield READ_IT if len(helped) == 1 else (
            READ_IT.replace("it before you use it", "them before you use one"))
    if found.left:
        yield (f"{found.left} more {'was' if found.left == 1 else 'were'} not tried: unrot stops after "
               f"{MOST_TRIES} tries or {EXTRA_TIME // 60} minutes.")


def as_json(r: RunReport, failed: Failure | None, found: Search) -> dict[str, Any]:
    """The --json object: that of `unrot run`, and what came of the search in `fix`."""
    def one(t: Try) -> dict[str, Any]:
        o = t.outcome
        return {"line": failed.line if failed else None, "remove": [clean(x) for x in t.corrected.removed],
                "add": [clean(x) for x in t.corrected.added], "why": clean(t.proposal.why),
                "guess": t.proposal.guess,
                "result": "still fails" if o is None else "works" if o.works else "past the error",
                "then": None if o is None or o.then is None else {
                    "line": o.then.line and o.then.line - (t.corrected.line - (failed.line if failed else 0)),
                    "detail": clean(o.then.detail)}}

    return {**report.to_json(r), "fix": None if failed is None else {
        "line": failed.line, "command": clean(failed.command), "error": _error(failed),
        "tries": [one(t) for t in found.tries], "not_tried": found.left}}
