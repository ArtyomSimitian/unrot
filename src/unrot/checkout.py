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


_GITHUB_PREFIXES = (
    "https://github.com/",
    "http://github.com/",
    "git://github.com/",
    "ssh://git@github.com/",
    "git@github.com:",
    "github.com/",
)


def github_slug(url: str) -> str | None:
    """"https://github.com/Psf/Requests.git" -> "psf/requests"; None if the
    URL is not a GitHub repo URL. Keep in sync with __unrot_is_self in
    runner.py, which does the same in bash."""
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


_CLONE = re.compile(r"\bgit\s+clone\b")


def _is_ssh(url: str) -> bool:
    u = url.strip().lower()
    return u.startswith(("git@", "ssh://"))


def clones_itself(block_text: str, slug: str | None) -> bool:
    """True if any `git clone` in the block names this repo over HTTPS (T4).
    Crude on purpose: it only has to decide where the shell starts. SSH
    clones don't count, because the wrapper won't intercept them."""
    if slug is None:
        return False
    for line in block_text.splitlines():
        if not _CLONE.search(line):
            continue
        try:
            words = shlex.split(line, comments=True)
        except ValueError:  # unbalanced quotes; fall back to whitespace
            words = line.split()
        if any(github_slug(w) == slug and not _is_ssh(w) for w in words):
            return True
    return False


def _git(path: Path, *args: str) -> str | None:
    r = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True,
                       check=False, stdin=subprocess.DEVNULL)
    return r.stdout.strip() if r.returncode == 0 else None
