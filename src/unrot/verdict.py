"""Why a failed block failed, when the reason changes the verdict.

Two cases from docs/design.md, section 4:

- `couldn't-verify: SSH key`: the failing command is a git command that
  talks to a remote, and ssh said it was refused or couldn't connect. A new
  user without a key on that host fails the same way, and nothing in the
  README is wrong.
- `fail: assumes a tool the README doesn't install`: bash said
  `<tool>: command not found`, and nothing earlier in the README (code or
  prose) installs that tool. Still a fail, with its own reason, so the study
  can count it apart from other failures.

Pure functions only; report.py wires them in.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable, Iterator

from unrot.check import is_installer
from unrot.runner import BLOCK_DIR

COULDNT_VERIFY = "couldn't-verify"
SSH_KEY = "SSH key"
MAY_DEPEND = "may depend on an earlier step"
UNCLEAR_ERROR = "unclear error"  # it can be the README's mistake or unrot's (evidence.py)
ASSUMES_TOOL = "assumes a tool the README doesn't install"
PRINTED_ERROR = "printed an error"  # though the block exits 0 (evidence.bad_line)
DOWNLOAD = "install by download"
SHOWN_FIRST = "installed further down"
NEW_TERMINAL = "needs a new terminal"  # and the README doesn't say so
NEEDS_VENV = "needs an active virtual environment"  # the same
PORT_TAKEN = "port taken"
# A README's verdict when all that is left is what nobody but its reader can check.
WORKS_SO_FAR = "works-so-far"

# git subcommands that talk to a remote and need the key.
_GIT_REMOTE = {"clone", "fetch", "pull", "push", "submodule", "ls-remote"}
# git options before the subcommand that take a value as the next word.
_GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
# scp-like `user@host:path` (git@github.com:org/repo.git) or an ssh:// URL.
_SSH_URL = re.compile(r"^(?:ssh|git\+ssh|ssh\+git)://|^[\w.-]+@[\w.-]+:(?!//)")


# What ssh prints when there is no key for the host, or no way to reach it.
_SSH_REFUSED = re.compile(
    r"Permission denied \([\w,-]*publickey|^[^\S\n]*(?:Host key verification failed|ssh: )", re.MULTILINE)
# git's own line after any ssh failure, but also after a bad local path.
_NO_REMOTE = "Could not read from remote repository"

# A line that the next one continues: a backslash or an open operator.
_CONTINUES = re.compile(r"(?:\\|\|\||&&|\|)\s*$")


def command_at(lines: list[str], n: int | None) -> tuple[int, str]:
    """The command on 1-based script line n, joined with the lines it
    continues from or onto, and the 0-based line it starts at. With no n
    (bash didn't say), or one past the end: the script's last command."""
    if n is None or not 0 < n <= len(lines):
        n = next((i + 1 for i in reversed(range(len(lines))) if lines[i].strip()), 1)
    first = last = n - 1
    while first > 0 and _CONTINUES.search(lines[first - 1]):
        first -= 1
    while last < len(lines) - 1 and _CONTINUES.search(lines[last]):
        last += 1
    return first, " ".join(re.sub(r"\\$", "", line) for line in lines[first:last + 1])


# `ssh://git@github.com:demo/demo` has a port after the colon, and "demo" is none: no key helps.
_NO_SSH_HOST = re.compile(r"^[^\S\n]*ssh: Could not resolve hostname [\w.-]+:(?![A-Z_]+: )[A-Za-z]",
                          re.MULTILINE)


def ssh_key_missing(command: str, output: str) -> bool:
    """Whether a failed command failed for want of an SSH key: it runs git
    against a remote, and ssh's error is in the output. The command alone
    isn't enough: `cd missing && git clone git@...` fails on the `cd`, and
    `git clone --bad-flag git@...` is the README's mistake. So do `pip
    install git+ssh://...` and the like, which run git themselves; the URL
    may be in a requirements file."""
    if _NO_SSH_HOST.search(output):
        return False
    if _SSH_REFUSED.search(output):
        if is_installer(command):
            return True
        # The URL may be out of sight: a submodule, or a remote set earlier.
        return any(True for _ in _git_remote_args(command))
    return _NO_REMOTE in output and is_ssh_git(command)


def is_ssh_git(command: str) -> bool:
    """Whether a command line runs git against an SSH remote it names, e.g.
    `git clone git@github.com:org/repo.git` or `cd x && git -C y fetch
    ssh://host/repo`."""
    return any(_SSH_URL.match(arg) for args in _git_remote_args(command) for arg in args)


def _git_remote_args(command: str) -> Iterator[list[str]]:
    """The arguments of each git command in a line that talks to a remote."""
    try:
        # punctuation_chars splits `cd x;git clone` as the shell does;
        # whitespace_split keeps a URL's ":" and "@" inside its word.
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:  # an unclosed quote: fall back to plain words
        words = command.split()
    for i, word in enumerate(words):
        if word.rsplit("/", 1)[-1] != "git":
            continue
        j = i + 1
        while j < len(words) and words[j].startswith("-"):
            j += 2 if words[j] in _GIT_VALUE_OPTIONS else 1
        if j < len(words) and words[j] in _GIT_REMOTE:
            end = next((k for k in range(j + 1, len(words)) if words[k] and not words[k].strip(";&|()")),
                       len(words))
            yield words[j + 1:end]


# How each program says it: bash in a file or `bash -c` ("<file>: line 3: uv:
# command not found") or reading a script on stdin ("bash: uv: command not
# found"), dash ("/bin/sh: 1: uv: not found"), sudo, and env on a script's
# "#!" line. Line numbers are bounded: a block can print anything.
_NOT_FOUND = re.compile(
    r"^(?:(?P<file>[^\n]*?): (?:line )?(?P<line>\d{1,9}): (?P<a>[^\s:/]+): (?:command )?not found"
    r"|(?:\S*/)?(?:ba|da)?sh: (?P<b>[^\s:/]+): (?:command )?not found"
    r"|(?P<sudo>sudo): (?P<c>[^\s:/]+): command not found"
    r"|(?:\S*/)?env: ['\u2018](?P<d>[^\s:/'\u2019]+)['\u2019]: No such file or directory)\r*$",
    re.MULTILINE)
# "./demo: 1: ELF...: not found": `sh` was given a program for another kind of processor (processor.py).
_PROGRAM_AS_SCRIPT = re.compile(r"\W{0,3}ELF(?!\w)")
# git's own word for an extension that isn't there, maybe with a guess at what was meant.
_NO_GIT_LFS = re.compile(
    r"^git: 'lfs' is not a git command\.[^\n]*"
    r"(?:\s*The most similar commands? (?:is|are)(?:\n\t\S+)+)?\s*\Z", re.MULTILINE)
# make runs a plain command itself ("make: uv: No such file or directory"),
# any other through sh, whose message _NOT_FOUND knows. Its own exit code is
# 2; the command's is in its last line.
_MAKE_NOT_FOUND = re.compile(
    r"g?make(?:\[\d{1,9}\])?: ([^\s:/]+): No such file or directory")
_MAKE_127 = re.compile(r"^g?make(?:\[\d{1,9}\])?: \*\*\* [^\n]{0,500} Error 127\r*$", re.MULTILINE)


def missing_tool(output: str, failed_line: int | None, exit_code: int | None) -> str | None:
    """The command that couldn't be found, if that is why the block failed.

    bash's message about the block's own file names a line, which must be
    the failing one: `if ! uv --version` on another line was handled. A
    message from anything else (a script, `sh -c`, env) can't be placed, so
    it counts only if the block ended in 127, the shell's "not found"; sudo
    exits 1 for it, so its message must be the last thing printed. make exits
    2, and says "Error 127" itself."""
    if exit_code == 2 and (m := _MAKE_127.search(output)) and all(
            # The makes above it add their own lines, and nothing else may follow.
            line.startswith(("make:", "make[", "gmake"))
            for line in output[m.end():].split("\n") if line.strip()):
        # Only the line right above: earlier ones may be about something else.
        above = output[:m.start()].rstrip().rsplit("\n", 1)[-1]
        if by_make := _MAKE_NOT_FOUND.fullmatch(above):
            return by_make[1]
        output, exit_code = above, 127
    if exit_code and _NO_GIT_LFS.search(output[-1000:]):
        return "git-lfs"
    end = len(output.rstrip())
    last = None  # what comes later is nearer the failure
    for m in _NOT_FOUND.finditer(output):
        tool = m["a"] or m["b"] or m["c"] or m["d"]
        if tool.endswith("...") or tool.startswith("-"):
            continue  # "Redirecting...": a web page's text, piped into the shell. "--name": an option
        if _PROGRAM_AS_SCRIPT.match(tool):
            continue
        if m["file"] and m["file"].startswith(f"{BLOCK_DIR}/") and failed_line is not None:
            if int(m["line"]) == failed_line:
                return tool
        elif exit_code == 127 or (m["sudo"] and len(m.group().rstrip()) + m.start() == end):
            last = tool
    return last


# Other names a tool is installed under.
_INSTALLED_AS = {
    "uvx": ("uv",),
    "bunx": ("bun",),
    "conda": ("miniconda", "miniconda3", "anaconda", "miniforge", "miniforge3"),
    "cargo": ("rust", "rustup"),
    "rustc": ("rust", "rustup"),
}
# How a README installs a tool, beyond the generic `<installer> install
# <tool>` below. Kept small: these are the tools READMEs most often assume.
# The README is up to 5 MiB, so none of these may backtrack over a line
# (`install.*uv` is quadratic on "install install install ...").
_RUSTUP = (r"\brustup\.rs\b", r"\brustup-init\b", r"\brustup (?:toolchain install|default)\b")
_CONDA = (r"\b(?:miniconda|anaconda|miniforge)3?-(?:latest|linux|py\d|\d|\$)",)  # Miniconda3-latest-Linux
_NODE = (r"\bnvm install\b", r"nodesource|nodejs\.org", r"\bfnm install\b")
_INSTALL_HINTS: dict[str, tuple[str, ...]] = {
    "uv": (r"astral\.sh/uv",),
    "uvx": (r"astral\.sh/uv",),
    "poetry": (r"install\.python-poetry\.org",),
    "pdm": (r"pdm-project\.org/install|pdm\.fming\.dev",),
    "rye": (r"rye\.astral\.sh|rye-up\.com",),
    "cargo": _RUSTUP,
    "rustc": _RUSTUP,
    "rustup": _RUSTUP[:2],
    "node": _NODE,
    "npm": _NODE,
    "npx": _NODE,
    "nvm": (r"nvm-sh/nvm",),
    "pnpm": (r"get\.pnpm\.io", r"\bcorepack enable\b"),
    "yarn": (r"\bcorepack enable\b", r"yarnpkg\.com/install"),
    "bun": (r"bun\.sh/install",),
    "bunx": (r"bun\.sh/install",),
    "conda": _CONDA,
    "mamba": _CONDA,
    "deno": (r"deno\.land/install|deno\.land/x/install",),
    "go": (r"go\.dev/dl|golang\.org/dl|storage\.googleapis\.com/golang",),
    "just": (r"just\.systems/install",),
    "pre-commit": (r"\binstall \W{0,3}pre-commit\b",),
}
# Tools that a project counts on without shipping them: a README that never
# installs one of these is missing a step. Any other name may be the
# project's own command, or something in a sample.
COMMON_TOOLS = frozenset(_INSTALL_HINTS) | {
    "pipx", "pipenv", "virtualenv", "hatch", "tox", "nox", "gh", "jq",
    "cmake", "cpack", "ctest", "ninja", "task", "ffmpeg", "git-lfs"}
# A package manager installing it by name: `pip install uv`, `pipx install
# poetry`, `npm i -g pnpm`, `cargo install just`, `apt-get install -y jq`.
_INSTALLER = re.compile(
    r"\b(?:(?:pip(?:3(?:\.\d+)?)?|pipx|uv(?: (?:tool|pip))?|conda|mamba|micromamba|brew|apt(?:-get)?|dnf"
    r"|yum|apk|snap|npm|yarn(?: global)?|pnpm|cargo|go|gem|nix-env|winget|choco|scoop|port)"
    r"\s+(?:install|add|i|get)|pacman\s+-S\w*)(?=\s)",
    re.IGNORECASE)
_URL = re.compile(r"https?://[^\s|]+", re.IGNORECASE)
_PIPED_TO_SH = re.compile(r"\|\s*(?:sudo\s+)?(?:ba)?sh\b", re.IGNORECASE)
_INLINE_COMMENT = re.compile(r"(?<=\s)#(?=\s)")
# What ends one command, in a shell line or in prose (`pip install x`, then).
_COMMAND_END = re.compile(r"&&|\|\||[;`]|[,.](?=\s)")


def installs(tool: str, text: str) -> bool:
    """Whether `text` (the README before the failing command) installs
    `tool`, in code or in prose. Any mention counts, also in a block that
    isn't run, such as macOS's `brew install uv`: the README does say how,
    so "assumes a tool" stays the narrower claim."""
    names = [re.compile(rf"(?<![\w-]){re.escape(n)}(?![\w-])", re.IGNORECASE)
             for n in (tool, *_INSTALLED_AS.get(tool, ()))]
    in_url = re.compile(rf"(?<![a-z0-9]){re.escape(tool)}(?![a-z0-9])", re.IGNORECASE)
    hints = [re.compile(p, re.IGNORECASE) for p in _INSTALL_HINTS.get(tool, ())]
    for line in text.replace("\\\n", " ").split("\n"):
        line = _without_comment(line)
        if any(h.search(line) for h in hints):
            return True
        if not any(name.search(line) for name in names) and not in_url.search(line):
            continue
        for part in _COMMAND_END.split(line):
            if (m := _INSTALLER.search(part)) and any(name.search(part, m.end()) for name in names):
                return True
            # `curl -fsSL https://.../install.sh | sh` with the tool in the URL.
            pipes = [p.start() for p in _PIPED_TO_SH.finditer(part)]
            if pipes and any(in_url.search(u.group()) for u in _URL.finditer(part, 0, pipes[-1])):
                return True
    return False


# `pip install -e .`, `pipx install ".[cli]"`, `npm install -g .`
_THIS_FOLDER = re.compile(r"""\s["']?\./?(?:\[[^\]\n]{0,500}\])?["']?(?=\s|$)""")


def installs_repo(text: str) -> bool:
    """Whether `text` installs what is in the current folder: the repo's own
    package, whatever its name."""
    for line in text.replace("\\\n", " ").split("\n"):
        for part in _COMMAND_END.split(_without_comment(line)):
            if (m := _INSTALLER.search(part)) and _THIS_FOLDER.search(part, m.end()):
                return True
    return False


_SETS_UP_REPO = re.compile(
    r"\b(?:uv sync|(?:poetry|pdm|pipenv) install)(?![\w-])"
    r"|\b(?:pip3?|uv pip) install\b[^\n;&|]{0,300}\s(?:-r|--requirement)[ =]")


def sets_up_repo(text: str) -> bool:
    """Whether a README installs what is in the repo's own folder."""
    return installs_repo(text) or _SETS_UP_REPO.search(text) is not None


_BARE = re.compile(r"\s--(?:bare|mirror)\b")  # those have no files to work with


def uses_repo(readme: str) -> bool:
    """Whether a reader of this README works in a copy of the repo."""
    clones = any("git clone" in line and not _BARE.search(line.rpartition("git clone")[2])
                 for line in readme.split("\n"))
    return clones or sets_up_repo(readme)


_IN_REPO = re.compile(
    r"\bclon(?:e|ed|ing)\b|\bcheck(?:ed|ing)?[ -]?out (?:the|this|our) (?:\w+ )?(?:repo|project|code|source)"
    r"|\bcheckout\b|\bfrom (?:the )?sources?\b|\bgo\.(?:mod|work)\b|\bgo (?:mod|work)\b"
    r"|\b(?:in|inside|from|of|to|into) (?:the|this|your|an?)(?: [\w-]+){0,2} "
    r"(?:repo(?:sitory)?|project|folder|directory|module|root)\b"
    r"|\bGOPATH\b|\bgo ?(?:version )?v?1\.\d+ (?:or|and) (?:older|earlier|below|lower)\b"  # those let it work
    r"|\b(?:repo(?:sitory)?|project)(?:'s)? (?:root|folder|directory)\b", re.IGNORECASE)


def says_in_repo(readme: str) -> bool:
    """Whether a README may have its reader stand in the repo, or in a project, by words alone."""
    return _IN_REPO.search(readme) is not None


def downloads(tool: str, text: str) -> bool:
    """Whether `text` links to a release file named after the tool, e.g.
    `[Linux](https://github.com/o/tool/releases/latest/download/tool)`: the
    README says how to get it, in a step that isn't a command. A link to the
    releases page alone doesn't count, as most are a badge or a changelog."""
    return re.search(r"""(?:\]\(|\]:[ \t]?|href=["']?|<)<?https?://[^\s()"'<>]{1,300}/releases/"""
                     rf"""(?:latest/download|download/[^\s()"'<>/]{{1,100}})/{re.escape(tool)}(?![a-z0-9])""",
                     text, re.IGNORECASE) is not None


def _without_comment(line: str) -> str:
    """The line up to an inline ` # comment` (`pip install x  # or use uv`).
    A line that starts with "#" stays: it's a heading, or a comment that
    tells the reader what to run."""
    start = len(line) - len(line.lstrip())
    m = _INLINE_COMMENT.search(line, start + 1)
    return line[:m.start()] if m else line


def before_tool(command: str, tool: str) -> str:
    """The part of a command line that runs before `tool` does, e.g.
    `pip install uv &&` of `pip install uv && uv sync`."""
    runs_tool = re.compile(rf"\s*(?:\w+=\S*\s+)*(?:sudo\s+)?{re.escape(tool)}(?!\S)")
    before = []
    for part in re.split(r"(&&|\|\||[;|])", command):
        if runs_tool.match(part):
            break
        before.append(part)
    return "".join(before)


def readme_verdict(statuses: Iterable[str]) -> str:
    """fail if any block failed, else couldn't-verify if any block
    couldn't be verified, else pass (design doc, section 4). A
    couldn't-verify may still turn out to be WORKS_SO_FAR."""
    seen = set(statuses)
    if "fail" in seen:
        return "fail"
    if COULDNT_VERIFY in seen:
        return COULDNT_VERIFY
    return "pass"
