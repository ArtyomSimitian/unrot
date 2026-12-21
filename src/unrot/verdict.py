"""Why a failed block failed, when the reason changes the verdict.

Two cases from docs/design.md, section 4:

- `couldn't-verify: SSH key`: the failing command is a git command that
  talks to an SSH remote (`git@host:path`, `ssh://...`). A new user without
  a key on that host fails the same way, and nothing in the README is wrong.
- `fail: assumes a tool the README doesn't install`: bash said
  `<tool>: command not found`, and nothing earlier in the README (code or
  prose) installs that tool. Still a fail, with its own reason, so the study
  can count it apart from other failures.

Pure functions only; cli.py wires them in.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable

COULDNT_VERIFY = "couldn't-verify"
SSH_KEY = "SSH key"
ASSUMES_TOOL = "assumes a tool the README doesn't install"

# git subcommands that talk to a remote and need the key.
_GIT_REMOTE = {"clone", "fetch", "pull", "push", "submodule", "ls-remote"}
# git options before the subcommand that take a value as the next word.
_GIT_VALUE_OPTIONS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path"}
# scp-like `user@host:path` (git@github.com:org/repo.git) or an ssh:// URL.
_SSH_URL = re.compile(r"^(?:ssh|git\+ssh|ssh\+git)://|^[\w.-]+@[\w.-]+:(?!//)")


def is_ssh_git(command: str) -> bool:
    """Whether a command line runs git against an SSH remote, e.g.
    `git clone git@github.com:org/repo.git` or `cd x && git -C y fetch
    ssh://host/repo`. Only what is on the line counts: `git pull` from a
    remote that is SSH because of an earlier clone is not detected."""
    try:
        words = shlex.split(command, comments=True)
    except ValueError:  # an unclosed quote: fall back to plain words
        words = command.split()
    for i, word in enumerate(words):
        if word.rsplit("/", 1)[-1] != "git":
            continue
        j = i + 1
        while j < len(words) and words[j].startswith("-"):
            j += 2 if words[j] in _GIT_VALUE_OPTIONS else 1
        if j < len(words) and words[j] in _GIT_REMOTE:
            # The URL is the first SSH-looking word up to the next command.
            for arg in words[j + 1:]:
                if arg in ("&&", "||", ";", "|"):
                    break
                if _SSH_URL.match(arg):
                    return True
    return False


# bash: "<file>: line 3: uv: command not found"; dash: "sh: 1: uv: not found".
_NOT_FOUND = re.compile(
    r"^(?:.*?: line (\d+)|sh: \d+): ([^\s:/]+): (?:command )?not found$", re.MULTILINE)


def missing_tool(output: str, failed_line: int | None) -> str | None:
    """The command bash couldn't find, if that is why the block failed: the
    message for the failing line if there is one, else the first one."""
    found = [(int(m.group(1)) if m.group(1) else None, m.group(2)) for m in _NOT_FOUND.finditer(output)]
    if not found:
        return None
    for line, tool in found:
        if failed_line is not None and line == failed_line:
            return tool
    return found[0][1]


# How a README installs a tool, beyond the generic `<installer> install
# <tool>` below. Kept small: these are the tools READMEs most often assume.
_INSTALL_HINTS: dict[str, tuple[str, ...]] = {
    "uv": (r"astral\.sh/uv", r"\bbrew install uv\b"),
    "uvx": (r"astral\.sh/uv", r"\binstall\b[^\n]*\buv\b"),
    "poetry": (r"install\.python-poetry\.org",),
    "pdm": (r"pdm-project\.org/install|pdm\.fming\.dev",),
    "rye": (r"rye\.astral\.sh|rye-up\.com",),
    "cargo": (r"rustup|sh\.rustup\.rs",),
    "rustc": (r"rustup|sh\.rustup\.rs",),
    "rustup": (r"rustup|sh\.rustup\.rs",),
    "node": (r"\bnvm install\b", r"nodesource|nodejs\.org", r"\bfnm install\b"),
    "npm": (r"\bnvm install\b", r"nodesource|nodejs\.org", r"\bfnm install\b"),
    "npx": (r"\bnvm install\b", r"nodesource|nodejs\.org", r"\bfnm install\b"),
    "nvm": (r"nvm-sh/nvm",),
    "pnpm": (r"get\.pnpm\.io", r"\bcorepack enable\b"),
    "yarn": (r"\bcorepack enable\b", r"yarnpkg\.com/install"),
    "bun": (r"bun\.sh/install",),
    "deno": (r"deno\.land/install|deno\.land/x/install",),
    "go": (r"go\.dev/dl|golang\.org/dl|storage\.googleapis\.com/golang",),
    "just": (r"just\.systems/install",),
    "pre-commit": (r"\binstall\b[^\n]*\bpre-commit\b",),
}
# A package manager installing it by name: `pip install uv`, `pipx install
# poetry`, `npm i -g pnpm`, `cargo install just`, `apt-get install -y jq`.
_INSTALLERS = (r"(?:pip3?|pipx|python3? -m pip|uv (?:tool|pip)|conda|mamba|brew|apt(?:-get)?|dnf|yum"
               r"|apk|snap|npm|yarn(?: global)?|pnpm|cargo|go|gem|nix-env)")


def installs(tool: str, text: str) -> bool:
    """Whether `text` (the README before the failing command) installs `tool`."""
    name = re.escape(tool)
    generic = rf"\b{_INSTALLERS}\s+(?:install|add|i|get)\b[^\n]*?(?<![\w-]){name}(?![\w-])"
    if re.search(generic, text, re.IGNORECASE):
        return True
    # `curl -fsSL https://.../install.sh | sh` with the tool in the URL.
    if re.search(rf"https?://\S*{name}\S*\s*\|\s*(?:sudo\s+)?(?:ba)?sh\b", text, re.IGNORECASE):
        return True
    return any(re.search(p, text, re.IGNORECASE) for p in _INSTALL_HINTS.get(tool, ()))


def readme_verdict(statuses: Iterable[str]) -> str:
    """fail if any block failed, else couldn't-verify if any block
    couldn't be verified, else pass (design doc, section 4)."""
    seen = set(statuses)
    if "fail" in seen:
        return "fail"
    if COULDNT_VERIFY in seen:
        return COULDNT_VERIFY
    return "pass"
