"""The result as Markdown, for the page of a GitHub Actions run.

A green job says nothing about steps that couldn't be checked, and a red one
only shows why at the end of a long log. All text from the README, the repo
and the container is escaped: GitHub renders Markdown and HTML here.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import quote

from unrot.report import (BROKEN_BESIDE, MAX_LINE, PRINTED, SKIP_COMMENT, TAIL_LINES, BlockReport, RunReport,
                          about, about_row, ai_lines, all_notes, also_wrong, can_skip, clean, error_above,
                          in_front, is_readme, last_lines, last_printed, nothing_checked, path_missing,
                          same_for, short, table_detail, to_show, unsure_error, what_stopped, whose_error)
from unrot.verdict import COULDNT_VERIFY, WORKS_SO_FAR

ENV = "GITHUB_STEP_SUMMARY"  # the file that GitHub shows on the run's page
MAX_BYTES = 200_000  # GitHub refuses a step's summary above 1 MiB
_ICONS = {"pass": "✅", "fail": "❌", COULDNT_VERIFY: "⚠️"}


def write(file: str, r: RunReport) -> None:
    """Add the summary to the run's page, if there is one. `file` is the
    README's path in the workspace. Not being able to must not fail the run."""
    path = os.environ.get(ENV)
    if not path:
        return
    text = markdown(file, r)
    if len(text.encode()) > MAX_BYTES:
        text = f"### {headline(file, r)}\n\nThe report is too long for this page: see the job's log.\n"
    try:
        with open(Path(path), "a", encoding="utf-8") as f:
            f.write(text + "\n")
    except OSError:
        pass


def headline(file: str, r: RunReport) -> str:
    """The verdict first: a pull request can name the file as it likes."""
    unsure = sum(b.status == COULDNT_VERIFY for b in r.blocks)
    if r.failed:
        verdict = "❌ Broken" if r.sure else "❌ Probably broken, please check"
    elif r.verdict == COULDNT_VERIFY and r.steps_work:
        verdict = f"⚠️ {_about(r, BROKEN_BESIDE)}"
    else:
        verdict = {
            "pass": "✅ Works",
            WORKS_SO_FAR: "✅ Works as far as unrot can check",
            COULDNT_VERIFY: "⚠️ Nothing failed for certain, but unrot couldn't verify "
                            f"{unsure} block{'s' * (unsure > 1)}",
        }.get(r.verdict, "⚠️ Nothing was checked")
    return f"{verdict}: {_code(file)}"


def markdown(file: str, r: RunReport) -> str:
    out = [f"### {headline(file, r)}", ""]
    if r.verdict == "none":
        out += [_text(nothing_checked(r)), ""]
    if r.verdict == COULDNT_VERIFY and r.not_on_path:
        said_so = path_missing(r)
        out += [f"{_text('T' + said_so[1:] if said_so.startswith('the ') else said_so)}.", ""]
    b = to_show(r)
    if b is not None:
        what = f"{_code(b.command)} at " if b.command else ""
        why = _text(about_row(r.readme, table_detail(b)))
        out += [f"{what}{_link(file, b.line or b.start_line, r)}: {why}", ""]
        said = last_lines(b, TAIL_LINES) if b.diff is None else [short(line, MAX_LINE) for line in b.diff]
        out += [_fenced(said), ""]
        if above := error_above(b):
            out += [_text(above), ""]
        if unsure_error(r):
            out += [_text(whose_error(r)), ""]
        if stopped := what_stopped(b):
            out += [stopped, ""]
        if can_skip(r, b):
            out += [f"{_about(r, 'If the README is right')}, put `{SKIP_COMMENT}` above this code block."
                    f"{in_front(b)}", ""]
        if others := also_wrong(r):
            out += ["Also went wrong, with one line of the output:", "", _fenced(others), ""]
    if r.blocks:
        more = same_for(r)
        out += ["| | Block | Result |", "|-|-|-|",
                *(_row(file, b, r, more.get(b.index, "")) for b in r.blocks if more.get(b.index) != ""), ""]
    out += [f"- {_text(note)}" for note in all_notes(r)]
    if printed := last_printed(r):
        out += ["", f"{PRINTED}:", "", _fenced(printed)]
    if r.ai is not None:
        out += ["", _fenced(ai_lines(r.ai, clean(r.readme)))]
    return "\n".join(out) + "\n"


def _row(file: str, b: BlockReport, r: RunReport, more: str) -> str:
    return (f"| {_ICONS.get(b.status, '')} | {_link(file, b.line or b.start_line, r)} "
            f"| {b.status}: {_text(about_row(r.readme, table_detail(b)))}{more} |")


# Whatever Markdown or HTML gives a meaning.
_MARKS = re.compile(r"[\\`*_\[\]()|~#!@:<>&\"']|(?<=www)\.", re.IGNORECASE)


def _text(text: str) -> str:
    """Text from the README or the container, to be shown as it is. As
    character references: they can't start a tag, a link or a table cell.
    GitHub looks for `@name` and mail addresses after that, but not across tags."""
    one_line = short(text, 500)
    marked = _MARKS.sub(lambda m: f"&#{ord(m[0])};", one_line)
    return marked.replace("&#64;", "<span>&#64;</span>")


def _about(r: RunReport, text: str) -> str:
    """A fixed text of unrot's own, with the name of the file that was run."""
    return text if is_readme(r.readme) else _text(about(r.readme, text))


def _code(text: str) -> str:
    return f"<code>{_text(short(text, 200))}</code>"


def _fenced(lines: list[str]) -> str:
    lines = [clean(line) for line in lines] or ["(no output)"]
    longest = max((len(run) for line in lines for run in re.findall("`+", line)), default=0)
    fence = "`" * max(3, longest + 1)
    return "\n".join([f"{fence}text", *lines, fence])


def _link(file: str, line: int, r: RunReport) -> str:
    """The README's line on GitHub, at the commit that was checked, if both are known."""
    label = _text(f"{file}:{line}")
    slug, sha = (r.target.slug or "", r.target.sha or "") if r.target else ("", "")
    if not (re.fullmatch(r"[\w.-]+/[\w.-]+", slug) and re.fullmatch(r"[0-9a-f]{40,64}", sha)):
        return label
    within = f"{r.target.within}/" if r.target and r.target.within else ""
    path = quote(within + r.readme, errors="replace")
    return f'<a href="https://github.com/{slug}/blob/{sha}/{path}?plain=1#L{line}">{label}</a>'
