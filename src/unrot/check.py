"""Output checks: does the output a README shows appear in the real output?

Design doc 3.4. Only output the README shows right after a command is
checked (planner.py decides which lines those are). Both sides are masked
first (versions, paths, hex ids, UUIDs, dates and times, durations, sizes)
and whitespace is normalized, then the shown lines must appear in the real
output in order: extra real lines (warnings, progress) are fine. The first
shown line that can't be found is the mismatch.

Pure functions, no Docker.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Order matters: paths first (they hold versions and hex), then the
# date and time forms (they hold digits a version or duration would eat).
_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?"
          r"|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)")
_WEEKDAY = r"(?:Mon|Tues|Wednes|Thurs|Fri|Satur|Sun)day"
_MASKS: list[tuple[re.Pattern[str], str]] = [
    # /abs/path, ~/path; not the path part of a URL (after ":" or "/").
    # A list of paths, like PATH's, is one.
    (re.compile(r"(?<![\w.:/~-])(?:~?/[\w.@+%=-]+)+/?(?::(?:~?/[\w.@+%=-]+)+/?)*"), "<path>"),
    (re.compile(r"\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b"), "<uuid>"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:[.,]\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"),
     "<date>"),
    (re.compile(r"\b(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+)?"
                r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}\b"
                # "Dec 21, 2026", or as `date` prints it: "Dec 21 19:40:00 UTC 2026"
                r"(?:,?\s+\d{4}\b|\s+\d{1,2}:\d{2}:\d{2}(?:\s+[AP]M)?(?:\s+(?:[A-Z]{2,5}|[+-]\d{2,4}))?\s+\d{4}\b)?"),
     "<date>"),
    # "Sunday, 27 December 2026", "27 Dec", "December 2026"
    (re.compile(rf"\b(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+)?\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}\b\.?"
                rf"(?:,?\s+\d{{4}}\b)?|\b{_MONTH}\s+\d{{4}}\b"), "<date>"),
    (re.compile(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"), "<date>"),
    # "Sunday 2026-12-27", "2026-12-27 (Sunday)"; one on its own may be what the command worked out.
    (re.compile(rf"\b{_WEEKDAY}\b,?\s+<date>|<date>,?\s+(?:{_WEEKDAY}\b|\({_WEEKDAY}\))"), "<date>"),
    (re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?(?:[.,]\d+)?(?:\s?[AP]M)?\b"), "<time>"),
    # 0.12s, 3 ms, 1m2s, 1h 2m, 5 seconds
    (re.compile(r"\b(?:\d+(?:\.\d+)?\s?(?:ns|us|µs|ms|s|sec|secs|seconds?|m|mins?|minutes?|h|hrs?|hours?)\s?)"
                r"{1,100}\b"), "<duration> "),
    (re.compile(r"\b\d+(?:\.\d+)?\s?(?:[kKmMgGtT]i?[bB]|B|bytes)\b"), "<size>"),
    # 1.2.3, v1.2, 1.2.3rc1, 2.0.0-beta.1, 1.2.3+local
    (re.compile(r"\bv?\d+(?:\.\d+)+(?:[-.]?(?:a|b|c|rc|alpha|beta|pre|preview|dev|post)\.?\d*)*"
                r"(?:\+[\w.]+)?\b"), "<version>"),
    # "The year is 2026", "Copyright (c) 2026 Demo". Any other number like it may be a count.
    (re.compile(r"((?i:\b(?:year|date|copyright)\b:?(?:\s+is\b)?|\(c\)|©)(?:\s*(?:©|\([cC]\)))?(?:\s+|(?<=©)))"
                r"20[1-3]\d(?![\w=/%+-]|[.,]\d|\s+[a-z])"), r"\1<year>"),
    # git and docker ids: 7+ hex characters with at least one digit and one
    # letter, so plain numbers and words like "defaced" stay.
    (re.compile(r"\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{7,}\b"), "<hex>"),
]

# CSI, OSC, 3-byte charset escapes (`tput sgr0` sends ESC ( B), other ESC x.
_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b[ -/]+[0-~]|\x1b.?")

# Shown lines that stand for "something here": skipped, which the in-order
# rule already allows.
_WILDCARD = re.compile(r"^(?:\.\.\.|…|\[\.\.\.\]|\[…\])$")
# And within a line, where the README left the rest out: "Loaded a.txt, b.txt, ...", `{"a": 1, ...}`,
# "Once upon a time ...". Not "Loading...", which is what programs print.
_LEFT_OUT = re.compile(r"(?<=,)\s?(?:\.\.\.|…)(?!\.)|(?<=\w\s)(?:\.\.\.|…)$")
# A progress bar or download meter as a terminal draws it. With no
# terminal (unrot's case) tools print none or a different one, so such a
# shown line is never required. Narrow on purpose: a table cell ("| 95% |")
# or a learning rate ("eta: 0.1") is real output.
_PROGRESS = re.compile(
    r"[━█▏▎▍▌▋▊▉░▒▓]"
    r"|\d%\|[# \d]*\|\s*\d+\S{0,100}/"  # tqdm --ascii: 40%|####      | 4/10
    r"|\[(?=[ -]*[=#>])[=#>\- ]{5,}\]"  # [====>    ]
    r"|\b(?i:eta)\s*(?:[:=]\s*)?(?:[\d-]+:[\d-]|\d+\s?[smh]\b)"  # eta 0:00:12, eta -:--:--, ETA: 3s
    r"|^\s*\d+%\s*$"
    # git's: "remote: Counting objects: 7, done.", "Resolving deltas: 100% (2/2), done."
    r"|^\s*(?:remote: )?(?:(?:Enumerating|Counting|Compressing|Receiving|Unpacking|Writing) objects"
    r"|Resolving deltas|Updating files|Checking out files): +\d"
    r"|^\s*(?:remote: )?Total \d+ \(delta \d+\)"
)

# Commands whose shown output is illustrative: what gets downloaded, how
# many packages, in what order, changes with every release. Their output
# isn't compared (design doc 3.4).
_INSTALLER = re.compile(
    r"^(?:sudo\s+(?:-\S+\s+)*)?(?:\w+=\S*\s+)*"
    r"(?:python[\d.]*\s+-m\s+)?"
    r"(?:pip[\d.]*|pipx|pipenv|pdm|npm|yarn|pnpm|bun|vlt|apt|apt-get|brew|cargo|go|gem|conda|mamba|micromamba|"
    r"poetry|uv|composer|bundle|dnf|yum|apk|pacman|choco|winget)"
    r"(?:\s+(?:pip|tool|global))?\s+(?:-\S+\s+)*"
    r"(?:install|i|add|sync|ci|update|upgrade|get|-S|bootstrap|env\s+create|(?<=conda\s|mamba\s)create)\b"
)
_SEGMENTS = re.compile(r"&&|\|\||;|\|")
CONDAS = {"conda", "mamba", "micromamba"}


def package_name(name: str) -> str:
    """A package's name as pip compares it."""
    return re.sub(r"[-_.]+", "-", name).lower()


def is_installer(command: str) -> bool:
    """Whether any command on this line installs packages."""
    return any(_INSTALLER.match(part.strip()) for part in _SEGMENTS.split(command))


def not_installs(command: str) -> str:
    """The commands on this line that don't install anything."""
    return "\n".join(part.strip() for part in _SEGMENTS.split(command) if not _INSTALLER.match(part.strip()))


def normalize(line: str) -> str:
    """A line as compared: masked, whitespace collapsed, ends stripped."""
    for pattern, repl in _MASKS:
        line = pattern.sub(repl, line)
    return " ".join(line.split())


def _screen(output: str) -> list[str]:
    """Real output lines as a terminal would leave them: only the last state
    of a line redrawn with \\r, no escape sequences."""
    lines = []
    for line in output.replace("\r\n", "\n").split("\n"):
        # Escapes first: in "text\r\x1b[0m" nothing was drawn over the text.
        lines.append(_ANSI.sub("", line).rstrip("\r").rsplit("\r", 1)[-1])
    return lines


# What Ubuntu's image has for `man`, whatever it is asked for. It exits with 0.
_NO_MANUAL = "This system has been minimized by removing packages and content"


# What may ask for a manual page: `man demo`, `git help add`, `git add --help`.
ASKS_MANUAL = re.compile(r"(?<![\w./-])man\s|(?<![\w./-])git\s(?:.*\s)?(?:--)?help(?![\w-])")


def no_manual(output: str) -> str | None:
    """The line with which `man` says that the image has no manual pages."""
    return next((line.strip() for line in _screen(output) if line.startswith(_NO_MANUAL)), None)


@dataclass(frozen=True)
class Mismatch:
    readme_line: int
    """README line of the first shown line that wasn't found."""

    shown: str
    """That line, as the README shows it."""

    near: tuple[str, ...]
    """Real output lines from where the search for it started, at most
    NEAR_LINES of them."""

    def diff(self) -> list[str]:
        """A small diff for the report: the missing line, then the real
        lines found where it was expected."""
        out = [f"- {_cut(self.shown)}    (README line {self.readme_line})"]
        out += [f"+ {_cut(line)}" for line in self.near] or ["+ (no more output)"]
        return out


NEAR_LINES = 5
_MAX_LINE = 200


def _cut(line: str) -> str:
    return line if len(line) <= _MAX_LINE else line[: _MAX_LINE - 3] + "..."


def compare(shown: tuple[tuple[int, str], ...] | list[tuple[int, str]], output: str,
            truncated: bool = False) -> Mismatch | None:
    """Check shown output, as (README line, text) pairs in order, against
    the real output. None if every shown line is found, in order.

    If the runner kept only the end of the output (`truncated`), shown
    lines may have scrolled off with the rest. The first kept line that is
    also a shown line says where in the shown output the kept part starts:
    shown lines before it are skipped, the ones after it must follow. With
    no such line there is nothing to go by, and nothing is reported."""
    screen = _screen(output)
    if truncated:
        screen = screen[2:]  # the runner's marker, and a line cut off at the front
    real_raw = [line for line in screen if line.strip()]
    real = [normalize(line) for line in real_raw]
    wanted = [(line_no, text, normalize(text)) for line_no, text in shown if _required(text)]
    if not truncated:
        return _find(wanted, real, real_raw)
    wants = {want for _, _, want in wanted}
    first = next((line for line in real if line in wants), None)
    mismatch = None
    for i, (_, _, want) in enumerate(wanted):
        # A line shown twice: the kept part may start at either one.
        if want == first:
            mismatch = _find(wanted[i:], real, real_raw)
            if mismatch is None:
                return None
    return mismatch


# What says that something is wrong: a word (not in a file's name), a mark, a place in a file ("a.md:3"), or
# a help text, as a program prints it if it can't run as it was called. And what says that nothing is.
_WRONG = re.compile(
    r"(?i:\b(?:\w*errors?|\w*exceptions?|traceback|fatal|fail(?:s|ed|ures?)?|cannot|could not|unable|not"
    r"|no such|\w+n['\u2019]t|invalid|illegal|unknown|unexpected|unrecogni[sz]ed|unsupported|denied|refused"
    r"|missing|mismatch\w*|aborted|wrong|bad|problems?|issues?|violations?)\b(?![./-]?\w)|^\s*usage:)"
    r"|[\u2717\u2718\u2716\u274c]|(?<![\w/@.-])[\w./-]*\.[A-Za-z]\w*:\d+\b"
    r"|^<(?:standard input|stdin|string|input)>:\d+\b")
_NOTHING_WRONG = re.compile(
    r"(?i)\b(?:0|no|zero|without)(?: \w+)? (?:errors?|exceptions?|failures?|problems?|issues?|violations?)\b"
    r"|\b(?:0 failed|failed: 0|(?:errors?|failures?|problems?|issues?): (?:0|none))\b")
# Words of an error that could be anyone's.
_ANYONES = frozenset(
    "error errors failed failure fail fatal exception traceback most recent call last aborted abort warning "
    "exit exited status code command something went wrong internal unknown unexpected invalid occurred has "
    "with and the for see usage options".split())


# "Config file not found, using the defaults", "12 links, 3 not checked": it goes on.
_GOES_ON = re.compile(
    r"(?i)\b(?:using|falling back|default(?:s|ing)|skipp(?:ed|ing)|continuing|ignor(?:ed|ing)"
    r"|not (?:checked|tested|run|needed|used|changed|counted|shown))\b")


def says_wrong(line: str) -> bool:
    """Whether a line of output has a word of an error."""
    return _WRONG.search(_NOTHING_WRONG.sub("", line[:1000])) is not None


def _tells_why(line: str) -> bool:
    """Whether the README shows by this line that the command is to fail."""
    return says_wrong(line) and _GOES_ON.search(line) is None


def fails_as_shown(shown: list[tuple[int, str]], above: list[tuple[int, str]], output: str,
                   told: bool = False) -> bool:
    """Whether a command that failed printed just what the README shows below it, `shown`, and nothing
    else that says what went wrong. `above`: what it shows for the commands before it, whose output is
    in `output` too. One that shows nothing of an error, or only "Error", doesn't say that the command
    is to fail, unless it was `told` in another way."""
    lines = [line for line in _screen(output) if line.strip()]
    own = {normalize(text): text for _, text in shown if _required(text)}
    known = {*own, *(normalize(text) for _, text in above)}
    return (bool(lines) and normalize(lines[-1]) in own
            and compare([*above, *shown], output) is None
            and all(normalize(line) in known for line in lines if says_wrong(line))
            and (told or any(map(_tells_why, own.values())) and any(
                word.lower() not in _ANYONES for want in own
                for word in re.findall(r"[^\W\d_]{3,}", re.sub(r"<\w+>", "", want)))))


_HELP = re.compile(r"\s--help(?=\s|$)|\s-h$|^\S+ help(?: [\w-]+)*$")
_USAGE = re.compile(r"\s*usage(?::|\s*$)", re.IGNORECASE)  # without the colon: of many Node.js tools
_NAMES = re.compile(r"\s{1,8}(?:(-{1,2}[A-Za-z].*)|([a-z][\w-]*)\s{2,}\S.*)$")
_OPTION = re.compile(r"(?<![\w-])--?[A-Za-z][\w-]*")
# What a help text names itself, and not in a sentence: "  add   Adds one",
# "  add, a", "{add,list}", "[name|size]", "│ --min  -m  INTEGER".
_LISTED = re.compile(r"[\s│|*\[(]*(-{1,2}[A-Za-z].*)")
_DESCRIPTION = re.compile(r"\s{2,}(?![\s-])")
_COMMAND = re.compile(r"[\s│|]{0,8}([a-z][\w-]*)(?=\s{2,}|\s*$|,\s| [(\[<])")
_CHOICES = re.compile(r"[{\[<]([\w-]+(?:[,|][\w-]+)+)[}\]>]")


def only_asks_help(script: str) -> bool:
    """Whether all that a script does, but for `cd` and installs, is `demo --help`."""
    lines = [line.split(" #", 1)[0] for line in script.split("\n")]
    commands = [part.strip() for line in lines for part in _SEGMENTS.split(line)]
    commands = [c for c in commands if c and not c.startswith(("#", "cd ")) and not _INSTALLER.match(c)]
    return bool(commands) and all(map(_HELP.search, commands))


def compare_help(shown: tuple[tuple[int, str], ...], output: str) -> Mismatch | None:
    """Check the help text that a README shows by its options and commands
    alone: how a help text is wrapped, sorted and worded changes with the
    version and the terminal, and nobody has to do anything about it. An
    option counts as there under any of the names on its line. If either has
    no "usage:" or line "Usage", this may be no help text (`df -h`), and every line counts."""
    there: set[str] = set()
    usage = False
    for line in _screen(output):
        usage = bool(line.strip()) and (usage or _USAGE.match(line) is not None)  # it may wrap
        there.update(_OPTION.findall(line) if usage else _options(line), _choices(line))
    screen = [line for line in _screen(output) if line.strip()]
    if not any(map(_USAGE.match, screen)) or not any(_USAGE.match(text) for _, text in shown):
        return compare(shown, output)
    there |= {m[1] for m in map(_COMMAND.match, screen) if m}
    checked = False
    for line_no, text in shown:
        for names in _names(text[:_MAX_LINE]):
            if there.isdisjoint(names):
                return Mismatch(line_no, text.strip(), tuple(screen[:NEAR_LINES]))
            checked = True
    return None if checked else compare(shown, output)


def _options(text: str) -> list[str]:
    """The options that a line lists, up to where their description starts, two spaces on."""
    return _OPTION.findall(_DESCRIPTION.split(m[1])[0]) if (
        m := _LISTED.match(text[:_MAX_LINE])) else []


def _choices(text: str) -> list[str]:
    return [name for names in _CHOICES.findall(text) for name in re.split(r"[,|]", names)]


def _names(text: str) -> list[list[str]]:
    """The options and commands on a line of a help text, each as all of its names."""
    if _USAGE.match(text):
        return [[n] for n in [*_OPTION.findall(text), *_choices(text)] if n != "-h"]
    if (m := _NAMES.match(text)) is None:
        return []
    return [_options(text) if m[1] else [m[2]]]


def _found(want: str, real: list[str], pos: int) -> int:
    """Where `want` is in `real` from `pos` on, or ValueError. What stands for the part that the README left
    out is anything but the word of an error."""
    parts = _LEFT_OUT.split(want)
    if len(parts) == 1:
        return real.index(want, pos)
    for i in range(pos, len(real)):
        if real[i] == want or _has_parts(parts, real[i]):
            return i
    raise ValueError


def _has_parts(parts: list[str], line: str) -> bool:
    """Whether the line is these parts with anything between them."""
    first, *between, last = parts
    if not line.startswith(first) or len(line) < len(first) + len(last) or not line.endswith(last):
        return False
    at, end, rest = len(first), len(line) - len(last), ""
    for part in between:
        if (then := line.find(part, at, end)) < 0:
            return False
        rest += line[at:then] + " "
        at = then + len(part)
    return not says_wrong(rest + line[at:end])


def _required(text: str) -> bool:
    want = normalize(text)
    return bool(want) and not _WILDCARD.match(want) and not _PROGRESS.search(text)


def _find(wanted: list[tuple[int, str, str]], real: list[str], real_raw: list[str]) -> Mismatch | None:
    pos = 0
    for line_no, text, want in wanted:
        try:
            pos = _found(want, real, pos) + 1
        except ValueError:
            return Mismatch(line_no, text.strip(), tuple(real_raw[pos : pos + NEAR_LINES]))
    return None
