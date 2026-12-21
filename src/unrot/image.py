"""The unrot-base image: built locally from the Dockerfile in this package
the first time it's needed (C5). Publishing it to ghcr comes later.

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


def ensure_image(tag: str | None = None, docker: str = "docker") -> str:
    """Make sure `tag` (default: the bundled image) exists; return it."""
    tag = tag or default_tag()
    exists = subprocess.run([docker, "image", "inspect", tag], capture_output=True, check=False)
    if exists.returncode == 0:
        return tag
    if not is_default(tag):
        print(f"unrot: pulling {tag}...", file=sys.stderr)
        r = subprocess.run([docker, "pull", "-q", tag], capture_output=True, text=True, check=False)
        if r.returncode != 0:
            raise ImageError(f"image {tag!r} not found locally and could not be pulled: {r.stderr.strip()}")
        return tag
    print(f"unrot: building {tag} (first run only, about a minute)...", file=sys.stderr)
    args = [docker, "build", "-q", "-t", tag]
    if base := os.environ.get(BASE_ENV):
        args += ["--build-arg", f"BASE={base}"]
    with as_file(files("unrot") / "docker") as context:
        r = subprocess.run([*args, str(context)], capture_output=True, text=True, check=False)
    if r.returncode != 0:
        raise ImageError(f"building {tag} failed:\n{r.stderr.strip()[-2000:]}")
    return tag
