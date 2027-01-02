"""Run code blocks in one persistent bash inside a fresh container.

One container per README, one `bash` process inside it for the whole run,
so `cd`, `export` and `source .venv/bin/activate` carry over between blocks
the way they do for a person typing into one terminal.

How one block runs (see docs/design.md, section 3.3):

1. Its text is written, read-only and as root, to a randomly named file in
   /tmp/unrot inside the container (a directory the README can't write).
2. The control shell gets one line that checks the file with `bash -n`,
   sets an ERR trap, `source`s it with stdin from /dev/null, restores the
   shell options, then prints a sentinel with a random nonce, the exit code
   and the failing line, on a file descriptor of its own.
3. We read the merged stdout+stderr stream until the sentinel shows up.

A block passes when it ends with exit code 0, no command in it failed under
`set -e` rules (the ERR trap), and bash printed no error about one of its
lines (command not found, bad substitution, ...). A failed `a` in the middle
of `a && b` that the block then moves on from, with no message from bash,
is not caught; in practice the next line that needs `a` fails.
"""

from __future__ import annotations

import math
import os
import re
import secrets
import shlex
import subprocess
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import IO, NamedTuple, Self, TypeVar

from unrot import causes
from unrot.answer import called_off, plain, press_enter
from unrot.apps import AppStart
from unrot.check import CONDAS, package_name
from unrot.checkout import COPY, Checkout, Copy, git_parts, in_copy, write_config
from unrot.image import IMAGE_PYTHON, check_name, default_tag
from unrot.needs import command_from, commands_in, enter_is_no
from unrot.processor import of_program
from unrot.refused import Call, Refusal, ask_command, read_refusals
from unrot.script import Scanner, statements
from unrot.shown import ShownFile
from unrot.supply import (MANAGER, environment_command, install_command, node_command, python_command,
                          shell_command)
from unrot.usage import (IMPORT_TIMEOUT, Example, Extras, Import, OldRelease, Start, apart,
                         commands_command,
                         examples_command, extras_command, import_command, installs, read_commands,
                         read_extras, read_import, read_own_versions, read_packages,
                         read_release, read_starts, release_command, start_command)

BLOCK_DIR = "/tmp/unrot"
TEMPLATE_DIR = "/opt/unrot/repo"  # clean copy of the repo under test; never modified
MAX_OUTPUT = 64 * 1024  # bytes kept per block, from the end
# What unrot's own commands in the container may print: far more than they do,
# but a README can replace `cat` with something that never ends.
MAX_ANSWER = 32 * 1024 * 1024
# Containers delete themselves after this long even if unrot is killed with
# SIGKILL and never gets to `docker rm` them. Longer than any total timeout.
DEFAULT_LIFETIME = 4 * 3600
# A dev server's output goes here, one log per block, not to the shell's
# pipe; the directory belongs to the image's user (BLOCK_DIR is root's).
BG_DIR = "/tmp/unrot-bg"
# What one container may use, so a runaway README can't take the machine
# down. Far above what installing and trying a package takes.
DEFAULT_MEMORY = "8g"
DEFAULT_PIDS = 4096
SERVER_WAIT = 300.0  # seconds a server gets to start listening; `npm run dev` may install first (3.3)
DETACHED_WAIT = 60.0  # the same for one that the README starts with `&`: what an app takes to load
_BUILT_IN = ("", "bin/", "build/", "dist/", "out/", "target/release/", "target/debug/")  # by go, make, cargo
_LINKS = ".unrot/bin"  # in the home folder: links to what is in one of those, see reach()
_VENV = ".unrot/venv"  # in the home folder: see make_venv()
_GO_WAIT = 120  # seconds to download what a Go program of the README imports
SETTLE = 10.0  # seconds a guessed one must stay up: `./start.sh` may start a second one that fails
_LISTENS_FIRST = re.compile(r"\bgunicorn\b")  # and loads the app only then: it must stay up as long
# A command that keeps the terminal, says nothing for HOLDS seconds and has the
# same new port open all that time, which answers HTTP, is a server the plan didn't see.
HOLDS = 30.0
DRAWS = 60.0  # the same for a game or an animation, which draws where nobody sees it
_POLL = 10.0
# How a full-screen program gets the terminal to itself, and how it gives it back.
_SCREEN_ON, _SCREEN_OFF = b"\x1b[?1049h", b"\x1b[?1049l"
_MOVES_CURSOR = re.compile(rb"\x1b\[[\d;]*[A-Hdf]|\x08")  # to a place on the screen, to draw there
LOOK_AGAIN = 30.0  # seconds between looks at whether a block past its limit still installs something
_MAX_NEEDS = 50  # paths of one block that enter_clone() looks for
_SERVER_LOG_LINES = 20
_RUN_GRACE = 10.0  # seconds an interrupted `docker run -d` gets to name its container
# Put in front of a server's command, on the same line: note the ports
# already listening and the processes already there.
_BEFORE_SERVER = (
    r"{ __unrot_before=$(\builtin command cat /proc/net/tcp /proc/net/tcp6; \builtin echo /proc/[0-9]*) || "
    rf"\builtin :; \builtin command mkdir -p {BG_DIR}; "
    r"\builtin export -n __unrot_before; } 2>/dev/null; "
)
# The file that `nohup app > app.log 2>&1 &` writes to, by a name that needs no shell to read.
_WRITES_TO = re.compile(r"(?<![\d&>])1?(?:&>|>)>?\s*([\w./-]+)(?=[\s&]|$)")
_NAMES_PORT = re.compile(r"(?i)\bport\b\W{0,3}\d{2,5}\b|:\d{2,5}\b|', \d{2,5}\)")
ANSWER_TIME = 300.0  # seconds a command gets that is answered with Enter
_IN_A_TERMINAL = (  # its size, as `script` has none to pass on
    '. "$1" || exit; export TERM="${TERM:-xterm-256color}"; '
    # `script` makes this shell the leader of a session, by which _STOP_SESSION finds the rest.
    # -e: as in a block, a command that fails ends it.
    """exec script -qefc "stty cols 120 rows 40; echo \\$\\$ >'$1.pid'; bash -e '$1.cmd'" /dev/null""")
# The container's first process, for $1 seconds. It collects the processes whose parent has gone, as
# on any machine: `while kill -0 $pid; do sleep 1; done` would never end if they stayed as zombies.
# Not `docker run --init`: with podman that needs a program that may not be there, and a README's
# `killall sleep` would end the container.
_FIRST_PROCESS = """
trap '' HUP INT TERM
end=$(($(date +%s) + $1))
while left=$((end - $(date +%s))); [ "$left" -gt 0 ]; do sleep "$left"; done
"""
_STOP_SESSION = r"""
read -r sid <"$1" && [ "$sid" -gt 1 ] || exit 0
for s in /proc/[0-9]*/stat; do
  { read -r line <"$s"; } 2>/dev/null || continue
  pid=${line%% *}; line=${line##*) }
  set -- $line  # state, parent, group, session
  [ "$4" != "$sid" ] || kill -KILL "$pid" 2>/dev/null
done
:
"""
_CHANGES_SHELL = re.compile(
    r"(?m)(?:^|[;&|(])[^\S\n]*(?:builtin\s+)?(?:cd|pushd|popd|source|\.|export|alias|unset|eval)\s"
    r"|\A\s*\w+=[\"']?(?:\$\(|`)")  # x=$(ask)
# Variables that every bash has.
_OF_BASH = re.compile(r"BASH\w*|E?UID|HOSTNAME|HOSTTYPE|MACHTYPE|OSTYPE|PPID|RANDOM|SECONDS|SHELL|TERM")
# An alias that only adds color, as Ubuntu's ~/.bashrc has for `ls` and `grep`.
_COLORED = re.compile(r"^alias (\S+)='\1 --color=auto'$", re.MULTILINE)
_FINDS = "import sys, importlib.util as u; sys.exit(u.find_spec(sys.argv[1]) is None)"
# Both addresses: some servers listen on only one of them. Then over TLS, with any certificate.
_ASK_HTTP = (
    "for a in 127.0.0.1 ::1; do ("
    "  exec 3<>/dev/tcp/$a/$1 && printf 'GET / HTTP/1.0\\r\\nHost: localhost\\r\\n\\r\\n' >&3 &&"
    "  timeout 5 head -c 5 <&3) 2>/dev/null; done | grep -a HTTP/ && exit; "
    "code=$(curl -qks --noproxy '*' --max-time 5 -o /dev/null -w '%{http_code}' \"https://localhost:$1/\"); "
    "[ \"${code:-000}\" = 000 ] || echo HTTP/")
# The Python processes that have loaded SDL, which pygame and most small games draw with. Without
# a screen it doesn't fail, as other toolkits do, but goes on with one of its own.
_HAS_SDL = r"""
[ -z "$DISPLAY$WAYLAND_DISPLAY" ] || exit 0
for m in $(grep -lsE '/libSDL[23]?-[^/]*\.so' /proc/[0-9]*/maps); do
  p=${m%/maps}; exe=$(readlink "$p/exe")
  case ${exe##*/} in python*) grep -qsE '/libav(codec|format)[-.]' "$m" || echo "${p#/proc/}" ;; esac
done
"""
# The shell $1 and the programs it runs, except for these: what earlier blocks left running.
_PAUSE = r"""
old=$1; shift
kill -STOP "$old" || exit
for c in $(cat "/proc/$old/task/$old/children" 2>/dev/null); do
  case " $* " in *" $c "*) ;; *) kill -STOP "$c" 2>/dev/null ;; esac
done
:
"""
# The environment is what _note_the_last wrote down. Without that, the running
# command's, as the shell's own file has only what it started with. In a loop there
# may be none, or one that is still a copy of the shell: then it is what
# _note_each wrote down before the loop. The shell's variables that aren't
# exported are lost.
_SAME_PLACE = r"""
cd "/proc/$1/cwd" && cd -- "$(pwd -P)" || exit 1
go_on_with() {
  exec env -i "$BASH" --noprofile --norc -c '. "$1"; exec "$BASH" --noprofile --norc' bash "$1"
}
[[ ! -s $2 ]] || go_on_with "$2"
child=/proc/$1 newest=0  # itself, if the README said `exec`
for s in /proc/[0-9]*/stat; do
  { read -r line <"$s"; } 2>/dev/null || continue
  line=${line##*) }
  [[ $line != Z* ]] || continue  # it has just ended, and nobody may read its environment
  line=${line#* }
  [[ ${line%% *} == "$1" ]] || continue
  pid=${s//[!0-9]/}
  (( pid < newest )) || child=/proc/$pid newest=$pid
done
mapfile -d '' -t own <"/proc/$1/environ"
mapfile -d '' -t vars <"$child/environ"
(( ${#vars[@]} )) || vars=("${own[@]}")  # that one has just ended
[[ ${vars[*]} != "${own[*]}" || ! -s ${2%last}loop ]] || go_on_with "${2%last}loop"
exec env -i "${vars[@]}" bash --noprofile --norc
"""
# Only a 401 makes git say this, not GitHub's rate limit (403, 429) or a bad day (5xx).
_WANTS_LOGIN = re.compile(r"^fatal: could not read Username for 'https://github\.com'", re.MULTILINE)
# The newest version on PyPI, then a line for each extra and for each package it needs.
_ASK_PYPI = """import json, sys, urllib.request
with urllib.request.urlopen(f"https://pypi.org/pypi/{sys.argv[1]}/json", timeout=20) as answer:
    info = json.load(answer)["info"]
print("version", info["version"])
for extra in info.get("provides_extra") or []:
    print("extra", extra)
for need in info.get("requires_dist") or []:
    print("needs", " ".join(need.split()))
"""
# What PyPI has for a requirement: a file for this machine ("here"), only ones for others
# ("elsewhere"), neither (""), or no answer to give ("down"). Any other trouble pip prints itself.
_ASK_INDEX = """import json, platform, sys, urllib.error, urllib.request
from pip._vendor.packaging import tags, utils
from pip._vendor.packaging.requirements import Requirement
need = Requirement(sys.argv[1])
page = urllib.request.Request(f"https://pypi.org/simple/{utils.canonicalize_name(need.name)}/",
                              headers={"Accept": "application/vnd.pypi.simple.v1+json"})
try:
    with urllib.request.urlopen(page, timeout=10) as answer:
        files = json.load(answer)["files"]
except urllib.error.HTTPError as e:
    sys.exit(print("down" if e.code in (403, 429) or e.code >= 500 else ""))
except OSError as e:
    sys.exit(print("down" if isinstance(getattr(e, "reason", e), TimeoutError) else ""))
here, runs, ours, others = platform.machine(), set(tags.sys_tags()), False, False
for file in files:
    name = file["filename"]
    try:
        if name.endswith(".whl"):
            _, version, _, made_for = utils.parse_wheel_filename(name)
        else:
            (_, version), made_for = utils.parse_sdist_filename(name), runs
    except ValueError:
        continue
    if file.get("yanked") or not need.specifier.contains(version, prereleases=True):
        continue
    if any(t.platform == "any" or "linux" in t.platform and t.platform.endswith(here) for t in made_for):
        wants = Requirement("x" + (file.get("requires-python") or "")).specifier
        if made_for & runs and wants.contains(platform.python_version()):
            sys.exit(print("here"))
        ours = True  # for another Python, such as an old release: a later file may do
    others = True
print("elsewhere", platform.system(), here) if others and not ours else None
"""
# Not a 404: a release that Ubuntu doesn't have (any more) is the README's mistake.
_NOT_FETCHED = re.compile(r"^Err:\d+ https?://(?:[\w-]+\.)*(?:archive|security|ports)\.ubuntu\.com/"
                          r".*\n(?!  404 )", re.MULTILINE)
_ASK_TIME = 15  # seconds for PyPI or Ubuntu's servers to say how they are; no step asks both
# With a version that was installed, and for which Python: the newest one and its `requires-python`,
# if it is newer and excludes that Python. pip's own rules, so that `!=3.12` allows 3.12.3.
_ASK_NEWER = """import json, sys, urllib.request
from pip._vendor.packaging.specifiers import SpecifierSet
from pip._vendor.packaging.version import Version
name, version, python = sys.argv[1:]
with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/json", timeout=20) as answer:
    told = json.load(answer)
info = told["info"]
requires = " ".join((info["requires_python"] or "").split())
if (version in told["releases"] and Version(info["version"]) > Version(version) and len(requires) <= 200
        and not SpecifierSet(requires).contains(python, prereleases=True)):
    print("newer", info["version"], requires, sep="\\t")
"""
# Prints "gone npm:x" for each name on the command line that a registry gives a clear 404 for, twice, while
# it has a package that is surely there. Nothing else is a no: not a proxy, a limit or a dead network. And
# "has pypi+:x a b" with the extras of the newest release, if PyPI knows them: of an old one they are only in
# what it needs. Asks nothing if the image or a step has set another index, which may have more.
_ASK_REGISTRIES = """import json, os, re, sys, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
settings = " ".join(os.environ)
for name in ("/etc/pip.conf", "~/.pip/pip.conf", "~/.config/pip/pip.conf", "~/.npmrc", "/etc/uv/uv.toml",
             "~/.config/uv/uv.toml"):
    try:
        with open(os.path.expanduser(name), errors="replace") as file:
            settings += file.read()
    except OSError:
        pass
if re.search("index.?url|default_index|uv_index|\\\\[index|registry", settings, re.IGNORECASE):
    sys.exit()
def extras(info):
    told, needs = info.get("provides_extra"), info.get("requires_dist")
    if told is None and needs is not None:
        return sorted({name for need in needs for name in re.findall("extra *== *.([a-zA-Z0-9._-]+)", need)})
    return told
def ask(what):
    index, _, name = what.partition(":")
    more = index == "pypi+"
    url = ("https://registry.npmjs.org/" + urllib.parse.quote(name, safe="@") if index == "npm" else
           f"https://pypi.org/pypi/{name}/json" if more else f"https://pypi.org/simple/{name}/")
    page = urllib.request.Request(url, method="GET" if more else "HEAD")
    try:
        with urllib.request.urlopen(page, timeout=8) as answer:
            return 200, extras(json.load(answer)["info"]) if more else []
    except urllib.error.HTTPError as e:
        return e.code, []
    except (OSError, ValueError):
        return 0, []
with ThreadPoolExecutor(8) as pool:
    said = dict(zip(sys.argv[1:], pool.map(ask, sys.argv[1:])))
up = {}
for what, (code, its_extras) in said.items():
    index = what[:4].rstrip(":")
    if code == 404:
        if index not in up:
            up[index] = ask({"npm": "npm:npm", "pypi": "pypi:pip"}[index])[0] == 200
        if up[index] and ask(what)[0] == 404:
            print("gone", what)
    elif code == 200 and what.startswith("pypi+") and its_extras is not None:
        print("has", what, *its_extras)
"""
_REGISTRY_TIME = 20  # seconds, for all of them
_PUBLIC = "https://github.com/git/git"
# Where a cloud machine gives its credentials to any program that asks: AWS, Google
# Cloud, Azure and others at 169.254.169.254, the first two over IPv6 as well.
# "unreachable": a program that asks is told at once, and doesn't wait.
_CLOSE_METADATA = r"""
command -v ip >/dev/null || { echo no-ip; exit 0; }
! grep -qE '(^|[^0-9.])169\.254\.|fd20:ce::254' /etc/resolv.conf || { echo dns; exit 0; }
ip route add unreachable 169.254.0.0/16 || exit
for a in fd00:ec2::254 fd20:ce::254; do ip -6 route add unreachable "$a" 2>/dev/null; done
:
"""
_STAYS_OPEN = {
    "no-ip": "unrot can't block that address, as the image has no `ip` command; to change that, "
             "install iproute2 in the image",
    "dns": "the container's DNS server has such an address too, so unrot didn't block them",
    "host": "the container shares this machine's network, so unrot didn't change it",
}
LABEL = "dev.unrot.session"  # `docker ps --filter label=dev.unrot.session` finds strays
# The control shell keeps its own copy of the output pipe here, so a block's
# `exec >/dev/null` can't swallow the sentinel. Far from the fds READMEs use
# for locks (9 is the classic flock example).
OUT_FD = 87
# Raw output kept in memory while a block runs; only the tail is reported.
_BUFFER_LIMIT = 4 * MAX_OUTPUT

# Runs when a command fails under set -e rules (so `cmd || true`, `if cmd`,
# `! cmd` and all but the last command of `a && b` don't count), in the
# control shell only: subshells and $(...) behave as bash would without it.
#  - In a block file: record the first failing line of the *current* block
#    and return, which stops the `source` early; a new user stops reading at
#    the first error too. A function defined in an earlier block returns to
#    its call site here, and that line is recorded.
#  - In a script the README sources, under its own `set -e`: return from it,
#    so the failure lands on the block's `source` line instead of killing
#    the session. `set +e` (needed, or bash exits anyway) would leave the
#    rest of that script without `set -e`, so __unrot_e remembers it was on
#    and later failures there return the same way, until the block ends.
#  - On the control line (the block's `source` returned non-zero): turn off
#    a `set -e` the block left on, or bash would end the whole session.
# The block's options are restored right after it. The logic lives in a
# read-only function, so `set -v` echoes only the short trap line, and the
# trap returns (stopping the block or the sourced script) when the function
# says so, with the failing command's status. Plumbing uses \builtin, so a
# README's aliases can't replace it (a README function named `builtin` is
# removed first), hides itself from `set -x`, and keeps its variables out of
# the environment under `set -a`. Inside the function, BASH_SOURCE[1] and
# BASH_LINENO[0] are the file and line the trap fired on.
_ON_ERROR = (
    "__unrot_on_error() { "
    # Not "${PIPESTATUS[*]}": a README's IFS would join it.
    r'__unrot_rc=$? __unrot_p="${PIPESTATUS[0]-} ${PIPESTATUS[1]-}"; '
    # `kill $PID; wait $PID`: that is how it ended, as asked. See _WAITED.
    r"\unset -f builtin; [[ -o errexit || $__unrot_rc != @(129|130|143) || $BASH_COMMAND != wait\ * ]] || "
    r"{ __unrot_quiet; \builtin return 0; }; "
    r"__unrot_x=${-//[^xv]/}; \builtin set +xv; "
    "if (( BASH_SUBSHELL == 0 )); then "
    "  case ${BASH_SOURCE[1]-} in "
    f"    {BLOCK_DIR}/*) "
    '      [[ -n $__unrot_line || ${BASH_SOURCE[1]} != "$__unrot_block" ]] || '
    "        { __unrot_line=${BASH_LINENO[0]} __unrot_pipe=$__unrot_p; }; "
    # A README function from an earlier block, called from a script the
    # README sources under `set -e`: remember the -e, as below.
    r"      [[ ! -o errexit ]] || __unrot_e=1; "
    r"      \builtin set +e; __unrot_quiet; \builtin return $__unrot_rc ;; "
    r'    "") \builtin set +e ;; '
    # -o, not $-: a README's `shopt -s nocasematch` would match set -E's "E".
    r"    *) if [[ -o errexit || -n $__unrot_e ]]; then "
    r"         __unrot_e=1; \builtin set +e; __unrot_quiet; \builtin return $__unrot_rc; fi ;; "
    "  esac; "
    "fi; "
    "__unrot_quiet; "
    r"[[ -z $__unrot_x ]] || \builtin set -$__unrot_x; "
    r"\builtin return 0; "
    "}; "
    r"__unrot_quiet() { \builtin export -n __unrot_rc __unrot_p __unrot_pipe "
    "__unrot_x __unrot_line __unrot_e 2>/dev/null; }; "
    "readonly -f __unrot_on_error __unrot_quiet"
)
_TRAP = r"{ __unrot_on_error; } 2>/dev/null || \builtin return"


# Debian's and Ubuntu's ~/.bashrc does nothing in a shell that isn't interactive, and unrot's isn't,
# though it stands for one that is. Only that shell gets past these lines, and only if they are
# exactly the usual ones: a script that sources the file still gets nothing, as at the reader's. Nor
# with `set -u`, where a variable that the file doesn't expect to be missing would end the shell.
_OPEN_BASHRC = r"""(
f=~/.bashrc; [[ -f $f && -w $f ]] || exit 0
swap() { [[ $text != *"$1"* ]] || text=${text%%"$1"*}$2${text#*"$1"}; }
old=$(cat "$f"; echo .); old=${old%.}; text=$old
swap $'\ncase $- in\n    *i*) ;;\n      *) return;;\nesac\n' \
  $'\ncase $-${__unrot_terminal-} in\n    *u*,i) return;;\n    *i*) ;;\n      *) return;;\nesac\n'
swap $'\n[ -z "$PS1" ] && return\n' $'\n[ -z "$PS1${__unrot_terminal-}" ] && return\n'  # root's on Ubuntu
[[ $text == "$old" ]] || printf %s "$text" >"$f"
) 2>/dev/null || :"""


# The startup files that bash reads in a new terminal, or after a login, and that an earlier block
# wrote: they are newer than the first block's file, $1, and older than this step's first, $2, if that
# has run. Prints them if a new shell ends reading them, and, if there is a $3, has that command then
# and not before.
_NEW_IN_TERMINAL = r"""
__unrot_files=()
for f in .bashrc .bash_profile .bash_login .profile; do
  [[ -r ~/$f ]] || continue
  [[ ! ~/$f -nt $1 || -n $2 && ! ~/$f -ot $2 ]] || __unrot_files+=("$f")
  [[ $f == .bashrc ]] || break  # of the others, bash reads the first
done
! type -- "$3" >/dev/null 2>&1 || exit 0
__unrot_terminal=,i
for __unrot_f in "${__unrot_files[@]}"; do \builtin source ~/"$__unrot_f"; done </dev/null >/dev/null 2>&1
[[ -n $3 ]] && ! \builtin type -- "$3" >/dev/null 2>&1 || \builtin printf '%s\n' "${__unrot_files[@]}"
"""
_STARTUP = (".bashrc", ".bash_profile", ".bash_login", ".profile")
_ENVIRONMENTS = ("VIRTUAL_ENV", "CONDA_PREFIX")


# One block, as sent to the control shell. The block's file is first checked
# with `bash -n` (with extglob, which a block may turn on before using it),
# so a syntax error fails clearly and nothing in the block runs.
# `set` options (`set -e`, `-x`, `-u`, ...), extdebug, BASH_XTRACEFD and
# DEBUG/RETURN traps last only for the block that sets them: a `set -e` left
# on would kill the session at the next failing command, which no README
# means to do. cd, variables, functions, aliases, an activated venv and other
# `shopt` options (extglob, nullglob, ...) carry over, as in one terminal.
# No pipefail: a new user's terminal doesn't have it either. {options} is for
# the one exception, a block that only pipes a download into a shell.
# Job control is on, as in a terminal (-m): each command gets a process group of its own. So a script that
# ends its group (`trap "kill 0" EXIT`) doesn't end this shell, `fg` and `kill -INT $!` work, and a server
# can be stopped with all its children. What bash then says of a stopped job is taken out (_without_notices).
# There is no prompt, but what the README has bash run before each one (PROMPT_COMMAND) runs before each
# block: direnv sets there what the folder's .envrc says. A DEBUG trap of its own would see unrot's commands.
# If the command in front ends by SIGINT, as a Python program does that sends it to itself, bash drops all
# that it has begun: the rest of the block, and of unrot's own line. So what is put back is on a second line.
# Without a trap for INT (_setup_shell) bash would end.
# bash remembers where it found each program, as every terminal does until the
# next one is opened. `hash -r` makes it look again, so that a program which a
# block installs is used from the next block on, also if an earlier one of
# the same name further down the PATH has run: a download that can't start
# here, say, and then the README's way to build it.
# The saved options are re-run with \builtin in front of each line, so a
# README's `set` or `shopt` function can't intercept the restore.
_RUN_BLOCK = (
    r"\builtin unset -f builtin 2>/dev/null; "
    "__unrot_line= __unrot_e= __unrot_pipe= __unrot_rc=interrupted; __unrot_block={path}; "
    r"__unrot_opts=$(\builtin set +o; \builtin shopt -p extdebug); "
    r"__unrot_opts=\\builtin\ ${{__unrot_opts//$'\n'/$'\n'\\builtin }}; "
    r'if __unrot_syntax=$("$__unrot_bash" -O extglob -n {path} 2>&1); then '
    r'  if [[ -n ${{PROMPT_COMMAND[*]-}} ]]; then {{ for __unrot_x in "${{PROMPT_COMMAND[@]}}"; do '
    r'\builtin eval "$__unrot_x"; done; \builtin trap - DEBUG; }} </dev/null >/dev/null 2>&1; fi; '
    r'  \builtin hash -r 2>/dev/null; \builtin set -Em {options}; \builtin trap -- "$__unrot_trap" ERR; '
    rf"  \builtin source {{path}} </dev/null >&{OUT_FD} 2>&1; "
    r"  {{ __unrot_rc=$?; \unset -f builtin; \builtin set +xv; }} 2>/dev/null; "
    "else "
    rf"""  __unrot_rc=2; __unrot_line=syntax; \builtin printf '%s\n' "$__unrot_syntax" >&{OUT_FD}; """
    "fi\n"
    r"{{ \unset -f builtin; \builtin set +xv; }} 2>/dev/null; "
    r'\builtin trap - ERR DEBUG RETURN; \builtin unset BASH_XTRACEFD; \builtin eval "$__unrot_opts"; '
    r"\builtin export -n __unrot_rc __unrot_x __unrot_line __unrot_e __unrot_pipe __unrot_block __unrot_opts "
    "__unrot_syntax"
)


# Installed as an executable at WRAPPER_DIR/git, first on PATH, when the repo
# has a GitHub slug. A `git clone` of this same repo over https/http becomes
# a copy of TEMPLATE_DIR, so the README is tested at the pinned commit. So does
# one of the same project under another owner (Checkout.also, checkout.COPY).
# Anything else (other repos or branches, unknown flags, extra arguments) runs the
# real git. Being a file rather than a shell function, it also covers clones
# from scripts, `sh -c`, `make` and `git -C dir clone`; `sudo git clone`
# still gets the real git because sudo resets PATH.
# A `git pull` in that copy gets nothing: the reader has just cloned, and what
# GitHub has by now would replace the commit, or the changes, under test.
# Never intercepted: SSH URLs (a new user has no SSH key on GitHub, so that
# clone really fails for them), git:// (GitHub shut it down in 2022) and
# schemeless github.com/o/r (real git treats it as a local path).
# The URL forms it accepts are kept in sync with checkout.github_slug.
WRAPPER_DIR = "/opt/unrot/bin"
# The installer writes "#!/bin/bash", then real=<path of the real git>,
# quoted with printf %q, then this.
_GIT_WRAPPER = r"""slug=@SLUG@ also=@ALSO@
all=("$@")
cd_to=()
# git's own options before the subcommand: -C dir (repeatable), -c k=v,
# as separate words (git rejects -Cdir and -ck=v here), and pager flags.
while (( $# )); do
  case $1 in
    -C) (( $# >= 2 )) || exec "$real" "${all[@]}"; cd_to+=("$2"); shift 2 ;;
    -c) (( $# >= 2 )) || exec "$real" "${all[@]}"; shift 2 ;;
    --no-pager|--paginate|-p|-P|--no-replace-objects) shift ;;
    *) break ;;
  esac
done
# A partial-clone filter git accepts; anything else is real git's to judge.
has() { "$real" show-ref -- "$1" || "$real" rev-parse -q --verify "$1^{commit}"; } >/dev/null 2>&1
filter_ok() { [[ $1 =~ ^(blob:none|blob:limit=[0-9]+[kKmMgG]?|tree:[0-9]+)$ ]]; }
# `pip install git+https://.../demo@v1.0` clones into a folder of its own, asks there with `show-ref` for
# v1.0, and goes to it. What pip has got from GitHub has all tags and branches, and no changes of the user's.
# Wherever TMPDIR says: `~/tmp/`, or a link. An own folder of the reader's has no such name.
if [[ $PWD/ =~ /pip-(req-build|install|wheel|download)-[a-z0-9_]{8}/ && \
      ${1-} == @(show-ref|checkout) && \
      $("$real" config --get-all remote.origin.url) == \
      $("$real" --git-dir=/opt/unrot/repo/.git config --get-all remote.origin.url) ]]; then
  if [[ $1 == checkout ]]; then
    "$real" reset -q --hard && "$real" clean -ffdq
  elif ! has "${@: -1}"; then
    whole=()
    [[ $("$real" rev-parse --is-shallow-repository) != true ]] || whole=(--unshallow)
    # Also for a copy that git was told to fetch one branch for only.
    "$real" config --replace-all remote.origin.fetch '+refs/heads/*:refs/remotes/origin/*'
    "$real" fetch -q --tags --filter=blob:none "${whole[@]}" origin </dev/null >/dev/null 2>&1
    # A fork often lacks the original's tags, and the README names the original.
    [[ -z $also ]] || has "${@: -1}" ||
      "$real" fetch -q --tags "https://github.com/$also" '+refs/heads/*:refs/remotes/origin/*' \
        </dev/null >/dev/null 2>&1
  fi
fi
# Whether `git pull` with these arguments, but for its options, has nothing to get for a reader.
up_to_date() {
  local d base branch changed copy=(--git-dir=/opt/unrot/repo/.git)
  unset CDPATH
  for d in "${cd_to[@]}"; do cd -- "$d" || return 1; done
  # In the copy, or a clone of it: with that commit, and commits of the reader's own at most.
  base=$("$real" "${copy[@]}" rev-parse -q --verify 'HEAD^{commit}') || return 1
  "$real" merge-base --is-ancestor "$base" HEAD || return 1
  [[ $("$real" config --get-all remote.origin.url) == \
     $("$real" "${copy[@]}" config --get-all remote.origin.url) ]] || return 1
  # `git pull --rebase` first refuses files that have changed: not for the user's own changes, if
  # those are all.
  changed=(diff HEAD --binary --no-ext-diff --no-textconv)
  (( !rebase )) || "$real" "${changed[@]}" --quiet ||
    [[ $("$real" "${changed[@]}" | "$real" hash-object --stdin) == \
       $("$real" -C /opt/unrot/repo "${changed[@]}" | "$real" hash-object --stdin) ]] || return 1
  branch=$("$real" "${copy[@]}" symbolic-ref -q HEAD)
  case $# in
    0|1) [[ ${1-origin} == origin && $("$real" symbolic-ref -q HEAD) == "$branch" ]] ;;
    2) [[ $1 == origin && refs/heads/$2 == "$branch" ]] ;;
    *) return 1 ;;
  esac
}
if [[ ${1-} == pull ]]; then
  shift
  from=() quiet=0 every=0 rebase=0
  for a in "$@"; do
    case $a in
      -q|--quiet) quiet=1 ;;
      -v|--verbose|--progress|--no-progress|--ff|--no-ff|--ff-only|--no-autostash|\
      -p|--prune|-t|--tags|--no-tags|--stat|-n|--no-stat|--edit|--no-edit|\
      --recurse-submodules) ;;
      -r|--rebase|--rebase=true|--rebase=merges|--rebase=interactive) rebase=1 ;;
      --no-rebase|--rebase=false|--autostash) rebase=0 ;;
      --all) every=1 ;;
      -*) exec "$real" "${all[@]}" ;;
      *) from+=("$a") ;;
    esac
  done
  (( !every || !${#from[@]} )) && (up_to_date "${from[@]}") 2>/dev/null || exec "$real" "${all[@]}"
  (( quiet )) || echo "Already up to date."
  exit 0
fi
[[ ${1-} == clone ]] || exec "$real" "${all[@]}"
shift
only=()  # the submodules asked for; none: all
url= dest= branch= have_url=0 have_dest=0 recursive=0 quiet=0 opts=1
while (( $# )); do
  a=$1
  if (( opts )); then
    case $a in
      -q|--quiet) quiet=1; shift; continue ;;
      # -qv, -vq, -qq; anything else bundled in (-qvfoo) is real git's to judge.
      -[qv]?*) [[ $a =~ ^-[qv]+$ ]] || exec "$real" "${all[@]}"; [[ $a != *q* ]] || quiet=1
        shift; continue ;;
      # Options that don't change which commit or files end up on disk.
      -v|--verbose|--progress|--no-progress|--single-branch|--no-single-branch|--no-tags|\
      --shallow-submodules|--no-shallow-submodules|--also-filter-submodules)
        shift; continue ;;
      --filter=*) filter_ok "${a#--filter=}" || exec "$real" "${all[@]}"; shift; continue ;;
      --filter) filter_ok "${2-}" || exec "$real" "${all[@]}"; shift 2; continue ;;
      -c|--config) (( $# >= 2 )) || exec "$real" "${all[@]}"; shift 2; continue ;;
      -c?*|--config=*) shift; continue ;;
      -j|--jobs) [[ ${2-} =~ ^[0-9]+$ ]] || exec "$real" "${all[@]}"; shift 2; continue ;;
      -j*|--jobs=*) [[ ${a#-j} =~ ^[0-9]+$ || ${a#--jobs=} =~ ^[0-9]+$ ]] || exec "$real" "${all[@]}"
        shift; continue ;;
      --depth=*) [[ ${a#--depth=} =~ ^[1-9][0-9]*$ ]] || exec "$real" "${all[@]}"; shift; continue ;;
      --depth) [[ ${2-} =~ ^[1-9][0-9]*$ ]] || exec "$real" "${all[@]}"; shift 2; continue ;;
      -b|--branch) [[ ${2-} ]] || exec "$real" "${all[@]}"; branch=$2; shift 2; continue ;;
      -b?*) branch=${a#-b}; shift; continue ;;
      --branch=?*) branch=${a#--branch=}; shift; continue ;;
      --recursive|--recurse-submodules) recursive=1; shift; continue ;;
      --recurse-submodules=*) recursive=1; only+=("${a#*=}"); shift; continue ;;
      --) opts=0; shift; continue ;;
      -*) exec "$real" "${all[@]}" ;;
    esac
  fi
  if (( !have_url )); then url=$a; have_url=1
  elif (( !have_dest )); then dest=$a; have_dest=1
  else exec "$real" "${all[@]}"; fi
  shift
done
(( have_url )) || exec "$real" "${all[@]}"
trimmed=$url
while [[ $trimmed == */ ]]; do trimmed=${trimmed%/}; done
u=${trimmed,,}; u=${u%.git}
case $u in
  https://*/*|http://*/*) u=${u#*://} ;;
  *) exec "$real" "${all[@]}" ;;
esac
# The same host forms as checkout.github_slug: user@, www., :443.
host=${u%%/*}; u=${u#*/}
host=${host##*@}; host=${host%:443}; host=${host#www.}
[[ $host == github.com ]] || exec "$real" "${all[@]}"
[[ $u == "$slug" || $u == "$also" || $u == @COPY@/* ]] || exec "$real" "${all[@]}"
# `-b main` is the copy if that is the branch that it stands for. But not if GitHub has none of that
# name: then the project has renamed it since.
if [[ $branch ]]; then
  [[ $("$real" --git-dir=/opt/unrot/repo/.git symbolic-ref -q HEAD) == "refs/heads/$branch" ]] ||
    exec "$real" "${all[@]}"
  heads=$("$real" ls-remote --heads -- "$url" </dev/null 2>/dev/null)
  [[ -z $heads || $heads$'\n' == *$'\trefs/heads/'"$branch"$'\n'* ]] || exec "$real" "${all[@]}"
fi

if (( !have_dest )); then
  dest=${trimmed##*/}
  dest=${dest%.git}  # as real git: only a lowercase ".git" (Demo.GIT stays Demo.GIT)
fi
# Before the cd: real git gets the original arguments and does its own -C.
[[ -n $dest ]] || exec "$real" "${all[@]}"
unset CDPATH
for d in "${cd_to[@]}"; do cd -- "$d" || exit 128; done
if [[ -e $dest || -L $dest ]]; then
  # Like real git: an empty directory (or a link to one) is fine, anything
  # else, a dangling link included, is not.
  if [[ ! -d $dest || -n $(ls -A -- "$dest/" 2>/dev/null) ]]; then
    echo "fatal: destination path '$dest' already exists and is not an empty directory." >&2
    exit 128
  fi
fi
(( quiet )) || echo "Cloning into '$dest'..." >&2
mkdir -p -- "$dest" && cp -a -- /opt/unrot/repo/. "$dest/" || exit 128
if (( recursive )); then
  cd -- "$dest" && "$real" submodule update --init --recursive --quiet -- "${only[@]}" || exit 128
fi
"""

# Run as root in the container on the copy of the repo, to make it what a reader has
# who has just cloned. Out go the user's own hooks (git-lfs, pre-commit), other remotes than
# `origin`, what is stashed, worktrees, which keep a branch to themselves, and a rebase or a merge
# that isn't done. So do the user's settings for this repo: a program that filters the files (nbstripout),
# or a key to sign with, which isn't here. What git itself writes into a new clone's config stays, and how
# line ends are kept, or files would look changed.
# An `origin` over SSH, for which nobody here has a key, gets the address in $2, which is the reader's. Not if
# that needs a login: then the key is what the user must hear of.
# And a new clone is on the default branch, which the copy stands for: the branch gets
# its name here, or `git switch main` would leave the copy for a `main` that may be months
# old, or stop at changes that no reader has. No file changes, nor what is staged. If git doesn't know
# which branch that is, as after actions/checkout, the copy stays on its own.
_AS_NEW_CLONE = r"""
command -v git >/dev/null 2>&1 && cd "$1" && [ -d .git ] && [ ! -L .git ] || exit 0
g() { git --git-dir=.git -c core.hooksPath=/dev/null "$@" 2>/dev/null; }
rm -rf .git/hooks .git/worktrees .git/rebase-merge .git/rebase-apply .git/sequencer .git/MERGE_HEAD \
  .git/MERGE_MODE .git/MERGE_MSG .git/CHERRY_PICK_HEAD .git/REVERT_HEAD
mkdir .git/hooks  # for a step such as `cp hooks/* .git/hooks/`
cp /usr/share/git-core/templates/hooks/*.sample .git/hooks/ 2>/dev/null  # as in every new clone
for its in --local --worktree; do
  g config "$its" --name-only --list | sort -u | grep -vE '^(remote|branch|submodule|extensions)\.|^core\.('\
'repositoryformatversion|filemode|bare|logallrefupdates|symlinks|ignorecase|precomposeunicode|sparsecheckout.*|'\
'autocrlf|eol|safecrlf)$' | while IFS= read -r key; do g config "$its" --unset-all "$key"; done
done
rm -f .git/info/attributes
case $(g config remote.origin.url) in
  ''|http://*|https://*) ;;
  *) if [ -n "$2" ] && timeout 20 git ls-remote "$2" HEAD </dev/null >/dev/null 2>&1; then
       g config --replace-all remote.origin.url "$2"
     fi ;;
esac
g stash clear
! g remote | grep -qx origin || g remote | grep -vx origin | while IFS= read -r other; do
  g remote remove "$other"
done
commit=$(g rev-parse -q --verify 'HEAD^{commit}') || exit 0
there() { g rev-parse -q --verify "$1^{commit}" >/dev/null; }
# origin/HEAD stays as it was when the project renames its branch.
name=$(g symbolic-ref -q refs/remotes/origin/HEAD) && name=${name#refs/remotes/origin/} &&
  there "refs/remotes/origin/$name" || {
  name= in=refs/remotes/origin
  [ -n "$(g remote)" ] || in=refs/heads
  for n in main master; do ! there "$in/$n" || name="$name$n"; done
}
case $name in ''|mainmaster) exit 0 ;; esac
[ "$(g symbolic-ref -q HEAD)" != "refs/heads/$name" ] || exit 0
g update-ref "refs/heads/$name" "$commit" && g symbolic-ref HEAD "refs/heads/$name" || exit 0
[ -z "$(g remote)" ] || {
  g config "branch.$name.remote" origin && g config "branch.$name.merge" "refs/heads/$name"
} || :
"""

# What each new bash says after `export LC_ALL=en_US.UTF-8`, which the image doesn't have.
_NO_LOCALE = re.compile(r"^.*\bwarning: setlocale: .*\n", re.MULTILINE)

# What of the copy a new clone doesn't have: files with changes that aren't
# committed, new files, and branches but for the one that it is on.
_COPY_STATE = r"""
cd "$1" && git status --porcelain -z --untracked-files=all --no-renames && printf '\0' &&
git for-each-ref --format='%(HEAD)%(refname:lstrip=2)' refs/heads
"""

# Run as root in the container right after the repo is copied in, before
# any block: the copy must not carry credentials into a container that runs
# untrusted commands with the network on. actions/checkout leaves the token
# in .git/config as http.<url>.extraheader; remotes can hold user:token@.
_SANITIZE_GIT_CONFIG = r"""
# Every .git in the copy, not only the top one: a local folder can hold
# other clones (actions/checkout with `path:`).
# FETCH_HEAD records fetched URLs; .git/credentials is a common place for
# `credential.helper "store --file ..."`; a stale lock would make every
# `git config` below fail.
find "$1" -type f \( -path '*/.git/*FETCH_HEAD' -o -path '*/.git/*config*.lock' \
  -o -path '*/.git/credentials' -o -path '*/.git/.git-credentials' \) -delete
# scheme://user:token@ anywhere in a line, up to the last "@" before the
# path: a user name may hold "@" itself.
userinfo='s#([a-zA-Z][a-zA-Z0-9+.-]*://)[^/[:space:]]*@#\1#g'
# A URL's ?private_token=..., &access_key=... and the like.
query='s,([?&][a-z0-9_.-]*(token|key|secret|passw|signature)[a-z0-9_.-]*=)[^&#"\[:space:]]*,\1,gI'
# The reflog keeps the arguments of `git pull https://user:token@...`.
find "$1" -type f \( -path '*/.git/logs/*' -o -path '*/.git/*/logs/HEAD' -o -path '*/.git/*/logs/refs/*' \) \
  -exec sed -i -E -e "$userinfo" -e "$query" {} +
# A bare clone (x.git, .bare) has the same files, but not in a .git.
bare() {
  find "$1" -name HEAD ! -path '*/.git/*' | while IFS= read -r head; do
    d=${head%/HEAD}
    [ ! -d "$d/objects" ] || [ ! -f "$d/config" ] || printf '%s\n' "$d"
  done
}
bare "$1" | while IFS= read -r d; do
  find "$d/config.lock" "$d"/worktrees/*/config.worktree.lock "$d/credentials" "$d/.git-credentials" \
    -type f -delete 2>/dev/null
  find "$d/FETCH_HEAD" "$d"/worktrees/*/FETCH_HEAD "$d/logs" "$d"/worktrees/*/logs -type f \
    -exec sed -i -E -e "$userinfo" -e "$query" {} + 2>/dev/null
done
# Every config git reads (the repo's, a worktree's, each submodule's), and
# copies like config.bak next to the repo's.
{
  find "$1" -type f \( -path '*/.git/config' -o -path '*/.git/config.*' \
    -o -path '*/.git/modules/*/config' -o -path '*/.git/*/config.worktree' \)
  bare "$1" | while IFS= read -r d; do
    find "$d/config" "$d/config.worktree" "$d"/worktrees/*/config.worktree -type f 2>/dev/null
  done
} |
while IFS= read -r cfg; do
  g() { git config --file "$cfg" "$@"; }
  if command -v git >/dev/null 2>&1 && g --list >/dev/null 2>&1; then
    # Section-wide ([http] extraheader) and per-URL forms alike; a proxy URL
    # can hold user:pass@; url.<base with user:token@>.insteadOf rewrites
    # carry tokens too, and so do [http "<url with userinfo>"] sections,
    # whatever their keys. Last, any key named like a secret (sendemail's
    # smtpPass, a tool's own github.token).
    secret='^(https?\.(.*\.)?(extraheader|cookiefile|proxy|proxyauthmethod)|remote\..*\.proxy'
    secret="$secret"'|credential\..*|https?\..*@.*|include\..*|includeif\..*|url\..*@.*'
    secret="$secret"'|core\.(askpass|sshcommand)|.*\.[^.]*(pass|token|secret)[^.]*)$'
    g --name-only --get-regexp "$secret" 2>/dev/null |
      sort -u | while IFS= read -r key; do g --unset-all "$key"; done
    # Only about worktrees, which stay on the host. A git before 2.48, such
    # as Ubuntu's, refuses a repo with it.
    g --unset-all extensions.relativeWorktrees
  else
    # No git in the image, or a config it can't parse: by line, also for a
    # key on its section's own line.
    keys='extraheader|helper|cookiefile|proxy|proxyauthmethod|askpass|sshcommand'
    keys="$keys|[a-z0-9-]*(pass|token|secret)[a-z0-9-]*"
    sed -i -E "s/(^|\\])[[:space:]]*($keys)[[:space:]]*=.*/\\1/I" "$cfg"
  fi
  # Then the text itself, so userinfo goes from every URL wherever it is:
  # remotes, submodules, branch.<name>.remote, section names, comments. In
  # a url = line it may even hold spaces.
  sed -i -E -e 's#^([[:space:]]*(push)?url[[:space:]]*=[^/]*://)[^/]*@#\1#I' -e "$userinfo" -e "$query" "$cfg"
done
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
    failing command is: from the ERR trap, or else from the first unhandled
    `path: line N:` error message bash printed (for a syntax error, the
    line `bash -n` named). None when the block passed, or failed without
    bash naming a line (e.g. a non-zero exit with no trap). For
    prompt-style blocks the script is not the README text, so map it back
    with planner.Step.readme_line()."""

    duration: float
    timed_out: bool = False
    shell_exited: bool = False

    truncated: bool = False
    """The block printed more than MAX_OUTPUT: `output` is the end of it,
    after a marker line, and its first line may be cut."""

    port: int | None = None
    """For a block that starts a server: the TCP port it started listening on.
    With `timed_out`: one that opened during the block and still is, so the
    block started a server that the plan didn't see coming."""

    out_of_memory: bool = False
    """The container hit its memory limit during the block, and the kernel
    killed a process."""

    server_error: str | None = None
    """For a block that starts a server: why it didn't come up ("exited
    with 1 before listening", "never listened within 60s"). The output
    then ends with the tail of the server's log."""

    kept_terminal: bool = False
    """The block runs a web server that the plan didn't see coming: it stays
    up in its terminal, and the next blocks get a new one."""

    went_on: bool = False
    """With `timed_out`: the block was stopped, and the next ones get a new
    shell in the same place, with what was exported."""

    asks_login: bool = False
    """GitHub asked who we are, for a repository that the block gets, and did
    so again while it served a public one (ShellSession.hides). Or it may, for the
    repository of a file that pip didn't find (not ShellSession.shows)."""

    said_no: bool = False
    """It asked whether to do something, and got Enter or nothing, which is a
    no there: what the reader says yes to may not have happened. Or its script
    ran again from the start with Enter: what it does before its question
    happened twice, or went another way."""

    lacks_extra: bool = False
    """The newest release of what the block installs doesn't have an extra
    that the block asks for, or the project's own copy, if it installs that
    (retry.py)."""

    extra_line: str | None = None
    """With `lacks_extra`: the line that says so. pipx doesn't show it, so
    then it isn't in `output`."""

    index_down: bool = False
    """pip or apt found no such package, and no wonder: PyPI or Ubuntu's servers
    turn us away or have a bad day (ShellSession.on_pypi, apt_is_down)."""

    turned_away: str = ""
    """A download isn't there (404), and its address has in it what this server should have said, which
    turns us away now ("api.github.com", which answers only so many questions an hour)."""

    on_index: bool = False
    """pip found no such package, but PyPI does have it, for this machine too."""

    own_release: str = ""
    """What unrot took for the project's own program ("release v1.2 from GitHub"), as no command of the README
    installs it: it may be older than the README, or built in another way."""

    no_build: str = ""
    """What there is only for another processor or system than this machine's: "x on Linux aarch64"."""

    no_build_of: str = ""
    """With `no_build`: the program or file, as the error names it, if it is one."""

    older_node: int | None = None
    """It ran with this Node.js, older than the image's, as it or an earlier step needs that (node.py). The
    README doesn't ask for it, so a failure may come from that."""

    own_commands: tuple[str, ...] = ()
    """For a command that wasn't found: the ones that the README's own
    package has, if the README installed it."""

    own_packages: tuple[str, ...] = ()
    """For the same: which of the README's own packages it installed for its
    Python, with or without a command."""

    python: int | None = None
    """For a block that failed in a conda environment: the minor version of
    the Python 3 there, which isn't the machine's."""

    other_python: bool = False
    """It failed to import a module there that the machine's Python has: the
    README installed it before that environment, which may be another way. Or
    the other way round: a program that pip installed for the machine's
    Python lacks what conda installed."""

    lines_left: bool = False
    """With `kept_terminal`: it isn't the last command, so the block's other
    ones didn't run."""

    at_line: int | None = None
    """For a block that was still running (`timed_out`, `kept_terminal`): the
    1-based script line where the command that kept it starts, if known."""

    full_screen: bool = False
    """With `timed_out`: it is a program that has taken over the whole
    terminal, and waits for its keys."""

    no_screen: bool = False
    """With `timed_out`: it draws with SDL, on a screen that isn't there."""

    asks_again: bool = False
    """With `timed_out`: it asked the same question over and over, as nobody
    answered."""

    answered: bool = False
    """A command of the block asked something, and passed once unrot pressed
    Enter for the defaults."""

    shorthand: bool = False
    """The word that the program refused stands for some of its commands: `demo start/stop`."""

    shown_exit: int | None = None
    """With exit code 0: a command of the block failed with this one, just as the README shows,
    and what came after it worked (retry.py)."""

    only_helped: bool = False
    """With `shown_exit`: the README doesn't show that, but the command only printed its program's help."""

    earlier_error: int | None = None
    """1-based script line of the first unhandled error bash printed
    (`cd: x: No such file or directory`) above the command that failed, if
    any: the reason for the failure may be there."""

    @property
    def ok(self) -> bool:
        return (self.exit_code == 0 and not self.timed_out and not self.shell_exited
                and self.server_error is None)


class SessionError(RuntimeError):
    """The container or shell could not be set up. A problem with unrot or
    Docker, never with the README."""


def _docker_failed(command: str, code: int, stderr: bytes) -> str:
    said = re.sub(r"\s*^Run 'docker .* --help' for more information\s*\Z", "", _decode(stderr),
                  flags=re.MULTILINE).strip()[-500:]
    advice = causes.docker(said)
    return (f"{advice}\n" if advice else "") + f"docker {command} failed (exit {code}): {said}"


@dataclass(frozen=True)
class Limits:
    """`docker run` options for what a container may use."""

    memory: str | None = DEFAULT_MEMORY
    """As Docker writes it: "8g". None: no limit."""

    pids: int | None = DEFAULT_PIDS
    cpus: float | None = None
    """None: all of them. Docker refuses more than the machine has."""

    runtime: str | None = None
    """Docker's own if None; "runsc" is gVisor's."""

    def options(self) -> list[str]:
        out = []
        if self.memory is not None:
            # Without the second one, Docker allows as much swap on top.
            out += ["--memory", self.memory, "--memory-swap", self.memory]
        if self.pids is not None:
            out += ["--pids-limit", str(self.pids)]
        if self.cpus is not None:
            out += ["--cpus", f"{self.cpus:g}"]
        if self.runtime is not None:
            out += ["--runtime", self.runtime]
        return out


class _ShellGone(Exception):
    """The control shell's stdin is closed: bash is gone."""


class _TooMuch(Exception):
    """A command printed more than MAX_ANSWER."""


def _run_capped(command: list[str], input: bytes | None, timeout: float) -> tuple[int, bytes, bytes]:
    """subprocess.run() with a limit on the output, which it keeps in memory:
    the exit code, stdout and stderr."""
    until = time.monotonic() + timeout
    said = bytearray(), bytearray()
    too_much = threading.Event()
    p = subprocess.Popen(command, stdin=None if input is None else subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert p.stdout is not None and p.stderr is not None

    def read(pipe: IO[bytes], into: bytearray) -> None:
        with pipe:
            while chunk := pipe.read1(65536):  # type: ignore[attr-defined]
                into += chunk
                if len(into) > MAX_ANSWER:
                    too_much.set()
                    p.kill()
                    return

    def write(pipe: IO[bytes]) -> None:
        try:
            with pipe:
                pipe.write(input or b"")
        except OSError:
            pass  # it doesn't want all of it

    readers = [threading.Thread(target=read, args=pair, daemon=True)
               for pair in zip((p.stdout, p.stderr), said, strict=True)]
    try:
        if p.stdin is not None:
            threading.Thread(target=write, args=(p.stdin,), daemon=True).start()
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join(max(0.0, until - time.monotonic()))
        if any(reader.is_alive() for reader in readers) and not too_much.is_set():
            raise subprocess.TimeoutExpired(command, timeout)
        p.wait(max(0.0, until - time.monotonic()))
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    if too_much.is_set():
        raise _TooMuch
    return p.returncode, bytes(said[0]), bytes(said[1])


def _check_seconds(name: str, value: float) -> float:
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number of seconds, not {value!r}")
    return float(value)


_FOR_NODE = re.compile(r"\.[cm]?[jt]sx?$")


class ShellSession:
    """A container with one long-lived bash. Use as a context manager.

    After a block exits the shell, or runs out of time and can't be stopped
    (BlockResult.went_on), the session is dead and further run() calls raise.
    That's fine: the run stops there (design doc, section 4).
    """

    def __init__(
        self,
        image: str | None = None,
        docker: str = "docker",
        checkout: Checkout | None = None,
        start_in_repo: bool = True,
        lifetime: float = DEFAULT_LIFETIME,
        limits: Limits | None = None,
    ) -> None:
        """With a checkout, the repo is copied in as a template. If
        start_in_repo, it is also copied to ~/<name> and the shell starts
        there, or in the folder of it that the README is about; otherwise the
        shell starts in ~ and the README's own `git clone` creates it via the wrapper."""
        self.image = default_tag() if image is None else check_name(image)
        self.home = ""
        """The image user's home directory, read from the container in
        start(). The shell starts here, or in ~/<repo> with start_in_repo
        and a checkout."""
        self.docker = docker
        self.checkout = checkout
        self.start_in_repo = start_in_repo
        self.limits = Limits() if limits is None else limits
        self.lifetime = _check_seconds("lifetime", lifetime)
        self.session_id = secrets.token_hex(6)
        """Value of the LABEL on this session's container."""
        self.container_id: str | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None
        self._shell_pid = ""  # in the container
        # Terminals that a server keeps, and what reads their output.
        self._kept: list[tuple[subprocess.Popen[bytes], threading.Thread]] = []
        self._last_output = 0.0
        self._kept_pids: set[int] = set()  # their shells, in the container
        self._draws = False  # whether the running block turned out to be a game, say
        self._serves: int | None = None  # the port, if the running block turned out to be a web server
        self._port_since: dict[int, float] = {}  # when each new port was seen first, or asked last
        # Filled by the reader thread, bounded to _BUFFER_LIMIT; _cond guards
        # all four. _base counts bytes ever removed from the front, so a scan
        # position survives the reader trimming the buffer.
        self._cond = threading.Condition()
        self._buf = bytearray()
        self._base = 0
        self._dropped = False
        self._eof = False
        self._error_pattern: re.Pattern[bytes] | None = None
        self._screen_since: float | None = None  # when a program took over the whole terminal
        self._helper: str | None = None  # the name of a second container that may still be there
        self.metadata_open: str | None = None
        """Why the README's commands could ask a cloud machine for its credentials, if so."""
        self._drawn = 0.0  # when it last drew there
        self._asks_again = False  # whether the running block turned out to go round a question
        self._python = IMAGE_PYTHON
        self._hooks: list[str] = []  # what each new shell runs, for the tools that unrot installed
        self._awaited: bytes | None = None  # how the sentinel line starts that _control waits for
        self._dropped_errors: list[tuple[int, bytes]] = []
        self._text = ""  # the running block
        self._count = 0
        self._servers: dict[int, str] = {}  # process group of each server that a block started, by port
        self._entered = ""  # the virtual environment that unrot activated for this step
        self._terminals: dict[int, int] = {}  # the shell of each that got a terminal of its own
        self._written = 0  # files the README shows
        self._first_path = self._path = ""  # the first and the last block's file
        self._step_path = ""  # the one that the step ran first, before any retry
        self._dead = False
        self._oom_kills = 0

    # -- lifecycle -------------------------------------------------------

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            self.close()
        except KeyboardInterrupt:
            self.close()  # Ctrl-C while it cleaned up; the container would go on for hours
            raise

    def start(self) -> None:
        """Start the container and shell. If anything fails, the container
        is removed before the error propagates, so nothing leaks."""
        try:
            self._start()
        except _ShellGone:
            self.close()
            raise SessionError("the shell in the container exited during setup") from None
        except BaseException:
            self.close()
            raise

    def _start(self) -> None:
        self.container_id = self._docker_run(
            "run", "-d", "--rm", "--label", f"{LABEL}={self.session_id}",
            # A custom image's ENTRYPOINT must not wrap it; with no log
            # driver, a noisy background process can't fill the host's disk.
            "--entrypoint", "", "--log-driver", "none", *self.limits.options(),
            # Block files in memory, so a README that fills the disk doesn't
            # stop unrot. It also keeps gVisor from putting all of /tmp in
            # memory, which it does if nothing in the image or mounted is there.
            "--tmpfs", f"{BLOCK_DIR}:mode=0755,size=64m",
            # Docker's own is 64 MB, and a program that needs more dies of a "Bus error".
            # What is in there counts as memory, too.
            "--shm-size", self.limits.memory or DEFAULT_MEMORY,
            self.image, "sh", "-c", _FIRST_PROCESS, "sh", str(math.ceil(self.lifetime)),
        )
        cid = self.container_id
        # Whoever the image runs as (ubuntu in unrot-base, maybe root or
        # someone else with --image) owns the repo copy and runs the blocks.
        owner, self.home = self._docker(
            "exec", cid, "sh", "-c", 'printf "%s:%s %s" "$(id -u)" "$(id -g)" "$HOME"'
        ).split(" ", 1)
        if not self.home.startswith("/") or self.home == "/":
            raise SessionError(
                f"image {self.image!r} runs as a user without a home directory (HOME={self.home!r})"
            )
        self.metadata_open = self._close_metadata(cid)
        # Root-owned and not writable by the README, like BLOCK_DIR, where a
        # block can't plant or replace the next block's file.
        self._docker("exec", "-u", "root", cid, "sh", "-c", "mkdir -p /opt/unrot && chmod 755 /opt/unrot")
        # Nobody is there to press Y when apt asks, as a reader would. In the
        # container, not the image, so it holds for --image too. apt still
        # refuses what it wants typed out, such as removing itself.
        self._docker("exec", "-u", "root", cid, "sh", "-c",
                     "umask 022; [ ! -d /etc/apt/apt.conf.d ] || "
                     """echo 'APT::Get::Assume-Yes "true";' > /etc/apt/apt.conf.d/99unrot""")
        # Nor to answer a package's own questions (tzdata's time zone): the
        # defaults are taken. In debconf's settings and not as
        # DEBIAN_FRONTEND, which sudo doesn't pass on.
        self._docker("exec", "-u", "root", cid, "sh", "-c",
                     "! command -v debconf-set-selections >/dev/null || "
                     "echo 'debconf debconf/frontend select Noninteractive' | debconf-set-selections || :")
        # Git won't commit for somebody it doesn't know, and a reader who works with it has
        # told it. For the whole system: what the README sets for the user goes first.
        self._docker("exec", "-u", "root", cid, "sh", "-c",
                     "umask 022; ! command -v git >/dev/null || "
                     "git config --system --get user.name >/dev/null || "
                     "{ git config --system user.name 'New User' && "
                     "git config --system user.email new.user@example.com; } || :")
        workdir = self.home
        co = self.checkout
        if co is not None:
            self._copy_repo(co)
            self._docker("exec", "-u", "root", cid, "sh", "-c", _SANITIZE_GIT_CONFIG, "sh", TEMPLATE_DIR)
            public = f"https://github.com/{co.slug}" if co.slug and not co.slug.startswith(f"{COPY}/") else ""
            self._docker("exec", "-u", "root", cid, "sh", "-c", _AS_NEW_CLONE, "sh", TEMPLATE_DIR, public)
            # It is root's so far; the user must own the copy so
            # that `cp -a` and later `pip install -e .` work without sudo.
            self._docker("exec", "-u", "root", cid, "chown", "-R", owner, TEMPLATE_DIR, timeout=600)
            if co.slug or co.sha:
                self._install_wrapper(co.slug or "", co.also or "")
            if self.start_in_repo:
                workdir = self._repo_folder()
                # Done here, synchronously and checked, so a failure is a
                # setup error and its time isn't charged to the first block.
                self._docker(
                    "exec", cid, "sh", "-c",
                    'if [ -e "$1" ] || [ -L "$1" ]; then echo "$1 already exists in the image" >&2; '
                    f'exit 1; fi; cp -a {TEMPLATE_DIR} "$1"',
                    "sh", self._top_folder(), timeout=600,
                )

        self._open_shell(["bash", "--noprofile", "--norc"], workdir)
        if co is not None and (co.slug or co.sha):
            self._setup_shell([_OPEN_BASHRC, f"export PATH={WRAPPER_DIR}:$PATH"])
        else:
            self._setup_shell([_OPEN_BASHRC])

    def _close_metadata(self, cid: str) -> str | None:
        """Leave the container no route to where a cloud machine hands out its
        credentials; if that can't be done, why. The README can't undo it, but
        with sudo it can write to the network without asking the routes.
        By a second container on the same network, which ends at once: `docker
        exec` could only do it with all rights over this machine, and the image
        may be anyone's. For that reason, and as most images have no `ip`, it is
        of unrot's own image if that is here already."""
        why = routes = ""
        try:
            network = self._docker("inspect", "-f", "{{.HostConfig.NetworkMode}}", cid, timeout=30)
            if network.strip() == "host":  # as podman can be set to
                return _STAYS_OPEN["host"]
            image = default_tag()
            try:
                self._docker("image", "inspect", "-f", "{{.Id}}", image, timeout=30)
            except SessionError:
                image = self.image
            self._helper = f"unrot-network-{self.session_id}"
            why = self._docker_run("run", "--rm", "--pull", "never", "--name", self._helper,
                                   "--label", f"{LABEL}={self.session_id}", "--entrypoint", "",
                                   "--log-driver", "none", *self.limits.options(),
                                   "--network", f"container:{cid}", "-u", "root",
                                   "--cap-drop", "ALL", "--cap-add", "NET_ADMIN",
                                   image, "sh", "-c", _CLOSE_METADATA, timeout=30)
            self._helper = None
            # As the README's container sees them: gVisor, for one, has routes of its own.
            routes = "" if why else self._docker("exec", cid, "cat", "/proc/net/route", timeout=30)
        except SessionError:
            pass
        # Any interface, 169.254.0.0 and the mask with their bytes the other way round, "reject" (0x200).
        if re.search(r"^\*\s+0000FEA9\s+0+\s+02\d\d\s.*\s0000FFFF\s", routes, re.MULTILINE):
            return None
        return _STAYS_OPEN.get(why, "unrot couldn't block that address")

    def _open_shell(self, command: list[str], workdir: str) -> None:
        assert self.container_id is not None
        proc = subprocess.Popen(
            [self.docker, "exec", "-i", "-w", workdir, self.container_id, *command],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        reader = threading.Thread(target=self._read_loop, args=(proc,), daemon=True)
        with self._cond:
            self._proc, self._reader = proc, reader
            self._take_all_locked()
            self._eof = False
        reader.start()

    def _setup_shell(self, more: Collection[str] = ()) -> None:
        setup = [
            f"exec {OUT_FD}>&1",
            # `docker exec` takes Docker's own, whatever the machine set it to;
            # with 000, pipx refuses to work.
            "umask 022",
            # As a login sets them; `docker exec` doesn't.
            'export USER="${USER:-$(id -un 2>/dev/null)}"; export LOGNAME="${LOGNAME:-$USER}"',
            # And as a terminal does. bash makes up a TERM=dumb and, from the user's entry, a SHELL
            # that may be another one, and exports neither: `tput` fails, and `pnpm setup` is lost.
            "[[ ${TERM-dumb} != dumb ]] || TERM=xterm-256color; "
            "[[ ${SHELL-} == */bash ]] || SHELL=$BASH; export TERM SHELL",
            "readonly __unrot_terminal=,i",
            _ON_ERROR,
            f"__unrot_trap={shlex.quote(_TRAP)}",
            'declare -r __unrot_bash="$BASH"',
            "readonly __unrot_trap",
            # Or the shell ends with a command that SIGINT ends, see _RUN_BLOCK. No other process inherits it.
            r"trap '\builtin :' INT",
            # Aliases work as in a terminal; non-interactive bash turns them off.
            "shopt -s expand_aliases",
            # Of Ubuntu's ~/.bashrc only `ll`, `la` and `l`. As functions: an alias would make the README's
            # own `ll() {` a syntax error. A program of that name goes first.
            r"""eval "$(sed -nE "s/^alias (ll|la|l)='(ls -[A-Za-z]+)'$/\1() { if type -P \1 >\/dev\/null; """
            r"""then command \1 \"\$@\"; else \2 \"\$@\"; fi; }/p" ~/.bashrc 2>/dev/null)" """,
            f"mkdir -p {BG_DIR}",
            *self._hooks,
            *more,
            "echo $$",
        ]
        # Wait for the setup to finish and check it printed nothing else, so a
        # broken wrapper can't leak errors into the first block's output.
        rc, out, _, ended = self._control("\n".join(setup), timeout=60)
        pid = _NO_LOCALE.sub("", _decode(out)).strip()
        if ended or rc != "0" or not pid.isdecimal():
            raise SessionError(f"shell setup failed (exit {rc}): {_decode(out)[-500:]}")
        self._shell_pid = pid

    def update_apt(self) -> None:
        """Fetch apt's package lists, for a README that runs `apt install`
        but not `apt update`. Plumbing: if it fails, the README isn't to
        blame. By default apt only warns when it can't fetch a list, and
        exits 0. Does nothing in an image without apt."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        self._docker("exec", "-u", "root", self.container_id, "sh", "-c",
                     "! command -v apt-get >/dev/null || "
                     "apt-get -qq -o APT::Update::Error-Mode=any update", timeout=300)

    def supply(self, tool: str) -> bool:
        """Install a tool that the README takes for granted; whether that
        worked. Not in the README's shell, which it leaves as it was, but
        for what a new terminal gets (`conda activate`)."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        command = install_command(tool)
        if command is None:
            return False
        if tool in ("yarn", "pnpm", "bun"):
            command = install_command(tool, self.look(MANAGER))
        try:
            # As in use_python().
            self._docker("exec", self.container_id, "timeout", "-k", "5", "280", "sh", "-c",
                         f"umask 022; ({command}) && command -v {tool} >/dev/null", timeout=300)
        except SessionError:  # a bad connection, or an image without pip
            return False
        if (hook := shell_command(tool)) is not None:
            self._hooks.append(hook)
            self._go(hook)
        return True

    def enter_environment(self) -> None:
        """Activate a conda environment for `conda install x`, if unrot
        installed conda and none is active. Its own has another Python than
        the image, and what pip installed so far isn't in there."""
        if shell_command("conda") in self._hooks:
            self._go(environment_command(), timeout=300)

    def conda_python(self) -> int | None:
        """The minor version of the Python 3 in the active conda environment, if any."""
        if self._dead:
            return None
        try:
            _, out = self._ask(r'[[ -z ${CONDA_PREFIX-} ]] || \builtin command python -c '
                               r"'import sys; print(*sys.version_info[:2])' </dev/null 2>/dev/null")
        except _ShellGone:
            return None
        found = re.fullmatch(r"3 (\d+)", _decode(out).strip())
        return int(found[1]) if found else None

    def conda_imports(self, module: str) -> bool:
        """Whether the Python in the active conda environment has a module."""
        if self._dead:
            return False
        try:
            rc, _ = self._ask(rf"(\builtin cd / && \builtin command python -c '{_FINDS}' {module}) "
                              "</dev/null >/dev/null 2>&1")
        except _ShellGone:
            return False
        return rc == "0"

    def machine_imports(self, module: str) -> bool:
        """Whether the Python outside of every environment has a module."""
        try:
            self._docker("exec", "-w", "/", self.container_id or "", "python3", "-c", _FINDS, module,
                         timeout=30)
        except SessionError:
            return False
        return True

    def fetch(self, tool: str, command: str) -> str:
        """Have an sh script put one of the project's own programs into unrot's folder of programs, `$to`;
        what it said, "" if that didn't work. As with reach(), that folder comes last on the README's PATH."""
        if self._dead or self.container_id is None or not re.fullmatch(r"[\w.-]+", tool):
            return ""
        to = shlex.quote(f"{self.home.rstrip('/')}/{_LINKS}")
        try:
            said = self._docker(
                "exec", self.container_id, "timeout", "-k", "5", "280", "sh", "-c",
                f'umask 022; to={to}; mkdir -p "$to"; ({command}) 2>/dev/null && [ -x "$to/{tool}" ]',
                timeout=300)
        except SessionError:
            return ""
        self._see_links()
        return said

    def _see_links(self) -> None:
        """Put unrot's folder of programs on the PATH, for this shell and later ones."""
        links = shlex.quote(f"{self.home.rstrip('/')}/{_LINKS}")
        # The shell remembers where it found a program: not past a `mv` of what the link is to.
        hook = (rf'case ":$PATH:" in *:{links}:*) ;; *) \builtin export PATH="$PATH":{links} ;; esac; '
                r"\builtin shopt -s checkhash")
        if hook not in self._hooks:
            self._hooks.append(hook)
        self._go(hook)

    def reach(self, tool: str) -> bool:
        """Put a program on the PATH that the README built (`go build`, `make`)
        in the folder where the shell is, in one above it or in the repo; whether it is
        there. Not one that the repo brings: a reader sees that in its folder, and types
        `./demo`. Never in place of another program. The link is in a folder of unrot's
        that comes last, so it isn't in the way when the README installs the program."""
        if self._dead or not re.fullmatch(r"[\w.-]+", tool):
            return False
        home, top = shlex.quote(self.home.rstrip("/")), self._top_folder()
        links = shlex.quote(f"{self.home.rstrip('/')}/{_LINKS}")
        original = f"{TEMPLATE_DIR}/${{d:{len(top)}}}/$f"  # git doesn't know every copy
        there = f"/usr/local/bin/{tool}"
        try:
            _, out = self._ask(
                rf"( ! \builtin type -- {tool} && [[ ! -e {there} && ! -L {there} ]] "
                r'|| \builtin exit; d=$PWD; dirs=("$d"); '
                rf'while d=${{d%/*}}; [[ -n $d && $d != {home} ]]; do dirs+=("$d"); done; '
                rf'for d in "${{dirs[@]}}" {shlex.quote(self._repo_folder())} {shlex.quote(top)}; do '
                rf"for f in {' '.join(f'{p}{tool}' for p in _BUILT_IN)}; do "
                r"if [[ -f $d/$f && -x $d/$f ]] && "
                r'! \builtin command git -C "$d" ls-files --error-unmatch "$f" && '
                rf"! [[ $d/ == {shlex.quote(top)}/* && -e {original} ]]; then "
                rf'\builtin command mkdir -p {links} && \builtin command ln -sfn "$d/$f" {links}/{tool} && '
                r"\builtin printf 'found\n' >&3; \builtin exit; fi; done; done ) 3>&1 >/dev/null 2>&1")
        except _ShellGone:
            return False
        if _decode(out).strip() != "found":
            return False
        self._see_links()
        return True

    def make_venv(self) -> bool:
        """Make a virtual environment and activate it, for `uv pip install x` where none is active; whether
        that worked. Not in the `.venv` of the folder, which a later step may make, and then uv is to use
        that one. So leave_venv() ends this, but its programs stay on the PATH. It has pip, and finds what
        pip installed before."""
        if self._dead:
            return False
        venv = f"{self.home.rstrip('/')}/{_VENV}"
        try:
            rc, _ = self._ask(
                rf"{{ [[ -e {shlex.quote(venv)}/bin/pip ]] || \builtin command timeout -k 5 100 "
                rf"uv venv --seed --system-site-packages {shlex.quote(venv)}; }} </dev/null >/dev/null 2>&1",
                timeout=120)
        except _ShellGone:
            return False
        if rc != "0":
            return False
        self._go(_activates(venv))
        self._entered = venv
        return True

    def enter_venv_with(self, program: str = "", module: str = "") -> bool:
        """Activate the `.venv` that uv made in the shell's folder, in one above it or in the
        reader's project, if it has this program, or this module for its Python, and no step has
        activated another one; whether it did. leave_venv() ends that."""
        if self._dead or not re.fullmatch(r"[\w.-]+", program or module):
            return False
        home, project = shlex.quote(self.home.rstrip("/")), shlex.quote(self._project_folder())
        has = (rf"[[ -f $v/bin/{program} && -x $v/bin/{program} ]]" if program else
               rf"""(\builtin cd / && \builtin command timeout 20 "$v/bin/python" -c '{_FINDS}' {module})""")
        try:
            _, out = self._ask(
                r"( [[ -z ${VIRTUAL_ENV-} ]] || \builtin exit; d=$PWD; dirs=(); "
                rf'while [[ -n $d && $d != {home} ]]; do dirs+=("$d"); d=${{d%/*}}; done; '
                rf'for d in "${{dirs[@]}}" {project}; do v=$d/.venv; '
                # What `python -m venv` made isn't uv's: the README has its reader see to that one.
                rf"""if \builtin command grep -q '^uv = ' "$v/pyvenv.cfg" && {has}; then """
                r"""\builtin printf '\nunrot-venv\t%s\n' "$v" >&3; \builtin exit; fi; """
                "done ) 3>&1 >/dev/null 2>&1 </dev/null")
        except _ShellGone:
            return False
        # A job of an earlier step may print in between.
        said = re.findall(r"^unrot-venv\t(/.*/\.venv)$", _decode(out), re.MULTILINE)
        self._entered = said[-1] if said else ""
        if self._entered:
            self._go(_activates(self._entered))
        return bool(self._entered)

    def leave_venv(self) -> None:
        """Undo enter_venv_with() or make_venv(), unless the step has activated an environment itself."""
        if self._entered:
            entered = "'" + self._entered.replace("'", r"'\''") + "'"  # quoted, as slashes end a pattern
            # The step may have put something in front.
            path = "" if self._entered.endswith(f"/{_VENV}") else (
                rf"PATH=:$PATH:; PATH=${{PATH/:{entered}'/bin:'/:}}; PATH=${{PATH#:}}; PATH=${{PATH%:}}; ")
            self._go(rf"if [[ -z ${{_OLD_VIRTUAL_PATH-}} && ${{VIRTUAL_ENV-}} == {entered} ]]; then "
                     rf"{path}\builtin unset VIRTUAL_ENV; fi")
            self._entered = ""

    def begin_step(self) -> None:
        """What runs from now on is another step, not a retry of the last one."""
        self._step_path = ""

    def open_terminal(self) -> None:
        """Before a step for which the README has its reader open a new terminal: read what
        earlier blocks changed, as open_terminal_for() does."""
        self.begin_step()
        self.open_terminal_for("")

    def open_terminal_for(self, tool: str) -> str | None:
        """If an earlier block changed ~/.bashrc or what bash reads after a login, and a new
        terminal has this tool for that reason: read these files, as for `exec $SHELL`, but keep
        the folder and the environment. Which file it was, None if there is no such reason."""
        if self._dead or self.container_id is None:
            return None
        try:
            told = self._docker("exec", self.container_id, "timeout", "-k", "5", "20", "bash", "--noprofile",
                                "--norc", "-c", _NEW_IN_TERMINAL, "bash", self._first_path, self._step_path,
                                tool, timeout=30)
        except SessionError:  # the file doesn't end, or ends the shell
            return None
        files = [file for file in told.split() if file in _STARTUP]  # it may print more when it ends
        if files:
            self._go(_reread(files))
        return files[0] if files else None

    def use_python(self, minor: int) -> bool:
        """Before the first block: give the container the Python that the
        README asks for; whether that worked."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        try:
            # Its own time limit is inside: past ours, it would go on by itself.
            self._docker("exec", self.container_id, "timeout", "-k", "5", "280", "sh", "-c",
                         f"umask 022; {python_command(minor)}", timeout=300)
        except SessionError:  # no such version, or a bad connection
            return False
        self._python = minor
        return True

    def use_node(self, major: int | None) -> bool:
        """Give the container the newest release of this Node.js in place of the image's, or that one
        again; whether that worked. Else it has the one from before."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        try:
            # As in use_python().
            self._docker("exec", self.container_id, "timeout", "-k", "5", "280", "sh", "-c",
                         f"umask 022; {node_command(major)}", timeout=300)
        except SessionError:
            return False
        return True

    def _copy_repo(self, co: Checkout) -> None:
        """Copy the repo in as the template, with a .git that is a folder."""
        top = co.top or co.path
        self._copy_in(top, TEMPLATE_DIR, wanted=in_copy(co))
        if parts := git_parts(top):
            for part, wanted in parts:
                self._copy_in(part, f"{TEMPLATE_DIR}/.git", wanted=wanted)
            with tempfile.TemporaryDirectory(prefix="unrot-") as tmp:
                write_config(top, Path(tmp))
                self._copy_in(Path(tmp), f"{TEMPLATE_DIR}/.git")

    def _copy_in(self, src: Path, dest: str, timeout: float = 600,
                 wanted: Callable[[str], bool] = lambda name: True) -> None:
        """Copy a folder's contents to `dest` in the container, as root's,
        but for the files and folders that aren't `wanted`, by their path in it.
        Not with `docker cp`: it writes to the container's files from the
        outside, and gVisor keeps those inside the sandbox.
        Of files that are hard links to each other each is a file of its own, as in
        a clone: the first one may not be wanted, and the others would point to nothing."""
        assert self.container_id is not None

        def chosen(entry: tarfile.TarInfo) -> tarfile.TarInfo | None:
            tar.inodes.clear()  # type: ignore[attr-defined]  # by which tarfile knows the second one
            return _as_root(entry) if wanted(entry.name.removeprefix("./")) else None

        with tempfile.TemporaryFile() as stderr:  # not a pipe, which could fill up while we write
            p = subprocess.Popen(
                [self.docker, "exec", "-i", "-u", "root", self.container_id, "sh", "-c",
                 'mkdir -p "$1" && exec tar -xpf - -C "$1"', "sh", dest],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=stderr)
            assert p.stdin is not None
            late = threading.Event()

            def give_up() -> None:
                late.set()
                p.kill()

            timer = threading.Timer(timeout, give_up)
            timer.daemon = True  # or unrot waits for it after an interruption
            timer.start()
            unread: OSError | None = None
            try:
                # GNU's format holds long names and names that aren't UTF-8,
                # and every tar reads it. "/.": src itself may be a symlink.
                with p.stdin, tarfile.open(fileobj=p.stdin, mode="w|", format=tarfile.GNU_FORMAT,
                                           encoding="utf-8", errors="surrogateescape") as tar:
                    tar.add(f"{src}/.", ".", filter=chosen)
            except BrokenPipeError:
                pass  # the other end gave up, and says why
            except OSError as e:
                unread = e
            except BaseException:
                p.kill()
                raise
            finally:
                p.wait()
                timer.cancel()
            stderr.seek(0)
            said = _decode(stderr.read()).strip()[-500:]
        if late.is_set():
            raise SessionError(f"copying the repo into the container did not finish within {timeout:.0f}s")
        if unread is not None:
            name = os.path.normpath(os.fsdecode(unread.filename)) if unread.filename else str(src)
            why = (unread.strerror or str(unread)).lower()
            raise SessionError(f"can't read {name} ({why}), and unrot copies the whole folder into the "
                               "container. Fix that, or run unrot on a clean clone.")
        if p.returncode != 0:
            raise SessionError(f"copying the repo into the container failed (exit {p.returncode}): {said}")

    def _install_wrapper(self, slug: str, also: str) -> None:
        assert self.container_id is not None
        script = _GIT_WRAPPER.replace("@SLUG@", shlex.quote(slug)).replace(
            "@ALSO@", shlex.quote(also)).replace("@COPY@", COPY)
        # The real git's path is found inside the image; an image without
        # git gets no wrapper, and the README's clone fails as it should.
        self._docker(
            "exec", "-i", "-u", "root", self.container_id, "bash", "-c",
            'real=$(command -v git) || exit 0; mkdir -p "$1" && '
            '{ printf "#!/bin/bash\\nreal=%q\\n" "$real"; cat; } > "$1/git" && chmod 755 "$1/git"',
            "bash", WRAPPER_DIR, input=script.encode(),
        )

    def copy_branch(self) -> str:
        """The branch that the repo's copy stands for; "" if git doesn't know."""
        try:
            return self._docker("exec", self.container_id or "", "git", f"--git-dir={TEMPLATE_DIR}/.git",
                                "symbolic-ref", "-q", "HEAD", timeout=30).strip().removeprefix("refs/heads/")
        except SessionError:  # no git, or on no branch
            return ""

    def copy_state(self) -> Copy:
        """What the repo's copy had from the start that a new clone
        hasn't. Asked in here, as `git status` runs programs that the repo's own config names."""
        try:
            out = self._docker("exec", self.container_id or "", "sh", "-c", _COPY_STATE, "sh", TEMPLATE_DIR,
                               timeout=60)
        except SessionError:  # no git, or no repo
            return Copy()
        listed, _, refs = out.rpartition("\0")
        files = [entry for entry in listed.split("\0") if entry]
        return Copy(changed=frozenset(f[3:] for f in files if not f.startswith("??")),
                    new=frozenset(f[3:] for f in files if f.startswith("??")),
                    branches=frozenset(r[1:] for r in refs.splitlines() if r.startswith(" ")))

    def close(self) -> None:
        self._dead = True
        shells, self._kept = [*self._kept], []
        if self._proc is not None and self._reader is not None:
            shells.append((self._proc, self._reader))
        self._proc = None
        for proc, reader in shells:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            # Join the reader before closing its pipe: once closed, the fd
            # number can be reused (by the next session, say) while a
            # still-running reader would read from it.
            reader.join(timeout=10)
            for pipe in (proc.stdin, proc.stdout):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        if self.container_id:
            try:
                # In a session of its own: a second Ctrl-C reaches all that runs in the terminal, and
                # would end docker before it has asked for that.
                subprocess.run([self.docker, "rm", "-f", "-v", self.container_id,
                                *([self._helper] if self._helper else [])],
                               capture_output=True, check=False, timeout=30, start_new_session=True)
            except subprocess.TimeoutExpired:
                pass  # the container still removes itself when `sleep` ends
            self.container_id = None

    def write_files(self, files: Collection[ShownFile], outside: bool = False,
                    needs: Collection[str] = ()) -> None:
        """Write the files that the README shows where the shell is, each
        version once. Never over one of the repo, and over another that
        something else made only if the README says that this is the file. Lines
        for a `.env` are added to it. With `outside`, not in the repo, unless
        that has one of the other paths the block `needs`: a reader who only
        installs the package has a folder of their own."""
        assert self.container_id is not None
        if self._dead or not files:
            return
        repo, top = self._repo_folder(), self._top_folder()
        if outside and not all(f.is_env for f in files):
            mine = shlex.quote(self._files_folder())
            others = {p for p in needs if p.removeprefix("./") not in {f.name for f in files}}
            alone = "".join(f" && ! -e {shlex.quote(p)}" for p in sorted(others)[:_MAX_NEEDS])
            # Node.js looks for what `npm install x` put into the repo from where the file is.
            # In a workspace that is the top folder's.
            link = "".join(f" && {{ [[ ! -d {modules} || -e node_modules ]] || "
                           rf"\builtin command ln -s {modules} .; }}"
                           for modules in dict.fromkeys(shlex.quote(f"{f}/node_modules") for f in (repo, top))
                           if any(_FOR_NODE.search(f.name) for f in files))
            self._go(rf"if [[ $PWD == {shlex.quote(repo)}{alone} ]]; then "
                     rf"\builtin command mkdir -p {mine} && \builtin cd -- {mine}{link}; fi 2>/dev/null")
        for f in files:
            self._written += 1
            new, last = (shlex.quote(f"{BG_DIR}/shown_{n}") for n in (self._written, f.name))
            try:  # the README may have emptied /tmp
                self._docker("exec", "-i", self.container_id, "sh", "-c",
                             f"umask 022 && mkdir -p {BG_DIR} && cat > {new}",
                             input=f.text.encode(), timeout=60)
            except SessionError:
                if not self._died_of_memory():
                    raise
                return  # the block itself finds that out
            here = shlex.quote(f"./{f.name}")
            if f.is_env:
                self._go(rf"{{ if [[ -s {here} ]]; then \builtin echo >>{here}; fi && "
                         rf"\builtin command cat {new} >>{here}; }} 2>/dev/null")
                continue
            same, copy = r"\builtin command cmp -s", r"\builtin command cp -f"
            theirs = (rf"\builtin command git ls-files --error-unmatch -- {here} >/dev/null || "
                      f"[[ $PWD/ == {shlex.quote(top)}/* && "
                      f"-e {TEMPLATE_DIR}/${{PWD:{len(top)}}}/{shlex.quote(f.name)} ]]")
            replaces = f" || ! {{ {same} {new} {last} || {theirs}; }}" if not f.guessed else ""
            self._go(f"{{ if [[ ! -e {here} ]] || {same} {here} {last}{replaces}; then "
                     f"{copy} {new} {here} && {copy} {new} {last}; fi; }} 2>/dev/null")
        if outside and any(f.name.endswith(".go") for f in files):
            # Go runs a file with imports only in a module that lists them, which its writer has.
            self._go(rf"if [[ $PWD == {shlex.quote(self._files_folder())} "
                     rf"|| $PWD == {shlex.quote(self._project_folder())} ]]; then "
                     r"{ [[ -e go.mod ]] || \builtin command go mod init example.com/my-files; } && "
                     rf"\builtin command timeout {_GO_WAIT} go mod tidy; fi >/dev/null 2>&1", _GO_WAIT + 30)

    def leave_files(self, needs: Collection[str], anyway: bool) -> None:
        """Back to the repo from the reader's own folder, if only the repo has
        one of the paths that the next block `needs`, or `anyway`."""
        self._leave_if_only_there(self._files_folder(), needs, anyway)

    def _leave_if_only_there(self, folder: str, needs: Collection[str], anyway: bool = False) -> None:
        repo = shlex.quote(self._repo_folder())
        tests = "1 -eq 1" if anyway else " || ".join(
            f"( ! -e {shlex.quote(p)} && -e {shlex.quote(f'{self._repo_folder()}/{p}')} )"
            for p in list(needs)[:_MAX_NEEDS])
        if tests:
            self._go(rf"if [[ $PWD == {shlex.quote(folder)} && ( {tests} ) ]]; then "
                     rf"\builtin cd -- {repo}; fi 2>/dev/null")

    def _files_folder(self) -> str:
        return f"{self.home.rstrip('/')}/my-files"

    def leave_repo(self, name: str) -> None:
        """Go to an empty folder if the shell is in a clone (or in the folder of
        one that it started in) that has a `name`, where git would refuse to make
        another. Plumbing: a README's own `cd`, `mktemp` or PATH has no say in it.
        If the shell is gone, the next block's result says so."""
        repo = self._repo_folder()
        started = f" || $PWD == {shlex.quote(repo)}" if repo != self._top_folder() else ""
        there = shlex.quote(name)
        self._go(rf"if [[ ( -e .git{started} ) && ( -e {there} || -L {there} ) ]]; then "
                 r'\builtin cd -- "$(\builtin command -p mktemp -d)"; fi 2>/dev/null')

    def enter_clone(self, name: str, needs: Collection[str], within: str = "") -> None:
        """Go into the clone `name` that an earlier block made here and no
        `cd` followed, if one of the paths in `needs` is there and not here: a
        reader who gets to "Setup: pip install -r requirements.txt" does. For the README
        of a folder `within` the repo, first look in that folder of the clone."""
        for folder in dict.fromkeys((f"{name}/{within}".rstrip("/"), name)):
            # `./algo` may be a script in a clone that is itself called algo.
            tests = " || ".join(f"( -e {there} && ( ! -e {here} || ( -d {here} && -f {there} ) ) )"
                                for here, there in ((shlex.quote(p), shlex.quote(f"{folder}/{p}"))
                                                    for p in list(dict.fromkeys(needs))[:_MAX_NEEDS]))
            if tests:
                self._go(rf"if [[ -e {shlex.quote(f'{name}/.git')} && ( {tests} ) ]]; then "
                         rf"\builtin cd -- {shlex.quote(folder)}; fi 2>/dev/null")

    def leave_for(self, name: str, needs: Collection[str], up: int = 1) -> None:
        """Go to the folder above if the shell is in the repo and the next
        block begins with `cd <repo>`, as if from there: the repo has no
        `name`, or one (its package) without any of the paths in `needs`,
        while the repo itself has one of them: `cd demo`, `pip install .`.
        `up`: so many folders above, where `name` is the way back to the repo
        (`cd packages/app`), or to one around it."""
        paths = list(dict.fromkeys(needs))[:_MAX_NEEDS]
        above = "../" * up
        here = " || ".join(f"-e {shlex.quote(f'{above}{name}/{p}')}" for p in paths) or "-n ''"
        there = " || ".join(f"-e {shlex.quote(f'{name}/{p}')}" for p in paths) or "-n ''"
        self._go(rf"if [[ $PWD == {shlex.quote(self._repo_folder())} && ( ! -e {shlex.quote(name)} "
                 rf"&& ! -L {shlex.quote(name)} || ( {here} ) && ! ( {there} ) ) ]]; then "
                 rf"\builtin cd {above}; fi 2>/dev/null")

    def folder(self) -> str:
        """Where the shell is, "" if it is gone."""
        if self._dead:
            return ""
        try:
            return _decode(self._ask(r'\builtin printf %s "$PWD"')[1])
        except _ShellGone:
            return ""

    def back_to(self, folders: Collection[str], needs: Collection[str], anyway: bool = False) -> bool:
        """Go back to the nearest of these folders around the shell's that has one of the paths in
        `needs`, if the shell's has none of them, or `anyway`; whether it did."""
        paths = [shlex.quote(p) for p in dict.fromkeys(needs)][:_MAX_NEEDS]
        if self._dead or not folders or not (paths or anyway):
            return False
        here = " || ".join(f"-e {p}" for p in paths) if not anyway else "-n ''"
        there = " || ".join(f"-e $__unrot_d/{p}" for p in paths) if not anyway else "-z ''"
        nearest = " ".join(map(shlex.quote, sorted(set(folders), key=len, reverse=True)))
        try:
            _, out = self._ask(
                rf"{{ [[ {here} ]] || for __unrot_d in {nearest}; do "
                rf'if [[ $PWD == "$__unrot_d"/* && ( {there} ) ]]; then '
                r'\builtin cd -- "$__unrot_d" && \builtin echo went; \builtin break; fi; done; '
                r"\builtin unset __unrot_d; } 2>/dev/null")
        except _ShellGone:
            return False
        return "went" in _decode(out).split()

    def enter_project(self) -> None:
        """Go to a new, empty Python project if the shell is in the repo, or
        in a folder that is no project: where a reader runs `uv add x`."""
        project = shlex.quote(self._project_folder())
        self._go(rf"if [[ $PWD == {shlex.quote(self._repo_folder())} || ! -e pyproject.toml ]]; then "
                 rf"\builtin command mkdir -p {project} && \builtin cd -- {project} && "
                 rf"{{ [[ -e pyproject.toml ]] || {self._pyproject()} >pyproject.toml; }}; "
                 "fi 2>/dev/null")

    def make_project(self, for_python: bool) -> None:
        """The same folder for `cd your-project`, which goes there itself: a git repository
        with nothing in it, but with a `pyproject.toml` if it is `for_python` (`uv add x`)."""
        project = shlex.quote(self._project_folder())
        file = (rf"{{ [[ -e {project}/pyproject.toml ]] || {self._pyproject()} >{project}/pyproject.toml; }}"
                if for_python else "true")
        self._go(rf"\builtin command mkdir -p {project} && {{ [[ -e {project}/.git ]] || "
                 rf"\builtin command git init --quiet {project}; }} && {file} 2>/dev/null")

    def _pyproject(self) -> str:
        return (r"""\builtin printf '%s\n' '[project]' 'name = "my-project"' 'version = "0.1.0"' """
                rf"""'requires-python = ">=3.{self._python}"' 'dependencies = []'""")

    def enter_project_of(self, tool: str) -> None:
        """The same for `npm install x`, `go get x` and `cargo add x`, but only from the
        repo: a folder that the README makes is where it wants the project. npm needs
        none, but in the repo's it installs what that lists, too, and has to make them fit."""
        repo, project = shlex.quote(self._repo_folder()), shlex.quote(self._project_folder())
        # `npm init` says "commonjs", and then `import` fails in a .js file. The package.json that
        # `npm install x` makes for a reader doesn't.
        file, makes = {"npm": ("package.json", r"npm init -y && \builtin command npm pkg delete type"),
                       "go": ("go.mod", "go mod init example.com/my-project"),
                       "cargo": ("Cargo.toml", "cargo init --quiet --vcs none --name my-project")}[tool]
        at_repo = f"$PWD == {repo}{' && -e package.json' * (tool == 'npm')}"
        self._go(rf"if [[ {at_repo} || $PWD == {project} ]]; then \builtin command mkdir -p {project} && "
                 rf"\builtin cd -- {project} && {{ [[ -e {file} ]] || {{ \builtin command {makes}; }}; }}; "
                 "fi >/dev/null 2>&1")

    def step_aside(self, back: bool = False) -> None:
        """From the repo to a folder with nothing in it, for one step that isn't about the repo, or `back`."""
        repo = shlex.quote(self._repo_folder())
        aside = shlex.quote(f"{self.home.rstrip('/')}/.unrot/aside")
        here, to = (aside, repo) if back else (repo, aside)
        self._go(rf"if [[ $PWD == {here} ]]; then \builtin command mkdir -p {aside} && "
                 rf"\builtin cd -- {to}; fi 2>/dev/null")

    def leave_project(self) -> None:
        """Back to the repo, for the parts of a README about working on it."""
        self._go(rf"if [[ $PWD == {shlex.quote(self._project_folder())}* ]]; then "
                 rf"\builtin cd -- {shlex.quote(self._repo_folder())}; fi 2>/dev/null")

    def leave_project_for(self, needs: Collection[str], anyway: bool) -> None:
        """Back to the repo if only that has one of the paths that the next block `needs`, or `anyway`."""
        self._leave_if_only_there(self._project_folder(), needs, anyway)

    def pick_project(self, uses: Collection[str], needs: Collection[str]) -> None:
        """Go to the reader's project if that has one of the paths that the next block
        `uses`, else back to the repo, or if only the repo has one of those that it
        `needs`. Not from another folder, also not from one that was made in either."""
        repo, project = shlex.quote(self._repo_folder()), shlex.quote(self._project_folder())
        there = " || ".join(f"-e {project}/{shlex.quote(p)}" for p in list(uses)[:_MAX_NEEDS]) or "-n ''"
        self._go(rf"if [[ $PWD == {repo} || $PWD == {project} ]]; then if [[ {there} ]]; then "
                 rf"\builtin cd -- {project}; else \builtin cd -- {repo}; fi; fi 2>/dev/null")
        self._leave_if_only_there(self._project_folder(), needs)

    def look(self, command: str, timeout: float = 30) -> str:
        """What a command prints that is given the README's folder and environment as they are now, "" if the
        shell is gone. In a bash of its own, so it changes nothing there: no `cd`, no variable."""
        if self._dead:
            return ""
        try:
            return _decode(self._ask(
                rf"(\builtin command timeout -k 1 {timeout:g} bash --norc -c {shlex.quote(command)} "
                rf"</dev/null 2>/dev/null) || \builtin :", timeout + 10)[1])
        except (SessionError, _ShellGone):
            self._dead = True
            return ""

    def commands_of(self, names: Collection[str], in_folder: bool = False) -> tuple[str, ...]:
        """The commands of these packages, of the ones that the README
        installed for its Python, or as a tool of its own. `in_folder`: or in the `.venv` there."""
        if self._dead or not names:
            return ()
        try:
            _, out, _, _ = self._control(commands_command(names, in_folder), timeout=30)
        except (SessionError, _ShellGone):
            self._dead = True
            return ()
        return read_commands(_decode(out))

    def lacks(self, names: Collection[str]) -> set[str]:
        """The names that are no command in the shell; none if it is gone."""
        if self._dead:
            return set()
        words = " ".join(shlex.quote(name) for name in names)
        try:
            _, out = self._ask(rf"for __unrot_n in {words}; do "
                               r'\builtin type -- "$__unrot_n" >/dev/null 2>&1 || '
                               r'\builtin printf "%s\n" "$__unrot_n"; done; \builtin unset __unrot_n')
        except _ShellGone:
            return set()
        return set(names) & set(_decode(out).split("\n"))

    def packages_of(self, names: Collection[str]) -> tuple[str, ...]:
        """Those of these packages that the README installed for its Python."""
        if self._dead or not names:
            return ()
        try:
            return read_packages(_decode(self._control(commands_command(names), timeout=30)[1]))
        except (SessionError, _ShellGone):
            self._dead = True
            return ()

    def old_release(self, name: str) -> OldRelease | None:
        """The release of this package that the README installed for its
        Python, if PyPI has a newer one that needs another Python."""
        if self._dead:
            return None
        try:
            status, out, _, _ = self._control(release_command(name), timeout=30)
        except (SessionError, _ShellGone):
            self._dead = True
            return None
        self._dead = status is None  # it still runs
        if (got := read_release(_decode(out))) is None:
            return None
        told = self._ask_pypi(_ASK_NEWER, name, got.version, got.python).rstrip("\n").split("\t")
        return OldRelease(got, told[1], told[2]) if told[0] == "newer" and len(told) == 3 else None

    def try_import(self, names: Collection[str]) -> Import | None:
        """Import the first of these packages that the README installed for
        its Python, in the shell as the README left it. None if there is
        none, or no answer."""
        if self._dead or not names:
            return None
        try:
            status, out, _, _ = self._control(import_command(names), timeout=IMPORT_TIMEOUT)
        except (SessionError, _ShellGone):
            self._dead = True
            return None
        self._dead = status is None  # it still runs
        return read_import(_decode(out))

    def try_start(self, names: Collection[str], programs: Collection[str], modules: Collection[str],
                  timeout: float, package: str = "", start: AppStart | None = None) -> list[Start]:
        """Those of these programs and modules of the project's own package that can't even be loaded, or
        `start`ed as an app does it, in the shell as the README left it, or in an environment that has
        nothing but this `package`."""
        if self._dead or not programs and not modules and start is None:
            return []
        command = start_command(names, programs, modules, start)
        command = apart(package, command) if package else command
        try:
            status, out, _, _ = self._control(command, timeout=timeout)
        except (SessionError, _ShellGone):
            self._dead = True
            return []
        self._dead = status is None  # it still runs
        starts = read_starts(_decode(out))
        if package and starts:
            # pip may have brought an old release, if the newest is for another Python or system.
            name = package.partition("[")[0]
            newest = read_extras(self._ask_pypi(_ASK_PYPI, name))
            if newest is None or read_own_versions(_decode(out)).get(package_name(name)) != newest.version:
                return []
        return starts

    def refusals(self, asked: list[Call], timeout: float) -> list[Refusal]:
        """Those of these lines that the project's own programs don't take, whatever the reader fills in."""
        if self._dead or not asked:
            return []
        try:
            status, out, _, _ = self._control(ask_command(asked), timeout=timeout)
        except (SessionError, _ShellGone):
            self._dead = True
            return []
        self._dead = status is None  # it still runs
        return read_refusals(_decode(out), asked)

    def check_examples(self, names: Collection[str], examples: list[Example], timeout: float) -> str:
        """What the examples use that the repo's package, by one of these names, doesn't have, if the README
        installed it for its Python: for usage.examples_notes()."""
        if self._dead:
            return ""
        try:
            # The command ends itself first, so that the shell can go on.
            command = examples_command(names, examples, timeout)
            status, out, _, _ = self._control(command, timeout=timeout + 10)
        except (SessionError, _ShellGone):
            self._dead = True
            return ""
        self._dead = status is None  # it still runs
        return _decode(out)

    def _project_folder(self) -> str:
        return f"{self.home.rstrip('/')}/my-project"

    def _repo_folder(self) -> str:
        """Where the shell starts."""
        within = self.checkout.within if self.checkout and self.start_in_repo else ""
        return f"{self._top_folder()}/{within}".rstrip("/")

    def _top_folder(self) -> str:
        """The top of the repo that the shell starts in, or in a folder of."""
        home, co = self.home.rstrip("/"), self.checkout
        return f"{home}/{co.top_name or co.name}" if co and self.start_in_repo else home

    def _go(self, command: str, timeout: float = 30) -> None:
        """As in leave_repo(), whatever the README has done to the shell."""
        if self._dead:
            return
        try:
            self._ask(command, timeout)
        except _ShellGone:
            pass

    def _ran_out_of_memory(self) -> int:
        """How often the kernel killed a process for the memory limit."""
        try:
            out = self._docker(
                "exec", "-u", "root", self.container_id or "", "sh", "-c",
                "cat /sys/fs/cgroup/memory.events /sys/fs/cgroup/memory/memory.oom_control 2>/dev/null || :",
                timeout=30)
        except SessionError:
            return self._oom_kills + self._died_of_memory()
        found = re.search(r"^oom_kill (\d+)$", out, re.MULTILINE)
        return int(found[1]) if found else 0

    def _died_of_memory(self) -> bool:
        """Whether the container is gone because it hit its memory limit. On
        gVisor the kernel sees one process, the sandbox, and kills it whole.
        With --rm there is nothing left to inspect, but Docker's events tell.
        They can come a moment after the end, so wait for them."""
        try:
            out = self._docker(
                "events", "--since", "1", "--until", f"{time.time() + 2:.0f}", "--format", "{{.Action}}",
                "--filter", f"container={self.container_id}", "--filter", "event=oom",
                "--filter", "event=die", timeout=30)
        except SessionError:
            return False
        return {"oom", "die"} <= set(out.split())

    def _with_memory(self, result: BlockResult) -> BlockResult:
        # After each block: a kill in one that passed isn't the next one's.
        if self.container_id is None:
            return result
        before, self._oom_kills = self._oom_kills, self._ran_out_of_memory()
        result = replace(result, out_of_memory=not result.ok and self._oom_kills > before)
        if result.shell_exited and not result.out_of_memory:
            # Docker or gVisor went down, which isn't the README's doing.
            # Raises if the container is no more.
            if self._docker("inspect", "-f", "{{.State.Running}}", self.container_id).strip() != "true":
                raise SessionError("the container stopped while the README ran")
        return result

    # -- running blocks --------------------------------------------------

    def run(self, text: str, timeout: float = 600, install_timeout: float | None = None) -> BlockResult:
        """Run a block. If it still installs something after `timeout`
        seconds, it goes on, for up to `install_timeout` in all. Once nothing
        is being installed, what is left of it gets `timeout` seconds."""
        return self._with_memory(self._run(text, timeout, install_timeout))

    def _run(self, text: str, timeout: float, install_timeout: float | None) -> BlockResult:
        timeout = _check_seconds("timeout", timeout)
        if install_timeout is not None:
            install_timeout = _check_seconds("install_timeout", install_timeout)
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        self._count += 1
        path = self._path = f"{BLOCK_DIR}/block_{self._count}_{secrets.token_hex(4)}.sh"
        self._first_path = self._first_path or path
        self._step_path = self._step_path or path
        at_last, at_now = f"{BG_DIR}/{self._count}.last", f"{BG_DIR}/{self._count}.at"
        start = time.monotonic()
        self._serves, self._port_since, self._screen_since, self._draws = None, {}, None, False
        self._asks_again = False
        text = text.replace("\r\n", "\n")
        script, replaced = _as_in_a_terminal(text)
        downloader = _pipes_download(text)
        marker = _marker(at_last)
        # Writing the file is plumbing with its own time limit: a block with
        # a tiny budget left must time out as a block, not fail to start.
        try:
            before = _before(self._docker(
                "exec", "-i", "-u", "root", self.container_id, "sh", "-c",
                f'umask 022 && cat > "$1" && chmod 444 "$1" && {_READ_PORTS}; echo /proc/[0-9]*', "sh", path,
                input=_note_each(_note_the_last(script, marker), at_now).encode(), timeout=60,
            ).encode())
        except SessionError:
            if not self._died_of_memory():
                raise
            # A server from an earlier block took the container down since.
            self._dead = True
            return BlockResult(137, "", None, time.monotonic() - start, shell_exited=True)
        with self._cond:
            # Output past the buffer limit is dropped, but bash's error
            # messages in it are still needed for the verdict.
            self._error_pattern, self._dropped_errors, self._text = _error_pattern(path), [], text

        try:
            rc, out, truncated, ended = self._control(
                _RUN_BLOCK.format(path=path, options="-o pipefail" if downloader else ""),
                timeout=_Limit(max(0.1, timeout - (time.monotonic() - start)),
                               start + install_timeout if install_timeout is not None else None,
                               lambda: self._installing(before)),
                status='"$__unrot_rc $__unrot_line/$__unrot_pipe"',
                serving=lambda: self._web_server(before) or self._draws_unseen(
                    before, time.monotonic() - max(start, self._last_output))
                or self._redraws() and not self._installing(before) or self._asks_in_vain(text, at_now),
            )
        except _ShellGone:
            with self._cond:
                truncated = self._dropped
                rc, out, ended = None, self._take_all_locked(), True
        duration = time.monotonic() - start
        # bash quotes the line of a syntax error, with what unrot put there.
        for added in (_and(marker), marker, _BEFORE_SERVER):
            out = out.replace(added.encode(), b"")
        out = _NOTE.sub(b"", out)
        for command, instead in replaced:
            out = out.replace(instead.encode(), command.encode())
        out = _on_own_lines(path, _without_notices(out))
        output = _tail(out, truncated)
        truncated = truncated or len(out) > MAX_OUTPUT
        with self._cond:
            errors = self._dropped_errors + _bash_errors(path, out)
            self._error_pattern = None
        errors = self._without_stopped(text, errors)
        if ended:  # the block ran `exit` (or bash died)
            assert self._proc is not None
            code = self._proc.wait()
            self._dead = True
            # bash names the line when it dies on an error (`set -u`). The
            # last mention is the fatal one; earlier ones were survived. A
            # handled line (`nope || true`) isn't one to blame for an `exit 1`.
            fatal = _real_errors(text, errors)
            return BlockResult(code, output, fatal[-1] if fatal else None, duration,
                               shell_exited=True, truncated=truncated)
        if rc is None:
            real = _real_errors(text, errors)
            at_line = self._line_now(at_now)
            screen = self._screen_since is not None and not real
            if self._serves is not None and (last := self._new_terminal(at_last)) is not None:
                if real:  # a failure, as if the server had ended well
                    return replace(_result("0", text, errors, output, duration), truncated=truncated,
                                   port=self._serves, kept_terminal=True, at_line=at_line)
                return BlockResult(0 if last else None, output, None, duration, truncated=truncated,
                                   port=self._serves, kept_terminal=True, lines_left=not last,
                                   at_line=at_line)
            # Not "still serving" either after an error: it didn't do what it should.
            port = None if real or screen else min(self._new_ports(before), default=None)
            went_on = self._interrupt(before, at_last)
            if not went_on:
                self.close()
            return BlockResult(None, output, real[0] if real else None, duration, timed_out=True,
                               truncated=truncated, port=port, went_on=went_on, at_line=at_line,
                               full_screen=screen, no_screen=self._draws,
                               asks_again=self._asks_again)
        rc, _, pipe = rc.partition("/")
        if rc.startswith("interrupted "):
            rc = _interrupted(text, rc.partition(" ")[2] or str(self._line_now(at_now) or ""))
        if downloader and pipe in _STOPPED_READING[downloader]:
            rc = "0 "  # the script had what it needed before its end
        if rc == "0 " and (dead := _dead_download(text, out)) is not None:
            rc = f"1 {dead}"
        return replace(_result(rc, text, errors, output, duration), truncated=truncated)

    def _without_stopped(self, text: str, errors: list[tuple[int, bytes]]) -> list[tuple[int, bytes]]:
        """bash's errors without those about a job that another line's command stopped, such as `./stop.sh`.
        But if memory ran out, that is what ended it."""
        left = [(n, msg) for n, msg in errors if not _ended_by_another(text, n, msg)]
        return errors if left == errors or self._ran_out_of_memory() > self._oom_kills else left

    def _line_now(self, at_now: str) -> int | None:
        """The script line of the command that the block is at (_note_each)."""
        try:
            told = self._docker("exec", self.container_id or "", "cat", at_now, timeout=30).strip()
        except SessionError:
            return None
        return int(told) if told.isdecimal() else None

    def _installing(self, before: _Before) -> bool:
        """Whether something that started since is an install that still runs."""
        try:
            told = self._docker("exec", "-u", "root", self.container_id or "", "sh", "-c", _COMMANDS,
                                timeout=30)
        except SessionError:
            return False
        return _installs_now(told, before.pids)

    def _new_ports(self, before: _Before) -> set[int]:
        """The ports that are open now and weren't before the block, which is
        still running."""
        try:
            now = self._docker("exec", "-u", "root", self.container_id or "", "sh", "-c", _READ_PORTS,
                               timeout=30)
        except SessionError:
            return set()
        return self._own_ports(_listeners(now.encode()), before)

    def _own_ports(self, listening: dict[int, set[str]], before: _Before) -> set[int]:
        """The new ports, without those that a job of an earlier block or line
        opened only now. A port stays in if nothing tells whose it is (gVisor
        may not), or if it is a daemon's: Gradle's runs the server for us."""
        new = {port: inodes for port, inodes in listening.items() if port not in before.ports}
        if not new:
            return set()
        try:
            parents, holders = self._processes()
        except SessionError:
            return set(new)

        # By process, whether an earlier block started it; None if it isn't below a shell of ours.
        known: dict[int, bool | None] = {**dict.fromkeys(self._kept_pids, True), int(self._shell_pid): False}

        def earlier(pid: int) -> bool | None:
            return _from_parents(pid, parents, known, lambda pid, above: (
                None if above is None else above or pid in before.pids))

        ours = {inode for inode, pids in holders.items() if not all(map(earlier, pids))}
        return {port for port, inodes in new.items()
                if inodes & ours or not inodes & holders.keys()}

    def _web_server(self, before: _Before) -> bool:
        """Whether the running block has a new port that answers HTTP. Only a
        port isn't enough: a training run opens one for its workers."""
        now = time.monotonic()
        self._port_since = {port: self._port_since.get(port, now) for port in self._new_ports(before)}
        # A job with a dashboard has such a port too, but goes on talking.
        due = [(since, port) for port, since in self._port_since.items()
               if now - max(since, self._last_output) >= HOLDS]
        if not due:
            return False
        port = min(due)[1]  # one at a time, as each may take a while
        try:
            answer = self._docker("exec", self.container_id or "", "bash", "-c", _ASK_HTTP, "bash", str(port),
                                  timeout=30)
        except SessionError:
            return False
        if "HTTP/" in answer:
            self._serves = port
            return True
        self._port_since[port] = time.monotonic()  # ask again later
        return False

    def _draws_unseen(self, before: _Before, quiet: float) -> bool:
        """Whether something that started since draws with SDL, and says nothing."""
        if quiet < DRAWS:
            return False
        try:
            # As in _processes: not even root may look into another user's.
            told = "".join(self._docker("exec", *user, self.container_id or "", "sh", "-c", _HAS_SDL,
                                        timeout=30) for user in ((), ("-u", "root")))
        except SessionError:
            return False
        self._draws = any(int(pid) not in before.pids for pid in told.split() if pid.isdecimal())
        return self._draws

    def _redraws(self) -> bool:
        """Whether a full-screen program goes on drawing (`watch date`): it waits
        for its keys as much as one that is still. Not one that writes line after
        line there: it may be at work."""
        now = time.monotonic()
        return (self._screen_since is not None and now - self._screen_since >= DRAWS
                and now - self._drawn < HOLDS)

    def _asks_in_vain(self, text: str, at_now: str) -> bool:
        """Whether a script of the running block goes round a question that gets no answer."""
        with self._cond:
            tail = bytes(self._buf[-MAX_OUTPUT:])
        self._asks_again = asks_again(tail) and (
            _READS.search(self.script_of(text, self._line_now(at_now))) is not None)
        return self._asks_again

    def script_of(self, text: str, at: int | None) -> str:
        """The text of the shell scripts that the command on this 1-based line runs, or
        any command if it isn't known. Read from where the shell is, which may be busy."""
        if self._dead:
            return ""
        lines, found = text.split("\n"), []
        first, end = command_from(text, at) or (0, 0 if at is not None else len(lines))
        for name in _scripts_run("\n".join(lines[first:end])):
            try:
                found.append(self._docker("exec", self.container_id or "", "sh", "-c",
                                          'cd "/proc/$1/cwd" && [ -f "$2" ] && head -c 100000 -- "$2"', "sh",
                                          self._shell_pid, name, timeout=30))
            except SessionError:
                continue
        return "\n".join(found)

    def _new_terminal(self, at_last: str) -> bool | None:
        """Leave the shell to the server that it runs, and go on in a new one,
        with the same folder and environment: a reader's second terminal.
        Whether the server is the block's last command; None if the new
        shell didn't come up."""
        assert self._proc is not None and self._reader is not None
        kept = self._proc, self._reader
        try:
            last = self._docker("exec", self.container_id or "", "sh", "-c",
                                '[ ! -e "$1" ] || echo yes', "sh", at_last).strip() == "yes"
            self._open_shell(["bash", "--noprofile", "--norc", "-c", _SAME_PLACE, "bash", self._shell_pid,
                              at_last], self.home)
            self._kept.append(kept)
            self._kept_pids.add(int(self._shell_pid))
            if self._serves is not None:
                self._terminals[self._serves] = int(self._shell_pid)
            self._setup_shell()
        except (SessionError, _ShellGone):
            return None
        return last

    def _interrupt(self, before: _Before, at_last: str) -> bool:
        """Stop a block that goes on for ever, an animation say, and go on in
        a new shell where it stood; whether that worked. What earlier blocks
        left running stays, and so does the old shell, but paused: they may
        print to it."""
        old = self._shell_pid
        self._serves = None
        kill = ("exec", "-u", "root", self.container_id or "", "sh", "-c")
        try:
            # Or it runs what comes after the command, if that ends now. That one
            # waits too: the new shell reads from it where it stood.
            self._docker(*kill, _PAUSE, "sh", old, *map(str, before.pids), timeout=30)
            if self._new_terminal(at_last) is None:
                return False
            pids = _below(int(old), self._processes()[0], before.pids)[1:]
            self._docker(*kill, 'kill -KILL "$@" 2>/dev/null; :', "sh", *map(str, pids), timeout=30)
        except SessionError:
            return False
        return True

    def hides(self, url: str) -> bool:
        """Whether GitHub wants a login for this repository while it serves a
        public one: it's private, or not there. When GitHub is down, slows us
        down or can't be reached, the public one doesn't come either."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        look = 'GIT_TERMINAL_PROMPT=0 git -c credential.helper= ls-remote "$1" HEAD 2>&1'
        try:
            told = self._docker("exec", self.container_id, "sh", "-c", f"{look}; :", "sh", url, timeout=60)
            if not _WANTS_LOGIN.search(told):
                return False
            public = self._docker("exec", self.container_id, "sh", "-c", f"{look}; :", "sh", _PUBLIC,
                                  timeout=60)
        except SessionError:
            return False
        return re.search(r"^[0-9a-f]{40}\s+HEAD$", public, re.MULTILINE) is not None

    def shows(self, url: str) -> bool:
        """Whether GitHub surely shows this repository to a stranger. Not if Git can't ask, as when the
        README has it use SSH for GitHub."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        look = 'GIT_TERMINAL_PROMPT=0 git -c credential.helper= ls-remote "$1" HEAD 2>&1; :'
        try:
            told = self._docker("exec", self.container_id, "sh", "-c", look, "sh", url, timeout=60)
        except SessionError:
            return False
        return re.search(r"^[0-9a-f]{40}\s+HEAD$", told, re.MULTILINE) is not None

    def lacks_extra(self, name: str, version: str, extra: str) -> bool:
        """Whether this is the newest version on PyPI, and has no such extra.
        An older one may be there for its Python version, or from an earlier
        step."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        told = self._ask_pypi(_ASK_PYPI, name)
        newest = read_extras(told)
        return newest is not None and newest.version == version and newest.lacks(extra)

    def is_newest(self, name: str) -> bool:
        """Whether what is installed of this package is its newest release on PyPI."""
        mine = self.extras_of(name)
        newest = read_extras(self._ask_pypi(_ASK_PYPI, name)) if mine else None
        return mine is not None and newest is not None and newest.version == mine.version

    def extras_of(self, name: str) -> Extras | None:
        """Which extras this package has, as the README installed it."""
        if self._dead:
            return None
        try:
            status, out, _, _ = self._control(extras_command(name, self._repo_folder(), TEMPLATE_DIR),
                                              timeout=30)
        except (SessionError, _ShellGone):
            self._dead = True
            return None
        self._dead = status is None  # it still runs
        return read_extras(_decode(out))

    def on_pypi(self, requirement: str) -> tuple[str, ...]:
        """What PyPI says of a package that pip found nowhere (_ASK_INDEX), as pip says the same if
        PyPI is down, slows us down or turns us away. Empty if that tells nothing new."""
        if self._dead:
            return ()
        # In the README's shell, with the Python that its pip is for: another one may get other files. An
        # environment without a pip of its own (`uv venv`) leaves `pip` to the next Python on the PATH.
        script, need = shlex.quote(_ASK_INDEX), shlex.quote(requirement)
        ask = (r"""(\builtin type -aP python3 | while IFS= \builtin read -r py; do
            \builtin command timeout -k 1 5 "$py" -I -c 'import pip' </dev/null || \builtin continue
            """
               rf"""\builtin command timeout -k 1 {_ASK_TIME} "$py" -I -c {script} {need} </dev/null ||
                [[ $? != 124 && $? != 137 ]] || \builtin echo down
            \builtin break; done) 2>/dev/null || \builtin :""")
        try:
            _, told = self._ask(ask, timeout=2 * _ASK_TIME)
        except _ShellGone:
            return ()
        return tuple(_decode(told)[:100].split()[:3])  # `python3` may be any program

    def apt_is_down(self) -> bool:
        """Whether Ubuntu's own servers give no package lists now. `apt update` only warns then, and exits 0.
        Asked in a folder of its own, so that nothing changes for later steps, and only for the small file
        that each list of packages starts from."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        look = ('d=$(mktemp -d) && mkdir "$d/partial" && LC_ALL=C '
                f'timeout -k 1 {_ASK_TIME} apt-get -o Dir::State::lists="$d" -o APT::Sandbox::User=root '
                '-o Acquire::Retries=0 -o Acquire::http::Timeout=5 -o Acquire::https::Timeout=5 '
                # Not for records that Ubuntu doesn't have: a slow name server would take all the time.
                '-o Acquire::EnableSrvRecords=false '
                '-o Acquire::IndexTargets::deb::Packages::DefaultEnabled=false '
                '-o Acquire::IndexTargets::deb::Translations::DefaultEnabled=false update 2>&1; '
                'rm -rf "$d"')
        try:
            told = self._docker("exec", "-u", "root", self.container_id, "sh", "-c", look,
                                timeout=2 * _ASK_TIME)
        except SessionError:
            return False
        return _NOT_FETCHED.search(told) is not None

    def processor_of(self, program: str = "") -> str:
        """The processor that a Linux program is for, as seen from where the shell is: `demo` on the PATH or
        `./demo`. "" if it isn't there or is no such program, such as an archive. Without a name, that of
        this machine (its own shell)."""
        if self._dead:
            return ""
        file = '"$BASH"' if not program else shlex.quote(program) if "/" in program else (
            rf'"$(\builtin type -P -- {shlex.quote(program)})"')
        try:
            # Of a pipe or a device, `od` might wait for ever.
            _, out = self._ask(rf"[[ ! -f {file} ]] || "
                               rf"\builtin command od -An -tu1 -N20 -- {file} 2>/dev/null")
        except _ShellGone:
            return ""
        return of_program(int(n) for n in _decode(out).split() if n.isdecimal() and int(n) < 256)

    def expanded(self, address: str) -> str:
        """An address from the README with the values that its variables have in the shell. It comes from
        processor.asked_address, so it runs nothing but `uname` and the like."""
        if self._dead:
            return ""
        try:
            _, out = self._ask(rf"""\builtin printf '%s' "{address}" 2>/dev/null""")
        except _ShellGone:
            return ""
        return _decode(out)

    def is_there(self, address: str) -> bool:
        """Whether a download is there, without getting it."""
        try:
            self._docker("exec", self.container_id or "", "curl", "-fsIL", "-o", "/dev/null", "--max-time",
                         "10", "--", address, timeout=30)
        except SessionError:
            return False
        return True

    def turns_away(self, address: str) -> bool:
        """Whether a server can't be reached, or won't answer now what anyone may ask it. Asked three times:
        behind a proxy with many addresses, it may turn only some of them away."""
        try:
            told = self._docker("exec", self.container_id or "", "sh", "-c",
                                "for i in 1 2 3; do curl -sL -o /dev/null -w '%{http_code}\\n' --max-time 5 "
                                "-- \"$1\"; done; :", "sh", address, timeout=30)
        except SessionError:
            return False
        return re.search(r"^(?:000|403|407|429|5\d\d)$", told, re.MULTILINE) is not None

    def ask_registries(self, questions: Collection[str]) -> str:
        """What PyPI and npm say of these packages (registry.py), "" if there is no answer in time."""
        if self.container_id is None:
            return ""
        try:
            return self._docker("exec", self.container_id, "sh", "-c",
                                f'timeout -k 1 {_REGISTRY_TIME} python3 -I -c "$@" 2>/dev/null; :', "sh",
                                _ASK_REGISTRIES, *questions, timeout=2 * _REGISTRY_TIME)
        except SessionError:
            return ""

    def _ask_pypi(self, script: str, *args: str) -> str:
        """What this script prints in the container, "" if PyPI doesn't answer."""
        try:
            return self._docker("exec", self.container_id or "", "sh", "-c",
                                'python3 -I -c "$@" 2>/dev/null; :', "sh", script, *args, timeout=60)
        except SessionError:
            return ""

    def answer(self, text: str, failed_line: int, timeout: float = ANSWER_TIME,
               asked: Collection[str] = ()) -> BlockResult | None:
        """Run the command on this 1-based script line again, which wanted an
        answer, and press Enter at each question; then the lines after it.
        None if it didn't pass like that, or came to none of the questions
        `asked`, if there are any: then it did something else. It runs in a shell of its own, so
        a command that changes this one isn't tried."""
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        start = time.monotonic()
        lines = text.replace("\r\n", "\n").split("\n")
        found = next(((a, b) for a, b in statements("\n".join(lines)) if a < failed_line <= b), None)
        if found is None:
            return None
        first, end = found
        command = "\n".join(lines[first:end])
        if _CHANGES_SHELL.search(command):
            return None
        where = f"{BG_DIR}/{self._count}.env"
        try:
            if self._uses_unexported(command):
                return None  # it would be another command
            self._ask(rf'{{ \builtin export -p; \builtin printf "cd -- %q\n" "$PWD"; }} >|{where}')
            self._docker("exec", "-i", self.container_id, "sh", "-c", 'cat > "$1"', "sh", f"{where}.cmd",
                         input=command.encode() + b"\n")
            said = _Said(f"{where}.cmd", command, asked)
            code, output = press_enter(
                [self.docker, "exec", "-i", self.container_id, "bash", "-c", _IN_A_TERMINAL, "bash", where],
                min(timeout, ANSWER_TIME), each=said.look)
            if code is None:  # only the `docker exec` is gone
                self._docker("exec", "-u", "root", self.container_id, "sh", "-c", _STOP_SESSION, "sh",
                             f"{where}.pid", timeout=30)
        except (SessionError, _ShellGone):
            return None
        if code != 0 or called_off(output) or _real_errors(command, said.errors) or not said.came_to:
            # A process killed for its memory here isn't the next block's.
            self._oom_kills = self._ran_out_of_memory()
            return None
        # Blank lines in front, so the line numbers stay the block's.
        rest = "\n" * end + "\n".join(lines[end:])
        left = max(1.0, timeout - (time.monotonic() - start))
        result = self.run(rest, left) if rest.strip() else BlockResult(0, "", None, 0.0)
        return replace(result, output=_tail((output + result.output).encode()), answered=True,
                       duration=time.monotonic() - start)

    def _uses_unexported(self, command: str) -> bool:
        """Whether the command needs something of this shell that isn't in its
        environment: a variable, a function or an alias."""
        listed = [_decode(self._ask(rf"\builtin compgen {kind}")[1]).split()
                  for kind in ("-v", "-e", "-A function", "-a")]
        variables, exported, functions, aliases = map(set, listed)
        if aliases:
            aliases -= set(_COLORED.findall(_decode(self._ask(r"\builtin alias")[1])))
        used = set(re.findall(r"\$\{?[#!]?(\w+)", command))
        # A loop's or an assignment's own.
        used -= {a or b for a, b in re.findall(r"\bfor\s+(\w+)\s|(?<![\w-])(\w+)=", command)}
        # conda's functions only pass on to the program of the same name, except for `activate`.
        return (any(name in variables - exported and not _OF_BASH.fullmatch(name) for name in used)
                or bool(set(re.findall(r"[\w.:+-]+", command)) & (functions - CONDAS | aliases)))

    def run_server(self, text: str, server_line: int, timeout: float = 600,
                   wait: float = SERVER_WAIT, guessed: bool = False,
                   install_timeout: float | None = None, detached: bool = False,
                   may_end: bool = False) -> BlockResult:
        """Run a block whose last command, from 0-based script line
        `server_line` on, starts a dev server. The lines before it run as
        usual; the server runs in the background in this same shell (so it
        sees the block's cd, venv and variables), with its output in a log
        under BG_DIR, and the block passes once a TCP port that wasn't
        listening when the server was launched starts listening and the
        server is still up. It fails if the server exits first, or if no
        port shows up within `wait` seconds (or the block's timeout); the
        server's log tail is then added to the output.

        With `guessed`, the command may not be a server at all. One that
        exits 0 without listening is then an ordinary block that finished,
        and one that does neither has the block's whole timeout.

        With `detached`, the command has an `&` of its own, and stays the job
        that `kill %1` and `$!` mean. A reader's shell goes on at once, so only
        a server that exits with an error fails: one that has no port after
        DETACHED_WAIT seconds, or ends well, is left alone.

        With `may_end`, it most often is one, but may also be a program that
        finishes, as with `guessed`, or a watcher, which runs out of time.

        `install_timeout` is as for run(), for the server too: `uv run app`
        installs first.

        The server keeps running for later blocks (`curl localhost:8000`)
        and dies with the container."""
        return self._with_memory(self._run_server(text, server_line, timeout, wait, guessed, install_timeout,
                                                  detached, may_end))

    def _run_server(self, text: str, server_line: int, timeout: float, wait: float,
                    guessed: bool, install_timeout: float | None, detached: bool,
                    may_end: bool) -> BlockResult:
        timeout = _check_seconds("timeout", timeout)
        wait = _check_seconds("wait", wait)
        if self._dead or self.container_id is None:
            raise RuntimeError("session is not running")
        start = time.monotonic()
        log = f"{BG_DIR}/{self._count + 1}.log"
        lines = text.replace("\r\n", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        if not 0 <= server_line < len(lines):
            raise ValueError(f"server_line {server_line} is outside the block")
        # Added to the server's own line, so line numbers stay the block's.
        # The ports are read here, after the setup lines: one of those may
        # start a service of its own.
        settles = guessed or _LISTENS_FIRST.search("\n".join(lines[server_line:])) is not None
        lines[server_line] = _BEFORE_SERVER + "{ " + lines[server_line]
        if re.search(r"(?<!\\)(?:\\\\)*\\$", lines[-1]):
            lines.append("")  # or the backslash would join what comes next to the command
        # A group, so the whole command (continuation lines included) goes
        # to the background; its fds are the log and /dev/null only, so it
        # can't hold the control shell's pipe open or read its input.
        lines.append(f"}} >{log} 2>&1 </dev/null {OUT_FD}>&-{';' if detached else ' &'} "
                     r"__unrot_bg=$!; \builtin export -n __unrot_bg")
        result = self._run("\n".join(lines) + "\n", timeout, install_timeout)
        if not result.ok:
            return result
        last = start + install_timeout if install_timeout is not None else None
        now = time.monotonic()
        allowed = max(0.0, start + timeout - now)
        if not allowed and last is not None:  # the lines before it took longer, as they installed something
            allowed = max(0.0, min(timeout, last - now))
        try:
            most = DETACHED_WAIT if detached else wait
            port, code, error = self._await_server(allowed if guessed else min(most, allowed), guessed,
                                                   last, log, detached or may_end, settles)
            if port is not None:
                # The reader has it in another terminal: a `wait` in a later block isn't for it.
                forget = "" if detached else r'; \builtin disown "$__unrot_bg" 2>/dev/null'
                pid = self._ask(rf'\builtin echo "$__unrot_bg"{forget}')[1].decode().strip()
                self._servers[port] = pid
                return self._with_log_errors(
                    replace(result, port=port, duration=time.monotonic() - start), text, log)
            if detached and (error is None or code is None):
                return self._with_log_errors(replace(result, duration=time.monotonic() - start), text, log)
            if error is None or code is None:
                return self._not_a_server(text, result, log, start, server_line + 1 if code is None else None)
            # A guessed one that never listened may be no server at all.
            section = self._log_tail(log, titled=not (guessed and error.endswith("before listening")))
            if detached and (to := _WRITES_TO.search("\n".join(lines[server_line:-1]))):
                section += self._log_tail(to[1], titled=False)
            self._stop_server()
        except _ShellGone:  # e.g. the server killed its parent
            assert self._proc is not None
            exit_code = self._proc.wait()
            self._dead = True
            return replace(result, exit_code=exit_code, shell_exited=True, duration=time.monotonic() - start)
        output = result.output
        if output and not output.endswith("\n"):
            output += "\n"
        return replace(result, exit_code=code, server_error=error, duration=time.monotonic() - start,
                       output=_tail((output + section).encode()))

    def _not_a_server(self, text: str, result: BlockResult, log: str, start: float,
                      still_at: int | None) -> BlockResult:
        """The result of a block whose last command was taken for a server,
        but finished or, `still_at` its line, ran out of time like any other."""
        _, raw = self._ask(rf"\builtin command tail -c {MAX_OUTPUT + 1} {log} 2>/dev/null")
        out = result.output.encode() + raw
        output, truncated = _tail(out, result.truncated), result.truncated or len(out) > MAX_OUTPUT
        duration = time.monotonic() - start
        if still_at is not None:
            self._stop_server()
            return BlockResult(None, output, None, duration, timed_out=True, truncated=truncated,
                               went_on=True, at_line=still_at, no_screen=self._draws)
        # Exit 0, but bash may have printed an error about the command.
        errors = _bash_errors(self._path, self._log_errors(log))
        return replace(_result("0", text, errors, output, duration), truncated=truncated)

    def _with_log_errors(self, result: BlockResult, text: str, log: str) -> BlockResult:
        """The result of a block whose server is up, unless bash printed an error about its command, as in
        `KEY="$(nope)" npm start`: then it fails, as any block does."""
        said = self._log_errors(log)
        errors = _bash_errors(self._path, said)
        if not _real_errors(text, errors):
            return result
        return replace(_result("0", text, errors, _tail(result.output.encode() + said), result.duration),
                       truncated=result.truncated, port=result.port)

    def _log_errors(self, log: str) -> bytes:
        """The lines with bash's errors in a server's log, however long that is."""
        return _on_own_lines(self._path, self._ask(
            rf"\builtin command timeout 10 grep -aF -m {_KEPT_ERRORS} -- {self._path}: {log} 2>/dev/null")[1])

    def _await_server(self, allowed: float, guessed: bool, last: float | None, log: str,
                      may_end: bool, settles: bool) -> tuple[int | None, int | None, str | None]:
        """Wait for the server just launched: (port, exit code, error).
        Until `last`, if it is still installing something.

        A port counts once it is seen on two polls in a row with the server
        up both times: some servers bind their port and then crash while
        loading the app. A server that exits 0 with a new port listening
        put itself in the background (`npm start` running a process
        manager), which works in a terminal too. A `guessed` one, or one that
        `may_end`, may exit 0 without a port, and has no exit code if the time
        runs out. One that `settles` must stay up for SETTLE seconds."""
        before = _before(self._ask(r"""\builtin printf '%s\n' "$__unrot_before" """)[1])
        own: dict[int, bool] = {}
        limit = _Limit(allowed, last, lambda: self._installing(before))
        seen: set[int] = set()
        since: float | None = None  # when the first port was seen
        look_at = time.monotonic() + DRAWS
        while True:
            # Ports first, then the server: if it is up now, it was up when
            # the port was read.
            _, out = self._ask(
                r"\builtin command cat /proc/net/tcp /proc/net/tcp6 2>/dev/null; "
                r'__unrot_s=$(\builtin command grep -s "^State:" "/proc/$__unrot_bg/status"); '
                r"[[ -z $__unrot_s || $__unrot_s == *Z* ]] || \builtin echo __unrot_alive; "
                r"\builtin unset __unrot_s")
            listening = _listeners(out)
            own = {port: its for port, its in own.items() if port in listening}
            if listening.keys() - own.keys() - before.ports:
                mine = self._own_ports(listening, before)
                own = {port: port in mine for port in listening}
            new = {port for port in listening if own.get(port)}
            if b"__unrot_alive" not in out:
                rc, _ = self._ask(r'\builtin wait "$__unrot_bg" 2>/dev/null')
                code = int(rc)
                if code == 0 and new:
                    return min(new), 0, None
                if code == 0 and (guessed or may_end):
                    return None, 0, None
                when = "right after it started listening" if seen else "before listening"
                return None, code, f"exited with {code} {when}"
            if new and since is None:
                since = time.monotonic()
            if not new and limit.due():
                limit.look()
            if guessed and not new and time.monotonic() >= look_at:
                _, age = self._ask(rf'\builtin command stat -c %Y {log}; \builtin command date +%s')
                times = [int(t) for t in age.split() if t.isdigit()]
                if len(times) == 2 and self._draws_unseen(before, times[1] - times[0]):
                    return None, None, None
                look_at = time.monotonic() + LOOK_AGAIN
            settled = not settles or (since is not None and time.monotonic() - since >= SETTLE)
            if new & seen and (settled or limit.left() <= 0):
                return min(new & seen), 0, None
            if limit.left() <= 0 and (seen or not new):  # a port just seen gets its second poll
                # Killed by unrot, so it has no exit code of its own.
                error = f"never listened on a port within {round(limit.seconds, 1):g}s"
                return None, None if guessed or may_end else 1, error
            seen = new
            time.sleep(0.25)

    def stop_server_on(self, told: str) -> bool:
        """Stop the server of an earlier block whose port a failed command's
        output `told` names, as a reader does with Ctrl+C before starting
        another one there; the only one, if it names no port. False if there
        is none."""
        if self._dead:
            return False
        tree, shells = self._in_terminals()
        ours = [*self._servers, *shells]
        port = next((p for p in ours if re.search(rf"(?<!\d){p}(?!\d)", told)), None)
        if port is None and len(set(ours)) == 1 and not _NAMES_PORT.search(told):
            port = ours[0]
        if port in shells:
            shell, server = shells[port]
            self._terminals = {p: pid for p, pid in self._terminals.items() if pid != shell}
            # Paused, or the shell would go on with its block. What it runs in
            # the background stays, as with Ctrl+C, and needs the shell's output.
            keep = {int(pid) for pid in self._servers.values() if pid.isdecimal()}
            pids = _below(server, tree, keep) if server else _below(shell, tree, keep)[1:]
            try:
                self._docker("exec", "-u", "root", self.container_id or "", "sh", "-c",
                             'kill -STOP "$1"; shift; kill -KILL "$@"; :', "sh", str(shell), *map(str, pids),
                             timeout=30)
            except SessionError:
                return False
            return True
        pid = self._servers.pop(port, "") if port is not None else ""
        if not pid.isdecimal() or int(pid) <= 1:
            return False
        self._go(rf"{{ \builtin kill -TERM -- -{pid}; \builtin command sleep 1; "
                 rf"\builtin kill -KILL -- -{pid}; \builtin wait {pid}; }} 2>/dev/null")
        return True

    def _in_terminals(self) -> tuple[dict[int, int], dict[int, tuple[int, int | None]]]:
        """Each process's parent, and by port the servers in terminals of
        their own: the shell and its child that has the port, if anything
        tells (gVisor may not)."""
        found: dict[int, tuple[int, int | None]] = {p: (shell, None) for p, shell in self._terminals.items()}
        if not found:
            return {}, {}
        try:
            parents, holders = self._processes()
            listening = _listeners(self._docker("exec", "-u", "root", self.container_id or "", "sh", "-c",
                                                _READ_PORTS, timeout=30).encode())
        except SessionError:
            return {}, found
        shells = set(self._terminals.values())
        # By process, the shell that it is below and that one's child.
        known: dict[int, tuple[int, int] | None] = {}
        servers = {}
        for inode, pids in holders.items():
            for pid in pids:
                child = _from_parents(pid, parents, known, lambda pid, above: (
                    (parents[pid], pid) if parents[pid] in shells else above))
                if child is not None:
                    servers[inode] = child
        for port, inodes in listening.items():
            for inode in inodes & servers.keys():
                found[port] = servers[inode]
        return parents, found

    def _processes(self) -> tuple[dict[int, int], dict[str, set[int]]]:
        """Each process's parent, and who has each socket."""
        # Not even root may look into another user's processes here.
        return _holders("".join(self._docker("exec", *user, self.container_id or "", "sh", "-c", _HOLDERS,
                                             timeout=30) for user in ((), ("-u", "root"))))

    def _stop_server(self) -> None:
        """Kill what is left of a failed server: its whole process group,
        as `npm run dev` or a reloader leaves the real server in a child.
        The group is the server's own (_BEFORE_SERVER), never this shell's."""
        self._ask(
            r"{ if [[ $__unrot_bg == [1-9]* ]] && \builtin kill -TERM -- -$__unrot_bg; then "
            r"\builtin command sleep 0.5; \builtin kill -KILL -- -$__unrot_bg; "
            # Reaped here, so bash doesn't report "Killed" in a later block.
            r"\builtin wait $__unrot_bg; fi; } 2>/dev/null")

    def _ask(self, command: str, timeout: float = 30) -> tuple[str, bytes]:
        """Plumbing between blocks: (exit status, output) of a command that
        answers at once, with a time limit of its own."""
        rc, out, _, ended = self._control(command, timeout=timeout)
        if ended:
            raise _ShellGone
        if rc is None:
            raise SessionError("the shell stopped answering between blocks")
        return rc, out

    def _log_tail(self, log: str, titled: bool) -> str:
        # Lines can be long (a minified bundle in a stack trace): leave room
        # for the block's own output. Only from a file: a README's `> /dev/stdout`
        # is a pipe here, which tail would read forever.
        _, out = self._ask(
            rf"[[ ! -f {log} ]] || \builtin command tail -n {_SERVER_LOG_LINES} -- {log} 2>/dev/null | "
            rf"\builtin command tail -c {MAX_OUTPUT // 2}")
        tail = _decode(out)
        if not titled:
            return tail
        if not tail.strip():
            return f"--- server log ({log}) is empty ---\n"
        return f"--- server log ({log}) ---\n{tail}"

    # -- plumbing --------------------------------------------------------

    def _control(self, command: str, timeout: float | _Limit, status: str = '"$?"',
                 serving: Callable[[], bool] | None = None) -> tuple[str | None, bytes, bool, bool]:
        """Send a command, then a sentinel line carrying `status`, and wait.

        Returns (status text or None on timeout, output, output truncated?,
        shell ended?). The sentinel's nonce keeps a README that prints
        "__UNROT_" from faking the end of a block. While the command says
        nothing, `serving` is asked now and then; once it says yes, waiting
        is over, as if the time was up.
        """
        marker = f"__UNROT_{secrets.token_hex(8)}".encode()
        # The leading \n puts the sentinel on its own line even when the
        # output doesn't end in a newline; it is not part of the output.
        with self._cond:
            self._awaited = b"\n" + marker
        try:
            self._send(f"{command}\n\\builtin printf '\\n%s %s\\n' {marker.decode()} {status} >&{OUT_FD}")
            return self._wait_for(marker, timeout, serving)
        finally:
            with self._cond:
                self._awaited = None
                self._cond.notify_all()

    def _wait_for(self, marker: bytes, timeout: float | _Limit,
                  serving: Callable[[], bool] | None) -> tuple[str | None, bytes, bool, bool]:
        sentinel = re.compile(b"\n" + re.escape(marker) + rb" ([^\n]*)\n")

        limit = timeout if isinstance(timeout, _Limit) else _Limit(timeout)
        next_poll = time.monotonic() + _POLL
        scan_at = 0  # absolute stream position to search from
        with self._cond:
            while True:
                buf = self._buf
                match = sentinel.search(buf, max(0, scan_at - self._base))
                if match:
                    # Read everything out of the match before touching buf: a
                    # match on a bytearray reads its groups from the live buffer.
                    out = bytes(buf[: match.start()])
                    status_text = bytes(match.group(1)).decode(errors="replace")
                    del buf[: match.end()]  # anything after belongs to the next command
                    self._base += match.end()
                    truncated, self._dropped = self._dropped, False
                    return status_text, out, truncated, False
                if self._eof:
                    return None, self._take_all_locked(), self._dropped, True
                # Only the last few bytes can still be the start of a sentinel,
                # so the next search starts there (linear in output).
                # A sentinel that is still coming in counts from its start: a
                # block may have made its status text long.
                begun = buf.rfind(b"\n" + marker, max(0, scan_at - self._base))
                scan_at = self._base + (begun if begun != -1 else max(0, len(buf) - len(marker) - 1))
                if limit.due():
                    self._cond.release()
                    try:
                        limit.look()
                    finally:
                        self._cond.acquire()
                    continue
                remaining = limit.left()
                if remaining <= 0:
                    return None, self._take_all_locked(), self._dropped, False
                if self._proc is not None and self._proc.poll() is not None:
                    # bash is gone: let the reader collect the last bytes.
                    reader = self._reader
                    self._cond.release()
                    try:
                        if reader is not None:
                            reader.join(timeout=5)
                    finally:
                        self._cond.acquire()
                    self._eof = True
                    continue
                now = time.monotonic()
                if serving is not None and self._screen_since is not None and (
                        now - max(self._screen_since, self._last_output) >= HOLDS):
                    return None, self._take_all_locked(), self._dropped, False
                quiet = now >= self._last_output + _POLL
                if serving is not None and now >= next_poll and not quiet and not (
                        self._redraws() or asks_again(bytes(self._buf[-MAX_OUTPUT:]))):
                    next_poll = now + _POLL / 5
                elif serving is not None and now >= next_poll:
                    self._cond.release()
                    try:
                        is_server = serving()
                    finally:
                        self._cond.acquire()
                    next_poll = time.monotonic() + _POLL
                    if is_server:
                        return None, self._take_all_locked(), self._dropped, False
                    continue
                self._cond.wait(timeout=min(remaining, 1.0))

    def _take_all_locked(self) -> bytes:
        out = bytes(self._buf)
        self._base += len(self._buf)
        self._buf.clear()
        self._dropped = False
        return out

    def _docker(self, *args: str, input: bytes | None = None, timeout: float = 120) -> str:
        try:
            code, out, err = _run_capped([self.docker, *args], input, timeout)
        except subprocess.TimeoutExpired:
            raise SessionError(f"docker {args[0]} did not finish within {timeout:.0f}s") from None
        except _TooMuch:
            raise SessionError(f"docker {args[0]} printed more than {MAX_ANSWER >> 20} MB, "
                               "so the README may have replaced a program that unrot uses") from None
        if code != 0:
            raise SessionError(_docker_failed(args[0], code, err))
        return _decode(out)

    def _docker_run(self, *args: str, timeout: float = 120) -> str:
        """`docker run -d`, giving the container's id. Once asked, the daemon
        creates the container even if we are interrupted, and only its id
        lets close() remove it: so wait for that, a little, before giving
        in. In a thread, as an interruption goes to the main one and could come
        before Popen has even returned; in a session of its own, or Ctrl-C would reach docker too.
        Without -d, for a second container that ends by itself: what that printed."""
        started: list[subprocess.Popen[bytes]] = []
        said: list[tuple[int, bytes, bytes] | OSError] = []
        over = threading.Event()

        def ask() -> None:
            try:
                p = subprocess.Popen([self.docker, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, start_new_session=True)
                started.append(p)
                out, err = p.communicate()
                self.container_id = self.container_id or _decode(out).strip() or None
                said.append((p.returncode, out, err))
            except OSError as e:
                said.append(e)
            finally:
                over.set()

        try:
            threading.Thread(target=ask, daemon=True).start()
            over.wait(timeout)
        finally:
            late = not over.wait(_RUN_GRACE)
            if late and started:
                started[0].kill()
                over.wait(_RUN_GRACE)
        if late or not said:
            raise SessionError("docker run did not finish in time")
        if isinstance(said[0], OSError):
            raise said[0]
        code, out, err = said[0]
        if code != 0:
            raise SessionError(_docker_failed("run", code, err))
        return _decode(out).strip()

    def _send(self, line: str) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        try:
            self._proc.stdin.write(line.encode() + b"\n")
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):
            raise _ShellGone from None

    def _read_loop(self, proc: subprocess.Popen[bytes]) -> None:
        stdout: IO[bytes] | None = proc.stdout
        assert stdout is not None
        while True:
            try:
                chunk = stdout.read1(65536)  # type: ignore[attr-defined]
            except (OSError, ValueError):
                chunk = b""
            with self._cond:
                if self._proc is not proc:  # a server has this terminal now
                    if chunk:
                        continue
                    return
                self._last_output = time.monotonic()
                if not chunk:
                    self._eof = True
                    self._cond.notify_all()
                    return
                self._buf += chunk
                # The last that was said about it, also across two chunks.
                recent = bytes(self._buf[-len(chunk) - len(_SCREEN_OFF) + 1:])
                if (on := recent.rfind(_SCREEN_ON)) > (off := recent.rfind(_SCREEN_OFF)):
                    self._screen_since = self._screen_since or time.monotonic()
                elif off > on:
                    self._screen_since = None
                if self._screen_since is not None and _MOVES_CURSOR.search(chunk):
                    self._drawn = self._last_output
                if len(self._buf) > _BUFFER_LIMIT:
                    cut = len(self._buf) - _BUFFER_LIMIT // 2
                    # Cut at a line boundary, so an error message isn't split
                    # into a missed half and a misread half.
                    nl = self._buf.rfind(b"\n", 0, cut)
                    cut = nl + 1 if nl != -1 else cut
                    # Nor the sentinel, which _control may not have got to see
                    # yet if a program in the background floods the terminal.
                    seen = -1 if self._awaited is None else self._buf.find(
                        self._awaited, 0, cut + len(self._awaited))
                    if seen != -1:
                        cut = seen
                    if self._error_pattern is not None:
                        self._dropped_errors = _merge_errors(
                            self._text, self._dropped_errors,
                            _matches(self._error_pattern, bytes(self._buf[:cut])))
                    del self._buf[:cut]
                    self._base += cut
                    self._dropped = self._dropped or cut > 0
                    if seen != -1:
                        self._cond.notify_all()
                        self._cond.wait_for(lambda: self._awaited is None, timeout=1)
                self._cond.notify_all()


_STARTS = r"(?:^|&&|\|\||;|\{[ \t]|\b(?:then|do|else)[ \t])[ \t]*"
_ENDS = r"(?=[ \t]*(?:$|;|&&|\|\|)|[ \t]+#)"
_SOURCES = re.compile(
    _STARTS + r"((?:source|\.)[ \t]+(\"?(?:~|\$HOME|\$\{HOME\})/"
    r"\.(?:bashrc|bash_profile|bash_login|profile)\"?))" + _ENDS, re.MULTILINE)
_NEW_SHELL = re.compile(
    _STARTS + r"(exec((?:[ \t]+-l)?)[ \t]+(?:\"?\$(?:SHELL|\{SHELL\})\"?|(?:(?:/usr)?/bin/)?bash)"
    r"((?:[ \t]+(?:-l|-i|-il|-li|--login))*))" + _ENDS, re.MULTILINE)


# `stty -ixon`, which wants a terminal on its input. Of a new one it takes its settings just as well.
_STTY = re.compile(_STARTS + r"(stty(?:[ \t]+-?[\w^?]+)+)" + _ENDS, re.MULTILINE)


def _activates(venv: str) -> str:
    """What `source VENV/bin/activate` does, but for the prompt and `deactivate`."""
    quoted = shlex.quote(venv)
    return (rf'\builtin export VIRTUAL_ENV={quoted}; case ":$PATH:" in *:{quoted}/bin:*) ;; '
            rf'*) \builtin export PATH={quoted}/bin:"$PATH" ;; esac')


def _as_in_a_terminal(script: str) -> tuple[str, list[tuple[str, str]]]:
    """The script, with what works only for somebody at a terminal put so that it
    works here, on the same lines; and each such command with what is there instead.
     - `exec $SHELL`, `exec bash -l`: it would read a new shell's commands from nowhere and end.
       What the reader wants of it is that bash reads its startup files again.
     - `source ~/.bashrc`: that its last line is a `[ -d x ] && ...` which isn't so is no failure to
       anyone who types this. Nor does the reader's shell end at an unset variable.
     - `stty -ixon`: it gets a terminal of its own, so that only a wrong setting is an error."""
    found = [(m, _sourced(m[2])[:-2] + f" {{ [[ -r {m[2]} ]]; }} 2>/dev/null; }}")
             for m in _SOURCES.finditer(script)]
    found += [(m, f"{m[1]} </dev/ptmx") for m in _STTY.finditer(script)]
    for m in _NEW_SHELL.finditer(script):
        files = ["bash_profile", "bash_login", "profile"] if "l" in m[2] + m[3] else ["bashrc"]
        either = "; el".join(f"if [[ -r ~/.{file} ]]; then {_sourced(f'~/.{file}')}" for file in files)
        found.append((m, f"{{ {either}; fi; }}"))
    replaced = []
    for m, instead in sorted(found, key=lambda each: each[0].start(), reverse=True):
        if _is_command(script[:m.start(1)]):
            script = script[:m.start(1)] + instead + script[m.end(1):]
            replaced.append((m[1], instead))
    return script, replaced


def _sourced(file: str) -> str:
    """Sources a file that isn't written for `set -u` or `set -e`, whatever it returns."""
    return ("{ if { [[ -o nounset ]]; } 2>/dev/null; then \\builtin set +u; "
            f"\\builtin source {file} || \\builtin :; \\builtin set -u; "
            f"else \\builtin source {file} || \\builtin :; fi; }}")


def _reread(files: Collection[str]) -> str:
    """Reads these startup files again. What was exported stays as it was, apart from the PATH,
    on which the environment that is active stays first."""
    active = "".join(rf'[[ -z ${{{name}-}} || :$PATH: != *:"${name}/bin":* ]] || '
                     rf"__unrot_path+=${name}/bin:; " for name in _ENVIRONMENTS)
    read = " ".join(_sourced(f"~/{file}") + ";" for file in files)
    return (rf"{{ __unrot_env=$(\builtin export -p) __unrot_here=$PWD __unrot_path=; {active}{read} "
            r'__unrot_path+=$PATH; \builtin eval "$__unrot_env"; \builtin export PATH="$__unrot_path"; '
            r'\builtin cd -- "$__unrot_here"; \builtin unset __unrot_env __unrot_here __unrot_path; '
            "} </dev/null >/dev/null 2>&1")


def _is_command(before: str) -> bool:
    """Whether what comes after this start of a script is a command for this
    shell, also in an `if` or a loop: not text, nor in a here-document or a subshell."""
    scanner, with_quote = Scanner(), Scanner()
    for line in before.split("\n"):
        scanner.feed(line)
    for line in f"{before}'".split("\n"):  # which in a comment opens nothing
        with_quote.feed(line)
    return (scanner.command_position and with_quote.quote == "'"
            and not (scanner.quote or scanner.heredocs or scanner.body or scanner.parens))


# A question in a shell script, and one whose words bash prints only at a terminal.
_READS = re.compile(r"(?m)^[^#\n]*?(?<![^\s;&|({!])(?:read|select)\s")
_READS_WITH_PROMPT = re.compile(
    r"(?m)^[^#\n]*?(?<![^\s;&|({!])read(?:\s+-(?!\w*p)\w+(?:\s+[\d.]+)?)*\s+-\w*p\s*"
    r"""\$?("(?:[^"\\]|\\.|\\\n)*"|'[^']*'|[^\s;"']+)""")
# What bash puts something else for: `$name`, `${name}`, `$(whoami)`, "\n".
_FILLED_IN = re.compile(r"\$\{[^}]*\}|\$\([^)]*\)|\$[\w@*#?]|`[^`]*`|\\.", re.DOTALL)

# Where a script ends, or where it isn't sure any more that it does.
_TURNS = re.compile(r"\s*(?:(?:exit|if|fi|else|elif|esac|done)\b|[})]|\S*;;)|.*\bread\s")


def questions(source: str) -> list[str]:
    """What a shell script's `read -p` asks: `Go on? [y/N] `."""
    return [q[1:-1] if q[0] in "\"'" else q for q in _READS_WITH_PROMPT.findall(source)]


def came_to(asked: Collection[str], output: str) -> bool:
    """Whether one of these questions is in what a script printed, by its longest part without a variable."""
    parts = [max((p.strip() for p in re.split(r"\n", _FILLED_IN.sub("\n", q))), key=len) for q in asked]
    return any(len(part) > 2 and part in plain(output) for part in parts)


class _Said:
    """What counts of all that an answered command prints, of which only the end is kept: bash's errors
    in the file at `path`, and whether one of the questions `asked` came, if there are any."""

    def __init__(self, path: str, command: str, asked: Collection[str]) -> None:
        self.errors: list[tuple[int, bytes]] = []
        self.came_to = not asked
        self._path, self._command, self._asked = path, command, asked

    def look(self, lines: bytes) -> None:
        self.errors = _merge_errors(self._command, self.errors,
                                    _bash_errors(self._path, lines.replace(b"\r\n", b"\n")))
        self.came_to = self.came_to or came_to(self._asked, _decode(lines))


def ends_itself(source: str, output: str) -> bool:
    """Whether a script printed this last where it says that it ends: "Created .env. Fill it
    in, and start this again." and `exit 1`. Then no question stopped it."""
    said = output.rstrip().rsplit("\n", 1)[-1].strip()
    if len(said) < 3:
        return False
    lines = source.split("\n")
    for at, line in enumerate(lines):
        if said in line:
            if re.search(r";\s*exit\b", line.split(said, 1)[1]):
                return True
            turn = next(filter(_TURNS.match, lines[at + 1:]), "")
            if turn.lstrip().startswith("exit"):
                return True
    return False


def took_no(source: str, output: str) -> bool:
    """Whether a script that got no answer, or only Enter, may have taken that for a no. bash shows
    a `read -p` only at a terminal, so its own text has to tell."""
    return _READS.search(source) is not None and enter_is_no("\n".join([*questions(source), output]))


def _scripts_run(command: str) -> list[str]:
    """The files that a command runs as scripts: `./install.sh`, `bash tools/setup.sh -v`."""
    found = []
    for c in commands_in(command):
        args = [a for a in c.args() if not a.startswith("-")]
        if re.fullmatch(r"(?:/(?:usr/)?bin/)?(?:ba|da)?sh", c.name):
            if args and "-c" not in c.args():
                found.append(args[0])
        elif "/" in c.name:
            found.append(c.name)
    return found


_WANTS_ANSWER = re.compile(
    rb"(?i)\b(?:please|pls) (?:answer|enter|type|choose|select|pick|respond|reply|provide|try again)\b"
    # Not "Invalid option: --fast", from a script that goes round its arguments.
    rb"|\b(?:invalid|wrong|unknown|unrecogni[sz]ed|not a valid) "
    rb"(?:choice|option|input|answer|response|selection|entry|reply)\b(?![^\w\n]*-)"
    rb"|\by(?:es)?(?:/| or )no?\b")
_COLOR = re.compile(rb"\x1b\[[\d;]*m")
_LONGEST_ROUND = 2000


def asks_again(tail: bytes) -> bool:
    """Whether the end of a program's output is nothing but one question or
    complaint about the answer, over and over: hundreds of times at least, so not what
    says "still waiting" once a second."""
    if len(tail) < MAX_OUTPUT:
        return False
    end = tail[-40:]
    each = len(tail) - len(end) - tail.rfind(end, 0, -1)
    return (each <= _LONGEST_ROUND and tail[each:] == tail[:-each]
            and _WANTS_ANSWER.search(_COLOR.sub(b"", tail[-2 * each:])) is not None)


def _marker(path: str) -> str:
    """Writes the exported variables and functions to `path`, for _new_terminal: that the
    file is there says that the last command was reached. Its folder may be
    gone, after `rm -rf /tmp/*`."""
    note = rf"{{ \builtin export -p; \builtin export -pf; }} >|{path}"
    return (rf"{{ {note} || {{ \builtin command mkdir -p {BG_DIR} && {note}; }} || \builtin :; }} "
            "2>/dev/null; ")


def _and(marker: str) -> str:
    """The marker for after an `&&`."""
    return f" {marker.removesuffix('; ')} && "


def _note_each(script: str, path: str) -> str:
    """The script, with a note in front of each command that its line is
    reached, so that unrot can tell where a block is that doesn't end. In
    front of a loop, which may be that one, also the environment. Not
    with a here-document in it: what goes into a file must stay as it is."""
    if "<<" in script:
        return script
    before_loop = _marker(path.removesuffix("at") + "loop")
    lines = script.split("\n")
    for first, end in statements(script):
        # What its first command reads of the one before would be the note's: `echo $?`.
        if not _LAST_STATUS.search(re.split(r"&&|\|\||;", "\n".join(lines[first:end]))[0]):
            lines[first] = (rf"{{ \builtin echo {first + 1} >|{path} || \builtin :; }} 2>/dev/null; "
                            + (before_loop if _LOOP.match(lines[first]) else "") + lines[first])
    return "\n".join(lines)


_NOTE = re.compile(rb"\{ \\builtin echo \d+ >\|" + re.escape(BG_DIR).encode()
                   + rb"/(\d+)\.at \|\| \\builtin :; \} 2>/dev/null; (?:"
                   + re.escape(_marker(f"{BG_DIR}/N.loop")).replace("/N", r"/\1").encode() + rb")?")


def _note_the_last(script: str, marker: str) -> str:
    """The script, with the marker before its last command. On that command's
    own line, so line numbers stay the block's."""
    commands = statements(script)
    if not commands:
        return script
    lines, (first, end) = script.split("\n"), commands[-1]
    last = "\n".join(lines[first:end])
    at = _last_command(last)
    if at is None:
        return script
    if last[:at].endswith("&&"):
        marker = _and(marker)
    return "\n".join([*lines[:first], last[:at] + marker + last[at:], *lines[end:]])


_SEPARATOR = re.compile(r"&&|\|\||(?<!\\);|(?<![<>&|\\])&(?![>&])")
_TEST = re.compile(r"(?:^|\s)\[\[\s(?!.*\s\]\])", re.DOTALL)  # an open `[[`, where && isn't bash's own
_LOOP = re.compile(r"\s*(?:for|while|until)\s")
# What another command in front would change: `mkdir x && cd $_`.
_LAST_STATUS = re.compile(r"\$\{?[?_](?!\w)|PIPESTATUS")


def _last_command(statement: str) -> int | None:
    """Where the last command of `cd app && python main.py` starts. None if a
    command can't go in front of it, or if it is a loop, whose last round
    can't be told."""
    at, either = 0, False
    for m in reversed(list(_SEPARATOR.finditer(statement))[-50:]):
        rest = statement[m.end():].strip()
        if not rest or rest.startswith("#") or not _is_top_level(statement[:m.end()]):
            continue
        if m[0] == "||":
            either = True  # `a && b || c`: any of them may be the last
        elif m[0] != "&&" or not either:
            at = m.end()
            break
    last = statement[at:]
    return None if _LOOP.match(last) or _LAST_STATUS.search(last) else at


def after_and(statement: str, tool: str | None = None) -> str:
    """What is left of `cd app && uv sync` once its last command failed, or
    the first one that names `tool`: what comes before an `&&` has worked."""
    at = 0
    for m in list(_SEPARATOR.finditer(statement))[-50:]:
        if tool is not None and re.search(rf"(?<![\w./-]){re.escape(tool)}(?![\w./-])",
                                          statement[at:m.start()]):
            break
        if m[0] in ("&&", "||") and _is_top_level(statement[:m.end()]):
            at = m.end() if m[0] == "&&" else 0  # `a && b || c`: it isn't known whether `b` ran
    return "\n" * statement[:at].count("\n") + statement[at:]


def _is_top_level(start: str) -> bool:
    """Whether this start of a command ends outside quotes, comments and
    anything else that is still open."""
    scanner = Scanner()
    for line in f"{start}'".split("\n"):
        scanner.feed(line)
    if _TEST.search(start):
        return False
    # The quote put at the end is all that is open, and wasn't in a comment.
    return scanner.quote == "'" and not (scanner.heredocs or scanner.body or scanner.blocks or scanner.parens)


def _as_root(entry: tarfile.TarInfo) -> tarfile.TarInfo:
    """The host's users mean nothing in the container."""
    entry.uid = entry.gid = 0
    entry.uname = entry.gname = ""
    return entry


_PIPED = re.compile(
    r"\s*(?:sudo\s+)?(curl|wget)\s[^|;&<>()`]*\|\s*(?:sudo\s+(?:-E\s+)?)?(?:\w+=[\w./-]*\s+)*(?:(?:ba|z|da)?sh"
    r"(?:\s[^|;&<>()`]*)?|python[\d.]*(?:\s+-(?:\s[^|;&<>()`]*)?)?\s*)")
# `bash -c "$(curl -fsSL https://example.com/install.sh)"` and `bash <(curl ...)`.
_INSERTED = re.compile(
    r"\s*(?:sudo\s+(?:-E\s+)?)?(?:\w+=[\w./-]*\s+)*(?:/[\w/]*/)?(?:ba|z|da)?sh\s+(?:-\w+\s+)*"
    r"(?:\"\$\(|<\()\s*(?:curl|wget)\s[^|;&<>()`]*\)\"?(?:\s[^|;&<>()`]*)?")
# Not curl's 23: the shell stopped reading.
_NO_DOWNLOAD = re.compile(r"curl: \((?!23\))\d+\) |.*\bERROR \d{3}: |wget: unable to resolve host address ")
# The exit codes of the download and of the shell when the shell was happy but
# stopped reading before the end: curl's "failed writing", wget's "file I/O
# error", or a SIGPIPE.
_STOPPED_READING = {"curl": ("23 0", "141 0"), "wget": ("3 0", "141 0")}


def _pipes_download(script: str) -> str | None:
    """"curl" or "wget" if all that the script does is pipe one download into
    a shell. With a dead link the shell reads nothing and exits 0, so only
    pipefail shows it: `curl -fsSL https://example.com/install.sh | sh`."""
    lines = [line for line in script.split("\n") if line.strip() and not line.lstrip().startswith("#")]
    m = _PIPED.fullmatch(re.sub(r"\\\n", " ", "\n".join(lines)))
    return m[1] if m and "\n" not in m[0].strip() else None


def _dead_download(script: str, out: bytes) -> int | None:
    """The 1-based line of the script's last command, if that only runs what
    it downloads and the download failed. The shell had nothing to run and
    exits 0, so the last word was curl's or wget's."""
    commands = statements(script)
    if not commands:
        return None
    first, end = commands[-1]
    command = re.sub(r"\\\n", " ", "\n".join(script.split("\n")[first:end]))
    said = _decode(out[-2000:]).split("\n")
    last = next((line for line in reversed(said) if line.strip()), "")
    if (_INSERTED.fullmatch(command) or _PIPED.fullmatch(command)) and _NO_DOWNLOAD.match(last):
        return first + 1
    return None


def _real_errors(script: str, errors: list[tuple[int, bytes]]) -> list[int]:
    """The lines of bash's errors that the script doesn't handle itself."""
    lines = script.split("\n")
    commands = statements(script) if errors else []
    real = {}
    for n, msg in {*errors}:  # a loop may print one thousands of times
        if (never_ends := _never_ends(script, msg)) is not None:
            real[n, msg] = never_ends
            continue
        at = _lines_of(lines, commands, n, msg)
        if not _is_notice(script, n, msg) and not any(_handled(lines, i) for i in at) and not (
                _handled_by_callers(lines, commands, at[0], msg)):
            # bash's own number, by which the missing tool is found, unless that is another command's.
            real[n, msg] = at[0] if n > at[-1] and not msg.endswith(b": command not found") else n
    return [real[error] for error in errors if error in real]


_DEFINES = re.compile(r"\s*(?:function\s+)?([\w.:-]+)\s*\(\s*\)")


# Then the command failed. After "bad substitution" or "readonly variable" bash doesn't run the `|| echo no`.
_NOT_RUN = re.compile(rb": (?:command not found|No such file or directory|Permission denied|Is a directory)$")


def _handled_by_callers(lines: list[str], commands: list[tuple[int, int]], n: int, message: bytes) -> bool:
    """Whether the error is of a function's last command, and each call of the function handles its failure:
    `have() {`, `docker info`, `}`, `have || echo no`. Not of a `$( ... )` in it: `echo "$(docker info)"`
    works all the same."""
    first, end = next(((a, b) for a, b in commands if a < n <= b), (0, 0))
    if (not (defines := _DEFINES.match(lines[first])) or not (m := _CALLED.match(message))
            or not _NOT_RUN.search(message)):
        return False
    before, _, rest = "\n".join(lines[n - 1:end]).partition(_decode(m[1]))
    if re.search(r"[(`][^()`]*$", before) or not re.fullmatch(r"[^\n;&|]*[;\s]*\}", rest):
        return False
    name = re.compile(rf"(?<![\w./:-]){re.escape(defines[1])}(?![\w./:-])")
    calls = [i + 1 for i, line in enumerate(lines)
             if not first <= i < end and defines[1] in line and name.search(_without_text(line))]
    return calls != [] and all(_handled(lines, i) for i in calls)


_CALLED = re.compile(rb"(?:cd: )?([^:\s]+): ")
_OPENS = re.compile(r"(?:\$\(|`)[^()`]*$")


def _lines_of(lines: list[str], commands: list[tuple[int, int]], n: int, message: bytes) -> list[int]:
    """The line of the command that bash's message is about. In a `$( ... )` over several lines bash counts
    from its end on: then it is the one above that runs what the message names, if there is just one, and
    after it come the line with the `$(` and the command's last one, which may handle its failure."""
    if (m := _CALLED.match(message)) is None:
        return [n]
    name = _decode(m[1])
    said = lines[n - 1] if n <= len(lines) else ""
    if name in said or re.search(r"(?:^|[;&|({])\s*\"?\$|\beval\b", said):  # `$tool x` may run it, too
        return [n]
    runs = re.compile(rf"(?:^|[;&|({{`]|\b(?:then|do|else)\s)\s*(?:cd\s+)?{re.escape(name)}(?![\w./:-])")
    found = [i for i, line in enumerate(lines[:n]) if name in line and runs.search(line)]
    first, end = next(((a, b) for a, b in commands if len(found) == 1 and a < found[0] < b), (0, 0))
    opens = next((i for i in range(end and found[0] - 1, first - 1, -1) if _OPENS.search(lines[i])), None)
    return [n] if opens is None or not end else [found[0] + 1, opens + 1, end]


# As the last command of a line. One that ended with SIGHUP, SIGINT or SIGTERM was told to: a crash
# has other signals, and so has the kernel when memory runs out.
_WAITED = re.compile(r"(?:^|[;&{])\s*wait\s(?:[^;&|]|(?<=>)&|(?<!>)&(?=>))*;?[\s}]*$")


def _result(rc: str, script: str, errors: list[tuple[int, bytes]], output: str,
            duration: float) -> BlockResult:
    """Turn the sentinel's "<exit code> <failing line>" into a result.

    A block passes only with exit code 0, no command failing under `set -e`
    rules, and no error message from bash itself about one of its lines
    ("command not found", "readonly variable", "bad substitution", ...).
    bash carries on after those, so the exit code alone would hide them, as
    it hides a failed `cd repo` in `cd repo && make` that the block then
    moves on from. An error on a line that handles failure itself (`||`,
    `if`, `while`, `until`, `!`), as in `cd build || mkdir build`, doesn't
    count: the README expects it.
    """
    rc_text, _, line = rc.partition(" ")
    try:
        code = int(rc_text)
    except ValueError:  # a block overwrote unrot's variables
        code = 1
    lines = script.split("\n")
    real = _real_errors(script, errors)
    if line == "syntax":
        return BlockResult(2, output, _syntax_line(errors), duration)
    try:
        failed: int | None = int(line) if line else None
    except ValueError:
        failed = None
    # The command that failed: the ERR trap's, or else the script's last one.
    at = failed or next((i + 1 for i in reversed(range(len(lines))) if lines[i].strip()), 1)
    last = next((ln for ln in reversed(lines) if ln.strip() and not ln.lstrip().startswith("#")), "")
    if code in (129, 130, 143) and failed is None and _WAITED.search(_without_text(last)):
        code = 0
    if failed is None and real:
        failed = real[0]
    if code == 0 and failed is None and not line:
        return BlockResult(0, output, None, duration)
    start = _command_lines(lines, at)[0]
    return BlockResult(code or 1, output, failed, duration,
                       earlier_error=next((n for n in real if n <= start), None))


def _interrupted(script: str, line: str) -> str:
    """The exit code and failing line of a block whose command on that line was ended by SIGINT. The lines
    below it didn't run. With none there, it is no failure if the command handles it, or is piped into another
    one."""
    lines = script.split("\n")
    first, end = _command_lines(lines, int(line)) if line.isdecimal() else (0, 0)
    below = any(ln.strip() and not ln.lstrip().startswith("#") for ln in lines[end:])
    if not below and (_handled(lines, end) or any("|" in _without_text(ln) for ln in lines[first:end])):
        return "0 "
    return f"130 {line}"


_NO_END = re.compile(rb"warning: here-document at line (\d+) delimited by end-of-file ")


def _never_ends(script: str, message: bytes) -> int | None:
    """The line of a here-document that takes in all the rest of the script, as the line that is to end it is
    indented or has a space behind it. For bash that is a warning, but nothing below has run, and somebody
    at a terminal waits at a `> `. Not in `x=$(cat <<EOF`, which bash ends at `EOF)` with the same warning."""
    if (m := _NO_END.match(message)) is None or not _ends_in_heredoc(script):
        return None
    return int(m[1])


@lru_cache(maxsize=32)
def _ends_in_heredoc(script: str) -> bool:
    scanner = Scanner()
    for line in script.removesuffix("\n").split("\n"):
        scanner.feed(line)
    return bool(scanner.body or scanner.heredocs) and not scanner.parens


def _syntax_line(errors: list[tuple[int, bytes]]) -> int | None:
    """The line to blame for what `bash -n` says. If the script ends too soon, a here-document without an
    end has taken in the rest."""
    first = next(((n, msg) for n, msg in errors if not msg.startswith(b"warning:")), None)
    if first is None or b"unexpected end of file" in first[1] or b"unexpected EOF" in first[1]:
        for _, msg in errors:
            if (m := _NO_END.match(msg)) is not None:
                return int(m[1])
    return first[0] if first else None


_ENDED = re.compile(rb"\s*\d+ (?:Killed|Terminated|Hangup|Quit)\b *([^\n]*)")
_KILLS = re.compile(r"\b(?:p?kill|killall|fuser)\b")


def _is_notice(script: str, n: int, message: bytes) -> bool:
    """Whether bash's message is a warning (`bind` has one without a terminal), or tells that a
    job ended by the script's own `kill`: "67 Killed   python3 -m x". Without one, a command
    crashed or ran out of memory, or see _ended_by_another."""
    return (message.startswith((b"warning:", b"bind: warning:")) and _never_ends(script, message) is None
            or bool(_ENDED.match(message) and _KILLS.search(script))
            or (own := _READONLY.fullmatch(message)) is not None and _runs_anyway(script, n, own[1].decode()))


_READONLY = re.compile(rb"(\w+): readonly variable\s*")
_ENDS_AT_ERROR = re.compile(r"\s*set\s+-(?:\w*e|o\s+errexit)")


def _runs_anyway(script: str, n: int, name: str) -> bool:
    """Whether 1-based line n sets a variable of bash's own, such as UID, only in front of commands:
    `UID=$(id -u) make up`. bash then runs those with the value it has. But of `UID=1; make up` it runs
    nothing, `export UID=1` fails, and after `set -e` it ends."""
    lines = script.split("\n")
    return not any(_ENDS_AT_ERROR.match(line) for line in lines[:n]) and _sets_in_front(
        "\n".join(lines[slice(*_command_lines(lines, n))]), name)


@lru_cache(maxsize=32)  # a loop may say it thousands of times
def _sets_in_front(command: str, name: str) -> bool:
    sets = [c for c in commands_in(command) if name in dict(c.assigns)]
    return bool(sets) and all(c.words and c.name not in ("export", "readonly") for c in sets)


def _ended_by_another(script: str, n: int, message: bytes) -> bool:
    """Whether bash tells at 1-based line n that a job ended which isn't of that line."""
    if (ended := _ENDED.match(message)) is None:
        return False
    lines = script.split("\n")
    command = "\n".join(lines[slice(*_command_lines(lines, n))])
    # Only its first words: bash writes the rest its own way, `>log` as `> log`.
    return any(word not in command for word in _decode(ended[1]).split()[:2])


_QUOTED = re.compile(r"'[^']*(?:'|$)|\"(?:[^\"\\]|\\.)*(?:\"|$|\\$)")
_COMMENT = re.compile(r"(?:^|(?<=\s))#.*")
_CONTINUES = re.compile(r"(\\|\|\||&&|\|)\s*$")
_HANDLING = re.compile(r"\|\||^\s*(?:if|elif|while|until|!)\s")
_FEEDS_LOOP = re.compile(r"\s*(?:while|until)\s.*\bdone\s*(<\s*<\(.*)", re.DOTALL)


def _handled(lines: list[str], n: int) -> bool:
    """Whether the command on 1-based line n handles its own failure. The
    command is the line plus the lines it continues from or onto."""
    if not 1 <= n <= len(lines):
        return False
    first, end = _command_lines(lines, n)
    return any(_HANDLING.search(_without_text(text)) for text in lines[first:end])


def unhandled(script: str) -> tuple[str, bool]:
    """The script without the commands that handle their own failure (`cat x || touch x`),
    and whether that is all of it. `while` and `until` only handle what stands behind them, not
    the command that the loop reads from: `done < <(cat x | sort)`."""
    lines = script.split("\n")
    left, whole = [], True
    for first, end in statements(script):
        text = "\n".join(lines[first:end])
        if _handled(lines, first + 1):
            whole = False
            if (fed := _FEEDS_LOOP.fullmatch(text)) is None or _HANDLING.search(_without_text(fed[1])):
                continue
            text = fed[1]
        left.append(text)
    return "\n".join(left), whole


def _without_text(line: str) -> str:
    """The line without its quoted text and comment, unless a command in the
    quotes may have an "||" of its own: `"$(x || y)"`, `eval "x || y"`."""
    if "$(" in line or "`" in line or re.search(r"\b(?:eval|trap|sh|bash)\b", line):
        return line
    return _COMMENT.sub("", _QUOTED.sub("Q", line))


def _command_lines(lines: list[str], n: int) -> tuple[int, int]:
    """The 0-based line range [first, end) of the command on 1-based line n."""
    n = min(max(n, 1), len(lines))
    first, end = n - 1, n
    while first > 0 and _CONTINUES.search(lines[first - 1]):
        first -= 1
    while end < len(lines) and _CONTINUES.search(lines[end - 1]):
        end += 1
    return first, end


def _error_pattern(path: str) -> re.Pattern[bytes]:
    return re.compile(re.escape(path.encode()) + rb": line (\d+): ([^\n]*)")


def _before_it(raw: bytes, m: re.Match[bytes]) -> bytes | None:
    """What is on the line in front of a message of bash's, such as `printf 'Building... '`; None if it is
    no message, but in what `set -x` shows, which starts with PS4 ("+ ") and has it in quotes."""
    before = raw[raw.rfind(b"\n", 0, m.start()) + 1:m.start()]
    return None if before.startswith(b"+") or before.endswith((b"'", b'"')) else before


def _on_own_lines(path: str, raw: bytes) -> bytes:
    """The output with each message of bash's on a line of its own, where all that reads them looks."""
    return _error_pattern(path).sub(lambda m: (b"\n" if _before_it(raw, m) else b"") + m[0], raw)


# What bash says of a job in the background that one of these signals ended, and only with job control.
_JOB_NOTICE = re.compile(
    rb"\[\d+\][ +-]  (?:Terminated {14}|Interrupt {15}|Broken pipe {13})([^\n]*)(?:\n|$)")
_MOVED = re.compile(rb"\(wd now: [^\n]*\)\n")  # if the shell has gone to another folder since
_NOTICE_LINES = 100


def _without_notices(raw: bytes) -> bytes:
    """The output without what bash says of jobs that were stopped: `[1]+  Terminated    sleep 9`. It writes
    a loop over several lines."""
    kept, at = [], 0
    for m in _JOB_NOTICE.finditer(raw):
        if m.start() < at:
            continue
        kept.append(raw[at:m.start()])
        at = end = m.end()
        scanner = Scanner()
        scanner.feed(_decode(m[1]))
        for _ in range(_NOTICE_LINES):
            if not scanner.needs_more() or end >= len(raw):
                break
            start, end = end, (raw.find(b"\n", end) + 1 or len(raw))
            scanner.feed(_decode(raw[start:end]).rstrip("\n"))
        if not scanner.needs_more():
            at = end
        if (moved := _MOVED.match(raw, at)) is not None:
            at = moved.end()
    return b"".join([*kept, raw[at:]]) if at else raw


_READ_PORTS = "{ cat /proc/net/tcp /proc/net/tcp6 2>/dev/null || :; }"


# Each process with its parent, and the sockets it has open.
_HOLDERS = "{ cat /proc/[0-9]*/stat; ls -l /proc/[0-9]*/fd; } 2>/dev/null; :"


class _Before(NamedTuple):
    """What was there before a command started."""
    ports: set[int]
    pids: set[int]


def _before(told: str | bytes) -> _Before:
    raw = told.encode() if isinstance(told, str) else told
    return _Before(_listen_ports(raw), {int(pid) for pid in re.findall(rb"/proc/(\d+)", raw)})


def _listeners(proc_net_tcp: bytes) -> dict[int, set[str]]:
    """Local ports in LISTEN state (0A) in /proc/net/tcp{,6} text, with the
    inodes of their sockets."""
    ports: dict[int, set[str]] = {}
    for line in proc_net_tcp.decode("ascii", "replace").splitlines():
        fields = line.split()
        if len(fields) > 3 and fields[3] == "0A" and ":" in fields[1]:
            try:
                port = int(fields[1].rsplit(":", 1)[1], 16)
            except ValueError:
                continue
            if port > 65535:  # a fake
                continue
            ports.setdefault(port, set()).update(fields[9:10])
    return ports


def _listen_ports(proc_net_tcp: bytes) -> set[int]:
    return set(_listeners(proc_net_tcp))


# Each process's stat and command line, the latter after a tab. Only its start: it can be
# 2 MB long, for each of thousands of processes.
_COMMANDS = r"""for p in /proc/[0-9]*; do
  { read -r s <"$p/stat" && printf '%s\t' "$s" && head -c 4096 "$p/cmdline" | tr '\0\n' '  '
    echo; } 2>/dev/null
done; :"""
_INTERPRETER = re.compile(r"(?:python[\d.]*|node|ruby|perl|(?:ba|da)?sh)$")
# These install first, in their own process, and then start another.
_INSTALLS_FIRST = re.compile(r"(?:uv (?:run|tool (?:run|uvx))|uvx|npx|npm exec)\b")
# What cargo, Go and make start for each package that they build: `cargo build` of a new clone compiles all
# that the project needs, as `cargo install` does.
_COMPILES = re.compile(r"(?:\S*/)?(?:rustc|cc1(?:plus)?)$|\S+/tool/\w+/(?:compile|link)$")


def _installs_now(told: str, before: Collection[int]) -> bool:
    """From _COMMANDS: whether a process that wasn't there before installs or compiles something."""
    found = re.findall(r"(?m)^(\d+) \(.{0,99}?\) \S (\d+) [^\t\n]*\t(.*)$", told)
    parents = {parent for _, parent, _ in found}
    for pid, _, command in found:
        words = command.split()
        if not words or int(pid) in before:
            continue
        if _COMPILES.match(words[0]):
            return True
        # `/usr/bin/python3 /usr/bin/pip install x` is `pip install x`.
        if (len(words) > 1 and _INTERPRETER.match(words[0].rsplit("/", 1)[-1])
                and not words[1].startswith("-") and words[1].rsplit("/", 1)[-1] != "setup.py"):
            del words[0]
        words[0] = words[0].rsplit("/", 1)[-1]
        # One command, though it may have others in its arguments.
        line = re.sub(r"[;|&]", " ", " ".join(words))
        if installs(line) or pid not in parents and _INSTALLS_FIRST.match(line):
            return True
    return False


class _Limit:
    """`seconds` from now on, or until `last` for as long as it takes to
    install something."""

    def __init__(self, seconds: float, last: float | None = None,
                 installing: Callable[[], bool] = lambda: False) -> None:
        self._start = time.monotonic()
        self._allowed, self._last, self._installing = seconds, last, installing
        self._until = self._look = self._start + seconds

    def left(self) -> float:
        return self._until - time.monotonic()

    @property
    def seconds(self) -> float:
        """How long it is by now."""
        return self._until - self._start

    def due(self) -> bool:
        """Whether it's time for look(), which can take a moment."""
        return self._last is not None and self._look <= time.monotonic() < self._last

    def look(self) -> None:
        now = time.monotonic()
        self._look = now + LOOK_AGAIN
        if self._installing():
            assert self._last is not None
            self._until = min(now + self._allowed, self._last)
        elif now >= self._until:
            self._last = None  # the time is up


def _holders(told: str) -> tuple[dict[int, int], dict[str, set[int]]]:
    """From _HOLDERS: each process's parent, and who has each socket."""
    parents = {int(pid): int(parent) for pid, parent in
               re.findall(r"(?m)^(\d+) \(.*\) \S (\d+) ", told)}
    holders: dict[str, set[int]] = {}
    pid = 0
    for m in re.finditer(r"(?m)^/proc/(\d+)/fd:$|-> socket:\[(\d+)\]$", told):
        if m[1]:
            pid = int(m[1])
        else:
            holders.setdefault(m[2], set()).add(pid)
    return parents, holders


_T = TypeVar("_T")


def _from_parents(pid: int, parents: dict[int, int], known: dict[int, _T | None],
                  step: Callable[[int, _T | None], _T | None]) -> _T | None:
    """What `known` says of a process, or else what `step` makes of the process
    and what is known of its parent; None above the topmost one. It notes all
    that on the way, so that it looks at each process once: a README can fake
    a chain of any length."""
    way = []
    while pid not in known:
        known[pid] = None  # also for one that is its own ancestor
        if pid not in parents:
            break
        way.append(pid)
        pid = parents[pid]
    said = known[pid]
    for pid in reversed(way):
        said = known[pid] = step(pid, said)
    return said


def _below(top: int, parents: dict[int, int], keep: Collection[int]) -> list[int]:
    """A process and all that it started, but for those in `keep`."""
    children: dict[int, list[int]] = {}
    for child, parent in parents.items():
        children.setdefault(parent, []).append(child)
    found, seen = [top], {top, *keep}
    for pid in found:
        new = [child for child in children.get(pid, ()) if child not in seen]
        found += new
        seen.update(new)
    return found


def _matches(pattern: re.Pattern[bytes], raw: bytes) -> list[tuple[int, bytes]]:
    return [(int(m[1]), m[2]) for m in pattern.finditer(raw) if _before_it(raw, m) is not None]


_KEPT_MESSAGE = 200
_KEPT_ERRORS = 1000


def _merge_errors(script: str, kept: list[tuple[int, bytes]],
                  new: list[tuple[int, bytes]]) -> list[tuple[int, bytes]]:
    """Error messages from dropped output, bounded: a loop printing the same
    error for ten minutes must not fill memory. _real_errors only
    needs, per line, whether bash said something that isn't a notice, so keep
    the first such message per line, cut short, and at most _KEPT_ERRORS of
    them: only the first real one decides the result, and a block can print
    made-up line numbers. One that tells of a job's end may not count
    (_without_stopped), and one that isn't of the line itself may be handled
    elsewhere (_lines_of), so they don't stand for the line's others."""
    lines = script.split("\n")

    def kind(n: int, msg: bytes) -> tuple[int, bool, bool]:
        m = _CALLED.match(msg[:_KEPT_MESSAGE])
        return n, _ENDED.match(msg) is None, m is None or n <= len(lines) and _decode(m[1]) in lines[n - 1]

    seen = {kind(n, msg) for n, msg in kept}
    out = list(kept)
    for n, msg in dict.fromkeys(new):
        if len(out) >= _KEPT_ERRORS:
            break
        if (key := kind(n, msg)) not in seen and not _is_notice(script, n, msg):
            seen.add(key)
            out.append((n, msg[:_KEPT_MESSAGE]))
    return out


def _bash_errors(path: str, raw: bytes) -> list[tuple[int, bytes]]:
    """(line, message) for each "<path>: line N: message" bash printed."""
    return _matches(_error_pattern(path), raw)


def _decode(data: bytes) -> str:
    return data.decode("utf-8", errors="replace")


def _tail(data: bytes, truncated: bool = False) -> str:
    if len(data) > MAX_OUTPUT:
        data = data[-MAX_OUTPUT:]
        truncated = True
    if truncated:
        # Don't start in the middle of a multi-byte UTF-8 character (at
        # most 3 continuation bytes follow a lead byte).
        i = 0
        while i < min(3, len(data)) and 0x80 <= data[i] < 0xC0:
            i += 1
        data = b"[... output truncated ...]\n" + data[i:]
    return _decode(data)
