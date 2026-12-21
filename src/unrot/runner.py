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
from unrot.image import default_tag

BLOCK_DIR = "/tmp/unrot"
TEMPLATE_DIR = "/opt/unrot/repo"  # clean copy of the repo under test; never modified
MAX_OUTPUT = 64 * 1024  # bytes kept per block, from the end
# Containers delete themselves after this long even if unrot is killed with
# SIGKILL and never gets to `docker rm` them. Longer than any total timeout.
DEFAULT_LIFETIME = 4 * 3600
LABEL = "dev.unrot.session"  # `docker ps --filter label=dev.unrot.session` finds strays

# Runs when a command fails under set -e rules (so `cmd || true`, `if cmd`,
# `! cmd` and all but the last command of `a && b` don't count). Inside block
# files it records the first failing line of the *current* block and returns,
# which stops the `source` early: a new user stops reading at the first error
# too. A function defined in an earlier block returns to its call site here,
# and that line is recorded. Outside block files it does nothing.
# Whether a block failed is decided by this trap alone, not by the exit code
# the block ends with: `grep -q x f && echo found` as the last line is not an
# error (D1). Exit 141 (SIGPIPE, as in `yes | head` under pipefail) is
# harmless and ignored (D2). Its own commands are hidden from `set -x` (D3).
_TRAP = (
    "{ __unrot_rc=$?; __unrot_x=${-//[^x]/}; set +x; } 2>/dev/null; "
    "if [[ $__unrot_rc != 141 ]]; then "
    f"  if [[ ${{BASH_SOURCE[0]-}} == {BLOCK_DIR}/* ]]; then "
    '    if [[ -z $__unrot_line && ${BASH_SOURCE[0]} == "$__unrot_block" ]]; then '
    "      __unrot_line=$LINENO; "
    "    fi; "
    # set +e: under a README's `set -e`, bash would exit the whole
    # session after this trap; the block's options are restored anyway.
    "    set +e; return $__unrot_rc; "
    "  fi; "
    "fi; "
    "[[ -z $__unrot_x ]] || set -x"
)

# One block, as sent to the control shell. The block's file is first checked
# with `bash -n`, so a syntax error fails clearly instead of half-running.
# Shell options (`set -e`, `set -x`, `shopt`) last only for the block that
# sets them (D3): a `set -e` left on would kill the session at the next
# failing command, which no README means to do. cd, variables, functions,
# aliases and an activated venv carry over, as in one terminal.
_RUN_BLOCK = (
    "__unrot_line=; __unrot_block={path}; __unrot_opts=$(set +o; shopt -p); "
    "if __unrot_syntax=$(bash -n {path} 2>&1); then "
    '  set -E -o pipefail; trap "$__unrot_trap" ERR; '
    "  source {path} </dev/null 2>&1; "
    "  {{ __unrot_rc=$?; set +x; }} 2>/dev/null; trap - ERR; eval \"$__unrot_opts\"; "
    "else "
    "  __unrot_rc=2; __unrot_line=syntax; printf '%s\\n' \"$__unrot_syntax\"; "
    "fi"
)
_SYNTAX_LINE = re.compile(rb": line (\d+): ")


# Installed as an executable at WRAPPER_DIR/git, first on PATH, when the repo
# has a GitHub slug. A `git clone` of this same repo over https/http becomes
# a copy of TEMPLATE_DIR, so the README is tested at the pinned commit (T3).
# Anything else (other repos, -b, unknown flags, extra arguments) runs the
# real git. Being a file rather than a shell function, it also covers clones
# from scripts, `sh -c`, `make` and `git -C dir clone`; `sudo git clone`
# still gets the real git because sudo resets PATH.
# Never intercepted: SSH URLs (a new user has no SSH key on GitHub, so that
# clone really fails for them), git:// (GitHub shut it down in 2022) and
# schemeless github.com/o/r (real git treats it as a local path).
# is_self is kept in sync with checkout.github_slug.
WRAPPER_DIR = "/opt/unrot/bin"
_GIT_WRAPPER = r"""#!/bin/bash
real=@REAL_GIT@
slug=@SLUG@
all=("$@")
cd_to=
if [[ ${1-} == -C && $# -ge 2 ]]; then cd_to=$2; shift 2; fi
[[ ${1-} == clone ]] || exec "$real" "${all[@]}"
shift
url= dest= recursive=0 quiet=0 opts=1
while (( $# )); do
  a=$1
  if (( opts )); then
    case $a in
      -q|--quiet) quiet=1; shift; continue ;;
      --depth=*) shift; continue ;;
      --depth) (( $# >= 2 )) || exec "$real" "${all[@]}"; shift 2; continue ;;
      --recursive|--recurse-submodules) recursive=1; shift; continue ;;
      --) opts=0; shift; continue ;;
      -*) exec "$real" "${all[@]}" ;;
    esac
  fi
  if [[ -z $url ]]; then url=$a
  elif [[ -z $dest ]]; then dest=$a
  else exec "$real" "${all[@]}"; fi
  shift
done
trimmed=$url
while [[ $trimmed == */ ]]; do trimmed=${trimmed%/}; done
u=${trimmed,,}; u=${u%.git}
case $u in
  https://github.com/*|http://github.com/*|https://www.github.com/*|http://www.github.com/*)
    u=${u#*://}; u=${u#www.}; u=${u#github.com/} ;;
  *) exec "$real" "${all[@]}" ;;
esac
[[ $u == "$slug" ]] || exec "$real" "${all[@]}"

if [[ -n $cd_to ]]; then cd "$cd_to" || exit 128; fi
if [[ -z $dest ]]; then dest=${trimmed##*/}; dest=${dest%.git}; fi
if [[ -e $dest || -L $dest ]]; then
  if [[ -L $dest || ! -d $dest || -n $(ls -A "$dest" 2>/dev/null) ]]; then
    echo "fatal: destination path '$dest' already exists and is not an empty directory." >&2
    exit 128
  fi
fi
(( quiet )) || echo "Cloning into '$dest'..." >&2
mkdir -p -- "$dest" && cp -a /opt/unrot/repo/. "$dest/" || exit 128
if (( recursive )); then
  cd "$dest" && "$real" submodule update --init --recursive --quiet || exit 128
fi
"""


@dataclass(frozen=True)
class BlockResult:
    exit_code: int | None
    """Exit status of the block, or of the shell if the block ran `exit`.
    None if the block timed out."""

    output: str
    """Merged stdout and stderr, at most MAX_OUTPUT bytes from the end."""

    failed_line: int | None
    """1-based line of the *script* the runner was given where the first
    failing command is. For prompt-style blocks the script is not the
    README text, so map it back with select.Step.readme_line()."""

    duration: float
    timed_out: bool = False
    shell_exited: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out and not self.shell_exited


class SessionError(RuntimeError):
    """The container or shell could not be set up. A problem with unrot or
    Docker, never with the README."""


class ShellSession:
    """A container with one long-lived bash. Use as a context manager.

    After a block times out or exits the shell, the session is dead and
    further run() calls raise. That's fine: the run stops at the first
    failure anyway (design doc, section 4).
    """

    def __init__(
        self,
        image: str | None = None,
        docker: str = "docker",
        checkout: Checkout | None = None,
        start_in_repo: bool = True,
        lifetime: float = DEFAULT_LIFETIME,
    ) -> None:
        """With a checkout, the repo is copied in as a template. If
        start_in_repo, it is also copied to ~/<name> and the shell starts
        there; otherwise the shell starts in ~ and the README's own
        `git clone` creates it via the wrapper."""
        self.image = image or default_tag()
        self.home = ""
        """The image user's home directory, where the shell starts."""
        self.docker = docker
        self.checkout = checkout
        self.start_in_repo = start_in_repo
        self.lifetime = lifetime
        self.container_id: str | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._chunks: queue.Queue[bytes | None] = queue.Queue()
        self._buffer = bytearray()
        self._eof = False
        self._count = 0
        self._dead = False

    # -- lifecycle -------------------------------------------------------

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self) -> None:
        """Start the container and shell. If anything fails, the container
        is removed before the error propagates, so nothing leaks."""
        try:
            self._start()
        except BaseException:
            self.close()
            raise

    def _start(self) -> None:
        self.container_id = self._docker(
            "run", "-d", "--rm", "--label", LABEL, self.image,
            "sleep", str(int(self.lifetime)),
        ).strip()
        cid = self.container_id
        # Whoever the image runs as (ubuntu in unrot-base, maybe root or
        # someone else with --image) owns the block dir and the template.
        owner, self.home = self._docker(
            "exec", cid, "sh", "-c", 'printf "%s:%s %s" "$(id -u)" "$(id -g)" "$HOME"'
        ).split(" ", 1)
        if not self.home.startswith("/"):
            raise SessionError(f"image {self.image!r} has no usable $HOME ({self.home!r})")
        self._docker("exec", "-u", "root", cid, "sh", "-c",
                     f"mkdir -p {BLOCK_DIR} /opt/unrot && chown {owner} {BLOCK_DIR}")
        workdir = self.home
        co = self.checkout
        if co is not None:
            # `docker cp SRC/. cid:/opt/unrot/repo` creates repo/ with SRC's contents.
            self._docker("cp", f"{co.path}/.", f"{cid}:{TEMPLATE_DIR}")
            # docker cp keeps host ownership; the user must own the files so
            # that `cp -a` and later `pip install -e .` work without sudo.
            self._docker("exec", "-u", "root", cid, "chown", "-R", owner, "/opt/unrot")
            if self.start_in_repo:
                workdir = f"{self.home.rstrip('/')}/{co.name}"
                # Done here, synchronously and checked, so a failure is a
                # setup error and its time isn't charged to the first block.
                self._docker("exec", cid, "sh", "-c",
                             f'test ! -e "$1" && cp -a {TEMPLATE_DIR} "$1"', "sh", workdir)

        self._proc = subprocess.Popen(
            [self.docker, "exec", "-i", "-w", workdir, cid, "bash", "--noprofile", "--norc"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        threading.Thread(target=self._read_loop, daemon=True).start()

        # Aliases work as in a terminal; non-interactive bash turns them off.
        setup = [f"__unrot_trap={shlex.quote(_TRAP)}", "shopt -s expand_aliases"]
        if co is not None and co.slug:
            self._install_wrapper(co.slug)
            setup.append(f"export PATH={WRAPPER_DIR}:$PATH")
        # Wait for the setup to finish and check it printed nothing, so a
        # broken wrapper can't leak errors into the first block's output.
        rc, out, _, ended = self._control("\n".join(setup), timeout=60)
        if ended or rc != "0" or out.strip():
            raise SessionError(f"shell setup failed (exit {rc}): {_decode(out)[-500:]}")

    def _install_wrapper(self, slug: str) -> None:
        assert self.container_id is not None
        script = _GIT_WRAPPER.replace("@SLUG@", shlex.quote(slug))
        # The real git's path is found inside the image; an image without
        # git gets no wrapper, and the README's clone fails as it should.
        self._docker(
            "exec", "-i", "-u", "root", self.container_id, "sh", "-c",
            'real=$(command -v git) || exit 0; mkdir -p "$1" && '
            'sed "s#@REAL_GIT@#$real#" > "$1/git" && chmod 755 "$1/git"',
            "sh", WRAPPER_DIR, input=script.encode(),
        )

    def close(self) -> None:
        self._dead = True
        proc, self._proc = self._proc, None
        if proc is not None:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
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
        self._docker("exec", "-i", self.container_id, "sh", "-c", f"cat > {path}",
                     input=text.encode())

        start = time.monotonic()
        rc, out, truncated, ended = self._control(
            _RUN_BLOCK.format(path=path), timeout=timeout, status='"$__unrot_rc $__unrot_line"'
        )
        duration = time.monotonic() - start
        output = _tail(out, truncated)
        if ended:  # the block ran `exit` (or bash died)
            assert self._proc is not None
            code = self._proc.wait()
            self._dead = True
            # bash names the line when it dies on an error (`set -u`).
            m = re.search(re.escape(path.encode()) + rb": line (\d+): ", out)
            line_no = int(m.group(1)) if m else None
            return BlockResult(code, output, line_no, duration, shell_exited=True)
        if rc is None:
            self.close()
            return BlockResult(None, output, None, duration, timed_out=True)
        rc_text, _, line = rc.partition(" ")
        if not line:  # the trap never fired: nothing failed (D1)
            return BlockResult(0, output, None, duration)
        if line == "syntax":
            m = _SYNTAX_LINE.search(out)
            return BlockResult(2, output, int(m.group(1)) if m else None, duration)
        return BlockResult(int(rc_text), output, int(line), duration)

    # -- plumbing --------------------------------------------------------

    def _control(self, command: str, timeout: float, status: str = '"$?"',
                 ) -> tuple[str | None, bytes, bool, bool]:
        """Send a command, then a sentinel line carrying `status`, and wait.

        Returns (status text or None on timeout, output, output truncated?,
        shell ended?). The sentinel's nonce keeps a README that prints
        "__UNROT_" from faking the end of a block.
        """
        marker = f"__UNROT_{secrets.token_hex(8)}".encode()
        # The leading \n puts the sentinel on its own line even when the
        # output doesn't end in a newline; it is not part of the output.
        self._send(f"{command}\nprintf '\\n%s %s\\n' {marker.decode()} {status}")
        sentinel = re.compile(b"\n" + re.escape(marker) + rb" ([^\n]*)\n")

        buf = self._buffer
        deadline = time.monotonic() + timeout
        scan_from = 0
        truncated = False
        while True:
            match = sentinel.search(buf, scan_from)
            if match:
                # Read everything out of the match before touching buf: a match
                # on a bytearray reads its groups from the live buffer.
                out = bytes(buf[: match.start()])
                status_text = bytes(match.group(1)).decode(errors="replace")
                del buf[: match.end()]  # anything after belongs to the next command
                return status_text, out, truncated, False
            if self._eof:
                out = bytes(buf)
                buf.clear()
                return None, out, truncated, True
            # Only the last few bytes can still be the start of a sentinel, so
            # the next search starts there (linear, not quadratic, in output).
            scan_from = max(0, len(buf) - len(marker) - 64)
            # Keep memory bounded on noisy blocks: only the tail is reported.
            if len(buf) > 2 * MAX_OUTPUT:
                cut = len(buf) - MAX_OUTPUT
                del buf[:cut]
                scan_from = max(0, scan_from - cut)
                truncated = True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                out = bytes(buf)
                buf.clear()
                return None, out, truncated, False
            try:
                chunk = self._chunks.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                # No output for a second: make sure the shell is still there.
                if self._proc is not None and self._proc.poll() is not None:
                    self._drain()
                    self._eof = True
                continue
            if chunk is None:
                self._eof = True
            else:
                buf += chunk

    def _drain(self) -> None:
        while True:
            try:
                chunk = self._chunks.get_nowait()
            except queue.Empty:
                return
            if chunk:
                self._buffer += chunk

    def _docker(self, *args: str, input: bytes | None = None) -> str:
        r = subprocess.run([self.docker, *args], input=input, capture_output=True, check=False)
        if r.returncode != 0:
            raise SessionError(f"docker {args[0]} failed (exit {r.returncode}): "
                               f"{_decode(r.stderr).strip()[-500:]}")
        return _decode(r.stdout)

    def _send(self, line: str) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        self._proc.stdin.write(line.encode() + b"\n")
        self._proc.stdin.flush()

    def _read_loop(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        fd = proc.stdout.fileno()
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                chunk = b""
            if not chunk:
                self._chunks.put(None)
                return
            self._chunks.put(chunk)


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _tail(data: bytes, truncated: bool = False) -> str:
    if len(data) > MAX_OUTPUT:
        data = data[-MAX_OUTPUT:]
        truncated = True
    if truncated:
        # Don't start in the middle of a multi-byte UTF-8 character.
        i = 0
        while i < min(4, len(data)) and 0x80 <= data[i] < 0xC0:
            i += 1
        data = b"[... output truncated ...]\n" + data[i:]
    return _decode(data)
