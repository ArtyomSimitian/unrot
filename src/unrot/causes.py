"""What went wrong on this machine, in words that say what to do next.

docker and git say it in their own way ("could not read Username ... terminal
prompts disabled" for a repo that doesn't exist). Each function here takes
their message and returns advice, or None for one it doesn't know, which is
then shown as it is.
"""

from __future__ import annotations

import re
import sys

NO_DOCKER = ("`unrot run` needs Docker, and there is no `docker` command here. "
             "Get it at https://docs.docker.com/get-docker/\n"
             "Without Docker, `unrot plan` still shows what would run.")
NO_GIT = "unrot needs git, which isn't installed here: https://git-scm.com/downloads"

_START_DOCKER = ("Start Docker Desktop" if sys.platform == "darwin"
                 else "Start it with `sudo systemctl start docker`, or open Docker Desktop if you use that")
_DOCKER: list[tuple[str, str]] = [
    (r"permission denied while trying to connect",
     "your user isn't allowed to use Docker. On Linux, run `sudo usermod -aG docker $USER`, "
     "log out and in again, and check that `docker ps` works. "
     "(It lets your user control this whole machine through Docker.)"),
    (r"cannot connect to the docker daemon|failed to connect to the docker API|error during connect",
     f"Docker isn't running. {_START_DOCKER}, then try again."),
    (r"no space left on device",
     "the disk is full. unrot's image needs about 3 GB; `docker system prune` removes what "
     "Docker no longer uses."),
    (r"toomanyrequests|429 too many requests",
     "Docker Hub's download limit is reached. Wait an hour, or run `docker login`, and try again."),
    (r"^(?:#\d+ [\d.]+ )?unrot-base: unsupported architecture",  # not where docker repeats the command
     "unrot's image needs an x86_64 or arm64 processor."),
    (r"buildx component is missing",
     "Docker can't build images without buildx: https://docs.docker.com/go/buildx/"),
    (r"temporary failure (?:in name resolution|resolving)|could not resolve host|no such host"
     r"|\bdial tcp\b|network is unreachable|TLS handshake timeout|\bi/o timeout",
     "Docker can't reach the internet. Check the connection (or the proxy or VPN) and try again."),
]


def docker(said: str) -> str | None:
    """What to do about an error of docker's."""
    return next((advice for error, advice in _DOCKER
                 if re.search(error, said, re.IGNORECASE | re.MULTILINE)), None)


def failed_build(log: str) -> str | None:
    """What to do about a `docker build` that failed: by its failing step, as
    an earlier one may have had trouble of its own and got over it."""
    errors = "\n".join(re.findall(r"^(?:#\d+ )?ERROR: .*", log, re.MULTILINE))
    return docker(failed_step(log)) or docker(errors)


def last_line(said: str) -> str:
    """The line that carries the error; docker adds a hint about its own --help."""
    lines = [line.strip() for line in said.splitlines()]
    return next((ln for ln in reversed(lines) if ln and not re.match(r"Run 'docker .* --help'", ln)), "")


def no_such_repo(said: str) -> bool:
    """Whether `git clone` failed because GitHub has no public repo of that
    name: it asks for a password then, as it does for a private one."""
    return re.search(r"could not read Username|Repository not found|Authentication failed", said) is not None


def offline(said: str) -> bool:
    """Whether `git clone` failed because it couldn't reach GitHub."""
    return re.search(r"Could not resolve (?:host|proxy)|Failed to connect|Couldn't connect"
                     r"|Connection timed out|Network is unreachable", said) is not None


def failed_step(log: str, lines: int = 10) -> str:
    """The end of the failing step's own output in a `docker build
    --progress=plain` log. After it, BuildKit repeats that step's whole
    command, several times over for a long one."""
    numbers = re.findall(r"^#(\d+) ERROR: ", log, re.MULTILINE)
    if not numbers:
        return log[-3000:]
    said = re.findall(rf"^#{numbers[-1]} [\d.]+ (.*)$", log, re.MULTILINE)
    error = re.search(rf"^#{numbers[-1]} ERROR: (.*)$", log, re.MULTILINE)
    assert error is not None
    return "\n".join(said[-lines:]) or error.group(1)[-1000:]
