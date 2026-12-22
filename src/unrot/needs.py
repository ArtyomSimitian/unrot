"""What a failed command said it needs that this machine doesn't have.

The planner stops at commands that visibly need an API key or a GPU, but
often nothing in the README shows it, and only the error does. Such a block
is `couldn't-verify`, not `fail`: the README may work for someone who has
the key (docs/design.md, section 4).

A wrong match hides a real failure, so only errors that name the need count,
and only where the reason for a failure is: the end of the output, or the
last exception of a Python traceback. When in doubt it stays a `fail`.

Pure functions only; report.py wires them in.
"""

from __future__ import annotations

import re

from unrot.rules import GPU, SECRET

DISPLAY, PROMPT, RATE_LIMIT = "display", "prompt", "rate limit"

_LAST_LINES = 15  # how far up from the end an error can start
_LINE_CHARS = 1000  # a minified bundle in a stack trace is one long line

# A variable that holds a key to someone's service. Not PASSWORD, nor the
# SECRET_KEY of a web framework: the reader makes those up, so a README that
# doesn't say to set them is missing a step.
_KEY = (r"\b(?!(?:DJANGO_|FLASK_|APP_)?SECRET_KEY\b)(?:[A-Z][A-Z0-9_]*_)?"
        r"(?:API_?KEY|API_TOKEN|ACCESS_TOKEN|AUTH_TOKEN|TOKEN|ACCESS_KEY(?:_ID)?|SECRET_KEY|CLIENT_SECRET"
        r"|CREDENTIALS)\b")
_UNSET = (r"(?i:not (?:been )?(?:set|found|provided|defined|configured|specified)|n't (?:set|found|provided)"
          r"|missing|required|must be|undefined|unset|unbound|empty)")
_SET_IT = r"(?i:please|\bset (?:the|your|an?)\b|\bsetting\b|\bprovide\b|\bno\b|missing)"

_NEEDS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (need, re.compile("|".join(patterns), re.MULTILINE)) for need, patterns in (
        (SECRET, (
            rf"^KeyError: ['\"]{_KEY}['\"]$",
            rf"{_KEY}[^\n]{{0,80}}{_UNSET}",
            rf"^\s*export {_KEY}=",
            rf"{_SET_IT}[^\n]{{0,60}}{_KEY}",
            r"(?i:\bapi[ _-]?key\b[^\n]{0,60}(?:not (?:set|found|provided|configured|specified|valid)"
            r"|missing|is required|must be (?:set|provided)|is invalid))",
            r"(?i:\b(?:no|missing|invalid|incorrect) (?:\w+ ){0,2}api[ _-]?key\b"
            r"(?! (?:argument|option|parameter)))",
            r"(?i:\w*api_?key\n\s+Field required)",  # pydantic settings
            r"(?i:\bmissing credentials\b|\bunable to locate credentials\b|\bcredentials were not found\b)",
            r"\bCould not resolve authentication method\b",
            r"^[\w.]*AuthenticationError:",
            r"(?i:\bnot (?:currently )?logged in\b|\byou (?:must|need to) (?:be logged|log) in\b)",
            r"\bgh auth login\b|\bENEEDAUTH\b|\bkaggle\.json\b|(?i:\bcannot access gated repo\b)",
        )),
        (GPU, (
            r"Found no NVIDIA driver|Torch not compiled with CUDA|No CUDA GPUs are available",
            r"torch\.cuda\.is_available\(\) is False|no CUDA-capable device",
            r"couldn't communicate with the NVIDIA driver|CUDA_HOME environment variable is not set",
            r"^(?:ImportError|OSError): lib(?:cuda|nvidia-ml)\.so",
            r"(?i:\bno (?:cuda |nvidia )?gpus? (?:was |were |is |are )?(?:found|detected|available))",
            r"(?i:\b(?:requires?|needs?) (?:an? )?(?:cuda|nvidia|gpu)\b(?! (?:toolkit|version)))",
        )),
        (DISPLAY, (
            r"\bno \$DISPLAY\b|\bDISPLAY environment variable is missing|\bMissing X server\b",
            r"(?i:\b(?:cannot|can't|could not|couldn't|unable to|failed to) "
            r"(?:open|connect to) (?:x )?display\b)",
            r"\bNoSuchDisplayException\b|\bDisplayNameError\b|\bNo available video device\b",
            r"\bheaded browser without having a XServer\b",
        )),
        (PROMPT, (
            r"^EOFError: EOF when reading a line$",
            r"^(?:click\.exceptions\.)?Abort$",
            # The prompt has no line end: `Name: Aborted!` (click), `Do you
            # want to continue? [Y/n] Abort.` (apt, if told to ask). A lone `Aborted!` can be anything.
            r"\S.*[\])?:]\s*Abort(?:ed)?[.!]$",
            r"(?i:\brequires an interactive terminal\b|\b(?:stdin|input) is not a (?:tty|terminal)\b)",
        )),
        (RATE_LIMIT, (
            r"(?i:\bAPI rate limit exceeded\b|\breached your (?:\w+ )?pull rate limit\b"
            r"|\b429\b.{0,20}Too Many Requests)",
        )),
    ))

# Not why it failed: a warning, or a program that went on without it. And a
# name the code gets wrong, which is a bug wherever it runs.
_NOT_IT = re.compile(
    r"(?i:\bwarn(?:ing)?\b|\w+Warning\b|\bskip|\bfall(?:ing|s)? ?back\b|\busing (?:the )?cpu\b|\boptional"
    r"|^\W*(?:info|debug|note)\b)|^(?:NameError|AttributeError|SyntaxError|ModuleNotFoundError):")
# Not pip's: it prints a build's traceback indented, and goes on after it.
_TRACEBACK = re.compile(r"^(?!\s).*Traceback \(most recent call last\):\s*$")
_TEST_FAILED = re.compile(r"^(?:FAILED|ERROR) \S+(?:::| - )")


def missing_need(lines: list[str]) -> str | None:
    """The need a failed command's output (as screen lines) names, if any."""
    failed_tests = [line for line in lines if _TEST_FAILED.match(line)]
    if failed_tests:
        # pytest's summary: every failure must be for the same need.
        needs = {_named(line.partition(" - ")[2]) for line in failed_tests}
        return needs.pop() if len(needs) == 1 else None
    return _named("\n".join(_reason(lines)))


def _reason(lines: list[str]) -> list[str]:
    """The lines that say why the command failed."""
    start = next((i for i in reversed(range(len(lines))) if _TRACEBACK.match(lines[i])), None)
    if start is None:
        return [line for line in lines if line.strip()][-_LAST_LINES:]
    # Below the header the frames are indented; the exception is not.
    error = next((i for i in range(start + 1, len(lines)) if lines[i][:1].strip()), len(lines))
    return lines[error:error + _LAST_LINES]


def _named(text: str) -> str | None:
    lines = [line[:_LINE_CHARS] for line in text.split("\n")]
    text = "\n".join(line for line in lines if not _NOT_IT.search(line))
    return next((need for need, pattern in _NEEDS if pattern.search(text)), None)
