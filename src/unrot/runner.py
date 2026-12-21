"""Run code blocks in one persistent bash inside a fresh container.

One container per README, one `bash` process inside it for the whole run,
so `cd`, `export` and `source .venv/bin/activate` carry over between blocks
the way they do for a person typing into one terminal.

How one block runs (see docs/design.md, section 3.3):

1. Its text is written to /tmp/unrot/block_N.sh inside the container.
2. The control shell gets one line that sets an ERR trap, `source`s the
   file with stdin from /dev/null, then prints a sentinel with a random
   nonce, the exit code and the failing line.
3. We read the merged stdout+stderr stream until the sentinel shows up.
"""

from __future__ import annotations

import os
import queue
import re
import secrets
import shlex
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Self

from unrot.checkout import Checkout

DEFAULT_IMAGE = "unrot-base:dev"
BLOCK_DIR = "/tmp/unrot"
TEMPLATE_DIR = "/opt/unrot/repo"  # clean copy of the repo under test; never modified
MAX_OUTPUT = 64 * 1024  # bytes kept per block, from the end

# Runs when a command fails under set -e rules (so `cmd || true` and
# `if cmd` don't count). Inside block files it records the first failing
# line of the *current* block and returns, which stops the `source` early:
# a new user stops reading at the first error too. A function defined in an
# earlier block returns to its call site here, and that line is recorded.
# Outside block files (the control line itself) it does nothing.
_TRAP = (
    "__unrot_rc=$?; "
    f'if [[ ${{BASH_SOURCE[0]-}} == {BLOCK_DIR}/* ]]; then '
    '  if [[ -z $__unrot_line && ${BASH_SOURCE[0]} == "$__unrot_block" ]]; then '
    "    __unrot_line=$LINENO; "
    "  fi; "
    "  return $__unrot_rc; "
    "fi"
)


# Defined in the control shell when the repo has a GitHub slug. A `git clone`
# of this same repo becomes a copy of TEMPLATE_DIR; anything else (other
# repos, -b, unknown flags, extra arguments) runs the real git (T3).
# SSH URLs are never intercepted: a brand-new user has no SSH key on GitHub,
# so that clone really fails for them, and the report should say so.
# Kept in sync with checkout.github_slug, which does the same in Python.
_GIT_WRAPPER = r"""
__unrot_is_self() {
  local u=${1,,}; u=${u%/}; u=${u%.git}
  case $u in
    https://github.com/*|http://github.com/*|git://github.com/*) u=${u#*://github.com/} ;;
    github.com/*) u=${u#github.com/} ;;
    *) return 1 ;;
  esac
  [[ $u == "$__unrot_slug" ]]
}
git() {
  if [[ ${1-} != clone ]]; then command git "$@"; return; fi
  local url="" dest="" recursive=0 i=1 a
  local -a args=("$@")
  while (( i < ${#args[@]} )); do
    a=${args[i]}
    case $a in
      -q|--quiet|--depth=*) ;;
      --depth) i=$((i + 1)) ;;
      --recursive|--recurse-submodules) recursive=1 ;;
      -*) command git "$@"; return ;;
      *) if [[ -z $url ]]; then url=$a
         elif [[ -z $dest ]]; then dest=$a
         else command git "$@"; return; fi ;;
    esac
    i=$((i + 1))
  done
  if ! __unrot_is_self "$url"; then command git "$@"; return; fi
  [[ -n $dest ]] || dest=$(basename "${url%/}" .git)
  if [[ -e $dest ]]; then
    if [[ -n $(ls -A "$dest" 2>/dev/null) || ! -d $dest ]]; then
      echo "fatal: destination path '$dest' already exists and is not an empty directory." >&2
      return 128
    fi
    rmdir "$dest"
  fi
  echo "Cloning into '$dest'..." >&2
  cp -a /opt/unrot/repo "$dest" || return
  if (( recursive )); then
    (cd "$dest" && command git submodule update --init --recursive --quiet) || return
  fi
}
"""


@dataclass(frozen=True)
class BlockResult:
    exit_code: int | None
    """Exit status of the block, or of the shell if the block ran `exit`.
    None if the block timed out."""

    output: str
    """Merged stdout and stderr, at most MAX_OUTPUT bytes from the end."""

    failed_line: int | None
    """1-based line inside the block where the first failing command is.
    Add it to Block.start_line - 1 to get the README line."""

    duration: float
    timed_out: bool = False
    shell_exited: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.shell_exited


class ShellSession:
    """A container with one long-lived bash. Use as a context manager.

    After a block times out or exits the shell, the session is dead and
    further run() calls raise. That's fine: the run stops at the first
    failure anyway (design doc, section 4).
    """

    def __init__(
        self,
        image: str = DEFAULT_IMAGE,
        docker: str = "docker",
        checkout: Checkout | None = None,
        start_in_repo: bool = True,
    ) -> None:
        """With a checkout, the repo is copied in as a template. If
        start_in_repo, it is also copied to ~/<name> and the shell starts
        there; otherwise the shell starts in ~ and the README's own
        `git clone` creates it via the wrapper."""
        self.image = image
        self.docker = docker
        self.checkout = checkout
        self.start_in_repo = start_in_repo
        self.container_id: str | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._chunks: queue.Queue[bytes | None] = queue.Queue()
        self._buffer = b""
        self._count = 0
        self._dead = False

    # -- lifecycle -------------------------------------------------------

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self) -> None:
        self.container_id = subprocess.run(
            [self.docker, "run", "-d", "--rm", self.image, "sleep", "infinity"],
            check=True, capture_output=True, text=True,
        ).stdout.strip()
        # Created here, synchronously, so the first block can be written
        # before the control shell has read anything.
        subprocess.run([self.docker, "exec", self.container_id, "mkdir", "-p", BLOCK_DIR],
                       check=True, capture_output=True)
        self._proc = subprocess.Popen(
            [self.docker, "exec", "-i", self.container_id,
             "bash", "--noprofile", "--norc"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        threading.Thread(target=self._read_loop, daemon=True).start()
        self._send(f"__unrot_trap={shlex.quote(_TRAP)}")
        if self.checkout is not None:
            self._install_checkout(self.checkout)

    def _install_checkout(self, co: Checkout) -> None:
        assert self.container_id is not None
        cid = self.container_id
        root = [self.docker, "exec", "-u", "root", cid]
        subprocess.run([*root, "mkdir", "-p", "/opt/unrot"], check=True, capture_output=True)
        # `docker cp SRC cid:/opt/unrot/repo` creates repo/ with SRC's contents.
        subprocess.run([self.docker, "cp", f"{co.path}/.", f"{cid}:{TEMPLATE_DIR}"],
                       check=True, capture_output=True)
        # docker cp keeps host ownership; the user must own the files so that
        # `cp -a` and later `pip install -e .` work without sudo.
        subprocess.run([*root, "chown", "-R", "ubuntu:ubuntu", "/opt/unrot"],
                       check=True, capture_output=True)
        if co.slug:
            self._send(f"__unrot_slug={shlex.quote(co.slug)}")
            self._send(_GIT_WRAPPER)
        if self.start_in_repo:
            dest = shlex.quote(co.name)
            self._send(f"cp -a {TEMPLATE_DIR} ~/{dest} && cd ~/{dest}")

    def close(self) -> None:
        self._dead = True
        if self._proc and self._proc.poll() is None:
            self._proc.kill()
        if self.container_id:
            subprocess.run([self.docker, "rm", "-f", self.container_id],
                           capture_output=True, check=False)
            self.container_id = None

    # -- running blocks --------------------------------------------------

    def run(self, text: str, timeout: float = 600) -> BlockResult:
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        self._count += 1
        path = f"{BLOCK_DIR}/block_{self._count}.sh"
        subprocess.run(
            [self.docker, "exec", "-i", self.container_id, "sh", "-c", f"cat > {path}"],
            input=text.encode(), check=True,
        )

        # The nonce keeps a README that happens to print "__UNROT_" from
        # faking the end of a block.
        marker = f"__UNROT_{secrets.token_hex(8)}".encode()
        self._send(
            f"__unrot_line=; __unrot_block={path}; set -E; trap \"$__unrot_trap\" ERR; "
            f"source {path} </dev/null 2>&1; "
            "__unrot_rc=$?; trap - ERR; set +E; "
            # The leading \n puts the sentinel on its own line even when the
            # block's output doesn't end in a newline; it is not part of output.
            f"printf '\\n%s %s %s\\n' {marker.decode()} \"$__unrot_rc\" \"$__unrot_line\""
        )
        sentinel = re.compile(b"\n" + re.escape(marker) + rb" (\d+) (\d*)\n")

        start = time.monotonic()
        deadline = start + timeout
        while True:
            match = sentinel.search(self._buffer)
            if match:
                out = self._buffer[: match.start()]
                self._buffer = self._buffer[match.end():]
                line = match.group(2)
                return BlockResult(
                    exit_code=int(match.group(1)),
                    output=_tail(out),
                    failed_line=int(line) if line else None,
                    duration=time.monotonic() - start,
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                out, self._buffer = self._buffer, b""
                self.close()
                return BlockResult(None, _tail(out), None,
                                   time.monotonic() - start, timed_out=True)
            try:
                chunk = self._chunks.get(timeout=remaining)
            except queue.Empty:
                continue
            if chunk is None:  # EOF: the block ran `exit` (or bash died)
                assert self._proc is not None
                code = self._proc.wait()
                out, self._buffer = self._buffer, b""
                self._dead = True
                return BlockResult(code, _tail(out), None,
                                   time.monotonic() - start, shell_exited=True)
            self._buffer += chunk

    # -- plumbing --------------------------------------------------------

    def _send(self, line: str) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        self._proc.stdin.write(line.encode() + b"\n")
        self._proc.stdin.flush()

    def _read_loop(self) -> None:
        assert self._proc is not None and self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        while True:
            chunk = _read(fd)
            if not chunk:
                self._chunks.put(None)
                return
            self._chunks.put(chunk)


def _read(fd: int) -> bytes:
    try:
        return os.read(fd, 65536)
    except OSError:
        return b""


def _tail(data: bytes) -> str:
    if len(data) > MAX_OUTPUT:
        data = b"[... output truncated ...]\n" + data[-MAX_OUTPUT:]
    return data.decode("utf-8", errors="replace")
