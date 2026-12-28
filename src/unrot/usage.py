"""What a `pass` proves when the README only installs things: that the install
works, not that what it installed does (docs/design.md, section 4). That is
common, and some packages install but crash on import. So such a pass gets a
note, and if the README installed the repo's own Python package, unrot also
tries to import it. Never a verdict: the README didn't promise anything about it.

And what the README's Python examples import from the project's own package, if
the installed one doesn't have it: unrot doesn't run them, but they can't work.

And whether pip took an older release of that package, as the newest needs another Python.
"""

from __future__ import annotations

import ast
import re
import sys
import warnings
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from shlex import quote
from textwrap import dedent

from unrot.check import is_installer, package_name
from unrot.parser import Block, InlineCode
from unrot.rules import Simple, commands_by_line
from unrot.script import SHELL_LANGS, language, split_lines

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


START_TIMEOUT = 20  # for a program that no step ran
IMPORT_TIMEOUT = 120  # seconds; torch alone can take 20 on a slow disk
LACKING_TIMEOUT = 60  # for what the examples import, which matters less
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


# The README goes on in the same shell after these questions, so it mustn't wait for a `python` that hangs.
_BRIEFLY = r"\builtin command -p timeout -k 1"


def commands_command(names: Collection[str]) -> str:
    """For the README's shell: which commands these packages have."""
    return (f"{_BRIEFLY} 10 python -c "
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


@dataclass(frozen=True)
class Start:
    """An attempt to load a program that the README names and no step ran."""
    program: str
    module: str
    error: str
    lacking: str = ""
    """The top-level module, or the one of the class, that has no such part or name."""
    package: str = ""
    """What brought that one, if it is installed and isn't the project's own."""


# Run like _SCRIPT: does what the program's own command does before it calls its `main`, and no more.
_START_SCRIPT = r'''
import os, sys
from importlib import metadata
programs = sys.argv[2:]
def same(name): return name.lower().replace("_", "-").replace(".", "-")
own = {same(name) for name in sys.argv[1].split(",")}
def lacking(error):
    if isinstance(error, AttributeError):
        it = getattr(error, "obj", None)
        if it is None: return "", ""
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
    return top, "" if len(found) != 1 or same([*found][0]) in own else [*found][0]
for name in sys.argv[1].split(","):
    try: found = metadata.distribution(name)
    except metadata.PackageNotFoundError: continue
    for e in found.entry_points:
        if e.group != "console_scripts" or e.name not in programs: continue
        try: e.load()
        except (ImportError, AttributeError) as error:
            said = type(error).__name__ + ": " + (str(error).strip().splitlines() or [""])[0]
            sys.stdout.flush()
            said = "\t".join(("unrot-start", e.name, e.value.split(":")[0].strip(), *lacking(error), said))
            os.write(1, ("\n" + said + "\n").encode("utf-8", "replace"))
        except BaseException: pass  # a key, a screen or a file of the reader's
sys.stdout.flush()
os._exit(0)
'''


def start_command(names: Collection[str], programs: Iterable[str]) -> str:
    """For the README's shell: load these programs of the project's own package, by any of these names."""
    argv = " ".join(map(quote, (",".join(sorted(names)), *programs)))
    return (r'( \builtin cd -- "$(\builtin command -p mktemp -d)" && \builtin command python -c '
            f"{quote(_START_SCRIPT)} {argv} </dev/null 2>/dev/null )")


def read_starts(output: str) -> list[Start]:
    """What start_command() printed: which can't be loaded, and not for want of something else."""
    found = re.findall(r"^unrot-start\t([^\t\n]+)\t([^\t\n]+)\t([^\t\n]*)\t([^\t\n]*)\t(.+)$",
                       output, re.MULTILINE)
    return [Start(program, module, re.sub(r"(No module named '[^']*')\. .*", r"\1", error), top, package)
            for program, module, top, package, error in found]


_RUNNERS = r"(?:(?:uvx|uv run|uv tool run|pipx run)(?: --?[\w-]+(?:[= ]\S+)?)* )?"
_DATA_LANGS = {"json", "jsonc", "json5", "toml", "yaml", "yml"}


def programs_not_run(programs: Iterable[str], ran: Iterable[str], blocks: Iterable[Block],
                     inline: Iterable[InlineCode], own: Collection[str]) -> list[str]:
    """Which of the project's `programs` the README tells its reader to run, or an app of theirs, though
    none of the scripts that `ran` did."""
    words = {w.rpartition("/")[2] for script in ran for _, line in commands_by_line(split_lines(script))
             for c in line if c.words and not installs(" ".join([c.name, *c.args()]))
             for w in (c.name, *c.args())}
    code = [(language(b.info), b.text) for b in blocks]
    spans = [(c.text, c.prose.partition(f"`{c.text}`")[2]) for c in inline]

    def named(program: str) -> bool:
        name = "[-_]".join(map(re.escape, re.split("[-_]", program)))
        command = re.compile(rf"^[ \t]*(?:[$>%] )?(?:\w+=\S+ )*{_RUNNERS}{name}(?=\s|$)", re.MULTILINE)
        setting = re.compile(rf"[\"']{name}[\"'](?!\s*:)")
        return any((setting if lang in _DATA_LANGS else command).search(text) for lang, text in code
                   if lang in _DATA_LANGS or not lang or lang in SHELL_LANGS) or any(
            command.match(text) and (" " in text.strip() or package_name(program) not in own
                                     or re.match(r"\W{0,3}(?:command|program|server)\b", after))
            for text, after in spans)
    return [p for p in programs if p not in words and named(p)]


# Of Python's own, or beside it, but not on every machine or in every version.
_PARTS_OF_PYTHON = {*sys.stdlib_module_names, "distutils", "imp", "asynchat", "asyncore", "smtpd",
                    "setuptools", "pkg_resources"}
# Only Windows or macOS has them.
_OTHER_SYSTEM = re.compile(
    r"win32\w*|winreg|pythoncom|pywintypes|win(?:rt|pty)|wmi|comtypes|objc|AppKit|Foundation|Cocoa"
    r"|Quartz|CoreFoundation|PyObjCTools|ScriptingBridge|rumps")
_READERS_SETTINGS = re.compile(r"(?:.*_)?(?:settings|config|conf|secrets?|credentials|local)$")
# How a README may call what brings a module. A `py` or `python-` in front needs no entry.
_CALLED = {"cv2": "opencv", "PIL": "pillow", "bs4": "beautiful ?soup", "sklearn": "scikit-learn",
           "gi": "gobject", "fitz": "mupdf", "skimage": "scikit-image", "Crypto": "cryptodome"}


def cant_start(start: Start, readme: str, own: Collection[str]) -> bool:
    """Whether nobody can start it after what the README installs: a module or a name isn't there, and the
    README says nothing about the module, or about extras that may bring it. Not for what Python itself
    lacks, in this version or on this system, nor for settings that the reader is to write."""
    if not re.match(r"ModuleNotFoundError: No module named '|ImportError: cannot import name '"
                    r"|AttributeError: (?:module|type object|partially initialized module) '"
                    r"|AttributeError: '(?!NoneType')[^']+' object has no attribute '", start.error):
        return False
    if start.lacking.lstrip("_") in _PARTS_OF_PYTHON:
        return False
    lacks = re.match(r"ModuleNotFoundError: No module named '([\w.]+)'", start.error)
    if lacks is None:
        # For one that has no `obj` or `name` to tell by.
        said = re.search(r" from '(\w+)|^AttributeError: module '(\w+)", start.error)
        return said is None or (said[1] or said[2]).lstrip("_") not in _PARTS_OF_PYTHON
    top = lacks[1].split(".")[0]
    if top.lstrip("_") in _PARTS_OF_PYTHON or _OTHER_SYSTEM.fullmatch(top) or (
            not start.package and _READERS_SETTINGS.match(lacks[1].rpartition(".")[2])):
        return False
    spelled = "[-_.]?".join(re.split(r"[_.]", lacks[1]))
    if "." not in lacks[1]:
        spelled = rf"(?:py|python\d?-?)?(?:{'|'.join(filter(None, (spelled, _CALLED.get(top))))})"
    names = "|".join("[-_.]".join(map(re.escape, name.split("-"))) for name in own)
    extras = rf"--(?:all-)?extras?\b|\bextras?\b|\b(?:{names})\["
    return not (re.search(rf"(?<![a-z0-9]){spelled}(?![a-z0-9])", readme, re.IGNORECASE)
                or "." not in lacks[1] and re.search(extras, readme, re.IGNORECASE))


@dataclass(frozen=True)
class Wanted:
    """`from module import name` in a Python example; `import module` without a name."""
    line: int
    """README line of the statement."""
    module: str
    name: str = ""


@dataclass(frozen=True)
class Lacking:
    """What an example imports, and the project's installed package doesn't have."""
    wanted: Wanted
    package: str
    version: str
    source: str
    """Where the README got the package from: "a release", "conda", "Git", "a download", "a folder", or
    "" if that isn't known."""


_PYTHON_LANGS = {"python", "py", "python3", "py3", "pycon", "ipython", "python-repl"}
_MAX_BLOCK, _MAX_WANTED = 50_000, 200
# Code that isn't for the package as it is: of an old version, of one to come, or how not to do it.
_NOT_NOW = re.compile(
    r"\b(?:migrat\w+|upgrading|change ?log|release notes|what's new|breaking changes?|deprecat\w+|legacy"
    r"|obsolete|removed|renamed|no longer|old|older|before|previous(?:ly)?|prior to|instead of|planned"
    r"|roadmap|coming soon|upcoming|unreleased|not yet|in the future|proposed|wrong|incorrect"
    r"|not (?:\w+ ){1,5}yet|next (?:\w+ )?(?:release|version)|(?<![\d.])v?\d+(?:\.\d+){0,3}\.x"
    r"|(?<!\bis )(?<!\bare )(?<!\bbe )used to (?:be|work)"
    r"|(?:doesn['’]t|don['’]t|does not|do not|won['’]t|will not) (?:work|exist)|will fail)\b"
    r"|❌|[<≤]=? ?v?\d+\.\d",
    re.IGNORECASE)
# `NewProvider`, `my_tool`: what a reader is to write.
_READERS_OWN = re.compile(r"(?:New|My|Your)[A-Z]|(?:new|my|your)_")


def _python(text: str, all_of_it: bool) -> ast.Module | None:
    """The Python code of a block, line by line where it was. What a prompt
    or a notebook adds is no code. If the block may be a sketch, what is
    above its first mistake will do."""
    lines = split_lines(dedent(text))
    if any(line.startswith(">>> ") for line in lines):
        lines = [line[4:] if line.startswith((">>> ", "... ")) else "" for line in lines]
    lines = ["" if line.startswith(("!", "%")) else line for line in lines]
    for _ in range(2):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                return ast.parse("\n".join(lines))
        except SyntaxError as e:
            if all_of_it or not e.lineno:
                return None
            lines = lines[:e.lineno - 1]
        except (ValueError, RecursionError, MemoryError):
            return None
    return None


def wanted_imports(blocks: Iterable[Block], readme: str) -> list[Wanted]:
    """What the Python examples among these blocks import at their top level,
    each once. Not from an example for another version, and nothing that the
    README itself has the code of, or the reader."""
    found: dict[tuple[str, str], Wanted] = {}
    shown: set[str] = set()
    for block in blocks:
        lang = language(block.info)
        if not (lang in _PYTHON_LANGS or not lang or lang in SHELL_LANGS) or len(block.text) > _MAX_BLOCK:
            continue
        # Untagged, or Python that is tagged as shell: only if all of it is Python.
        if (tree := _python(block.text, lang not in _PYTHON_LANGS)) is None:
            continue
        shown |= {n.name for n in tree.body if isinstance(n, _DEFINES) and not _is_stub(n)}
        comments = " ".join(re.findall(r"^[ \t]*#.*", block.text, re.MULTILINE))
        if _NOT_NOW.search(" ".join((*block.headings, block.prose_before or "", *block.summary, comments))):
            continue
        lines = split_lines(block.text)
        for node in tree.body:
            line = block.start_line + getattr(node, "lineno", 1) - 1
            new = ([Wanted(line, a.name) for a in node.names] if isinstance(node, ast.Import)
                   else [Wanted(line, node.module, a.name if a.name != "*" else "") for a in node.names]
                   if isinstance(node, ast.ImportFrom) and node.module and not node.level else [])
            # An import has no strings, so a # begins a comment.
            if new and any(_NOT_NOW.search(ln.partition("#")[2])
                           for ln in lines[node.lineno - 1:node.end_lineno]):
                continue
            for w in new:
                found.setdefault((w.module, w.name), w)
    wanted = [w for w in found.values() if not (w.name in shown or _READERS_OWN.match(w.name))]
    return [w for w in wanted[:_MAX_WANTED] if not _comes_otherwise(w, readme)]


_DEFINES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _is_stub(node: ast.stmt) -> bool:
    """`def f(x) -> int: ...`, as a reference shows what the package has."""
    if isinstance(node, _DEFINES):
        return all(map(_is_stub, node.body))
    return (isinstance(node, ast.Pass) or isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            or isinstance(node, ast.AnnAssign) and node.value is None)


def _comes_otherwise(w: Wanted, readme: str) -> bool:
    """Whether the README shows a file of that name, or names another package
    or an extra that may bring it."""
    top, _, sub = w.module.partition(".")
    path = re.escape(w.module).replace(r"\.", "/")
    return (re.search(rf"\b{path}\.py\b", readme) is not None
            or any(re.search(rf"\b{re.escape(top).replace('_', '[-_]')}(?:-|\[(?:[\w-]+, ?)*)"
                             rf"{re.escape(part).replace('_', '[-_]')}\b", readme) is not None
                   for part in (sub.partition(".")[0], "" if sub else w.name) if part))


# Run like _SCRIPT. An import can fail for a GPU, a key or a package that the
# example needs besides, so only two errors count: Python's own words that the
# project's package has no such module, or no such name. A name that its code
# does have, in an `if` or a `try` say, depends on something else. So may one
# from a star import or a `__getattr__` that can't be followed.
_WANTED_SCRIPT = r'''
import ast, functools, importlib.util, json, os, re, sys
from importlib import metadata
def same(name): return re.sub(r"[-_.]+", "-", name).lower()
def say(*what):
    os.write(1, ("\n" + "\t".join(("unrot-lacks", *what)) + "\n").encode("utf-8", "replace"))
@functools.lru_cache(None)
def source(module):
    file = getattr(sys.modules.get(module), "__file__", None) or ""
    if not file.endswith(".py"): return None
    with open(file, encoding="utf-8") as f: return f.read()
@functools.lru_cache(None)
def code(module):
    text = source(module)
    return [] if text is None else [*ast.walk(ast.parse(text))]
def makes_names(module):
    # `globals()[name] = x`, or `setattr(sys.modules[...], name, x)` from anywhere in the package.
    top = module.split(".")[0]
    for text in [source(m) or "" for m in [*sys.modules] if m.split(".")[0] == top]:
        ways = ["sys.modules[", *(v + "," for v in re.findall(r"\b(\w+) ?= ?sys\.modules\[", text))]
        if any("setattr(" + way in text for way in ways): return True
    nodes = code(module)
    # In these two it only keeps or lists what `__getattr__` gives.
    inner = {id(n) for f in nodes if getattr(f, "name", "") in ("__getattr__", "__dir__")
             for n in ast.walk(f)}
    return any(isinstance(n, ast.Call) and not n.args and getattr(n.func, "id", "") in ("globals", "vars")
               and id(n) not in inner for n in nodes)
def has(module, name, seen):
    if makes_names(module): return True
    nodes = code(module)
    names = {getattr(n, k, None) for n in nodes for k in ("name", "asname", "id")}
    lazy = any(getattr(n, "name", "") == "__getattr__" for n in nodes if not isinstance(n, ast.alias))
    if name in names or "__getattr__" in names and not lazy: return True
    if lazy and any(getattr(n, "value", "") == name for n in nodes): return True
    if any(isinstance(n, (ast.If, ast.Try)) and any(getattr(a, "name", "") == "*" for a in ast.walk(n))
           for n in nodes): return True
    seen.add(module)
    for n in nodes:
        if not isinstance(n, ast.ImportFrom) or n.names[0].name != "*": continue
        star = importlib.util.resolve_name("." * n.level + (n.module or ""), sys.modules[module].__package__)
        if star in seen: continue
        if not code(star): return True
        # What it has now, but doesn't give away, isn't there for anyone.
        if name not in vars(sys.modules[star]) and has(star, name, seen): return True
    return False
def shared(module):
    return re.search(r"\b(?:extend_path|declare_namespace)\b"
                     r"|\b__path__(?:\s*\+?=[^=]|\.(?:append|extend|insert)\b)", source(module) or "")
def origin(found):
    by, url = ((found.read_text(f) or "").strip() for f in ("INSTALLER", "direct_url.json"))
    if by == "conda": return by  # its direct_url.json is from where the package was built
    if not url: return "a release" if by in ("pip", "uv") else ""
    try: url = {**json.loads(url)}
    except (ValueError, TypeError): return ""
    return ("Git" if "vcs_info" in url else "a folder" if "dir_info" in url else
            "a download" if str(url.get("url")).startswith(("http:", "https:")) else "")
own = {}
for name in sys.argv[1].split(","):
    try: found = metadata.distribution(name)
    except metadata.PackageNotFoundError: continue
    tops = {f.parts[0].split(".")[0] for f in found.files or () if f.suffix in (".py", ".so")}
    tops |= {*(found.read_text("top_level.txt") or "").split()}
    tops = {t for t in tops if t.isidentifier() and t[0] != "_"}
    named = same(name).replace("-", "_")
    if not tops or not importlib.util.find_spec(named): tops.add(named)
    for top in tops - {"tests", "test", "docs", "examples", "src"}:
        own.setdefault(top, (found.metadata["Name"], found.version, origin(found)))
for want in sys.argv[2:]:
    module, _, name = want.partition(":")
    top = module.split(".")[0]
    if top not in own: continue
    try: exec("from %s import %s" % (module, name) if name else "import " + module, {})
    except BaseException as e:
        said, lacks = str(e), getattr(e, "name", None) or ""
        try:
            if isinstance(e, ModuleNotFoundError): lacking = (module + ".").startswith(lacks + ".") and lacks
            else: lacking = said.startswith("cannot import name %r from %r (" % (name, module))
            lacking = lacking and not (name and has(module, name, set()))
            # Other packages can add to a folder without an __init__.py, or with one that says so.
            if top in sys.modules and not getattr(sys.modules[top], "__file__", None): lacking = False
            parts = module.split(".")
            if any(shared(".".join(parts[:i + 1])) for i in range(len(parts))): lacking = False
        except Exception: lacking = False
        if lacking: say(want, *own[top])
sys.stdout.flush()
os._exit(0)
'''


def wanted_command(names: Collection[str], wanted: Iterable[Wanted]) -> str:
    """For the README's shell: which of these the project's own package, by
    any of these names, doesn't have."""
    argv = " ".join(map(quote, (",".join(sorted(names)), *(f"{w.module}:{w.name}" for w in wanted))))
    return (r'( \builtin cd -- "$(\builtin command -p mktemp -d)" && \builtin command python -c '
            f"{quote(_WANTED_SCRIPT)} {argv} </dev/null 2>/dev/null )")


def read_lacking(output: str, wanted: Iterable[Wanted]) -> list[Lacking]:
    """What wanted_command() printed."""
    by_name = {f"{w.module}:{w.name}": w for w in wanted}
    found: dict[str, Lacking] = {}
    for line in output.split("\n"):
        mark, *rest = line.split("\t")
        if mark == "unrot-lacks" and len(rest) == 4 and rest[0] in by_name:
            found[rest[0]] = Lacking(by_name[rest[0]], *rest[1:])
    return [*found.values()]


def lacking_note(lacking: list[Lacking]) -> str:
    """For the report: what the examples import, and the installed package doesn't have."""
    what = [f"`{x.wanted.name}` from {x.wanted.module}" if x.wanted.name else f"`{x.wanted.module}`"
            for x in lacking]
    first, more = lacking[0], len(lacking) - 3
    if len(lacking) == 1:
        said = f"the Python example at line {first.wanted.line} imports {what[0]}"
    else:
        said = "the Python examples import " + ", ".join(
            f"{w} (line {x.wanted.line})" for w, x in zip(what[:3], lacking, strict=False))
        said += f" and {more} more" if more > 0 else ""
    source = f" (from {first.source})" if first.source else ""
    return f"{said}, which the installed {first.package} {first.version}{source} doesn't have"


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
    tools = " ".join(f'"$HOME/.local/share/{at}/{package_name(name)}/bin/python"'
                     for at in ("pipx/venvs", "uv/tools"))
    return (r'( here=$PWD; \builtin cd -- "$(\builtin command -p mktemp -d)" && '
            rf'for p in python "$here/.venv/bin/python" {tools}; do {_BRIEFLY} 6 "$p" -c '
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
