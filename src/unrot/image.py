"""The unrot-base image: built locally from the Dockerfile in this package
the first time it's needed (C5). Publishing it to ghcr comes later."""

from __future__ import annotations

import subprocess
import sys
from importlib.resources import as_file, files

DEFAULT_TAG = "unrot-base:dev"


def ensure_image(tag: str = DEFAULT_TAG, docker: str = "docker") -> None:
    exists = subprocess.run([docker, "image", "inspect", tag], capture_output=True, check=False)
    if exists.returncode == 0:
        return
    print(f"unrot: building {tag} (first run only, about a minute)...", file=sys.stderr)
    with as_file(files("unrot") / "docker") as context:
        subprocess.run([docker, "build", "-q", "-t", tag, str(context)],
                       check=True, stdout=subprocess.DEVNULL)
