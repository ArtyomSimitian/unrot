"""The unrot-base image: built locally from the Dockerfile in this package
the first time it's needed. Publishing it to ghcr comes later.

The default tag carries a hash of the Dockerfile, so upgrading unrot (or
editing the Dockerfile) builds a fresh image instead of reusing a stale one.
An image passed with --image is the caller's: it is pulled if missing, but
never built from this Dockerfile.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from importlib.resources import as_file, files

REPO = "unrot-base"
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


def is_default(tag: str) -> bool:
    return tag == default_tag()


# Timeouts for docker itself: a hung daemon or registry must not hang unrot.
INSPECT_TIMEOUT = 60
PULL_TIMEOUT = 30 * 60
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
        raise ImageError(f"can't reach Docker: {exists.stderr.strip() or 'docker image inspect failed'}")
    if not is_default(tag):
        print(f"unrot: pulling {tag}...", file=sys.stderr)
        r = _docker(docker, ["pull", "-q", tag], PULL_TIMEOUT)
        if r.returncode != 0:
            raise ImageError(f"image {tag!r} not found locally and could not be pulled: {r.stderr.strip()}")
        return tag
    print(f"unrot: building {tag} (first run only, about a minute)...", file=sys.stderr)
    # --progress=plain rather than -q: the output is captured either way,
    # and on failure it holds the failing step's own error messages.
    args = ["build", "--progress=plain", "-t", tag]
    if base := os.environ.get(BASE_ENV):
        args += ["--build-arg", f"BASE={base}"]
    with as_file(files("unrot") / "docker") as context:
        r = _docker(docker, [*args, str(context)], BUILD_TIMEOUT)
    if r.returncode != 0:
        log = (r.stderr.strip() + "\n" + r.stdout.strip()).strip()  # the legacy builder logs to stdout
        raise ImageError(f"building {tag} failed:\n{log[-3000:]}")
    return tag


def _docker(docker: str, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run([docker, *args], capture_output=True, text=True, check=False,
                              stdin=subprocess.DEVNULL, timeout=timeout)
    except FileNotFoundError:
        raise ImageError(f"{docker}: not found (is Docker installed?)") from None
    except subprocess.TimeoutExpired:
        raise ImageError(f"docker {args[0]} took longer than {timeout:g}s") from None
