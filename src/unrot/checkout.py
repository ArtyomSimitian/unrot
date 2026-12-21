"""Getting the repo under test onto the host, and recognizing a README that
clones it.

The runner copies a Checkout into the container as a clean template. If the
README clones this same repo, the shell's `git` wrapper turns that clone
into a copy of the template (see runner.py), so every run tests the pinned
commit instead of whatever the default branch is that day.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Checkout:
    path: Path
    """The repo on the host."""

    name: str
    """Directory name a `git clone` would create, e.g. "requests"."""

    slug: str | None
    """Lowercase "owner/repo" on GitHub, if known. None disables the
    clone wrapper, so the shell starts inside the repo."""

    sha: str | None
    """Commit that was checked out, if the folder is a git repo."""


# Every way a README or a CLI argument might name a GitHub repo. Only the
# https/http forms are ever intercepted (see _GIT_WRAPPER in runner.py):
# git:// is shut down on GitHub, a schemeless URL is a local path to real
# git, and SSH needs a key a new user doesn't have.
_GITHUB_PREFIXES = (
    "https://github.com/",
    "http://github.com/",
    "https://www.github.com/",
    "http://www.github.com/",
    "git://github.com/",
    "ssh://git@github.com/",
    "git@github.com:",
    "github.com/",
)


def github_slug(url: str) -> str | None:
    """"https://github.com/Psf/Requests.git" -> "psf/requests"; None if the
    URL is not a GitHub repo URL. Keep in sync with is_self in runner.py's
    git wrapper, which does the same in bash for the https/http forms."""
    u = url.strip().lower().rstrip("/")
    u = u.removesuffix(".git")
    for prefix in _GITHUB_PREFIXES:
        if u.startswith(prefix):
            rest = u[len(prefix):]
            parts = rest.split("/")
            if len(parts) == 2 and all(p not in ("", ".", "..") for p in parts):
                return rest
    return None


def from_local(path: str | Path) -> Checkout:
    """Use a folder as it is, uncommitted changes included (T1)."""
    p = Path(path).resolve()
    if not p.is_dir():
        raise FileNotFoundError(p)
    # Only trust git if the folder is the top of its own repo. Otherwise a
    # plain folder inside some other checkout would get that repo's slug
    # and commit, and its README's clone of that repo would be intercepted.
    top = _git(p, "rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != p:
        return Checkout(path=p, name=p.name, slug=None, sha=None)
    origin = _git(p, "remote", "get-url", "origin")
    return Checkout(
        path=p,
        name=p.name,
        slug=github_slug(origin) if origin else None,
        sha=_git(p, "rev-parse", "HEAD"),
    )


def clone(url: str, dest: str | Path, ref: str | None = None) -> Checkout:
    """Blobless clone (T2): full history and tags, so tools that read the
    version from git (setuptools-scm) work, but file contents are only
    downloaded for the commit that is checked out."""
    if ref is not None and (not ref or ref.startswith("-")):
        raise ValueError(f"not a valid ref: {ref!r}")
    dest = Path(dest)
    # A missing or private repo makes GitHub ask for credentials. Without a
    # terminal prompt and with no stdin, git fails at once instead of hanging.
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    subprocess.run(
        ["git", "clone", "--quiet", "--filter=blob:none", "--", url, str(dest)],
        check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env,
    )
    if ref:
        subprocess.run(["git", "-C", str(dest), "checkout", "--quiet", ref, "--"],
                       check=True, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, env=env)
    slug = github_slug(url)
    name = slug.split("/")[1] if slug else Path(url.rstrip("/")).name.removesuffix(".git")
    return Checkout(path=dest.resolve(), name=name, slug=slug,
                    sha=_git(dest, "rev-parse", "HEAD"))


_SEPARATORS = frozenset(";&|()")
_PREFIX_WORDS = {"sudo", "command", "exec", "time", "env", "nohup"}
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _commands(script: str) -> list[list[str]]:
    """Split a script into simple commands, roughly the way bash would:
    continuations joined, comments dropped, `;`, `&&`, `||`, `|` and `&`
    ending a command. Good enough to find `git clone` calls."""
    out: list[list[str]] = []
    for line in script.replace("\\\n", " ").splitlines():
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        try:
            tokens = list(lex)
        except ValueError:  # unbalanced quotes; fall back to whitespace
            tokens = line.split("#")[0].split()
        cmd: list[str] = []
        for t in tokens:
            if set(t) <= _SEPARATORS:
                out.append(cmd)
                cmd = []
            else:
                cmd.append(t)
        out.append(cmd)
    return [c for c in out if c]


def _clone_args(words: list[str]) -> list[str] | None:
    """The arguments after `clone` if `words` is a git clone, else None.
    Skips `sudo`, `VAR=x`, and git's own `-C dir` / `-c k=v`."""
    i = 0
    while i < len(words) and (words[i] in _PREFIX_WORDS or _ASSIGNMENT.match(words[i])):
        i += 1
    if i >= len(words) or words[i].rsplit("/", 1)[-1] != "git":
        return None
    i += 1
    while i + 1 < len(words) and words[i] in ("-C", "-c"):
        i += 2
    if i < len(words) and words[i] == "clone":
        return words[i + 1:]
    return None


def clones_itself(block_text: str, slug: str | None) -> bool:
    """True if the block runs `git clone` on this repo, by any URL form,
    SSH included (T4). This only decides where the shell starts: whether
    the clone is turned into a copy of the pinned commit is up to the
    wrapper in runner.py. An SSH clone counts so that it fails on the
    missing key, not on "destination already exists" inside the repo."""
    if slug is None:
        return False
    for words in _commands(block_text):
        args = _clone_args(words)
        if args and any(github_slug(a) == slug for a in args):
            return True
    return False


def _git(path: Path, *args: str) -> str | None:
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                       check=False, stdin=subprocess.DEVNULL)
    return r.stdout.strip() if r.returncode == 0 else None
