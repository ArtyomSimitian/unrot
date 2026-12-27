"""What a `pass` proves when the README only installs things: that the install
works, not that what it installed does (docs/design.md, section 4). That is
common, and some packages install but crash on import. So such a pass gets a
note, and if the README installed the repo's own Python package, unrot also
tries to import it. Never a verdict: the README didn't promise anything about it.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from shlex import quote

from unrot.check import is_installer
from unrot.rules import Simple, commands_by_line
from unrot.script import split_lines

# They prepare or look around, and use nothing that was installed.
_SETUP = {"cd", "pushd", "popd", "git", "source", ".", "export", "set", "mkdir", "touch", "cp", "mv", "rm",
          "chmod", "ln", "echo", "printf", "cat", "ls", "pwd", "which", "wget", "curl", "tar", "unzip", "tee",
          "true", "sh", "bash", "virtualenv", "conda", "mamba", "micromamba",
          "add-apt-repository", "pre-commit"}
_LOOKS = re.compile(r"(?:-V|--version|--help)$")


# Not for the output check: check.is_installer also decides which output is compared.
_INSTALLS = re.compile(r"(?:sudo )?(?:(?:pipenv|pdm|rye|pixi) (?:install|sync|add)|make install"
                       r"|python[\d.]* setup\.py (?:install|develop))\b")


def installs(line: str) -> bool:
    """Whether this command, without its folder, installs something."""
    return is_installer(line) or _INSTALLS.match(line) is not None


def _uses(c: Simple) -> bool:
    if not c.words:
        return False
    name, args = c.name.rsplit("/", 1)[-1], c.args()
    line = " ".join([name, *args])
    return not (name in _SETUP or installs(line) or args[:2] in (["-m", "venv"], ["-m", "virtualenv"])
                or (name, *args[:1]) in (("uv", "venv"), ("uv", "init"), ("poetry", "shell"), ("npm", "init"))
                or len(args) == 1 and _LOOKS.match(args[0]))


def only_installs(scripts: Iterable[str]) -> bool:
    """Whether these commands install something and never use it."""
    commands = [c for script in scripts for _, line in commands_by_line(split_lines(script)) for c in line]
    return (any(installs(" ".join([c.name, *c.args()])) for c in commands if c.words)
            and not any(map(_uses, commands)))


def does_something(script: str) -> bool:
    """Whether these commands install or use anything: `git clone` and `cd`
    don't."""
    return any(installs(" ".join([c.name, *c.args()])) or _uses(c)
               for _, line in commands_by_line(split_lines(script)) for c in line if c.words)


@dataclass(frozen=True)
class Import:
    """An attempt to import what the README installed."""
    module: str
    error: str | None
    """The last line of its traceback, if it failed."""


IMPORT_TIMEOUT = 120  # seconds; torch alone can take 20 on a slow disk
_MARK = "unrot-import"

# Run by the README's own Python, in an empty folder, so that only an
# installed package can be found. A package can bring several modules: the one
# with its name, or else its only one. `os._exit`, as threads that a
# module starts would keep Python running.
_SCRIPT = r'''
import importlib.util, os, re, sys
from importlib import metadata
def same(name): return re.sub(r"[-_.]+", "-", name).lower()
def say(*what):
    sys.stdout.flush()
    os.write(1, ("\n" + "\t".join(("unrot-import", *what)) + "\n").encode("utf-8", "replace"))
    os._exit(0)
for name in sys.argv[1:]:
    try: found = metadata.distribution(name)
    except metadata.PackageNotFoundError: continue
    files = [str(f) for f in found.files or ()]
    tops = {f[:-len("/__init__.py")] for f in files if f.count("/") == 1 and f.endswith("/__init__.py")}
    tops |= {f[:-3] for f in files if "/" not in f and f.endswith(".py")}
    tops = {t for t in tops if t.isidentifier() and t[0] != "_"} - {"tests", "test", "docs", "examples"}
    named = {t for t in tops if same(t) in (same(name), same(name).removeprefix("python-"))}
    top = same(name).replace("-", "_")
    if not tops and importlib.util.find_spec(top): named = {top}  # `pip install -e .`
    module = [*named][0] if named else tops.pop() if len(tops) == 1 else None
    if module is None: continue
    try: importlib.import_module(module)
    except BaseException as e:
        lines = str(e).strip().splitlines() or [""]
        say(module, (type(e).__name__ + ": " + lines[0]).strip(" :"))
    say(module)
'''


def import_command(names: Collection[str]) -> str:
    """For the README's shell: import the first of these packages that is installed."""
    argv = " ".join(map(quote, sorted(names)))
    return (r'( \builtin cd -- "$(\builtin command -p mktemp -d)" && \builtin command python -c '
            f"{quote(_SCRIPT)} {argv} </dev/null 2>/dev/null )")


# The commands that these packages have put where the README's Python has its own.
_COMMANDS_SCRIPT = r'''
import sys
from importlib import metadata
for name in sys.argv[1:]:
    try: found = metadata.distribution(name)
    except metadata.PackageNotFoundError: continue
    names = {e.name for e in found.entry_points if e.group == "console_scripts"}
    names |= {f.name for f in found.files or () if f.parent.name == "bin" and ".." in f.parts}
    print("unrot-package\t" + name)
    for command in sorted(names): print("unrot-command\t" + command)
'''


def commands_command(names: Collection[str]) -> str:
    """For the README's shell: which commands these packages have."""
    return (r"\builtin command python -c "
            f"{quote(_COMMANDS_SCRIPT)} {' '.join(map(quote, sorted(names)))} </dev/null 2>/dev/null")


def read_commands(output: str) -> tuple[str, ...]:
    return tuple(line.partition("\t")[2] for line in output.split("\n") if line.startswith("unrot-command\t"))


def read_packages(output: str) -> tuple[str, ...]:
    """Those of the packages that are installed, from the same output."""
    return tuple(line.partition("\t")[2] for line in output.split("\n") if line.startswith("unrot-package\t"))


def read_import(output: str) -> Import | None:
    """What import_command() printed. None if there was nothing to import."""
    for line in reversed(output.split("\n")):
        mark, _, rest = line.partition("\t")
        if mark == _MARK and rest:
            module, _, error = rest.partition("\t")
            return Import(module, error or None)
    return None
