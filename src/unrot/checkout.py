"""Getting the repo under test onto the host, and recognizing a README that
clones it.

The runner copies a Checkout into the container as a clean template. If the
README clones this same repo, the shell's `git` wrapper turns that clone
into a copy of the template (see runner.py), so every run tests the pinned
commit instead of whatever the default branch is that day.
"""

from __future__ import annotations

import atexit
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from unrot.causes import NO_GIT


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

    partial: bool = False
    """Shallow, or on no branch, as actions/checkout leaves it: `git pull` or
    `git checkout main` fails in it, but not in a reader's clone."""

    inside: str | None = None
    """For a subfolder of a repo from GitHub: that repo's slug. Its own is None."""

    ignored: frozenset[str] = frozenset()
    """Files and folders of a local folder that git ignores, relative to it: a
    reader's clone doesn't have them, so the container doesn't get them."""

    also: str | None = None
    """The same project under another owner, as its README clones it: a fork's
    README names the original. A clone of that is a copy of this one, too."""


# Every way a README or a CLI argument might name a GitHub repo. Only the
# https/http forms are ever intercepted (see _GIT_WRAPPER in runner.py):
# git:// is shut down on GitHub, a schemeless URL is a local path to real
# git, and SSH needs a key a new user doesn't have. A user name and :443 /
# :22 ports show up in some origins; ?query and #fragment in URLs pasted
# from a browser (accepted for CLI targets only: git itself doesn't take
# them, so a README clone with one isn't this repo to the wrapper either).
_GITHUB_URL = re.compile(
    r"(?:https?://(?:[^@/\s]*@)?(?:www\.)?github\.com(?::443)?/"
    r"|git://github\.com/"
    r"|ssh://git@github\.com(?::22)?/"
    r"|git@github\.com:"
    r"|(?:www\.)?github\.com/)"
    r"(?P<owner>[a-z0-9][a-z0-9-]*)/(?P<repo>[a-z0-9._-]+?)(?:\.git)?/*(?P<extra>[?#][^\s]*)?",
    re.IGNORECASE,
)


def github_slug(url: str, browser: bool = False) -> str | None:
    """"https://github.com/Psf/Requests.git" -> "psf/requests"; None if the
    URL is not a GitHub repo URL. With browser=True, a ?query or #fragment
    (a URL pasted from the browser) is allowed. The git wrapper in
    runner.py recognizes the https/http forms of the same thing in bash."""
    path = github_path(url, browser)
    return path.lower() if path else None


def github_path(url: str, browser: bool = False) -> str | None:
    """Like github_slug, but "Owner/Repo" keeps the URL's case, which is
    the case of the folder `git clone` creates."""
    m = _GITHUB_URL.fullmatch(url.strip())
    if not m or m.group("repo").lower() in (".", "..", ".git") or (m.group("extra") and not browser):
        return None
    return f"{m.group('owner')}/{m.group('repo')}"


_GITHUB_PAGE = re.compile(
    r"(?:https?://)?(?:www\.)?github\.com/([a-z0-9][a-z0-9-]*/[a-z0-9._-]+)/(\w+)(?:/([^?#]+))?(?:[?#].*)?",
    re.IGNORECASE)


def github_page(url: str) -> tuple[str, str, str] | None:
    """A page of a repo, as copied from the browser: "Owner/Repo", what it
    shows ("tree", "blob", "issues") and the rest, such as "main/README.md"."""
    m = _GITHUB_PAGE.fullmatch(url.strip())
    if m is None or github_path(f"github.com/{m[1]}") is None:
        return None
    return m[1], m[2].lower(), unquote(m[3] or "").strip("/")


def top_folder(folder: Path) -> Path | None:
    """The top of the git repo that a folder is in."""
    top = _git(folder, "rev-parse", "--show-toplevel")
    return Path(top).resolve() if top else None


def from_local(path: str | Path) -> Checkout:
    """Use a folder as it is, uncommitted changes included."""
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
    top = top_folder(p)
    if top is None:
        if (broken := _broken_repo(p)) is not None:
            raise _unreadable(broken, _run_git(p, "rev-parse", "--show-toplevel").stderr)
        return Checkout(path=p, name=p.name, slug=None, sha=None)
    origin = _git(p, "remote", "get-url", "origin")
    slug = github_slug(origin) if origin else None
    if top != p:
        return Checkout(path=p, name=p.name, slug=None, sha=None, inside=slug, ignored=_ignored(p))
    return Checkout(path=p, name=p.name, slug=slug, sha=_git(p, "rev-parse", "HEAD"), partial=_partial(p),
                    ignored=_ignored(p))


def _broken_repo(folder: Path) -> Path | None:
    """The first folder with a repo from here up, for one where git finds none
    that it can use. Like git, only as far as this disk goes."""
    disk = folder.stat().st_dev
    for top in (folder, *folder.parents):
        if top.stat().st_dev != disk:
            return None
        if _holds_repo(top / ".git"):
            return top
    return None


def _holds_repo(git: Path) -> bool:
    """Whether a .git is one, damaged or not: some sandboxes and mounts leave
    an empty one behind, which says nothing about the files around it."""
    try:
        return not {"HEAD", "objects", "refs"}.isdisjoint(os.listdir(git))
    except NotADirectoryError:  # a worktree's or a submodule's, which names the real one
        return git.is_file() and git.stat().st_size > 0
    except FileNotFoundError:
        return git.is_symlink()
    except OSError:  # not ours to read, or a link to itself
        return True


def _unreadable(repo: Path, error: bytes) -> CheckoutError:
    said = " ".join(error.decode(errors="replace").split()).removeprefix("fatal: ")[:300]
    return CheckoutError(f"git can't read the repo in {repo} ({said}), so unrot can't tell which files it "
                         "ignores, and those may hold secrets. Repair it, or run unrot on a fresh clone.")


def _ignored(folder: Path) -> frozenset[str]:
    """What git ignores in a folder, a whole folder as one name: by the .gitignore
    files of its repo and of the repos inside it, and by the user's own ignore
    file. A tracked file is never in it. None for a folder that is ignored
    itself: whoever points unrot at it wants it as it is."""
    def names(excludes: str, *which: str) -> list[str]:
        r = _run_git(folder, "ls-files", "-z", *which, "--exclude-standard", excludes=excludes)
        if r.returncode:
            raise _unreadable(folder, r.stderr)
        return [os.fsdecode(name) for name in r.stdout.split(b"\0") if name]

    for mine in (_own_ignore_file(folder), os.devnull):  # the second if the user's hides the folder itself
        found = {n.rstrip("/") for n in names(mine, "--others", "--ignored", "--directory")}
        if "." not in found:
            break
    else:
        return frozenset()
    # git doesn't look into another repo: a submodule, or a clone or a worktree that
    # isn't tracked, whose name ends in "/" here (with --directory, any folder's does).
    inner = {n.partition("\t")[2] for n in names(mine, "--stage") if n.startswith("160000 ")}
    inner |= {n.rstrip("/") for n in names(mine, "--others") if n.endswith("/")}
    for name in inner:
        repo = folder / name
        # Not through a link, which is copied as one.
        if repo.resolve() != folder.resolve() / name or not _holds_repo(repo / ".git"):
            continue
        asked = _run_git(repo, "rev-parse", "--show-toplevel")
        if asked.returncode:
            raise _unreadable(repo, asked.stderr)
        top = asked.stdout.removesuffix(b"\n")
        # Git would answer for that one: the repo around it, or its core.worktree, which may be gone.
        if not (os.path.exists(top) and os.path.samefile(top, repo)):
            raise _unreadable(repo, b"git takes it for a part of " + top)
        found |= {f"{name}/{n}" for n in _ignored(repo)}
    return frozenset(found)


def _own_ignore_file(folder: Path) -> str:
    """The user's own ignore file, as their git finds it in this folder. What
    the repo's config says is left out: it must not choose a file here."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}

    def ask(where: str, *how: str) -> subprocess.CompletedProcess[bytes]:
        return _run(["git", "-c", "safe.directory=*", "-C", where, "config", "-z", *how, "--includes",
                     "--type=path", "--get-all", "core.excludesFile"], env, f"git config in {where}")
    r = ask(str(folder), "--show-scope")
    if old := r.returncode == 129:
        # Git before 2.26 doesn't know that option. Then from a folder in no repo,
        # which only loses what the user's config says for this one (includeIf).
        env["GIT_CEILING_DIRECTORIES"] = os.path.dirname(_home())
        r = ask(_home())
    if r.returncode > 1:  # 1: nobody set it
        raise _unreadable(folder, r.stderr)
    told = r.stdout.split(b"\0")[:-1]
    own = told if old else [file for scope, file in zip(told[::2], told[1::2], strict=True)
                            if scope not in (b"local", b"worktree")]
    if own:
        return os.fsdecode(own[-1])
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "git", "ignore")


def _partial(path: Path) -> bool:
    return (_git(path, "rev-parse", "--is-shallow-repository") == "true"
            or _git(path, "symbolic-ref", "HEAD") is None)


# git run on the host for unrot's own clone: none of the user's config,
# credentials (helpers, askpass programs, ~/.netrc), attributes, hooks or
# SSH agent, and no prompts. The repo is untrusted.
_ISOLATED_GIT = [
    "git", "-c", "credential.helper=", "-c", "core.hooksPath=/dev/null",
    "-c", "core.askPass=", "-c", f"core.attributesFile={os.devnull}",
    "-c", f"core.excludesFile={os.devnull}", "-c", "submodule.recurse=false",
]
CLONE_TIMEOUT = 600
_DROPPED_ENV = {"SSH_AUTH_SOCK", "SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "GCM_INTERACTIVE",
                "XDG_CONFIG_HOME", "NETRC", "CURL_HOME"}
_empty_home: str | None = None


def _home() -> str:
    """An empty directory used as HOME for unrot's git: curl reads ~/.netrc
    and git ~/.config/git/* from there, even with the global config off."""
    global _empty_home
    if _empty_home is None or not os.path.isdir(_empty_home):
        _empty_home = tempfile.mkdtemp(prefix="unrot-home-")
        atexit.register(shutil.rmtree, _empty_home, True)
    return _empty_home


def _git_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in _DROPPED_ENV}
    env.update(
        HOME=_home(),
        GIT_TERMINAL_PROMPT="0",  # a missing or private repo fails instead of asking
        GIT_ASKPASS="",
        GCM_INTERACTIVE="never",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_SSH_COMMAND="false",
        GIT_LFS_SKIP_SMUDGE="1",
    )
    return env


_COMMIT = re.compile(r"[0-9a-f]{40}")


def clone(url: str, dest: str | Path, ref: str | None = None) -> Checkout:
    """Blobless clone: full history and tags, so tools that read the
    version from git (setuptools-scm) work, but file contents are only
    downloaded for the commit that is checked out. With a ref, nothing is
    checked out until that ref is. A commit is checked out on the default
    branch, moved back to it: a reader's clone is on a branch, where a plain
    `git pull` works."""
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
        on = _git(dest, "symbolic-ref", "HEAD") if _COMMIT.fullmatch(ref) else None
        branch = ["-B", on.removeprefix("refs/heads/")] if on else []  # not --short: a tag may have the name
        subprocess.run(
            [*_ISOLATED_GIT, "-C", str(dest), "checkout", "--quiet", *branch, ref, "--"],
            check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env,
            timeout=CLONE_TIMEOUT,
        )
    slug = github_slug(url)
    # The folder name `git clone URL` would pick, in the URL's case.
    name = Path(url.rstrip("/")).name.removesuffix(".git")
    return Checkout(path=dest.resolve(), name=name, slug=slug, sha=_git(dest, "rev-parse", "HEAD"),
                    partial=_partial(dest))


_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_DELIMITER = re.compile(r"[ \t]*(?:'([^']*)'|\"([^\"]*)\"|\\?([^\s;&|<>()'\"]+))")


def _commands(script: str) -> list[list[str]]:
    """Split a script into simple commands, roughly the way bash would.
    Quotes (multi-line too) keep separators, `#` and `<<` inside them
    literal; comments and heredoc bodies are dropped; `<<<` is a here-string
    and `$((...))` arithmetic, neither a heredoc; `;`, `&`, `|`, parentheses
    and newlines end a command; `sh -c '...'` is looked into. Good enough to
    find `git clone` calls. Linear in the script."""
    out: list[list[str]] = []
    cmd: list[str] = []
    word: list[str] = []
    in_word = False
    pending: list[tuple[str, bool]] = []  # heredoc delimiters waiting for the line's end
    i, n = 0, len(script)

    def end_word() -> None:
        nonlocal in_word
        if in_word:
            cmd.append("".join(word))
            word.clear()
            in_word = False

    def end_command() -> None:
        nonlocal cmd
        end_word()
        if cmd:
            out.append(cmd)
        cmd = []

    while i < n:
        c = script[i]
        if c == "\\":
            if script.startswith("\\\n", i):  # line continuation
                i += 2
                continue
            word.append(script[i + 1 : i + 2])
            in_word = True
            i += 2
            continue
        if c in "'\"" or script.startswith("$'", i):
            quote = "'" if c == "$" else c
            j = i + (2 if c == "$" else 1)
            while j < n and script[j] != quote:
                j += 2 if script[j] == "\\" and (quote != "'" or c == "$") else 1
            word.append(script[i + (2 if c == "$" else 1) : j])
            in_word = True
            i = j + 1
            continue
        if script.startswith("$((", i):  # arithmetic: << there is a shift
            depth, j = 0, i + 1
            while j < n:
                if script[j] == "(":
                    depth += 1
                elif script[j] == ")":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            word.append(script[i : j + 1])
            in_word = True
            i = j + 1
            continue
        if c == "#" and not in_word:
            while i < n and script[i] != "\n":
                i += 1
            continue
        if script.startswith("<<<", i):  # a here-string: a word follows, no body
            end_word()
            i += 3
            continue
        if script.startswith("<<", i):
            end_word()
            tabs = script.startswith("<<-", i)
            m = _DELIMITER.match(script, i + (3 if tabs else 2))
            if m:
                pending.append((next(g for g in m.groups() if g is not None), tabs))
                i = m.end()
                continue
        if c == "\n":
            end_command()
            i += 1
            while pending:  # skip the heredoc bodies that start here
                delim, tabs = pending.pop(0)
                while i < n:
                    eol = script.find("\n", i)
                    line = script[i:] if eol == -1 else script[i:eol]
                    i = n if eol == -1 else eol + 1
                    if (line.lstrip("\t") if tabs else line) == delim:
                        break
            continue
        if c in ";&|()":
            end_command()
            i += 1
            continue
        if c in " \t":
            end_word()
            i += 1
            continue
        word.append(c)
        in_word = True
        i += 1
    end_command()

    result: list[list[str]] = []
    for words in out:
        # `sh -c 'git clone ...'` / `bash -c ...`: the string is a script too.
        if len(words) >= 3 and words[0] in ("sh", "bash") and words[1] == "-c":
            result.extend(_commands(words[2]))
        else:
            result.append(words)
    return result


_KEYWORDS = {"then", "do", "else", "elif", "{", "!", "if", "while", "until"}
# Commands that run the next word as a command, and their options that take
# a value: `sudo -u user git`, `env -u VAR git`, `nice -n 5 git`.
_PREFIX_COMMANDS: dict[str, set[str]] = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T"},
    "env": {"-u", "-C", "-S"},
    "nice": {"-n"},
    "time": {"-f", "-o"},
    "exec": {"-a"},
    "command": set(),
    "nohup": set(),
}


def _clone_args(words: list[str]) -> list[str] | None:
    """The arguments after `clone` if `words` is a git clone, else None.
    Skips shell keywords, `VAR=x`, `sudo -E` / `env -i` and their options,
    and git's own `-C dir` / `-c k=v` options (separate words, as git
    requires)."""
    i, prefix = 0, None
    while i < len(words):
        w = words[i]
        if w in _KEYWORDS or _ASSIGNMENT.match(w):
            i += 1
        elif w in _PREFIX_COMMANDS:
            i, prefix = i + 1, w
        elif prefix is not None and w.startswith("-"):
            i += 2 if w in _PREFIX_COMMANDS[prefix] else 1
        else:
            break
    if i >= len(words) or words[i].rsplit("/", 1)[-1] != "git":
        return None
    i += 1
    while i < len(words):
        w = words[i]
        if w in ("-C", "-c") and i + 1 < len(words):
            i += 2
        elif w in ("--no-pager", "--paginate", "-P", "-p", "--no-replace-objects", "--bare"):
            i += 1
        else:
            break
    if i < len(words) and words[i] == "clone":
        return words[i + 1 :]
    return None


def _is_clone_of(url: str, slug: str) -> bool:
    """Whether a URL is this repo's, also under an owner it had before:
    GitHub sends that one on (google-deepmind/alphafold's README clones
    deepmind/alphafold). A fork's README names the original the same way."""
    named = github_slug(url)
    return named is not None and named.split("/")[1] == slug.split("/")[1]


def clones_itself(block_text: str, slug: str | None) -> bool:
    """True if the block runs `git clone` on this repo, by any URL form,
    SSH included. This only decides where the shell starts: whether
    the clone is turned into a copy of the pinned commit is up to the
    wrapper in runner.py. An SSH clone counts so that it fails on the
    missing key, not on "destination already exists" inside the repo."""
    if slug is None:
        return False
    for words in _commands(block_text):
        args = _clone_args(words)
        if args and any(_is_clone_of(a, slug) for a in args):
            return True
    return False


def cloned_slugs(block_text: str, as_root: bool = True) -> list[str]:
    """The GitHub repos that the block clones in a way that the git wrapper
    (runner.py) can stand in for: over https, and not a branch of them.
    With `sudo` the real git does it all the same: not those, unless `as_root`."""
    found = []
    for words in _commands(block_text):
        args = _clone_args(words) or []
        if not as_root and "sudo" in words[:len(words) - len(args)]:
            continue
        if not any(a.startswith(("-b", "--branch", "--revision")) for a in args):
            found += [s for a in args if a.lower().startswith(("https:", "http:")) and (s := github_slug(a))]
    return found


def clones_another(block_text: str, slug: str | None) -> bool:
    """True if the block clones a repo that isn't this one."""
    return any(args is not None and not any(slug and _is_clone_of(a, slug) for a in args)
               for args in map(_clone_args, _commands(block_text)))


# What git says when the branch, or the history, that a command wants isn't there.
_NO_BRANCH = re.compile(
    r"You are not currently on a branch|did not match any file\(s\) known to git|invalid reference: "
    r"|refusing to merge unrelated histories|specify how to reconcile divergent branches")
_WANTS_BRANCH = re.compile(r"\s*git\s+(?:pull|checkout|switch)\b")


def wants_branch(command: str, output: str) -> bool:
    """Whether this git command failed for what a partial checkout lacks."""
    return bool(_WANTS_BRANCH.match(command) and _NO_BRANCH.search(output))


def enters(block_text: str, name: str) -> str | None:
    """If the block begins with `cd NAME` or `cd NAME/folder`: "" or that
    folder, else None."""
    first = next(iter(_commands(block_text)), [])
    if len(first) != 2 or first[0] != "cd":
        return None
    top, _, folder = first[1].removeprefix("./").partition("/")
    return folder.rstrip("/") if top == name else None


_WITH_VALUE = {"-b", "--branch", "--depth", "-o", "--origin", "-c", "--config", "-j", "--jobs", "--filter",
               "--reference", "--separate-git-dir", "--shallow-since", "-u", "--upload-pack", "--template"}


_IF = re.compile(r"(?:^|;)\s*if\s")
_FI = re.compile(r"(?:^|;)\s*fi\b")
_CLONE = re.compile(r"\bgit\s+clone\s")
_TEST = re.compile(r"(?:^|&&|\|\||[;!(])\s*(?:\[\[?|test)\s")


def _guarded_clone(block_text: str) -> bool:
    """Whether a clone copes with a folder that is there: `[ -d x ] || git
    clone`, `git clone ... || true`, or one in an `if`."""
    above, depth = "", 0
    for line in block_text.split("\n"):
        depth += len(_IF.findall(line))
        clone = _CLONE.search(line)
        if clone and depth > 0:
            return True
        before, after = (line[: clone.start()], line[clone.end():]) if clone else (line, "")
        depth -= len(_FI.findall(line))
        guards = above + before
        if clone and ("||" in guards or ("&&" in guards and _TEST.search(guards))
                      or re.search(r"\|\|(?!\s*exit\b)", after)):
            return True
        above = line if line.rstrip().endswith(("||", "&&", "\\")) else ""
    return False


def clone_folder(block_text: str, slug: str) -> str | None:
    """The folder that the block's last clone of this repo makes, as a path
    from where git runs."""
    found = None
    for words in _commands(block_text):
        args = _clone_args(words) or []
        plain = [a for i, a in enumerate(args)
                 if not a.startswith("-") and not (i and args[i - 1] in _WITH_VALUE)]
        if plain and _is_clone_of(plain[0], slug):
            named = plain[0].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")
            found = plain[1] if len(plain) > 1 else named
    return found


def clones_into(block_text: str, slug: str) -> str | None:
    """The folder that the block's first clone of this repo makes where the
    block starts; None if it names one itself, or goes elsewhere first, or
    if the block copes with one that is there."""
    if _guarded_clone(block_text):
        return None
    for words in _commands(block_text):
        if words[:1] in (["cd"], ["pushd"]):
            return None
        args = _clone_args(words) or []
        plain = [a for i, a in enumerate(args)
                 if not a.startswith("-") and not (i and args[i - 1] in _WITH_VALUE)]
        if any(_is_clone_of(a, slug) for a in args):
            if "-C" in words[: len(words) - len(args)]:
                return None
            return plain[0].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git") if len(plain) == 1 else None
    return None


_GITHUB = "https://github.com/"


def shares_history(path: Path, slug: str) -> bool | None:
    """Whether a commit that a branch or a tag of the GitHub repo is at is in
    this one's history: a fork, or the same project. None if anyone who asks
    GitHub gets no answer: no such repo, a private or empty one, or no network."""
    try:
        r = subprocess.run(
            [*_ISOLATED_GIT, "ls-remote", "--quiet", "--heads", "--tags", "--", _GITHUB + slug],
            capture_output=True, check=False, stdin=subprocess.DEVNULL, env=_git_env(), timeout=10,
            cwd=_home())
    except (OSError, subprocess.TimeoutExpired):
        return None
    theirs = {line.partition(b"\t")[0].decode(errors="replace") for line in r.stdout.splitlines()}
    if r.returncode or not theirs:
        return None
    return not theirs.isdisjoint((_git(path, "rev-list", "HEAD") or "").split())


def has_remote(path: Path) -> bool:
    return bool(_git(path, "remote"))


def _git(path: Path, *args: str) -> str | None:
    out = _git_bytes(path, *args)
    return None if out is None else out.decode(errors="replace").strip()


def _git_bytes(path: Path, *args: str) -> bytes | None:
    r = _run_git(path, *args)
    return r.stdout if r.returncode == 0 else None


def _run_git(path: Path, *args: str, excludes: str = os.devnull) -> subprocess.CompletedProcess[bytes]:
    """Only for commands that read: the folder may be another user's (a mounted
    one, or root's in a container), which git refuses unless told it's fine.
    Its own config must not start a program or a download either: git asks an
    fsmonitor for changes, and fetches what a partial clone lacks. Nor may it
    choose an ignore file: only `excludes` counts, next to the repo's .gitignore files."""
    # In a file as well: git 2.35.2 to 2.37, and older ones with that fix, don't take it from `-c`.
    mine = Path(_home()) / ".gitconfig"
    mine.write_text("[safe]\n\tdirectory = *\n")
    env = _git_env() | {"GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1", "GIT_CONFIG_GLOBAL": str(mine)}
    return _run([*_ISOLATED_GIT, "-c", "safe.directory=*", "-c", "core.fsmonitor=false",
                 "-c", f"core.excludesFile={excludes}", "-C", str(path), *args],
                env, f"git {args[0]} in {path}")


def _run(command: list[str], env: dict[str, str], what: str) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(command, capture_output=True, check=False, stdin=subprocess.DEVNULL, env=env,
                              timeout=60)
    except FileNotFoundError:
        raise CheckoutError(NO_GIT) from None
    except subprocess.TimeoutExpired:
        raise CheckoutError(f"{what} took longer than 60s") from None


def git_files(path: Path) -> list[str]:
    """The files that git tracks in a folder, relative to it; none if it isn't
    in a repo. Without links and submodules, which can lead out of it, and
    without names that can't be shown on one line, or files that git is told
    to ignore changes in: that is how people keep a secret in a tracked file."""
    listed = _git_bytes(path, "ls-files", "-v", "--stage", "-z", "--", ".") or b""
    names = set()  # in a merge a file is listed once per side
    for entry in listed.split(b"\0"):
        meta, _, raw = entry.partition(b"\t")
        name = os.fsdecode(raw)
        inside = not name.startswith("/") and not {"..", ".git"} & set(name.lower().split("/"))
        if meta.startswith((b"H 100", b"M 100")) and name.isprintable() and inside:
            names.add(name)
    return sorted(names)
