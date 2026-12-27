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
from textwrap import dedent

from unrot.rules import DOCKER, GPU, PLACEHOLDER, SECRET, YOUR_FILE, commands_by_line
from unrot.script import split_lines

DISPLAY, PROMPT, RATE_LIMIT = "display", "prompt", "rate limit"
DISK = "out of disk space"  # the container's limit, or the machine's
ROOT, SYSTEMD = "root", "systemd"  # a README for a server, where you are root
PRODUCT, PYTHON_VERSION = "another product", "another Python version"
ALREADY_THERE = "folder already there"

# What a README adds to but doesn't install: the reader has it already, or
# wouldn't read on ("add this skill to Claude Code").
_PRODUCTS = {
    "adb", "agy", "claude", "code", "codex", "copilot", "cursor", "cursor-agent", "emacs", "flatpak", "gedit",
    "gemini", "helm", "kubectl", "minikube", "nvim", "ollama", "openclaw", "opencode", "snap", "vim"}
_DOCKER = {"docker", "docker-compose", "podman"}
_PYTHON = re.compile(r"python3\.\d{1,2}")


def assumed_product(tool: str) -> str | None:
    """Why a command that isn't there says nothing about the README, if so."""
    if _PYTHON.fullmatch(tool):
        return PYTHON_VERSION  # `python3.10 -m venv x`: it says which one you need
    return DOCKER if tool in _DOCKER else PRODUCT if tool in _PRODUCTS else None


# What only the reader has, so no run of unrot can tell how such a step goes.
ONLY_THE_READER = frozenset({PLACEHOLDER, SECRET, GPU, DOCKER, YOUR_FILE, PRODUCT, PROMPT, DISPLAY, SYSTEMD})

_ISNT_THERE = re.compile(
    r"no such file|not found|n't exist|not exist|not a file"
    r"|cannot (?:find|stat|open|read)|can(?:'|\u2019)t (?:find|open|read)|FileNotFound"
    r"|could not (?:find|open|read)", re.IGNORECASE)
# Data by its name. A script, a template or a settings file is as likely part
# of the project, moved or never added.
_DATA = re.compile(
    r"[\w+-][\w.+-]*\.(?:csv|tsv|xlsx?|parquet|jsonl|ndjson|npy|npz|h5|hdf5|mat|pkl|pdf|docx?|pptx?|epub"
    r"|png|jpe?g|gif|webp|tiff?|bmp|svg|heic|mp[34]|wav|flac|ogg|m4a|mov|mkv|webm|avi|srt"
    r"|vcf|bcf|bam|sam|cram|bed|gtf|gff3?|fa|fasta|fna|faa|fai|fastq|fq|gb|gbk|pdb|cif|sdf|mol2?|smi|xyz"
    r"|nii|dcm|mrc|las|laz|ply|stl|obj|step|dxf|shp|geojson|kml|gpx|nc|grib|tle|pcap|dump|lime|evtx|bak)"
    r"(?:\.(?:gz|bz2|xz|zst))?$", re.IGNORECASE)
_MAKES_IT = r"\b(?:writes?|creates?|generates?|saves?|saved|produces?|outputs?|exports?)\b[^\n]{0,80}"


def readers_file(command: str, output: list[str]) -> str | None:
    """The file of the reader's own that a failed command didn't find: data
    by its name (`demo run scan.vcf`), or something in their home folder
    (`cd ~/projects/app`). The error has to name it."""
    errors = [line[:_LINE_CHARS] for line in output[-_LAST_LINES:] if _ISNT_THERE.search(line[:_LINE_CHARS])]
    if not errors:
        return None
    for _, commands in commands_by_line(split_lines(command)):
        for c in commands:
            for word in c.args():
                path = (word.rpartition("=")[2] if word.startswith("-") else word).removeprefix("./")
                home = re.match(r"~/[^\s.]", path) is not None
                name = path[2:] if home else path
                if (home or _DATA.match(name)) and any(name in line for line in errors):
                    return path
    return None


def made_above(path: str, commands: str, prose: str) -> bool:
    """Whether the README has the reader make this file, or its folder,
    above: a command names it, or the text says that one writes it."""
    home = "/".join(path.split("/")[:2]) if path.startswith("~/") else path
    return home in commands or re.search(_MAKES_IT + re.escape(home), prose, re.IGNORECASE) is not None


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

# What Python says when a command (or a file) isn't there.
_NO_COMMAND = r"FileNotFoundError: \[Errno 2\] [^\n]*:"

_NO_LATER_ERROR = r"(?![\s\S]*\n\W*(?i:error|fatal)\b(?![^\n]*(?i:terminal|interactive|tty)))"

_NEEDS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (need, re.compile("|".join(patterns), re.MULTILINE)) for need, patterns in (
        (DISK, (
            # As the end of an error, not in a sentence about it. After it:
            # Python's file name, Rust's "(os error 28)", Node's ", open '/x'".
            r"(?:[:\](]|ENOSPC:) ?[Nn]o space left on device(?: \((?:os error )?28\))?"
            r"(?:: ['\"b][^\n]*|, [a-z]+(?: ['\"/][^\n]*)?)?[\s'\")\].]*$",
            r"^E: You don't have enough free space in ",  # apt
        )),
        # A program that looks for one itself: "Error: 'claude' not found in PATH".
        # The exceptions are Python's for a command, not a file (error_lines).
        *((need, (rf"['\"`](?:{names})['\"`] (?:was )?(?i:not found (?:in|on) (?:your )?path\b)",
                  rf"^{_NO_COMMAND} '(?:{names})'$"))
          for need, names in ((PRODUCT, "|".join(sorted(_PRODUCTS))), (DOCKER, "|".join(sorted(_DOCKER))))),
        (DOCKER, (
            r"(?i:\bcannot connect to the docker daemon\b|\bdocker daemon is not running\b"
            r"|\b(?:could not|couldn't|failed to|unable to) start (?:the )?docker daemon\b)",
            # Not a tip, or a program that goes on without it.
            r"(?i:^(?!\W*(?:hint|tip)\b)(?![^\n]*\b(?:instead|locally|continuing|without)\b)[^\n]*"
            r"\bdocker (?:(?:executable |command )?(?:was |is )?not (?:found|installed)|is required)\b)",
            r"(?i:^\W*(?:error|fatal)\b[^\n]*\b(?:requires?|needs|runs on) docker\b)",
            r"\bError while fetching server API version\b",  # docker's Python package
        )),
        (SYSTEMD, (r"^System has not been booted with systemd as init system\b",)),
        (ROOT, (
            r"^E: [^\n]*\bare you root\?$|^E: [^\n]*/var/lib/(?:apt|dpkg)/[^\n]*\(13: Permission denied\)$",
            r"(?i:\b(?:must|needs? to|has to|should) be run (?:as|with) (?:the )?(?:root|sudo)\b"
            r"|\bplease run (?:this (?:script )?)?(?:as|with) (?:root|sudo)\b)",
        )),
        # The README shows two ways to clone, or unrot started inside the repo.
        (ALREADY_THERE, (
            r"^fatal: destination path '[^\n]*' already exists and is not an empty directory\.$",)),
        (PYTHON_VERSION, (  # `pipx install x --python=3.11`
            r"^\W*No executable for the provided Python version '3[.\d]*' found in PATH\b",)),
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
            r"(?i:^error: no [^\n]{1,40} configured\b[^\n]{0,20}\b(?:run|use)\b[^\n]{0,60}\blogin\b)",
            r"\bgh auth login\b|\bENEEDAUTH\b|\bkaggle\.json\b|(?i:\bcannot access gated repo\b)",
        )),
        (GPU, (
            r"Found no NVIDIA driver|Torch not compiled with CUDA|No CUDA GPUs are available",
            r"torch\.cuda\.is_available\(\) is False|no CUDA-capable device",
            r"couldn't communicate with the NVIDIA driver|CUDA_HOME environment variable is not set",
            r"^(?:ImportError|OSError): lib(?:cuda|nvidia-ml)\.so",
            r"\bfatal error: (?:cuda|cuda_runtime|cutlass/\S+|vector_types|nvml)\.h: No such file",
            r"(?i:\bno (?:cuda |nvidia |supported |compatible )?gpus? "
            r"(?:was |were |is |are )?(?:found|detected|available))",
            r"(?i:\b(?:requires?|needs?) (?:an? )?(?:cuda|nvidia|gpu)\b(?! (?:toolkit|version)))",
        )),
        (DISPLAY, (
            r"\bCould not load the Qt platform plugin \"xcb\"",
            r"\bno \$DISPLAY\b|\bDISPLAY environment variable is missing|\bMissing X server\b",
            r"(?i:\b(?:cannot|can't|could not|couldn't|unable to|failed to) "
            r"(?:open|connect to) (?:x )?display\b)",
            r"\bNoSuchDisplayException\b|\bDisplayNameError\b|\bNo available video device\b",
            r"\bheaded browser without having a XServer\b",
        )),
        (PROMPT, (
            r"^(?:\W*)EOFError:(?: |\s*\n\W*)EOF when reading a line$",
            # epoll says so of an input that is no terminal, without a file's name.
            r"^PermissionError: \[Errno 1\] Operation not permitted$",
            r"\breadline: No such device or address\b"
            rf"|(?i:\bno (?:terminal|tty) (?:is )?(?:available|detected|found)\b"
            rf"(?![^\n]*(?:using|disabl|falling)))(?![\s\S]*\n[^\n]*(?i:\berror:)){_NO_LATER_ERROR}",
            r"^termios\.error: \(25, 'Inappropriate ioctl for device'\)$",
            r"\[ERR_USE_AFTER_CLOSE\]: readline was closed$",
            r"^(?:click\.exceptions\.)?Abort$",
            # The prompt has no line end: `Name: Aborted!` (click), `Do you
            # want to continue? [Y/n] Abort.` (apt, if told to ask). A lone `Aborted!` can be anything.
            r"\S.*[\])?:]\s*Abort(?:ed)?[.!]$",
            r"\S.*\]:\s*Error making certificate request$",  # openssl req
            r"(?i:\b(?:requires|needs) (?:an interactive|a) terminal\b"
            r"|\bstdin is not a (?:tty|terminal)\b|\bunable to run interactively\b)",
            # Only a remark, if another error comes after it.
            r"(?:(?i:\binput is not a (?:tty|terminal)\b"
            r"|\bnon-interactive (?:environment|terminal|shell) detected\b"
            r"|\bin (?:an? )?non-interactive (?:mode|(?:session|environment|shell|terminal)s?)\b)"
            rf"|/dev/tty: No such device or address){_NO_LATER_ERROR}",
        )),
        (RATE_LIMIT, (
            r"(?i:\bAPI rate limit exceeded\b|\breached your (?:\w+ )?pull rate limit\b"
            r"|\b429\b.{0,20}Too Many Requests"
            r"|\breturned error: 429\b|\bHTTP error 429\b)",  # git's and curl's, pip's
            r"^[\w.]*RateLimitError:",  # openai's and others' exceptions
        )),
    ))

# Not why it failed: a warning, or a program that went on without it, or says
# it needs no key. And a name the code gets wrong or an argument the README
# leaves out, which is a mistake wherever it runs. ("Warning: Input is not a
# terminal" is all that Python's prompt_toolkit says before it gives up.)
_NOT_IT = re.compile(
    r"(?i:\bwarn(?:ing)?\b(?!: Input is not a terminal)"
    r"|\w+Warning\b|\bskip|\bfall(?:ing|s)? ?back\b|\busing (?:the )?cpu\b|\boptional"
    r"|^\W*(?:info|debug|note)\b|^\W*(?:error: )?missing argument\b"
    r"|\b(?:no|without(?: an?)?) (?:\w+ ){0,2}(?:api[ _-]?key|token)s? (?:is |are )?"
    r"(?:required|needed|necessary)\b"
    r"|(?:api[ _-]?key|token)s? (?:is |are )?not (?:required|needed|necessary)\b)"
    r"|^(?:NameError|ReferenceError|AttributeError|SyntaxError|ModuleNotFoundError):")
# Not pip's: it prints a build's traceback indented, and goes on after it.
_TRACEBACK = re.compile(r"^(?!\s).*Traceback \(most recent call last\):\s*$")
# pytest's summary, and the title of a failed test's own section. Tracebacks
# have rules like "_ _ _ _" between their frames.
_TEST_FAILED = re.compile(r"^(?:FAILED|ERROR) \S+(?:::| - |\.py$)")
_TEST_TITLE = re.compile(r"^_+ (?!_ |coverage: ).+ _+$")
# unittest's (and Django's) "ERROR: test_x (module.Class.test_x)", below a rule.
_UNITTEST_RULE = "=" * 70
_UNITTEST_TITLE = re.compile(r"^(?:ERROR|FAIL): \S+ \(")
_UNITTEST_SUMMARY = re.compile(r"^FAILED \((.*)\)$")
_UNITTEST_COUNT = re.compile(r"(?<!expected )(?:failures|errors|unexpected successes)=(\d{1,9})")


def missing_need(lines: list[str]) -> str | None:
    """The need a failed command's output (as screen lines) names, if any."""
    failed_tests = [line for line in lines if _TEST_FAILED.match(line)]
    if failed_tests:
        # pytest's summary: every failure must be for the same need.
        need = _same_need([line.partition(" - ")[2] for line in failed_tests])
        if need or not any(" - " not in line or line.endswith("...") for line in failed_tests):
            return need
        # Cut to the terminal's width: each test's own section has it whole.
        tests = _sections(lines, [i for i, line in enumerate(lines) if _TEST_TITLE.match(line)])
        return _same_need([_test_error(t) for t in tests]) if len(tests) == len(failed_tests) else None
    tests = _sections(lines, [i for i, line in enumerate(lines)
                              if i and lines[i - 1] == _UNITTEST_RULE and _UNITTEST_TITLE.match(line)])
    if tests:
        # The same for unittest, if its count says that these are all of them.
        counts = [m[1] for line in lines if (m := _UNITTEST_SUMMARY.match(line))]
        whole = len(counts) == 1 and sum(map(int, _UNITTEST_COUNT.findall(counts[0]))) == len(tests)
        return _same_need(["\n".join(error_lines(t)) for t in tests]) if whole else None
    return _named("\n".join(error_lines(lines)))


def _sections(lines: list[str], starts: list[int]) -> list[list[str]]:
    return [lines[i:j] for i, j in zip(starts, [*starts[1:], len(lines)], strict=False)]


def _same_need(errors: list[str]) -> str | None:
    needs = {_named(error) for error in errors}
    return needs.pop() if len(needs) == 1 else None


def _test_error(section: list[str]) -> str:
    """The exception in pytest's section of a failed test: its last `E  ` lines."""
    end = next((i + 1 for i in reversed(range(len(section))) if section[i].startswith("E  ")), 0)
    start = end
    while start > 0 and section[start - 1].startswith("E  "):
        start -= 1
    return dedent("\n".join(line[1:] for line in section[start:end]))


def error_lines(lines: list[str]) -> list[str]:
    """The lines that say why the command failed."""
    start = next((i for i in reversed(range(len(lines))) if _TRACEBACK.match(lines[i])), None)
    if start is None:
        return [line for line in lines if line.strip()][-_LAST_LINES:]
    # Below the header the frames are indented; the exception is not.
    error = next((i for i in range(start + 1, len(lines)) if lines[i][:1].strip()), len(lines))
    if start and any(ln.startswith("subprocess.CalledProcessError: ") for ln in lines[error:error + 1]):
        return error_lines(lines[:start])  # a script around the command that failed, which printed why
    if not any("_execute_child" in line for line in lines[start:error]):  # subprocess: it is a command
        return [ln for ln in lines[error:error + _LAST_LINES] if not re.match(_NO_COMMAND, ln)]
    return lines[error:error + _LAST_LINES]


def _named(text: str) -> str | None:
    lines = [line[:_LINE_CHARS] for line in text.split("\n")]
    text = "\n".join(line for line in lines if not _NOT_IT.search(line))
    return next((need for need, pattern in _NEEDS if pattern.search(text)), None)
