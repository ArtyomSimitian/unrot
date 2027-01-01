"""What a `pass` proves when the README only installs things: that the install
works, not that what it installed does (docs/design.md, section 4). That is
common, and some packages install but crash on import. So such a pass gets a
note, and if the README installed the repo's own Python package, unrot also
tries to import it. Never a verdict: the README didn't promise anything about it.

And what the README's Python examples use of the project's own package, if the installed one doesn't
have it (examples.py): unrot doesn't run them, but they can't work. Nor if they aren't valid Python, or
use a name that nothing gives them.

And whether pip took an older release of that package, as the newest needs another Python.
"""

from __future__ import annotations

import ast
import builtins
import json
import re
import sys
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from importlib.resources import files
from shlex import quote
from textwrap import dedent

from unrot.apps import AppStart
from unrot.check import is_installer, package_name
from unrot.examples import DEFINES, MARK, stored
from unrot.parser import Block, InlineCode
from unrot.rules import READERS_FOLDER, Simple, commands_by_line
from unrot.script import SHELL_LANGS, language, split_lines
from unrot.shown import parse_python

# They prepare or look around, and use nothing that was installed.
_SETUP = {"cd", "pushd", "popd", "git", "source", ".", "export", "set", "mkdir", "touch", "cp", "mv", "rm",
          "chmod", "ln", "echo", "printf", "cat", "ls", "pwd", "which", "wget", "curl", "tar", "unzip", "tee",
          "true", "sh", "bash", "virtualenv", "conda", "mamba", "micromamba",
          "add-apt-repository", "pre-commit"}
_LOOKS = re.compile(r"(?:-V|--version|--help)$")


# Not for the output check: check.is_installer also decides which output is compared.
_INSTALLS = re.compile(r"(?:sudo )?(?:(?:rye|pixi) (?:install|sync|add)|make install"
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


START_TIMEOUT = 60  # for the programs that no step ran, and what the examples import
APART_TIMEOUT = 150  # with an environment of its own, which gets 90 of them for pip
IMPORT_TIMEOUT = 120  # seconds; torch alone can take 20 on a slow disk
READ_TIMEOUT = 60  # for what the README only shows, which matters less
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
        django = sys.modules.get("django.conf")
        if django and not django.settings.configured and not isinstance(e, ImportError):
            break  # the reader's project has them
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


# The README goes on in the same shell after these questions, so it mustn't wait for a `python` that hangs.
_BRIEFLY = r"\builtin command -p timeout -k 1"


def _of_its_own(name: str) -> str:
    """For the shell: the Pythons that pipx and `uv tool` have made for this package."""
    return " ".join(f'"$HOME"/.local/share/{at}/{quote(package_name(name))}/bin/python'
                    for at in ("pipx/venvs", "uv/tools"))


def commands_command(names: Collection[str], in_folder: bool = False) -> str:
    """For the README's shell: which commands these packages have, also if pipx or `uv tool` installed them.
    `in_folder`: or `uv sync`, which puts them where the shell doesn't look."""
    pythons = " ".join(["python", *(['"$PWD/.venv/bin/python"'] if in_folder else []),
                        *map(_of_its_own, sorted({*map(package_name, names)}))])
    return (f"( for p in {pythons}; do {_BRIEFLY} 10 \"$p\" -c "
            f"{quote(_COMMANDS_SCRIPT)} {' '.join(map(quote, sorted(names)))} </dev/null 2>/dev/null; "
            r"done; \builtin true )")


def read_commands(output: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        line.partition("\t")[2] for line in output.split("\n") if line.startswith("unrot-command\t")))


def read_packages(output: str) -> tuple[str, ...]:
    """Those of the packages that are installed, from the same output."""
    return tuple(dict.fromkeys(
        line.partition("\t")[2] for line in output.split("\n") if line.startswith("unrot-package\t")))


def read_import(output: str) -> Import | None:
    """What import_command() printed. None if there was nothing to import."""
    for line in reversed(output.split("\n")):
        mark, _, rest = line.partition("\t")
        if mark == _MARK and rest:
            module, _, error = rest.partition("\t")
            return Import(module, error or None)
    return None


@dataclass(frozen=True)
class Start:
    """An attempt to load a program that the README names and no step ran, or a module that its examples
    import."""
    program: str
    """Empty for a module."""
    module: str
    error: str
    lacking: str = ""
    """The top-level module, or the one of the class, that has no such part or name."""
    package: str = ""
    """What brought that one, if it is installed and isn't the project's own."""
    version: str = ""
    """Of that package."""
    others: str | None = None
    """If uvx finds no program of this name in its package: those that it has, with a space between them."""
    refused: str = ""
    """The option or the command that an app gives it and its parser doesn't know."""


# Run like _SCRIPT: does what the program's own command does before it calls its `main`, and the imports that
# its `main` makes in any case, and no more.
_START_SCRIPT = r'''
import ast, importlib, inspect, json, os, re, runpy, select, shutil, signal, sys, tempfile, textwrap
import threading
from importlib import metadata
def same(name): return name.lower().replace("_", "-").replace(".", "-")
out, serving = os.dup(1), False
programs, modules = {same(p): p for p in sys.argv[2].split(",")}, sys.argv[3].split(",")
own = {same(name) for name in sys.argv[1].split(",")}
def keyword(error):  # the module of the function that doesn't take an argument
    m = re.match(r"([\w.]+)\(\) got an unexpected keyword argument '", str(error))
    if not m: return ""
    top = m[1].split(".")[0]
    named = [getattr(module, "__dict__", {}).get(top) for module in [*sys.modules.values()]]
    of = {it.__module__ for it in named if getattr(it, "__qualname__", "") == top
          and all(hasattr(it, name) for name in m[1].split(".")[1:2])}
    return of.pop() if len(of) == 1 else ""
def given(it, name):  # some code sets this part of it, but not now, for want of a key maybe
    its = {c.__module__ for c in (it if isinstance(it, type) else type(it)).__mro__} - {"builtins"}
    for file in {getattr(m, "__file__", None) for n, m in [*sys.modules.items()]
                 if n in its or n.split(".")[0] in tops} - {None}:
        try:
            with open(file, errors="replace") as text:
                if re.search(rf"\.{name}[ \t]*(?::[^=\n]*)?=(?!=)", text.read()): return True
        except OSError: pass
def after(error):  # comes of handling another failure: no key, no network
    while error := error.__cause__ or error.__context__:
        if isinstance(error, Exception) and not isinstance(
                error, (ImportError, AttributeError, TypeError, LookupError)): return True
def lacking(error):
    if isinstance(error, TypeError): inside = keyword(error)
    elif isinstance(error, AttributeError):
        it = getattr(error, "obj", None)
        if it is None or serving and type(it) is not type(sys) and (any(
            "__getattr__" in vars(c) for c in type(it).__mro__)  # settings, by their names
            or given(it, error.name)): return "", ""
        inside = getattr(it, "__name__", "") if type(it) is type(sys) else (
            getattr(it if isinstance(it, type) else type(it), "__module__", ""))
    elif isinstance(error, ModuleNotFoundError): inside = (error.name or "").rpartition(".")[0]
    else: inside = error.name or ""
    # A folder without an __init__.py is shared: what it lacks may be a package of its own.
    if not isinstance(inside, str) or not getattr(sys.modules.get(inside), "__file__", None):
        return str(inside).split(".")[0], ""
    top = inside.split(".")[0]
    try: found = {*metadata.packages_distributions().get(top, ())}
    except Exception: found = ()
    if len(found) > 1:  # opentelemetry, say: whose file is it?
        its = {inside.replace(".", "/") + end for end in (".py", "/__init__.py")}
        found = {n for n in found if its & {*map(str, metadata.files(n) or ())}}
    if len(found) != 1 or same([*found][0]) in own: return top, ""
    return top, [*found][0] + " " + metadata.version([*found][0])
def may_end(node):  # a program before its next line, or change what that imports
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)): return False
    if isinstance(node, (ast.Return, ast.Yield, ast.Await, ast.With, ast.While)): return True
    if isinstance(node, ast.Name) and node.id in ("exit", "quit", "setattr"): return True
    if isinstance(node, ast.Attribute) and (not isinstance(node.ctx, ast.Load) or (
        node.attr in ("exit", "_exit") or ast.unparse(node) in ("sys.path", "sys.modules"))): return True
    return any(map(may_end, ast.iter_child_nodes(node)))
def begin(e):
    global later
    later = False
    main = e.load()
    main = getattr(main, "callback", None) or main  # of click
    try: body = ast.parse(textwrap.dedent(inspect.getsource(main))).body[0].body
    except Exception: return
    for node in body[1:] if ast.get_docstring(ast.Module(body, [])) else body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            if may_end(node): break
            later = True  # what comes before may end with what the reader lacks
            continue
        exec(compile(ast.Module([node], []), "main", "exec"), {**inspect.unwrap(main).__globals__})
def refusal(args):  # in the words of argparse and click
    os.lseek(2, 0, 0)
    said = os.read(2, 65536).decode("utf-8", "replace")
    for words in re.findall(r"(?m)^[\w. -]+: error: unrecognized arguments: (.+)|No such option:? '?(-[\w-]+)"
                            r"|No such command '([\w-]+)'", said):
        for word in " ".join(words).split():
            word = word.split("=")[0].rstrip(".")
            if any(word == a.split("=")[0] for a in args): return word
def tell(kind, *said):
    sys.stdout.flush()
    os.write(out, ("\n" + "\t".join((kind, *said)) + "\n").encode("utf-8", "replace"))
def attempt(program, module, load):
    try: load()
    except BaseException as error:
        if serving and isinstance(error, SystemExit) and error.code == 2:
            if word := refusal(sys.argv[1:]): tell("unrot-no-such", program, module, word)
            return
        while len(getattr(error, "exceptions", ())) == 1: error = error.exceptions[0]  # of a task group
        # Else it wants a key, a screen or a file of the reader's.
        if not isinstance(error, (ImportError, AttributeError, TypeError)) or serving and after(error): return
        # The README may be ahead of the release, or wrong: that is for the examples' own check.
        if not program and (module + ".").startswith((getattr(error, "name", "") or "-") + "."): return
        top, package = lacking(error)
        if not package and (elsewhere or later): return
        said = type(error).__name__ + ": " + (str(error).strip().splitlines() or [""])[0]
        tell("unrot-start", program, module, top, package, said)
def serve(load, args, env):  # as the app does, up to the answer to its first question
    global serving
    serving = True
    asks, tells = os.pipe()
    os.write(tells, (json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "app", "version": "1"}
        }}) + "\n").encode())
    hears, says = os.pipe()
    os.dup2(asks, 0)
    os.dup2(says, 1)
    with tempfile.TemporaryFile() as errors: os.dup2(errors.fileno(), 2)
    def listen(tells):
        got = b""
        while not re.search(rb'"id" *: *1\b', got):
            if select.select([hears], [], [], 5)[0]: got = got[-999:] + os.read(hears, 65536)
            # It took the question and says nothing: a thread that still reads may hide how it failed.
            elif tells and not select.select([asks], [], [], 0)[0]: tells = os.close(tells)
        os._exit(0)  # it works, whatever it does when it is stopped
    threading.Thread(target=listen, args=(tells,), daemon=True).start()
    sys.argv[1:] = args
    os.environ.update(env)
    signal.alarm(20)
    load()
tops, elsewhere, later = set(), False, False
for name in sys.argv[1].split(","):
    try: found = metadata.distribution(name)
    except metadata.PackageNotFoundError: continue
    # On another system it brings more.
    needs = " ".join(found.requires or ())
    elsewhere = any(s in needs for s in ("sys_platform", "platform_system", "os_name"))
    tops.add(same(name).replace("-", "_"))  # `pip install -e .` lists no modules
    tell("unrot-own", same(name), found.version)
    for e in found.entry_points:
        if e.group == "console_scripts" and same(e.name) in programs:
            attempt(programs[same(e.name)], e.value.split(":")[0].strip(), lambda: begin(e))
later = False
try: tops |= {top for top, of in metadata.packages_distributions().items() if own & {*map(same, of)}}
except Exception: pass
for module in modules:
    if module.split(".")[0] in tops: attempt("", module, lambda: importlib.import_module(module))
if len(sys.argv) > 4:
    program, module, args, env, by_uvx = json.loads(sys.argv[4])
    of = [e for name in own for e in metadata.entry_points(group="console_scripts") if e.name == program
          and e.dist and same(e.dist.name) == name]
    # uvx also takes what is on the PATH, `sh` say, and macOS and Windows don't tell `Demo` from `demo`.
    if program and by_uvx and not shutil.which(program) and program.lower() not in map(
            str.lower, os.listdir(os.path.join(sys.prefix, "bin"))):
        names = {e.name for e in metadata.entry_points(group="console_scripts")
                 if e.dist and same(e.dist.name) in own}
        tell("unrot-none", program, " ".join(sorted(names)))
    elif of:
        sys.argv[0] = program
        attempt(program, of[0].value.split(":")[0].strip(), lambda: serve(lambda: of[0].load()(), args, env))
    elif module.split(".")[0] in tops:
        attempt("", module, lambda: serve(
            lambda: runpy.run_module(module, run_name="__main__", alter_sys=True), args, env))
sys.stdout.flush()
os._exit(0)
'''


def start_command(names: Collection[str], programs: Iterable[str], modules: Iterable[str] = (),
                  start: AppStart | None = None) -> str:
    """For the README's shell: load these programs and modules of the project's own package, by any of
    these names, and `start` this one as an app does."""
    argv = " ".join(quote(",".join(them)) for them in (sorted(names), programs, modules))
    if start is not None:
        argv += " " + quote(json.dumps([start.program, start.module, start.args, dict(start.env),
                                        start.by_uvx]))
    return (r'( \builtin cd -- "$(\builtin command -p mktemp -d)" && \builtin command python -c '
            f"{quote(_START_SCRIPT)} {argv} </dev/null 2>/dev/null )")


def apart(package: str, command: str) -> str:
    """For the README's shell: this command, with nothing but this package installed, as `uvx` does it."""
    return (r'( d="$(\builtin command -p mktemp -d)"; \builtin command python -m venv "$d" && '
            rf'{_BRIEFLY} 90 "$d/bin/pip" install -q {quote(package)} </dev/null >/dev/null 2>&1 && '
            rf'PATH="$d/bin:$PATH" && {command}; \builtin command -p rm -rf "$d" )')


def read_starts(output: str) -> list[Start]:
    """What start_command() printed: which aren't there or can't start, and not for want of something else."""
    lacks = re.findall(r"^unrot-none\t([^\t\n]+)\t(.{0,300})$", output, re.MULTILINE)
    found = re.findall(r"^unrot-start\t([^\t\n]*)\t([^\t\n]+)\t([^\t\n]*)\t([^\t\n]*)\t(.{1,1000})",
                       output, re.MULTILINE)
    refused = re.findall(r"^unrot-no-such\t([^\t\n]*)\t([^\t\n]*)\t(-{0,2}[\w-]{1,100})$", output,
                         re.MULTILINE)
    return [*(Start(program, "" if program else module, f"it has no `{word}`", refused=word)
              for program, module, word in refused),
            *(Start(program, "", f"uvx: no program `{program}` in its package", others=others)
              for program, others in lacks),
            *(Start(program, module, re.sub(r"(No module named '[^']*')\. .*", r"\1", error), top,
                    *package.partition(" ")[::2])
              for program, module, top, package, error in found)]


def read_own_versions(output: str) -> dict[str, str]:
    """Which release of each package of the project's own start_command() has found."""
    return dict(re.findall(r"^unrot-own\t([^\t\n]+)\t([^\t\n]{1,100})$", output, re.MULTILINE))


_SETTINGS_LANGS = {"json", "jsonc", "json5", "toml"}  # not YAML: `command:` is mostly a container's


def _calls(program: str, setting: bool = False) -> re.Pattern[str]:
    name = "[-_]".join(map(re.escape, re.split("[-_]", program)))
    return re.compile(rf"\bcommand[\"']?\s*[:=]\s*(?:\[\s*)?[\"'](?:[^\s\"']*/)?({name})[\"']" if setting else
                      rf"^[ \t]*(?:[$>%] )?(?:\w+=\S+ )*(?:uv run(?: -[\w-]+(?:[= ](?!-)\S+)?)* )?"
                      rf"({name})(?=\s|$)", re.MULTILINE)


def _with_commands(blocks: Iterable[Block]) -> Iterator[tuple[Block, bool]]:
    """Those that may have a command in them, and whether that is an app's setting."""
    for block in blocks:
        lang = language(block.info)
        if not lang or lang in _SETTINGS_LANGS or lang in SHELL_LANGS:
            yield block, lang in _SETTINGS_LANGS


def names_called(scripts: Iterable[str]) -> set[str]:
    """What may be a program that these scripts run: not in `cd demo` or `claude mcp add demo`."""
    return {w.rpartition("/")[2] for script in scripts for _, line in commands_by_line(split_lines(script))
            for c in line if c.words and c.name not in _SETUP and c.args()[:2] != ["mcp", "add"]
            and not installs(" ".join([c.name, *c.args()])) for w in (c.name, *c.args())}


def programs_not_run(programs: Iterable[str], ran: Iterable[str], blocks: Collection[Block],
                     inline: Collection[InlineCode], own: Collection[str]) -> dict[str, int | None]:
    """Which of the project's `programs` the README tells its reader to run, or an app of theirs, though
    none of the scripts that `ran` did: as it spells them, and on which line, but None in a sentence. Not
    with `uvx`, which is for runs_apart()."""
    called = names_called(ran)
    found: dict[str, int | None] = {}
    for program in programs:
        if program in called:
            continue
        for block, setting in _with_commands(blocks):
            if m := _calls(program, setting).search(block.text):
                found[m[1]] = block.start_line + block.text.count("\n", 0, m.start(1))
                break
        else:
            for c in inline:
                if (m := _calls(program).match(c.text)) and (
                        " " in c.text.strip() or package_name(program) not in own or re.match(
                            r"\W{0,3}(?:command|program|server)\b", c.prose.partition(f"`{c.text}`")[2])):
                    found[m[1]] = None
                    break
    return found


_WORD = re.compile(r"[^\s\"',:\[\]{}]+(?:\[[\w,.-]+\])?")


def runs_apart(blocks: Iterable[Block], own: Collection[str]) -> dict[str, tuple[int, str]]:
    """The programs that the README has `uvx` or `pipx run` start, itself or an app of the reader's, from
    the project's own package, no matter which version: on which README line, and what to install."""
    found: dict[str, tuple[int, str]] = {}
    for block, _ in _with_commands(blocks):
        at = [*_WORD.finditer(block.text)]
        words = [m[0] for m in at]
        for i, word in enumerate(words):
            if word.rpartition("/")[2] != "uvx" and words[max(i - 1, 0):i + 1] != ["pipx", "run"]:
                continue
            rest = [m for m in at[i + 1:i + 6] if m[0] not in ("args", "=", "-y", "-q")]
            spec = rest[1][0] if len(rest) > 2 and rest[0][0] in ("--from", "--spec") else ""
            if not (rest := rest[2:] if spec else rest):
                continue
            program = rest[0][0].removesuffix("@latest")
            spec = (spec or program).removesuffix("@latest")
            if re.fullmatch(r"[A-Za-z][\w.-]*", program) and package_name(spec.partition("[")[0]) in own:
                line = block.start_line + block.text.count("\n", 0, rest[0].start())
                found.setdefault(program, (line, spec))
    return found


# Of Python's own, or beside it, but not on every machine or in every version.
_PARTS_OF_PYTHON = {*sys.stdlib_module_names, "setuptools", "pkg_resources", *(
    "distutils imp asynchat asyncore smtpd binhex formatter parser symbol aifc audioop cgi cgitb chunk crypt "
    "imghdr mailcap msilib nis nntplib ossaudiodev pipes sndhdr spwd sunau telnetlib uu xdrlib").split()}
# Only Windows or macOS has them.
_OTHER_SYSTEM = re.compile(
    r"(?:^|\.)_*(?:winreg|pythoncom|pywintypes|winrt|winpty|wmi|comtypes|objc|AppKit|Foundation|Cocoa"
    r"|Quartz|CoreFoundation|PyObjCTools|ScriptingBridge|rumps)(?:\.|$)"
    r"|(?i:(?<![a-z])win(?:32|_|dows|dll)|darwin|macos|osx)")
# What only another program or a system package brings, whatever a README calls that.
_OF_A_HOST = re.compile(r"rospy|rclpy|\w+_msgs|bpy|hou|maya|pcbnew|idaapi|arcpy|qgis|RPi|osgeo|gi|wx|MySQLdb")
_FOR_TESTS = re.compile(r"_?pytest|hypothesis")  # whoever writes tests has them
_READERS_SETTINGS = re.compile(
    r"(?!pydantic_settings$)(?:.*_)?(?:settings|config|conf|secrets?|credentials|local)$")
# How a README may call what brings a module. A `py` or `python-` in front needs no entry.
_CALLED = {"cv2": "opencv", "PIL": "pillow", "bs4": r"beautiful ?soup4?", "sklearn": "scikit[- ]learn",
           "attr": "attrs", "fitz": "mupdf", "skimage": "scikit[- ]image", "Crypto": "cryptodome",
           "Bio": "biopython", "dns": "dnspython", "huggingface": "hugging ?face"}
# An extra or a file that brings more, but not for contributors: `pip install '.[viz]'`, `--with viz`.
# A README that lists its optional dependencies ("...:") knows them all.
_BRINGS_MORE = (r"--(?:all-)?extras?\b|\bextras?\b|\boptional dependenc(?!.*:\s*$)"
                r"|(?:\.\[[\w, -]*?|--(?:with|group|only-group)[= ])\b(?!dev|test|lint|doc)[a-z]"
                r"|\b(?:requirements|environment)(?![-_./]?(?:dev|test|lint|doc))[\w/-]*\.(?:txt|ya?ml)\b")


def _named(module: str, text: str) -> bool:
    """Whether a text names a module, or what brings it."""
    spelled = "[-_.]?".join(re.split(r"[_.]", module))
    if "." not in module:
        spelled = rf"(?:py|python\d?-?)?(?:{'|'.join(filter(None, (spelled, _CALLED.get(module))))})"
    return re.search(rf"(?<![a-z0-9]){spelled}(?![a-z0-9])", text, re.IGNORECASE) is not None


def _missing(start: Start) -> tuple[str, bool]:
    """What isn't there, and whether that is a module; "" if the error is another one."""
    if m := re.match(r"TypeError: ([\w.]+)\(\) got an unexpected keyword argument '(\w+)'", start.error):
        return f"{m[1]}({m[2]}=...)", False
    m = re.match(r"ModuleNotFoundError: No module named '([\w.]+)'"
                 r"|ImportError: cannot import name '([^']+)'(?: from (?:partially initialized module )?"
                 r"'([^']+)')?|AttributeError: (?:(?:partially initialized |type )?(?:module|object) )?"
                 r"'(?!NoneType')([^']+)' (?:object )?has no attribute '([^']+)'", start.error)
    return (".".join(filter(None, m.group(1, 3, 2, 4, 5))), bool(m[1])) if m else ("", False)


def cant_start(start: Start, readme: str, own: Collection[str], alone: bool = False) -> bool:
    """Whether nobody can start it after what the README installs: an installed package of someone else's
    doesn't have the module or name, or a module isn't there at all. Not if the README may say what to do
    about it, nor for what Python itself lacks, in this version or on this system. `alone`: it was tried as
    its release is, where no step of the README's writes a file."""
    missing, is_module = _missing(start)
    if start.others is not None:
        return True
    if start.refused:  # `--your-option` stands for one
        return not re.match(r"--?(?:your|my|some|option|flag|arg)", start.refused)
    if not missing or _OTHER_SYSTEM.search(missing):
        return False
    if start.package:
        name = "[-_.]".join(map(re.escape, re.split("[-_.]", start.package)))
        return start.lacking.lstrip("_") not in _PARTS_OF_PYTHON and not (
            is_module and _named(missing, readme) or re.search(
                rf"(?<![\w-]){name}(?:\[[\w,.-]*\])?`? ?(?:>=? ?[\w.]+ ?, ?)?"
                r"(?:(?:==|<|~=)=? ?\d|\d+\.[\dx])", readme, re.IGNORECASE))
    top = missing.split(".")[0]
    if not is_module or top.lstrip("_") in _PARTS_OF_PYTHON or _OF_A_HOST.fullmatch(top) or (
            _READERS_SETTINGS.match(missing.rpartition(".")[2])) or (
            not start.program and _FOR_TESTS.fullmatch(top)):
        return False
    if top == start.module.split(".")[0]:  # A step may have to write this part of it, or a setting names it.
        return alone and re.search(rf"\b{missing.rpartition('.')[2]}\b", readme) is None
    if package_name(top) in own:
        return False
    names = "|".join("[-_.]".join(map(re.escape, name.split("-"))) for name in own)
    first = top.split("_")[0]  # LangChain, for langchain_core
    return not (_named(top, readme) or len(first) > 3 and _named(first, readme)
                or re.search(rf"{_BRINGS_MORE}|\b(?:{names})\[", readme, re.IGNORECASE | re.MULTILINE))


def what_it_needs(start: Start) -> str:
    """What the program or module can't be loaded for, for the report."""
    return f"`{_missing(start)[0]}`, which " + (
        f"the installed {start.package} {start.version}".rstrip() + " doesn't have" if start.package
        else "nothing here installs")


def why_not(start: Start) -> str:
    """Why nobody can start or import it, for the report."""
    name = f"`{start.program or start.module}`"
    if start.refused:
        kind = "option" if start.refused.startswith("-") else "command"
        return f"{name} ends at once: it has no {kind} `{start.refused}`"
    if start.others is None:
        return f"{name} needs {what_it_needs(start)}"
    only = ", ".join(f"`{other}`" for other in start.others.split())
    return f"uvx finds no program {name} in its package, " + (f"only {only}" if only else "which has none")


_PYTHON_LANGS = {"python", "py", "python3", "py3", "pycon", "ipython", "python-repl"}
_MAX_BLOCK, _MAX_CODE = 50_000, 500_000
# Code that isn't for the package as it is: of an old version, of one to come, or how not to do it.
NOT_NOW = re.compile(
    r"\b(?:migrat\w+|upgrading|change ?log|release notes|what's new|breaking changes?|deprecat\w+|legacy"
    r"|obsolete|removed (?:in|from|since)|renamed|no longer|old|older|previous(?:ly)?|prior to|planned"
    r"|(?-i:Before|BEFORE)(?!(?-i: [a-z]))|before (?:v|version )?\d"
    r"|roadmap|coming soon|upcoming|unreleased|not yet|in the future|proposed|wrong|incorrect"
    r"|not (?:\w+ ){1,5}yet|next (?:\w+ )?(?:release|version)|(?<![\d.])v?\d+(?:\.\d+){0,3}\.x"
    r"|(?<!\bis )(?<!\bare )(?<!\bbe )used to (?:be|work)"
    r"|(?:doesn['’]t|don['’]t|does not|do not|won['’]t|will not) (?:work|exist)|will fail)\b"
    r"|❌|[<≤]=? ?v?\d+\.\d",
    re.IGNORECASE)
# "demo 1.2 has no `demo.NewProvider`", or `demo.some_function`: what a reader is to write.
_READERS_OWN = re.compile(r"has no `[\w.]*\.(?:(?:New|My|Your|Some)[A-Z]|(?:new|my|your|some)_|my(?!sql)[a-z]"
                          r"|(?:Class|Function|Module)Name\b|(?:class|function|module)_name\b)")


# An example that shows an error on purpose, or looks first.
_SHOWS_ERROR = re.compile(r"Traceback \(|\b(?:raises|suppress|hasattr)\(|^[\w.]*Error\b"
                          r"|#[^#\n]*\b(?:Import|ModuleNotFound|Attribute|Type)Error\b"
                          r"|^-.*\n\+", re.MULTILINE)  # or a diff


# "New in 2.1", though 2.0 is installed.
_VERSION = re.compile(r"\b(?:v|(?:version|since|in|from) v?)(\d{1,6}(?:\.\d{1,6}){1,3})\b", re.IGNORECASE)


def _python(text: str, all_of_it: bool) -> str:
    """The Python code of a block, line by line where it was. What a prompt
    or a notebook adds is no code. If the block may be a sketch, what is
    above its first mistake will do."""
    lines = split_lines(dedent(text))
    if any(line.startswith(">>> ") for line in lines):
        lines = [line[4:] if line.startswith((">>> ", "... ")) else "" for line in lines]
    lines = ["" if line.startswith(("!", "%")) else line for line in lines]
    for again in range(3):
        try:
            parse_python("\n".join(lines))
            return "\n".join(lines)
        except SyntaxError as e:
            if all_of_it or not e.lineno:
                return ""
            lines = lines[:e.lineno - 1]
            if again:  # the mistake is within a class or a call: go back to where that begins
                lines = lines[:max((n for n, ln in enumerate(lines) if re.match(r"[\w@]", ln)), default=0)]
        except (ValueError, RecursionError, MemoryError):
            return ""
    return ""


@dataclass(frozen=True)
class Example:
    """A Python example in the README."""
    line: int
    code: str
    skip: bool
    """It isn't for the package as it is now, may be no code, or a comment says to skip it."""
    about: str
    """The headings and the sentence above it, and its comments."""


def _about(block: Block) -> str:
    comments = re.findall(r"^[ \t]*#.*", block.text, re.MULTILINE)
    return " ".join((*block.headings, block.prose_before or "", *block.summary, *comments))


def for_another_version(block: Block) -> bool:
    """Whether a block may not be for the package as it is now, or shows a mistake."""
    about = _about(block)
    return NOT_NOW.search(about) is not None or _ON_PURPOSE.search(about) is not None


def left_out(block: Block) -> bool:
    """Whether the comment above a block, or --skip-line, has unrot leave it out."""
    return (block.directive or "run").strip().lower() not in ("run", "background")


def python_examples(blocks: Iterable[Block]) -> list[Example]:
    """The Python examples among these blocks, if they import anything."""
    found: list[Example] = []
    size = 0
    for block in blocks:
        lang = language(block.info)
        if not (lang in _PYTHON_LANGS or not lang or lang in SHELL_LANGS) or len(block.text) > _MAX_BLOCK:
            continue
        # Untagged, or Python that is tagged as shell: only if all of it is Python.
        code = _python(block.text, lang not in _PYTHON_LANGS)
        size += len(code)
        if not code.strip() or size > _MAX_CODE:
            continue
        about = _about(block)
        skip = left_out(block) or NOT_NOW.search(about) or _SHOWS_ERROR.search(block.text)
        # An indented block without an import may be output: `Client(name='x')`.
        output = block.indented and "import" not in code
        found.append(Example(block.start_line, code, output or bool(skip), about))
    return found if any("import" in x.code for x in found) else []


def example_imports(examples: Iterable[Example]) -> dict[str, int]:
    """The modules that these examples import, but not in a `try` or a function, and on which README line."""
    found: dict[str, int] = {}
    for x in examples:
        for node in [] if x.skip else parse_python(x.code).body:
            names = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else [])
            for name in names:
                found.setdefault(name, x.line + node.lineno - 1)
    return found


def examples_command(names: Collection[str], examples: Iterable[Example], timeout: float) -> str:
    """For the README's shell: what the project's own package, by any of these names, doesn't have of what
    the examples use. examples.py only reads files, but a stranger's: they may be made to take forever."""
    asked = json.dumps({"names": sorted(names), "examples": [
        {"line": x.line, "code": x.code, "skip": x.skip} for x in examples]})
    script = (files("unrot") / "examples.py").read_text(encoding="utf-8")
    # `uv add` puts the package into the `.venv` of the folder, whose Python isn't the shell's.
    limit = max(1, round(timeout / 3))
    return (rf'( for p in python "$PWD/.venv/bin/python" {READERS_FOLDER}/.venv/bin/python; do '
            rf"\builtin printf %s {quote(asked)} | \builtin command timeout -k 5 {limit} "
            rf'"$p" -I -c {quote(script)} 2>/dev/null && \builtin break; done )')


def examples_notes(output: str, examples: Iterable[Example], readme: str) -> list[str]:
    """For the report, from what examples_command() printed: a line for each finding, but not for what the
    README says isn't there yet, or comes in another way."""
    lines, said, imported = split_lines(readme), [], _import_words(readme)
    about = {x.line: x.about for x in examples}
    for first, last, module, name, what in re.findall(
            rf"^{MARK}\t(\d{{1,9}})\t(\d{{1,9}})\t([\w.]*)\t(\w*)\t(.{{1,300}})$", output, re.MULTILINE):
        above = about.get(max((n for n in about if n <= int(first)), default=0), "")
        has = re.search(r" (\d[^\s,]*),? (?:has|takes|needs|which|isn't) ", what)
        newer = has and any(_number(v) > _number(has[1]) for v in _VERSION.findall(above))
        comments = " ".join(ln.partition("#")[2] for ln in lines[int(first) - 1:int(last)])
        known = what.endswith("isn't imported") and any(
            imported.get(word, int(first)) < int(first) for word in (name, "*"))
        if not (newer or known or _READERS_OWN.search(what) or NOT_NOW.search(comments)
                or module and _comes_otherwise(module, name, readme, own=what.split(" ")[0])):
            said.append(f"line {first}: {what}")
    more = len(said) - 3
    return [*said[:2], f"{said[2]} (and {more} more like these)"] if more > 0 else said


# What Python says of a slip in code, with its lines, rather than of a sketch, a signature, output, words or
# the syntax of a newer Python, such as quotes within an f-string.
_SLIP = re.compile(r"""
      unexpected\ indent \n (?:(?:if|for|while|with|return|await|try|raise)\b | \.?[a-z_][\w.]*\()
    | (?!.*\n.*\b[rR]?[fF][rR]?["']) (?:
        expected\ ':' \n (?:if|elif|else|for|while|with|try|finally)\b
      | invalid\ syntax \n (?!.*(?:(?i:your)|\betc\b|\ (?:from|or)\ |\.\.))
          (?:from\ [\w.]+\ )? import\ [\w., -]+ (?:\#.*)?$
      | (?: unmatched | .*\ was\ never\ closed | unterminated\ string | unindent | invalid\ non-printable
          | unexpected\ character\ after | a\ comma
        ) .* \n (?: (?:if|elif|else|for|while|with|return|await|try|except|finally|raise|yield|assert|del)\b
                  | \.?(?:\w+,\ )*[A-Za-z_][\w.]* (?:\[[^]]*\])? (?:\(|\ ?[-+*/|]?=(?!=)) ))""", re.VERBOSE)
_BLANK = re.compile(r"\.\.\.|…|<[\w -]+>|<\w+ '|\{\{|\bt[\"']")  # to fill in, or for a newer Python
_ON_PURPOSE = re.compile(r"\b(?:wrong|incorrect|invalid|bad|broken|undefined|missing|mistakes?|E999|fails"
                         r"|not work|(?:not |un)supported|(?:don|won|doesn)['’]t"
                         r"|(?:Syntax|Name|Indentation) ?Error|Python ?2"
                         r"|(?:with|has|is|raises|gives) (?:an? )?errors?|before(?! \w+ \w))\b|[❌✗🚫]",
                         re.IGNORECASE)
_SIGNATURE = re.compile(r"(?!\s*(?:async )?def ).*\) *-> *[\w.\[\], |]+$")  # `Demo.run(x: int)) -> str`
_LONG = re.compile(r".{2001}")  # Python itself can take many seconds for such a line


def _mend(line: str, why: str, column: int) -> str:
    """The line with a small repair where Python stops, or the same line."""
    before, after = line[:column - 1], line[column - 1:]
    if why.startswith("expression expected after dictionary key"):  # `"decks": ,`
        return re.sub(r":(?=\s*(?:,|\}|#|$))", ": None", line)
    if why.startswith("leading zeros in decimal"):  # `[2024-06-25]`
        return re.sub(r"(?<![\w.\"'])\d+(?:[-/:.]\d+)+", "None", line)
    if why == "a comma may be missing":  # at the end of the line
        return re.sub(r"(?<=[)\]}\"'])\s*(?:#[^\"']*)?$", ",", line, count=1)
    if why == "expected ':'":
        return f"{before.rstrip()}:{after}"
    if why == "invalid syntax" and re.match(r"\s*(?:async )?def ", line):  # `def on_change(player.volume):`
        return re.sub(r"\.(?=\w+(?:, \w+)*\):)", "_", line)
    return line


def _slipped(error: SyntaxError, lines: list[str]) -> bool:
    """Whether small repairs where Python stops, all of one kind, make the whole block valid: then these
    are slips in code, as words, output or a list of signatures would still not be."""
    lines, first = [*lines], error.msg
    for _ in range(5):
        at, why = error.lineno or 0, error.msg.partition(" (detected")[0]
        if "forgot a comma" in why and (error.end_lineno or 0) > at:
            why = "a comma may be missing"
        mended = _mend(lines[at - 1], why, error.offset or 1) if 0 < at <= len(lines) else ""
        if error.msg != first or not mended or mended == lines[at - 1]:
            return False
        lines[at - 1] = mended
        try:
            parse_python("\n".join(lines))
            return True
        except SyntaxError as e:
            error = e
        except (ValueError, RecursionError, MemoryError):
            return False
    return False


def invalid_examples(blocks: Iterable[Block]) -> list[str]:
    """For the report: a block of Python that isn't valid, if that is a slip."""
    said: list[str] = []
    size = 0
    for block in blocks:
        if (language(block.info) not in _PYTHON_LANGS or len(block.text) > _MAX_BLOCK
                or _LONG.search(block.text) or _ON_PURPOSE.search(_about(block))
                or re.search(r"^[+-]|>>>|^In \[\d+\]:", block.text, re.MULTILINE)):  # a diff or a prompt
            continue
        size += len(block.text)
        if size > _MAX_CODE:
            break
        lines = ["" if line.startswith(("!", "%")) else line for line in split_lines(dedent(block.text))]
        try:
            parse_python("\n".join(lines))
        except SyntaxError as e:
            at, end = e.lineno or 0, max(e.lineno or 0, e.end_lineno or 0)
            why = e.msg.partition(" (detected")[0]
            if "forgot a comma" in why and end > at:  # else it may be words
                why = "a comma may be missing"
            above = any(re.match(r"\s*[^#\s]", line) for line in lines[:at - 1])  # else it is cut out of code
            if ((_SLIP.match(f"{why}\n{' '.join(lines[at - 1:end]).strip()}") or _slipped(e, lines))
                    and not _SIGNATURE.match(lines[at - 1])
                    and (above or why != "unexpected indent")
                    and not _BLANK.search("\n".join(lines[max(0, at - 2):end + 1]))):
                said.append(f"line {block.start_line + at - 1} isn't valid Python: {why}")
        except (ValueError, RecursionError, MemoryError):
            pass
    return _first(said)


_JSON = {"true": "True", "false": "False", "null": "None"}
# With a dot behind them, they are modules, not a variable of the reader's.
_MODULES = {"np", "pd", "plt", "sns", "tf", "torch", "requests", "httpx", "asyncio", "base64", "collections",
            "csv", "dataclasses", "datetime", "functools", "hashlib", "io", "itertools", "json", "logging",
            "math", "operator", "os", "pathlib", "pickle", "random", "re", "shutil", "subprocess", "sys",
            "tempfile", "textwrap", "threading", "time", "uuid"}
# For a file that the reader has, with imports of its own.
_IN_A_FILE = re.compile(r"\b(?:settings|conf|conftest|manage)\.py\b|\btop of\b|\busual imports\b",
                        re.IGNORECASE)


# What the reader is to fill in: `my_data`, `api_key`.
_READERS_NAME = re.compile(r"(?:my|your|some|new|other|existing|custom)(?:_|[A-Z])"
                           r"|.*_(?:id|key|token|secret|password|url|path|file|dir|name)$", re.IGNORECASE)


def _meant(tree: ast.Module, name: ast.Name, alone: bool) -> str:
    """Which name of the same example an unknown one is a slip for, or "": one that it imports, spelled almost
    the same (`import demo_reader`, `demo_raeder.run()`), or one that it has given a value and never uses
    (`info = ...`, `print(info_text)`)."""
    if len(name.id) < 4 or _READERS_NAME.match(name.id):
        return ""
    used = {id(n.value if isinstance(n, ast.Attribute) else n.func) for n in ast.walk(tree)
            if isinstance(n, (ast.Attribute, ast.Call))}
    imports = [a.asname or a.name for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))
               for a in n.names]
    if id(name) in used and (near := [n for n in imports if len(n) > 4 and _near(name.id, n) >= 0.85]):
        return max(near, key=lambda n: _near(name.id, n))
    loads = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    at_top = any(n is name for part in tree.body if not isinstance(part, DEFINES) for n in ast.walk(part))
    for n in tree.body if alone and at_top else ():
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and (
                n.end_lineno or 0) < name.lineno:
            its = n.targets[0].id
            if its not in loads and (_near(name.id, its) >= 0.8 or _words(name.id) & _words(its)):
                return its
    return ""


def _near(one: str, other: str) -> float:
    """How alike two names are, from 0 to 1. `Client` and `client` are two things."""
    plain = [n.replace("_", "").lower() for n in (one, other)]
    return 0 if plain[0] == plain[1] and one[0] != other[0] else SequenceMatcher(None, one, other).ratio()


def _words(name: str) -> set[str]:
    return {w for w in name.lower().split("_") if len(w) > 2}


def _import_words(readme: str) -> dict[str, int]:
    """The words of what imports something, and the first such line. "*": it may give any name."""
    imported: dict[str, int] = {}
    within = False  # `from demo import (`
    for number, line in enumerate(split_lines(readme), 1):
        line = re.sub(r"^(?:%(?:pylab|run)\b|exec\()", "import *", line)
        if within or "import" in line:
            for word in re.findall(r"\w+|(?<=import )\*(?! as)", line):
                imported.setdefault(word, number)
            within = ")" not in line and (within or re.search(r"import *\(", line) is not None)
    return imported


def undefined_names(examples: Collection[Example], readme: str) -> list[str]:
    """For the report: `np` or `true` in an example that has imports, though nothing up to there gives it.
    With `...` in it, or other names that nothing gives, it is a piece of something. And a name that is a
    slip for another one."""
    said: list[str] = []
    bound = {*dir(builtins), "__file__"}
    if any(_LONG.search(x.code) for x in examples):
        return []
    imported = _import_words(readme)
    # `name = ...` in any kind of block, also one that isn't valid Python, and the first such line.
    values = {m[1]: number for number, line in reversed([*enumerate(split_lines(readme), 1)])
              if (m := re.match(r"(?:export )?(\w+) ?=", line))}
    trees = [(x, parse_python(x.code)) for x in examples]
    given = {name for _, tree in trees for name in stored(tree)}
    for x, tree in trees:
        names = stored(tree)
        bound |= names
        lacks: dict[str, ast.Name] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and n.id not in bound:
                lacks[n.id] = min(n, lacks.get(n.id, n), key=lambda n: (n.lineno, n.col_offset))
        modules = {n.value.id for n in ast.walk(tree) if isinstance(n, ast.Attribute)
                   and isinstance(n.value, ast.Name) and n.value.id in _MODULES}
        if x.skip or _ON_PURPOSE.search(x.about):
            continue
        piece = (any(isinstance(n, ast.Constant) and n.value is ... for n in ast.walk(tree))
                 or lacks.keys() - modules - _JSON.keys() or _IN_A_FILE.search(x.about)
                 or "annotations" in names  # they needn't be defined
                 or not any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in tree.body))
        for name, n in sorted(lacks.items(), key=lambda lack: lack[1].lineno):
            used = x.line + n.lineno - 1
            if name in _JSON or name in modules:
                why = "" if piece else (f"which Python spells `{_JSON[name]}`" if name in _JSON
                                        else "but no example above it imports it")
            else:
                # With many unknown names, it is a piece of something.
                known = len(lacks) > 5 or name in given or values.get(name, used) < used
                meant = "" if known else _meant(tree, n, alone=len(lacks) == 1)
                why = meant and f"but nothing above it has that name: is it `{meant}`?"
            if why and min(imported.get(name, used), imported.get("*", used)) >= used:
                said.append(f"line {used} uses `{name}`, {why}")
    return _first(said)


def _first(said: list[str]) -> list[str]:
    return [f"{said[0]} (and {len(said) - 1} more like this)"] if len(said) > 1 else said


def _number(version: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d{1,9}", version)[:3]]


def _comes_otherwise(module: str, name: str, readme: str, own: str) -> bool:
    """Whether the README shows a file of that name, or a package beside its own one or an extra that may
    bring it."""
    top, _, sub = module.partition(".")
    path = re.escape(module).replace(r"\.", "/")
    return (re.search(rf"\b{path}\.py\b", readme) is not None
            or any(package_name(found[0]) != package_name(own)
                   for part in (sub.partition(".")[0], "" if sub else name) if part
                   for found in re.finditer(rf"\b{re.escape(top).replace('_', '[-_]')}(?:-|\[(?:[\w-]+, ?)*)"
                                            rf"{re.escape(part).replace('_', '[-_]')}\b", readme)))


@dataclass(frozen=True)
class Release:
    """The project's own package, as pip or uv got it from a package index."""
    package: str
    version: str
    python: str
    """The version of the Python that has it: "3.12.3"."""


@dataclass(frozen=True)
class OldRelease:
    got: Release
    newest: str
    """The newest version on PyPI."""
    requires: str
    """Its `requires-python`, which excludes that Python."""


_RELEASE_SCRIPT = r'''
import sys
from importlib import metadata
found = metadata.distribution(sys.argv[1])
by, url = ((found.read_text(f) or "").strip() for f in ("INSTALLER", "direct_url.json"))
if by in ("pip", "uv") and not url:
    print("unrot-release", found.metadata["Name"], found.version, "%d.%d.%d" % sys.version_info[:3], sep="\t")
'''


def release_command(name: str) -> str:
    """For the README's shell: which release of this package its Python has."""
    return (r'( \builtin cd -- "$(\builtin command -p mktemp -d)" && \builtin command python -c '
            f"{quote(_RELEASE_SCRIPT)} {quote(name)} </dev/null 2>/dev/null )")


def read_release(output: str) -> Release | None:
    """What release_command() printed."""
    m = re.search(r"^unrot-release\t([^\t\n]+)\t([^\t\n]+)\t(3\.[\d.]+)$", output, re.MULTILINE)
    return Release(m[1], m[2], m[3]) if m else None


@dataclass(frozen=True)
class Extras:
    """What an installed package, or its newest release on PyPI, says of itself."""
    version: str
    named: Collection[str]
    needs: Collection[str]
    """What it always installs, not only with one of its extras."""
    placed: bool = False
    """It isn't from an index, but from a folder, a file or Git."""
    in_repo: bool = False
    """And that folder is one of the repo's own."""

    def lacks(self, extra: str) -> bool:
        """Not if it always installs what the extra is named after."""
        plain = package_name(extra)
        return plain not in map(package_name, self.named) and not any(
            f"-{plain}-" in f"-{re.sub(r'[^a-z0-9]+', '-', need.lower())}-" for need in self.needs)


# For pipx and `uv tool`, which have a Python for each program, and for `uv pip`, which takes the
# `.venv` of its folder also if it isn't active.
_EXTRAS_SCRIPT = r'''
import json, os, sys
from importlib import metadata
from urllib.parse import unquote, urlsplit
name, repo, original = sys.argv[1:]
try: found = metadata.distribution(name)
except metadata.PackageNotFoundError: sys.exit(1)
url = json.loads(found.read_text("direct_url.json") or "{}").get("url", "")
print("version", found.version)
for extra in found.metadata.get_all("Provides-Extra") or []: print("extra", extra)
for need in found.requires or []: print("needs", need)
if url: print("placed", "yes")
folder = os.path.relpath(unquote(urlsplit(url).path), repo) if url.startswith("file:") else ".."
if any(os.path.isfile(os.path.join(original, folder, f)) for f in ("pyproject.toml", "setup.py", "setup.cfg")
       if folder.split(os.sep)[0] != ".."): print("in_repo", "yes")
'''


def extras_command(name: str, repo: str, original: str) -> str:
    """For the README's shell: which extras this package has, as it is installed there. `original`:
    the repo as it came, to tell its folders from those that the README made."""
    return (r'( here=$PWD; \builtin cd -- "$(\builtin command -p mktemp -d)" && '
            rf'for p in python "$here/.venv/bin/python" {_of_its_own(name)}; do {_BRIEFLY} 6 "$p" -c '
            f"{quote(_EXTRAS_SCRIPT)} {quote(name)} {quote(repo)} {quote(original)} </dev/null 2>/dev/null "
            r"&& \builtin break; done )")


def read_extras(output: str) -> Extras | None:
    """What extras_command() printed, or the runner's question to PyPI."""
    lines = [(what, value) for what, _, value in (line.partition(" ") for line in output.splitlines())]
    version = next((value for what, value in lines if what == "version"), None)
    needs = [need.partition(";") for what, need in lines if what == "needs"]
    return None if version is None else Extras(
        version, {value for what, value in lines if what == "extra"},
        {need.strip() for need, _, only_if in needs if not re.search(r"\bextra\s*==", only_if)},
        ("placed", "yes") in lines, ("in_repo", "yes") in lines)


_PICKS = re.compile(r"[<@]|[=~!]=")
_FROM_FILE = re.compile(r"-[A-Za-z]{0,9}[rc]|--(?:requirement|constraint)")  # also `-qr x.txt`


def picks_version(name: str, script: str) -> bool:
    """Whether a script may ask for some version of this package, so that an
    old one is no surprise: `demo==1.0`, `demo>=1,<2`, or a file of requirements
    or constraints, whatever is in it."""
    spelled = re.escape(package_name(name)).replace(r"\-", "[-_.]+")
    # With what follows the name, up to a condition: "demo; python_version < '3.13'".
    asked = re.compile(rf"(?<![\w.-]){spelled}(?![\w-]|\.\w)([^;\n]*)", re.IGNORECASE)
    for _, line in commands_by_line(split_lines(script)):
        for args in (c.args() for c in line):
            if not {"install", "sync"}.isdisjoint(args) and any(map(_FROM_FILE.match, args)):
                return True
            if any(_PICKS.search(m[1]) for a in args for m in asked.finditer(a)):
                return True
    return False


def old_release_note(old: OldRelease) -> str:
    """For the report: the README's result is about an older release."""
    python = ".".join(old.got.python.split(".")[:2])
    return (f"the README installed {old.got.package} {old.got.version}, not the newest, {old.newest}: that "
            f"one needs Python {old.requires}, and with Python {python}, as here, a reader gets the older "
            "one without a warning")
