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


class CheckoutError(Exception):
    """The folder or repo can't be used as a checkout."""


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
# git, and SSH needs a key a new user doesn't have. A user name and :443 /
# :22 ports show up in some origins; ?query and #fragment in URLs pasted
# from a browser.
_GITHUB_URL = re.compile(
    r"(?:https?://(?:[^@/\s]+@)?(?:www\.)?github\.com(?::443)?/"
    r"|git://github\.com/"
    r"|ssh://git@github\.com(?::22)?/"
    r"|git@github\.com:"
    r"|github\.com/)"
    r"(?P<owner>[a-z0-9][a-z0-9-]*)/(?P<repo>[a-z0-9._-]+?)(?:\.git)?/*(?:[?#][^\s]*)?",
)


def github_slug(url: str) -> str | None:
    """"https://github.com/Psf/Requests.git" -> "psf/requests"; None if the
    URL is not a GitHub repo URL. The git wrapper in runner.py recognizes
    the https/http forms of the same thing in bash."""
    m = _GITHUB_URL.fullmatch(url.strip().lower())
    if not m or m.group("repo") in (".", ".."):
        return None
    return f"{m.group('owner')}/{m.group('repo')}"


def from_local(path: str | Path) -> Checkout:
    """Use a folder as it is, uncommitted changes included (T1)."""
    p = Path(path).resolve()
    if not p.is_dir():
        raise FileNotFoundError(p)
    if (p / ".git").is_file():
        # A worktree or submodule: .git is a file pointing at a path on this
        # machine, which doesn't exist inside the container.
        raise CheckoutError(
            f"{p} is a git worktree or submodule; run unrot on the main checkout or a fresh clone"
        )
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


# git run on the host for unrot's own clone: none of the user's config,
# credentials, hooks or SSH agent, and no prompts. The repo is untrusted.
_ISOLATED_GIT = [
    "git", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null",
    "-c", "submodule.recurse=false",
]
CLONE_TIMEOUT = 600


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") and k not in ("SSH_AUTH_SOCK", "GCM_INTERACTIVE")}
    env.update(
        GIT_TERMINAL_PROMPT="0",  # a missing or private repo fails instead of asking
        GCM_INTERACTIVE="never",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_SSH_COMMAND="false",
        GIT_LFS_SKIP_SMUDGE="1",
    )
    return env


def clone(url: str, dest: str | Path, ref: str | None = None) -> Checkout:
    """Blobless clone (T2): full history and tags, so tools that read the
    version from git (setuptools-scm) work, but file contents are only
    downloaded for the commit that is checked out. With a ref, nothing is
    checked out until that ref is."""
    if ref is not None and (not ref or ref.startswith("-")):
        raise ValueError(f"not a valid ref: {ref!r}")
    dest = Path(dest)
    env = _git_env()
    args = [*_ISOLATED_GIT, "clone", "--quiet", "--filter=blob:none"]
    if ref is not None:
        args.append("--no-checkout")
    subprocess.run(
        [*args, "--", url, str(dest)],
        check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env,
        timeout=CLONE_TIMEOUT,
    )
    if ref is not None:
        subprocess.run(
            [*_ISOLATED_GIT, "-C", str(dest), "checkout", "--quiet", ref, "--"],
            check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env,
            timeout=CLONE_TIMEOUT,
        )
    slug = github_slug(url)
    name = slug.split("/")[1] if slug else Path(url.rstrip("/")).name.removesuffix(".git")
    return Checkout(path=dest.resolve(), name=name, slug=slug, sha=_git(dest, "rev-parse", "HEAD"))


_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_HEREDOC_START = re.compile(r"<<-?\s*(?:'([^']*)'|\"([^\"]*)\"|\\?([A-Za-z_]\w*))")


def _commands(script: str) -> list[list[str]]:
    """Split a script into simple commands, roughly the way bash would:
    continuations joined, comments and heredoc bodies dropped, `;`, `&&`,
    `||`, `|` and `&` ending a command, `sh -c '...'` looked into. Good
    enough to find `git clone` calls."""
    out: list[list[str]] = []
    heredoc: str | None = None
    for line in script.replace("\\\n", " ").splitlines():
        if heredoc is not None:
            if line.strip() == heredoc:
                heredoc = None
            continue
        if m := _HEREDOC_START.search(line):
            heredoc = next(g for g in m.groups() if g is not None)
        lex = shlex.shlex(line, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        try:
            tokens = list(lex)
        except ValueError:  # unbalanced quotes; fall back to whitespace
            tokens = line.split("#")[0].split()
        cmd: list[str] = []
        for t in tokens:
            if t and set(t) <= _SEPARATORS:
                out.append(cmd)
                cmd = []
            else:
                cmd.append(t)
        out.append(cmd)
    result: list[list[str]] = []
    for cmd in out:
        # `sh -c 'git clone ...'` / `bash -c ...`: the string is a script too.
        if len(cmd) >= 3 and cmd[0] in ("sh", "bash") and cmd[1] == "-c":
            result.extend(_commands(cmd[2]))
        elif cmd:
            result.append(cmd)
    return result


_SEPARATORS = frozenset(";&|()")
_KEYWORDS = {"then", "do", "else", "elif", "{", "!", "if", "while", "until"}
_PREFIX_COMMANDS = {"sudo", "command", "exec", "time", "env", "nohup", "nice"}
# Options of the prefix commands that take a value: `sudo -u user`, `env -u VAR`.
_PREFIX_VALUE_OPTS = {"-u", "-g", "-h", "-p", "-C", "-D", "-n"}


def _clone_args(words: list[str]) -> list[str] | None:
    """The arguments after `clone` if `words` is a git clone, else None.
    Skips shell keywords, `VAR=x`, `sudo -E` / `env -i` and their options,
    and git's own `-C dir` / `-Cdir` / `-c k=v` options."""
    i, after_prefix = 0, False
    while i < len(words):
        w = words[i]
        if w in _KEYWORDS or _ASSIGNMENT.match(w):
            i += 1
        elif w in _PREFIX_COMMANDS:
            i, after_prefix = i + 1, True
        elif after_prefix and w.startswith("-"):
            i += 2 if w in _PREFIX_VALUE_OPTS else 1
        else:
            break
    if i >= len(words) or words[i].rsplit("/", 1)[-1] != "git":
        return None
    i += 1
    while i < len(words):
        w = words[i]
        if w in ("-C", "-c") and i + 1 < len(words):
            i += 2
        elif w.startswith(("-C", "-c")) and len(w) > 2:
            i += 1
        else:
            break
    if i < len(words) and words[i] == "clone":
        return words[i + 1 :]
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
    r = subprocess.run(
        [*_ISOLATED_GIT, "-C", str(path), *args], capture_output=True, text=True,
        check=False, stdin=subprocess.DEVNULL, env=_git_env(), timeout=60,
    )
    return r.stdout.strip() if r.returncode == 0 else None
