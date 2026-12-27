"""The unrot-base image: downloaded from ghcr the first time it's needed, or
built locally from the Dockerfile in this package if it isn't published there.

Both tags carry a hash of the Dockerfile, so upgrading unrot (or editing the
Dockerfile) gets a fresh image instead of reusing a stale one, and an edited
Dockerfile is always built, never swapped for the published image.
An image passed with --image is the caller's: it is pulled if missing, but
never built from this Dockerfile.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.resources import as_file, files

from unrot import causes

REPO = "unrot-base"
PUBLISHED = "ghcr.io/artyomsimitian/unrot-base"  # pushed by .github/workflows/image.yml
IMAGE_PYTHON = 12  # Python 3's minor version in the Dockerfile

# Workspace and CI escape hatch: build FROM another base (for example one with
# an extra CA certificate for a TLS proxy). The tag changes with it.
BASE_ENV = "UNROT_BASE_IMAGE"


class ImageError(RuntimeError):
    pass


def _dockerfile() -> bytes:
    return (files("unrot") / "docker" / "Dockerfile").read_bytes()


def default_tag() -> str:
    h = hashlib.sha256(_dockerfile())
    if base := os.environ.get(BASE_ENV):
        h.update(b"\0" + base.encode())
    return f"{REPO}:{h.hexdigest()[:12]}"


def published_tag() -> str:
    """Where the image for this Dockerfile is published, if it is."""
    return f"{PUBLISHED}:{default_tag().split(':')[1]}"


def is_default(tag: str) -> bool:
    return tag == default_tag()


# Timeouts for docker itself: a hung daemon or registry must not hang unrot.
INSPECT_TIMEOUT = 60
PULL_TIMEOUT = 30 * 60
PUBLISHED_TIMEOUT = 10 * 60  # building takes a few minutes, so don't wait longer than that
BUILD_TIMEOUT = 30 * 60


def check_name(tag: str) -> str:
    """Reject what can't be an image reference, before docker sees it:
    "--help" would be read as an option, and "BAD IMAGE" gets docker's
    cryptic "invalid reference format". Full validation stays with docker."""
    if not tag or tag.startswith("-") or any(c.isspace() or not c.isprintable() for c in tag):
        raise ImageError(f"not a valid image name: {tag!r}")
    return tag


def ensure_image(tag: str | None = None, docker: str = "docker") -> str:
    """Make sure `tag` (default: the bundled image) exists; return it."""
    tag = default_tag() if tag is None else check_name(tag)
    exists = _docker(docker, ["image", "inspect", tag], INSPECT_TIMEOUT)
    if exists.returncode == 0:
        return tag
    if "invalid reference format" in exists.stderr.lower():
        # e.g. upper case, which check_name leaves to docker to judge
        raise ImageError(f"not a valid image name: {tag!r}")
    if "no such image" not in exists.stderr.lower():
        # The daemon is down, or we may not talk to it: say so now, rather
        # than "building..." and a second, more confusing failure.
        said = exists.stderr.strip()
        if advice := causes.docker(said):
            raise ImageError(f"{advice}\nDocker said: {causes.last_line(said)}")
        raise ImageError(f"can't reach Docker: {said or 'docker image inspect failed'}")
    if not is_default(tag):
        print(f"unrot: pulling {tag}...", file=sys.stderr)
        r = _docker(docker, ["pull", "-q", tag], PULL_TIMEOUT)
        if r.returncode != 0:
            raise ImageError(f"image {tag!r} not found locally and could not be pulled: {r.stderr.strip()}")
        return tag
    if not os.environ.get(BASE_ENV) and _pull_published(tag, docker):
        return tag
    print(f"unrot: building the image that READMEs run in, {tag} (first run only, a few minutes) ...",
          file=sys.stderr)
    # --progress=plain rather than -q: the output is captured either way,
    # and on failure it holds the failing step's own error messages.
    args = ["build", "--progress=plain", "-t", tag]
    if base := os.environ.get(BASE_ENV):
        args += ["--build-arg", f"BASE={base}"]
    with as_file(files("unrot") / "docker") as context, still("building"):
        r = _docker(docker, [*args, str(context)], BUILD_TIMEOUT)
    if r.returncode != 0:
        log = (r.stderr.strip() + "\n" + r.stdout.strip()).strip()  # the legacy builder logs to stdout
        advice = causes.failed_build(log)
        raise ImageError("building the image that READMEs run in failed, which isn't your README's fault"
                         + (f": {advice}" if advice else ".")
                         + f"\nThe step that failed said:\n{causes.failed_step(log)}")
    return tag


def _pull_published(tag: str, docker: str) -> bool:
    """Download the published image and give it the local name `tag`, the one
    a build would have. False if that didn't work, whatever the reason: a
    Dockerfile that was edited or not published yet, or no way to ghcr."""
    from unrot.report import clean  # here, as report imports runner, which imports this module

    published = published_tag()
    print(f"unrot: downloading the image that READMEs run in, {published} "
          "(first run only, a few minutes) ...", file=sys.stderr)
    try:
        with still("downloading"):
            r = _docker(docker, ["pull", "-q", published], PUBLISHED_TIMEOUT)
        if r.returncode == 0:
            r = _docker(docker, ["tag", published, tag], INSPECT_TIMEOUT)
        if r.returncode == 0:
            return True
        reason = (r.stderr.strip().splitlines() or ["docker pull failed"])[-1]
    except ImageError as e:  # it took too long
        reason = str(e)
    if re.search(r"^denied$|manifest unknown|manifest for \S+ not found"
                 r"|(?:from registry|to the resource is|https://ghcr\.io\S*): denied", reason):
        # What a registry says of an image that nobody published.
        print("unrot: there is no ready-made image for this version yet", file=sys.stderr)
    else:
        print(f"unrot: couldn't download it: {clean(reason)}", file=sys.stderr)
    return False


@contextmanager
def still(doing: str, every: float = 30, of: float | None = None) -> Iterator[None]:
    """Say now and then that the code inside is still busy. `of`: its time
    limit, which a step passes only while it installs something."""
    done = threading.Event()

    def tell() -> None:
        seconds = 0.0
        while not done.wait(every):
            seconds += every
            limit = "" if of is None else f", limit {of:.0f}s" if seconds <= of else ", still installing"
            print(f"unrot: still {doing} ({seconds:g}s{limit}) ...", file=sys.stderr, flush=True)

    teller = threading.Thread(target=tell, daemon=True)
    teller.start()
    try:
        yield
    finally:
        done.set()
        teller.join()


# Where Docker Desktop puts its commands on a Mac. It adds the first to the PATH in
# ~/.zprofile, which a shell that isn't a login shell doesn't read.
_DESKTOP = ("~/.docker/bin", "/usr/local/bin", "/opt/homebrew/bin",
            "/Applications/Docker.app/Contents/Resources/bin")


def find_docker() -> None:
    """Put Docker Desktop's folder on the PATH if `docker` isn't there."""
    path = os.environ.get("PATH", os.defpath)
    if shutil.which("docker", path=path) is None:
        folders = map(os.path.expanduser, _DESKTOP)
        if (folder := next((d for d in folders if os.access(f"{d}/docker", os.X_OK)), None)) is not None:
            os.environ["PATH"] = os.pathsep.join(filter(None, (path, folder)))


def _docker(docker: str, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run([docker, *args], capture_output=True, text=True, errors="replace", check=False,
                              stdin=subprocess.DEVNULL, timeout=timeout)
    except FileNotFoundError:
        raise ImageError(causes.NO_DOCKER) from None
    except subprocess.TimeoutExpired:
        raise ImageError(f"docker {args[0]} took longer than {timeout:g}s") from None
