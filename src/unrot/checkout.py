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
from collections.abc import Callable, Collection
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from urllib.parse import unquote

from unrot.causes import NO_GIT
from unrot.check import package_name


class CheckoutError(Exception):
    """The folder or repo can't be used as a checkout."""


@dataclass(frozen=True)
class Checkout:
    path: Path
    """The repo on the host, or a folder of one: where the README's reader starts."""

    name: str
    """Directory name a `git clone` would create, e.g. "requests"; for a folder of
    a repo, its own name."""

    slug: str | None
    """Lowercase "owner/repo" on GitHub, if known, of the repo that is copied. None
    disables the clone wrapper, so the shell starts inside the repo."""

    sha: str | None
    """Commit that was checked out, if the folder is a git repo."""

    partial: bool = False
    """Shallow, or on no branch, as actions/checkout leaves it: `git pull` or
    `git checkout main` fails in it, but not in a reader's clone."""

    newest: bool = False
    """A clone that unrot just made, of the default branch: all that git says in it, it
    says to a reader, too."""

    github_name: str = ""
    """For a local repo whose `origin` is at GitHub: the name of the folder that a clone of that makes."""

    inside: str | None = None
    """For a subfolder of a repo from GitHub that is copied without the rest of
    it: that repo's slug. Its own is None."""

    ignored: frozenset[str] = frozenset()
    """Files and folders of a local folder that git ignores, relative to it: a
    reader's clone doesn't have them, so the container doesn't get them."""

    also: str | None = None
    """The same project under another owner, as its README clones it: a fork's
    README names the original. A clone of that is a copy of this one, too."""

    top: Path | None = None
    """For a folder that git tracks in a bigger repo: that repo's top folder. It is
    copied too, as the folder's steps may use what is beside it: `../core`, or
    the workspace that it is a part of."""

    top_name: str = ""
    """What `name` is for `top`."""

    beside: frozenset[str] = frozenset()
    """What goes along from outside the folder, relative to `top`: the files that git
    tracks, and all folders on the way to them and to this one. Nobody pointed
    unrot at the others, so they stay out: notes, keys, another project."""

    @property
    def within(self) -> str:
        """Where the folder is in the bigger repo: "packages/app". Else ""."""
        return self.path.relative_to(self.top).as_posix() if self.top else ""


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


# "your-username/demo" in the README of demo: the planner writes COPY for that owner, for which
# the git wrapper has the project itself. Nobody can clone it from GitHub.
COPY = "unrot-copy"
_BLANK_CLONE = re.compile(
    r"(?P<git>\s*git clone (?:--depth[ =]\d+ |--recurs(?:iv|e-submodul)es? )?[\"']?https?://github\.com/)"
    r"(?P<owner>[<{\[]?(?:your[-_ ]?(?:github[-_ ]?)?(?:user[-_ ]?name|user|name|org(?:ani[sz]ation)?|repo"
    r"|account|handle|id|fork)|user[-_]?name|user|owner)[>}\]]?)"
    # Then a folder, a comment or another command, but no option: that is for the real git.
    r"(?P<rest>/(?P<repo>[\w.-]+?)(?:\.git)?/?[\"']?"
    r"(?:\s+(?!-)[\w./~-]+)?\s*(?:(?:\s#|&&).*)?)", re.IGNORECASE)


def without_blank(line: str, names: Collection[str]) -> tuple[str, str] | None:
    """A `git clone` of the project itself, by one of its `names`, whose address has a blank
    for the owner: the same with COPY, and the blank."""
    m = _BLANK_CLONE.fullmatch(line[:1000])
    if m is None or package_name(m["repo"]) not in names:
        return None
    return f"{m['git']}{COPY}{m['rest']}", m["owner"]


def github_slug(url: str, browser: bool = False) -> str | None:
    """"https://github.com/Psf/Requests.git" -> "psf/requests"; None if the
    URL is not a GitHub repo URL. With browser=True, a ?query or #fragment
    (a URL pasted from the browser) is allowed. The git wrapper in
    runner.py recognizes the https/http forms of the same thing in bash."""
    path = github_path(url, browser)
    return path.lower() if path else None


# An address for SSH, without the port: `git@github.com:o/r`, `work:o/r`, `ssh://git@ssh.github.com:443/o/r`.
_SSH_ADDRESS = re.compile(r"(?:ssh://(?:[\w.-]+@)?(\w[\w.-]*)(?::\d+)?/|(?:[\w.-]+@)?(\w[\w.-]*):)([\w.-]+/[\w.-]+/?)")


def origin_path(url: str) -> str | None:
    """Like github_path, for what a local repo has as its `origin`. Its user may have a name of their own for
    GitHub: a short form in their git config (`gh:o/r`), or a host in their SSH config, for a second account
    (`git@github.com-work:o/r`) or another port. Their own git and ssh say what it stands for, and don't
    connect to anything for that."""
    if (known := github_path(url)) is not None or url.lower().startswith(("https:", "http:")) or (
            len(url) > 4096):  # no real one, and too long for a program's argument
        return known
    asked = _run(["git", "-C", _home(), "ls-remote", "--get-url", "--", url], _own_env(), "git ls-remote")
    url = os.fsdecode(asked.stdout).strip() or url
    m = _SSH_ADDRESS.fullmatch(url)
    if m is None:
        return github_path(url)
    host = m[1] or m[2]
    stands_for = _ssh_host(host)
    # That is the usual form of an alias. The SSH config itself may not be here, as in a dev container.
    if stands_for in ("github.com", "ssh.github.com") or (
            stands_for == host.lower() and stands_for.startswith("github.com-")):
        return github_path(f"github.com/{m[3]}")
    return None


def _ssh_host(name: str) -> str:
    """The host that a name stands for in the user's SSH config."""
    try:
        r = subprocess.run(["ssh", "-G", name], capture_output=True, check=False, stdin=subprocess.DEVNULL,
                           timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return name.lower()
    m = re.search(rb"^hostname (\S+)$", r.stdout, re.MULTILINE)
    return os.fsdecode(m[1] if m else name).lower()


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
    # Only trust git if the folder is the top of its own repo. Otherwise a
    # plain folder inside some other checkout would get that repo's slug
    # and commit, and its README's clone of that repo would be intercepted.
    top = top_folder(p)
    if top is None:
        if (broken := _broken_repo(p)) is not None:
            raise _unreadable(broken, _run_git(p, "rev-parse", "--show-toplevel").stderr)
        return Checkout(path=p, name=p.name, slug=None, sha=None)
    origin = _git(p, "remote", "get-url", "origin")
    known = origin_path(origin) if origin else None
    slug, github_name = (known.lower(), known.split("/")[1]) if known else (None, "")
    sha = _git(p, "rev-parse", "HEAD")
    if top == p:
        return Checkout(path=p, name=_repo_name(p), slug=slug, sha=sha, partial=_partial(p),
                        ignored=_ignored(p), github_name=github_name)
    beside = frozenset[str]() if left_alone(p, top) else _beside(p, top)
    if not beside:
        return Checkout(path=p, name=p.name, slug=None, sha=None, inside=slug, ignored=_ignored(p))
    return Checkout(path=p, name=p.name, slug=slug, sha=sha, partial=_partial(p), ignored=_ignored(p),
                    top=top, top_name=_repo_name(top), beside=beside, github_name=github_name)


def lacks_parts(path: Path) -> str | None:
    """What of a local clone isn't in its folder, so that the container doesn't get it."""
    if _git(path, "config", "core.sparseCheckout") == "true":
        return ("your folder has only a part of the repo's files (git sparse-checkout), so a step may miss "
                "one that a new user has")
    borrowed = _git(path, "rev-parse", "--git-path", "objects/info/alternates")
    if borrowed and (path / borrowed).is_file():
        return ("your clone takes its history from another folder (git clone --shared or --reference), which "
                "isn't copied, so git commands may fail: a normal clone has it all")
    return None


def left_alone(folder: Path, top: Path) -> str | None:
    """Why a folder is copied without the rest of the repo that git says it is in, if so."""
    if (why := not_its_repo(folder, top)) is not None:
        return why
    # A plain folder that happens to be below a repo has nothing to do with that. An entry with
    # just the folder's name is of a submodule that isn't there, or of a file that was.
    here = folder.relative_to(top).as_posix()
    listed = (_git_bytes(top, "--literal-pathspecs", "ls-files", "-z", "--", here) or b"").split(b"\0")
    tracked = any(raw.startswith(os.fsencode(f"{here}/")) for raw in listed)
    return None if tracked else "git tracks no file of this folder"


def not_its_repo(folder: Path, top: Path) -> str | None:
    """Why what git says is the top of a folder's repo is not to be copied with
    it, if so: that may be all that somebody has."""
    if not folder.is_relative_to(top):
        return "git doesn't say where in it the folder is"
    # core.worktree in a repo's own config can name any folder above it, and its
    # index any file in there.
    if next((d for d in (folder, *folder.parents) if os.path.lexists(d / ".git")), None) != top:
        return "its .git is in another folder"
    # A folder needs no .git for git to take it for a repo, if it is laid out as a bare one.
    if (used := _git(folder, "rev-parse", "--absolute-git-dir")) is None or used != _git(
            top, "rev-parse", "--absolute-git-dir"):
        return "it, or a folder above it, is laid out as a git repo itself"
    if _is_home(top):
        return "that is a home folder, or has one in it"
    return None


def _is_home(folder: Path) -> bool:
    """Whether a folder is somebody's home, or above one, as `/` is: some people keep
    their settings in git there. Not only the home of who runs unrot, which may
    be root with `sudo`. ~/.ssh tells one that this machine has no account for,
    such as a mounted disk, or Windows' own seen from WSL."""
    homes = [os.path.expanduser("~")]
    try:
        import pwd
    except ImportError:  # Windows
        pass
    else:  # not of the accounts that services have, whose home may be /var/www
        homes += [user.pw_dir for user in pwd.getpwall() if user.pw_uid == 0 or user.pw_uid >= 500]
    # A home may be behind a link, and a path here never is.
    known = [Path(path) for home in homes if os.path.isabs(home) for path in (home, os.path.realpath(home))]
    return folder == Path("/") or (folder / ".ssh").is_dir() or any(h.is_relative_to(folder) for h in known)


def _beside(folder: Path, top: Path) -> frozenset[str]:
    """See Checkout.beside."""
    here = folder.relative_to(top).as_posix()
    names = set[str]()
    for module in _with_submodules(top):
        names |= {f"{module}{name}" for name, hidden in _tracked(top / module).items() if not hidden}
        if module:
            names.add(f"{module}.git")  # a file that names a folder in the repo's own .git
    names = {name for name in names if not name.startswith(f"{here}/")}
    above = {"."}
    for name in (*names, here):
        while (name := name.rpartition("/")[0]) and name not in above:
            above.add(name)
    return frozenset(names | above | {here})


def _tracked(top: Path) -> dict[str, bool]:
    """What git tracks in a repo, and whether that may be a secret on the disk: git is told to
    ignore changes in it (`git update-index --skip-worktree`: S, or `--assume-unchanged`: lower
    case), or has it encrypted, by git-crypt or transcrypt."""
    listed = [raw for raw in (_git_bytes(top, "ls-files", "-v", "-z") or b"").split(b"\0") if raw]
    asked = ["config", "--name-only", "--get-regexp", r"^filter\..*[Cc]rypt.*\.smudge$"]
    # Or the user has set it up for all their repos.
    own = _run(["git", "-c", "safe.directory=*", "-C", str(top), *asked], _own_env(), f"git config in {top}")
    filters = (_git(top, *asked) or "") + "\n" + os.fsdecode(own.stdout)
    # Without one the files are on the disk as they are in git: encrypted.
    here = {os.fsencode(f.split(".", 1)[1].removesuffix(".smudge")) for f in filters.split("\n") if f}
    crypt = _encrypted(top, [raw[2:] for raw in listed]) if here else {}
    return {os.fsdecode(raw[2:]): raw[:1] == b"S" or raw[:1].islower()
            or crypt is None or crypt.get(raw[2:]) in here for raw in listed}


def _encrypted(folder: Path, names: list[bytes]) -> dict[bytes, bytes] | None:
    """Which of these files git has encrypted, by git-crypt, transcrypt or the like, and the name of the
    filter that .gitattributes gives them for that. None if git doesn't say."""
    r = _run_git(folder, "check-attr", "-z", "--stdin", "filter", given=b"".join(n + b"\0" for n in names))
    told = r.stdout.split(b"\0")[:-1]  # name, "filter", value
    if r.returncode or told[::3] != names:
        return None
    return {name: value for name, value in zip(names, told[2::3], strict=True) if b"crypt" in value.lower()}


def _with_submodules(top: Path, name: str = "") -> list[str]:
    """The repo ("") and the submodules that are there, as "third_party/lib/". Not with git's
    own --recurse-submodules, which lists nothing at all if one of them is damaged."""
    found = [name]
    for entry in (_git_bytes(top / name, "ls-files", "--stage", "-z") or b"").split(b"\0"):
        if entry.startswith(b"160000 "):
            below = name + os.fsdecode(entry.partition(b"\t")[2])
            module = top / below
            # Only if git asked there answers for that very folder, not for one that a link leads to.
            # Nor for one of another project: a stranger's index can hold "/home/me/x".
            if not os.path.isabs(below) and (module / ".git").is_file() and top_folder(module) == module:
                found += _with_submodules(top, f"{below}/")
    return found


def new_beside(co: Checkout) -> list[str]:
    """What is new in the repo around the folder, and so isn't copied, but for
    what git ignores."""
    if co.top is None:
        return []
    names = []
    for module in _with_submodules(co.top):
        repo = co.top / module
        listed = _run_git(repo, "ls-files", "--others", "--exclude-standard", "--directory",
                          "--no-empty-directory", "-z", excludes=_own_ignore_file(repo)).stdout
        names += [module + os.fsdecode(raw).rstrip("/") for raw in listed.split(b"\0") if raw]
    return [name for name in names if not f"{name}/".startswith(f"{co.within}/")]


def hidden_beside(co: Checkout) -> list[str]:
    """The tracked files around the folder that aren't copied, as they may hold
    a secret (_tracked)."""
    top = co.top
    if top is None:
        return []
    names = [module + name for module in _with_submodules(top)
             for name, hidden in _tracked(top / module).items() if hidden]
    # A sparse checkout has the same mark on the files that aren't there.
    return [name for name in names if not name.startswith(f"{co.within}/") and os.path.lexists(top / name)]


def in_copy(co: Checkout) -> Callable[[str], bool]:
    """Whether a file or folder goes into the container, by its path from the
    top of what is copied, if the folder that it is in does."""
    root, here = co.top or co.path, co.within
    ignored = {f"{here}/{name}" for name in co.ignored} if here else co.ignored
    # A worktree's or a submodule's own .git is made from its parts (git_parts), and those of
    # submodules in it name a place there. Without them they are plain folders, as git sees it.
    linked = (root / ".git").is_file()

    def wanted(name: str) -> bool:
        if linked and name.rpartition("/")[2] == ".git" and (root / name).is_file():
            return False
        ours = not here or name in co.beside or name == ".git" or name.startswith((".git/", f"{here}/"))
        # The key to all that git-crypt encrypts, which stays out (_tracked).
        return ours and name not in ignored and not (
            here and name.startswith(".git/") and _is_key(name.removeprefix(".git/")))

    return wanted


def _is_key(name: str) -> bool:
    """Whether that is git-crypt's key in a .git, or in one of a submodule or a worktree there. Not
    a submodule that is called git-crypt."""
    return name == "git-crypt" or (
        name.startswith(("modules/", "worktrees/")) and name.endswith("/git-crypt/keys"))


def _git_folders(top: Path) -> tuple[Path, Path] | None:
    """For a worktree or submodule, whose .git is a file that names a folder
    elsewhere: that folder, and the one with what all worktrees of the repo share,
    which is the same one for a submodule."""
    if not (top / ".git").is_file():
        return None
    own, shared = _git(top, "rev-parse", "--absolute-git-dir"), _git(top, "rev-parse", "--git-common-dir")
    if own is None or shared is None:
        raise CheckoutError(f"git can't find the repo that {top / '.git'} names. Run unrot on a fresh clone.")
    return Path(own).resolve(), (top / shared).resolve()


def _repo_name(top: Path) -> str:
    """The name of a repo's folder. A worktree's is of its branch, often: so that of
    the main checkout, or of a bare repo (`demo.git`, `demo/.bare`)."""
    folders = _git_folders(top)
    if folders is None or folders[0] == folders[1]:
        return top.name
    shared = folders[1]
    folder = shared.parent if shared.name in (".git", ".bare") else shared
    return folder.name.removesuffix(".git") or top.name


# What of a .git all worktrees share (gitrepository-layout). The rest is each one's
# own: the branch it is on, what is staged, a merge that isn't done.
_SHARED = {".", "branches", "config", "description", "hooks", "info", "lfs", "logs", "objects", "packed-refs",
           "refs", "remotes", "shallow", "svn"}
_POINTERS = {"commondir", "gitdir", "locked", "worktrees"}


def git_parts(top: Path) -> list[tuple[Path, Callable[[str], bool]]]:
    """For a worktree or submodule, the folders that make up a .git of its own if
    they are laid over each other, and what to take of each; none if it has one.
    Not a `git clone`: that loses what is staged and where `origin` is at, breaks
    a partial clone, and a repo can be made so that cloning it from the disk runs
    a program (CVE-2024-32004). This only copies files."""
    folders = _git_folders(top)
    if folders is None:
        return []
    own, shared = folders
    if own == shared:
        told = _git(top, "config", "core.worktree")
    else:
        told = _first_line(own / "gitdir") if own.parent == shared / "worktrees" else None
    back = None if told is None else (own / told).resolve()
    # The .git file may come from a stranger's zip, and name any repo of the user's.
    if back != (top if own == shared else top / ".git"):
        raise CheckoutError(
            f"{top / '.git'} names {own}, which doesn't name this folder in turn: it may be another "
            "project's, so unrot doesn't copy it. If you moved a git worktree, `git worktree repair` in it "
            "helps. Else run unrot on the main checkout or a fresh clone.")
    if (shared / "reftable").exists():
        raise CheckoutError(f"{top} is a git worktree or submodule of a repo in git's new \"reftable\" "
                            "format, which unrot can't copy yet. Run unrot on the main checkout or a "
                            "fresh clone.")

    def is_shared(name: str) -> bool:
        return (name.partition("/")[0] in _SHARED and name != "info/sparse-checkout"
                and not name.endswith(".lock"))

    # A lock is of a git that runs right now, and would stop each one in the container.
    # Nor git-crypt's key.
    mine = (own, lambda name: name not in _POINTERS and not name.endswith(".lock") and not _is_key(name))
    return [mine] if own == shared else [(shared, is_shared), mine]


def write_config(top: Path, to: Path) -> None:
    """The config for the .git that git_parts() makes: without where the
    files are, and that the repo has none of its own."""
    folders = _git_folders(top)
    assert folders is not None
    for source in (folders[1] / "config", folders[0] / "config.worktree"):
        if source.is_file() and not source.is_symlink():
            shutil.copyfile(source, to / source.name)
            _git_bytes(to, "config", "--file", source.name, "--unset-all", "core.worktree")
            _git_bytes(to, "config", "--file", source.name, "--unset-all", "core.bare")


def _first_line(file: Path) -> str | None:
    try:
        return os.fsdecode(file.read_bytes().partition(b"\n")[0])
    except OSError:
        return None


def copy_size(co: Checkout) -> tuple[int, int]:
    """The bytes that go into the container, about, and in how many files."""
    top = co.top or co.path
    size = files = 0
    for root, wanted in ((top, in_copy(co)), *git_parts(top)):
        folders = [""]
        while folders:
            above = folders.pop()
            try:
                with os.scandir(root / above) as entries:
                    for entry in entries:
                        if not wanted(name := above + entry.name):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            folders.append(f"{name}/")
                        elif entry.is_file(follow_symlinks=False):
                            size += entry.stat(follow_symlinks=False).st_size
                            files += 1
            except OSError:
                pass  # the copy itself says why
    return size, files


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


def _own_env() -> dict[str, str]:
    """For a git that is to read the user's own config."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}


def _own_ignore_file(folder: Path) -> str:
    """The user's own ignore file, as their git finds it in this folder. What
    the repo's config says is left out: it must not choose a file here."""
    env = _own_env()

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
                    partial=_partial(dest), newest=ref is None)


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


def _git_does(words: list[str]) -> list[str] | None:
    """What a git command is to do, from the subcommand on; None for any other command.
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
    return words[i:]


def _clone_args(words: list[str]) -> list[str] | None:
    """The arguments after `clone` if `words` is a git clone, else None."""
    does = _git_does(words)
    return does[1:] if does and does[0] == "clone" else None


def _is_clone_of(url: str, slug: str) -> bool:
    """Whether a URL is this repo's, also under an owner it had before:
    GitHub sends that one on (google-deepmind/alphafold's README clones
    deepmind/alphafold). A fork's README names the original the same way."""
    named = github_slug(url)
    return named is not None and (named.split("/")[0] == COPY or named.split("/")[1] == slug.split("/")[1])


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


def _branch(clone_args: list[str]) -> str | None:
    """The branch or tag that a `git clone` names."""
    for flag, value in pairwise([*clone_args, ""]):
        if flag in ("-b", "--branch"):
            return value
        if flag.startswith(("-b", "--branch=")):
            return flag.removeprefix("--branch=").removeprefix("-b")
    return None


_GIT_PLUS = re.compile(r"\bgit\+(https?://[^\s@#?]+)")


def past_the_copy(block_text: str, slugs: Collection[str | None], branch: str) -> bool:
    """Whether the block gets one of these repos from GitHub itself, as the git wrapper (runner.py) doesn't
    stand in for that: a clone with `sudo`, or of another branch than the copy's, and what uv and cargo
    fetch, which don't use `git clone`."""
    for words in _commands(block_text):
        args = _clone_args(words)
        if args is not None:
            if "sudo" not in words[:len(words) - len(args)] and _branch(args) in (None, branch):
                continue
            urls = [a for a in args if a.lower().startswith(("https:", "http:"))]
        elif {"uv", "run", "pip"} <= {*words}:
            continue  # that is pip
        elif not {"uv", "uvx"}.isdisjoint(words):
            urls = _GIT_PLUS.findall(" ".join(words))
        else:
            urls = [url for flag, url in pairwise(words) if flag == "--git" and "cargo" in words]
        if any((slug := github_slug(url)) and slug in slugs for url in urls):
            return True
    return False


def clones_another(block_text: str, slug: str | None) -> bool:
    """True if the block clones a repo that isn't this one."""
    return any(args is not None and not any(slug and _is_clone_of(a, slug) for a in args)
               for args in map(_clone_args, _commands(block_text)))


@dataclass(frozen=True)
class Copy:
    """How the copy of the repo in the container may differ, for git, from what
    a reader has just cloned."""

    partial: bool = False
    """Checkout.partial"""

    newest: bool = True
    """Checkout.newest"""

    changed: frozenset[str] = frozenset()
    """Files with changes that aren't committed."""

    new: frozenset[str] = frozenset()
    """Files that aren't in git."""

    branches: frozenset[str] = frozenset()
    """Branches that a clone doesn't start with."""

    made: frozenset[str] = frozenset()
    """Branches that the README's own steps make."""

    origin: str | None = None
    """For a local folder: Checkout.slug, which may not be public yet."""


NEW_CLONE = Copy()

# What git says when the branch, or the history, that a command wants isn't there.
_NO_BRANCH = re.compile(
    r"You are not currently on a branch|did not match any file\(s\) known to git|invalid reference: "
    r"|refusing to merge unrelated histories|specify how to reconcile divergent branches")
_WANTS_BRANCH = re.compile(r"\s*git\s+(?:pull|checkout|switch)\b")
_MOVES = {"pull", "merge", "rebase", "checkout", "switch", "branch", "cherry-pick", "revert", "stash",
          "worktree"}

# What it says when the state of the repo is in the way. First, with the files below it: "Your local
# changes to the following files would be overwritten by merge:", "The following untracked working tree
# files would be removed by checkout:".
_IN_THE_WAY = re.compile(
    r"^error: (?:Your local changes to the following files would be overwritten"
    r"|The following untracked working tree files would be (?:overwritten|removed)) by [\w -]+:\n"
    r"((?:[ \t]+\S.*\n?)+)", re.MULTILINE)
_NOT_COMMITTED = re.compile(
    r"^error: (?:cannot [\w -]+: (?:You have unstaged changes|Your index contains uncommitted changes)"
    r"|(?:Your local changes|your local changes) would be overwritten by"
    r"|(?:Pulling|Merging|Cherry-picking|Reverting|Rebasing) is not possible because you have unmerged files"
    r"|you need to resolve your current index first|Entry '.*' (?:not uptodate|would be overwritten))"
    r"|^fatal: You have not concluded your|^.+: needs merge$",
    re.MULTILINE)
_OTHER_COMMITS = re.compile(
    r"^CONFLICT \(|^fatal: (?:Not possible to fast-forward|Need to specify how to reconcile divergent "
    r"branches)|^error: could not apply [0-9a-f]+", re.MULTILINE)
_BRANCH_THERE = re.compile(r"^fatal: a branch named '(.+)' already exists", re.MULTILINE)


def wants_branch(command: str, output: str) -> bool:
    """Whether this git command failed for what a partial checkout lacks."""
    return bool(_WANTS_BRANCH.match(command) and _NO_BRANCH.search(output))


def _moves(command: str) -> bool:
    """Whether a command has git go to other commits, which the state of the repo can prevent."""
    return any("git" in words and not _MOVES.isdisjoint(words) for words in _commands(command))


def makes_repo(block_text: str) -> bool:
    """True if the block runs `git init`."""
    return any(does[:1] == ["init"] for does in map(_git_does, _commands(block_text)) if does)


def makes_branches(text: str) -> frozenset[str]:
    """The branches that these commands make: `git switch -c x`, `git branch x`."""
    made = set()
    for does in filter(None, map(_git_does, _commands(text))):
        if does[0] == "branch":
            made.update(does[1:2])
        elif does[0] in ("checkout", "switch", "worktree"):
            made.update(name for flag, name in pairwise(does)
                        if re.fullmatch(r"-[a-z]*[bBcC]|--orphan", flag))
    return frozenset(made)


def _of_the_readmes_own(command: str, copy: Copy) -> bool:
    """Whether a merge or a rebase is only of branches that the README's own steps made."""
    names = [word for does in filter(None, map(_git_does, _commands(command)))
             if does[0] in ("merge", "rebase") for word in does[1:] if not word.startswith("-")]
    return bool(names) and copy.made.issuperset(names) and copy.branches.isdisjoint(names)


def state_matters(command: str, output: str) -> bool:
    """Whether blames_copy() needs to know what is changed in the copy, and its branches."""
    return _moves(command) and any(
        says.search(output) for says in (_IN_THE_WAY, _NOT_COMMITTED, _BRANCH_THERE, _OTHER_COMMITS))


def blames_copy(command: str, output: str, copy: Copy) -> str | None:
    """What of the copy stopped this git command, if a reader who has just cloned
    the project doesn't have that."""
    if copy.newest or not _moves(command):
        return None
    listed = {line.strip() for m in _IN_THE_WAY.finditer(output) for line in m[1].splitlines()}
    # Not a file that only the README's own steps changed.
    yours = sorted(listed & (copy.changed | copy.new))
    if yours or copy.changed and _NOT_COMMITTED.search(output):
        return "changes that aren't committed" + (
            f", in {yours[0]}{f' and {len(yours) - 1} more' * (len(yours) > 1)}" if yours else "")
    if any(m[1] in copy.branches for m in _BRANCH_THERE.finditer(output)):
        return "it has that branch already"
    if _OTHER_COMMITS.search(output) and not _of_the_readmes_own(command, copy):
        return "it may not have the project's newest commits, or has others"
    return None


def enters_from_above(block_text: str, co: Checkout) -> tuple[str, str, int] | None:
    """If the block begins with a `cd` to where the shell starts, or to a folder
    around or in that, as if from further up: what enters() takes and gives, and how
    many folders up that is. For packages/app in demo that may be `cd app`,
    `cd packages/app` or `cd demo/packages`."""
    names = [co.top_name, *co.within.split("/")] if co.top else [co.name]
    found = [(name, folder, len(names) - i) for i, name in enumerate(names)
             if (folder := enters(block_text, name)) is not None]
    for name, folder, up in reversed(found):  # one name may be there twice: demo/demo
        if (co.path / ("../" * (up - 1)) / folder).is_dir():
            return name, folder, up
    return found[-1] if found else None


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
    GitHub gets no answer: no such repo, a private or empty one, or no network.
    Or if git here takes too long."""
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
    try:
        return not theirs.isdisjoint((_git(path, "rev-list", "HEAD") or "").split())
    except CheckoutError:  # a history so long that git takes too much time for it
        return None


def has_remote(path: Path) -> bool:
    return bool(_git(path, "remote"))


def _git(path: Path, *args: str) -> str | None:
    out = _git_bytes(path, *args)
    return None if out is None else os.fsdecode(out).removesuffix("\n")  # a folder may end in a space


def _git_bytes(path: Path, *args: str) -> bytes | None:
    r = _run_git(path, *args)
    return r.stdout if r.returncode == 0 else None


def _run_git(path: Path, *args: str, excludes: str = os.devnull,
             given: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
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
                env, f"git {args[0]} in {path}", given)


def _run(command: list[str], env: dict[str, str], what: str,
         given: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(command, capture_output=True, check=False, env=env, timeout=60, input=given,
                              stdin=subprocess.DEVNULL if given is None else None)
    except FileNotFoundError:
        raise CheckoutError(NO_GIT) from None
    except subprocess.TimeoutExpired:
        raise CheckoutError(f"{what} took longer than 60s") from None


def git_files(path: Path) -> list[str]:
    """The files that git tracks in a folder, relative to it; none if it isn't
    in a repo. Without links and submodules, which can lead out of it, and
    without names that can't be shown on one line, or files that git is told
    to ignore changes in, or has encrypted: that is how people keep a secret in
    a tracked file."""
    listed = _git_bytes(path, "ls-files", "-v", "--stage", "-z", "--", ".") or b""
    names = set()  # in a merge a file is listed once per side
    for entry in listed.split(b"\0"):
        meta, _, raw = entry.partition(b"\t")
        name = os.fsdecode(raw)
        inside = not name.startswith("/") and not {"..", ".git"} & set(name.lower().split("/"))
        if meta.startswith((b"H 100", b"M 100")) and name.isprintable() and inside:
            names.add(name)
    # Whether or not the filter is set up here: encrypted, there is nothing to read in them.
    crypt = _encrypted(path, [os.fsencode(name) for name in names]) if names else {}
    return [] if crypt is None else sorted(name for name in names if os.fsencode(name) not in crypt)
