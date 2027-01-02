"""How sure a failure is the README's fault, and whether an earlier step that
wasn't done could be the cause (docs/design.md, section 4).

In the study's review (READMEs unrot's author hadn't annotated), most failures
turned out to be unrot's mistake: it ran a sample, stood in the wrong folder or
lacked something of the reader's. The error tells the two apart fairly well. "No
matching distribution found" or "cannot import name" comes from the packages
themselves, wherever and however they are installed; "No such file" and an exit
code of 1 can be anything. So a failure with an error of the first kind is
`clear`, any other `unclear`.

The same errors say what could have caused them. A package that isn't on PyPI
isn't there because `docker run` was skipped above, but it may be there for the
Python of a skipped `conda create`. So a clear error is the README's also after
a step that couldn't be verified, unless what was left out there does something
that this kind of error can come from.

Both ways, no match only means "can't tell". Pure functions; report.py wires
them in.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import NamedTuple
from functools import lru_cache
from itertools import accumulate, dropwhile, pairwise
from urllib.parse import unquote

from unrot.check import CONDAS, not_installs, package_name as _plain
from unrot.commands import KNOWN, looks_like_commands
from unrot.needs import commands_in, error_lines
from unrot.parser import parse
from unrot.rules import Simple, commands_by_line, names_ours
from unrot.script import SHELL_LANGS, language, split_lines
from unrot.runner import BLOCK_DIR
from unrot.verdict import COMMON_TOOLS, installs, installs_repo, sets_up_repo, uses_repo

CLEAR, UNCLEAR = "clear", "unclear"

# What a command that wasn't run would have changed for the ones after it.
_PYTHON, _VENV, _PACKAGES, _NODE, _SOURCES, _FOLDER, _SETUP, _LISTED, _TOOL, _SYSTEM = (
    "python version", "virtual environment", "packages", "node packages", "package sources", "folder",
    "a setup script", "packages listed in a file", "a tool", "system packages")


@dataclass(frozen=True)
class Kind:
    what: str
    """For the report: what is wrong."""
    causes: frozenset[str]
    """What could be behind it, if an earlier step didn't do it."""
    sure: bool = False
    """Whether an error like it has nearly always been the README's mistake.
    The others were unrot's own about as often (design doc, section 4)."""


_LOGIN = r"^[ \t]*(?:\S+ )?fatal: could not read Username for 'https://github\.com'"


def _kind(what: str, *causes: str) -> Kind:
    return Kind(what, frozenset(causes))


def _sure(what: str, *causes: str) -> Kind:
    return Kind(what, frozenset(causes), sure=True)


PACKAGE = _kind("package not found", _PYTHON, _SOURCES)
NOT_ON_PYPI = _sure(PACKAGE.what, *PACKAGE.causes)  # says pip
CONFLICT = _sure("the versions it asks for conflict", _PYTHON, _SOURCES, _SETUP)
EXTRA = _kind("the project has no such extra or group", _FOLDER)
BUILD = _kind("a package doesn't build", _PYTHON, _PACKAGES, _NODE, _SETUP, _SYSTEM)
NO_VENV = _kind("no virtual environment", _VENV, _PYTHON, _SETUP)
IMPORT = _kind("an import fails", _PYTHON, _VENV, _PACKAGES, _FOLDER, _SETUP)
INSTALLED_IMPORT = _sure(IMPORT.what, *IMPORT.causes - {_FOLDER})  # by what is installed, wherever it's run
CRASH = _kind("its own code has a mistake", _PYTHON, _VENV, _PACKAGES, _SETUP)
CLASH = _kind("the installed versions don't fit together", *IMPORT.causes)
INSTALLED_CLASH = _sure(CLASH.what, *CLASH.causes - {_FOLDER})
ASKS_FOR = _kind("it stops and asks for a package that the README doesn't name", _PYTHON, _VENV, _PACKAGES,
                 _SETUP)
ITS_OWN_FOLDER = _kind("its script imports the folder that it is in, which Python doesn't look for there",
                       _PYTHON, _VENV, _PACKAGES)
NOT_A_VALUE = _kind("the command can't read a value that the README gives it", _PYTHON, _VENV, _PACKAGES)
BESIDE = _kind("it needs the folder of another project beside its own, which the README doesn't get", _FOLDER)
NO_MODULE = _kind("no package has a module of that name", _FOLDER, _SETUP)
NO_MAIN = _kind("the package can't be run with `python -m`", _PYTHON, _VENV, _PACKAGES, _FOLDER, _SETUP)
WRONG_FOLDER = _kind("wrong folder after its own `git clone`")
OLD_PYTHON = _kind("needs another Python version, which the README doesn't say", _PYTHON)
WRONG_PYTHON = _kind("needs another Python version than that of the README's own environment", _PYTHON)
LIBRARY = _kind("a system library is missing", _PYTHON, _PACKAGES, _SETUP, _SYSTEM)
LINK = _sure("dead link")
NO_REPO = _sure("the repository it gets isn't there, or isn't public")
MOVED = _kind("its download address has moved, and the command doesn't follow it")
MISNAMED = _kind("what it installs isn't there under that name")
LOCKFILE = _kind("its lockfile is out of date", _FOLDER, _PACKAGES, _NODE, _SETUP, _TOOL, _SYSTEM)
TEMPLATE = _kind("the template's own text was never filled in")
CRATE = _kind("the crate has no program to install")
BAD_URL = _kind("curl can't read the address")
NO_PORT = _kind("its address has a name where SSH looks for a port")
NOT_A_NAME = _kind("pip can't read what it should install")
OPTION = _sure("no such option or command", _PYTHON, _VENV, _PACKAGES, _NODE, _SETUP, _TOOL, _SYSTEM)
NO_OPTION = _sure(OPTION.what, *OPTION.causes)  # not a command, which a plugin or a setup may add
FLAG = _kind(OPTION.what, *OPTION.causes)  # as Go's programs say it, docker's among them
WORDS = _kind("the command takes no such argument", *OPTION.causes)
VALUE = _kind("the option takes no such value", *OPTION.causes)
SCRIPT = _kind("the project has no such script", _FOLDER, _SETUP)
# Only with --strict: readers disagree whether a README has to say how to get a usual tool.
TOOL = _kind("the README doesn't install it", _SETUP, _LISTED, _TOOL)
# uvx takes a program of the package that it is asked for, and no plugin or setup brings another. But
# another index has another package, and an older release for an older Python may lack the program.
UVX_PROGRAM = _sure("the package that uvx takes has no program of that name", _PYTHON, _SOURCES)
# A setup script or a list may bring Poetry 1.
POETRY_SHELL = _kind("Poetry has no `shell` command since version 2, which the README doesn't say", _SETUP,
                     _LISTED)
POETRY_ROOT = _kind("Poetry finds no code of the project under its name, so it doesn't install it", _SETUP,
                    _LISTED)
PYPROJECT = _kind("its pyproject.toml isn't valid, so it can't be installed", _PYTHON)
NO_WINDOWS = _kind("opening a window needs GTK or Qt, which nothing here installs", _PYTHON, _PACKAGES,
                   _SYSTEM)
COMMAND = _sure("the installed package has no command of that name", _VENV, _PACKAGES, _NODE, _SETUP, _SYSTEM)
NO_COMMAND = _kind(COMMAND.what, *COMMAND.causes)  # it has none at all
MISSPELT = _kind("the installed package spells its command another way", *COMMAND.causes)
NOT_ACTIVATED = _kind("installed in a virtual environment that no step activates", _VENV, _PACKAGES, _SETUP)
NEEDS_OPTION = _kind("the command needs an option that isn't there", *OPTION.causes - {_TOOL})
REQUIRES_OPTION = _kind(NEEDS_OPTION.what, *NEEDS_OPTION.causes)  # argparse's: no setting stands in for it
NEEDS_ARGUMENT = _kind("the command needs an argument that isn't there", *NEEDS_OPTION.causes)
AT_IMPORT = _kind("the installed package fails while it is imported", _PYTHON, _VENV, _PACKAGES, _SETUP)
NEVER_STARTS = _kind(IMPORT.what, *AT_IMPORT.causes)  # an installed program, whatever its command
NOT_IN_PACKAGE = _kind("the installed package has no module of that name", _PYTHON, _VENV, _LISTED)
APART = _kind("installed only as a tool of its own, where Python doesn't find it", _PYTHON, _VENV, _PACKAGES,
              _FOLDER, _SETUP)
NO_TARGET = _kind("the project that it clones has no such make target")
NO_FOLDER = _kind("it writes into a folder that nobody has made")
GO_GET = _kind("`go get` doesn't install programs any more, `go install` does, with a version", _TOOL)
GO_REPLACES = _kind("Go installs no program this way whose go.mod has `replace` or `exclude` lines", _TOOL)
GO_LACKS = _kind("the Go module has no such package", _TOOL)
GO_RENAMED = _kind("the Go module has another name by now", _TOOL)
CUT = _kind("a line break cuts the command in two")
DASH = _kind("a long dash stands where an option needs `-` or `--`")
NOTE = _kind("npm takes the note after `//` for a folder to install")
NEW_NODE = _kind("needs an older Node.js, which the README doesn't say", _NODE, _SETUP, _TOOL)

# Not what a site answered with, or an error: those differ from one machine to the next.
_A_CLASS = (r"(?!(?:Namespace|NoneType)')(?!\w{0,80}(?:Response|Result|Reply|Message|Error|Exception)')"
            r"[A-Z](?=\w{0,80}[a-z])\w{0,80}")
_KINDS: tuple[tuple[Kind, re.Pattern[str]], ...] = tuple((kind, re.compile("|".join(patterns), re.MULTILINE))
                                                         for kind, patterns in (
    # Of `ssh://git@github.com:demo/demo`, also if pip runs git.
    (NO_PORT, (r"^ *ssh: Could not resolve hostname [\w.-]+:(?![A-Z_]+: )[A-Za-z][\w.-]*: ",)),
    (NO_VENV, (r"^error: No virtual environment found",)),
    (UVX_PROGRAM, (r"^An executable named `[^`\n]+` is not provided by package `[^`\n]+`\.$"
                   r"|^Package `[^`\n]+` does not provide any executables\.$",)),
    (POETRY_SHELL, (r"^Since Poetry \(2\.0\.0\), the shell command is not installed by default\.",)),
    (POETRY_ROOT, (r"^Error: The current project could not be installed: "
                   r"No file/folder found for package \S",)),
    # pywebview's, and not in a line that says how the program goes on.
    (NO_WINDOWS, (r"^(?:[\w.]+\.)?WebViewException: You must have either QT or GTK with Python "
                  r"extensions\b",)),
    (EXTRA, (r"^error: (?:Extra|Group|Default group) `[^`\n]+` (?:\([^)\n]*\) )?is not defined in "
             r"(?![^\n]* for `my-project`)",)),  # not in the project that unrot made for `uv add`
    (PACKAGE, (
        r"^ERROR: No matching distribution found for ",
        r"^E: Unable to locate package |^E: Package '[^'\n]+' has no installation candidate$",
        r"^npm (?:ERR!|error) code (?:E404|ETARGET)$",
        r"^error: could not find `[^`\n]+` in registry ",
        r"^PackagesNotFound(?:InChannels)?Error: ",
        r"^\W*(?:cause: )?Because [^\n]+ (?:was|were) not found in the package registry\b",
        r"^\W*(?:cause: )?Because there (?:is|are) no versions? of ",
    )),
    (CONFLICT, (r"^ERROR: ResolutionImpossible: ",)),
    (NOT_A_NAME, (
        r"^ERROR: Invalid requirement: ",
        r"^ERROR: [^\n]*\bInvalid URL '[^'\n]*': No scheme supplied\b",
        r"^error: Failed to parse: `[^`\[\n]+\[[^`\]\n]*`\n\s*(?:cause|Caused by): Missing closing bracket\b",
    )),
    (BUILD, (
        r"^\W*(?:ERROR|error): Failed (?:to build|building)\b",
        r"^\W*(?:ERROR|error): (?:failed-wheel-build-for-install|metadata-generation-failed)$",
        r"^\W*Failed to build `[^`\n]+`$|^hint: Build failures usually indicate a problem with the package",
        r"^pip\._vendor\.[\w.]+\.BackendUnavailable: ",
        r"^\W*pip subprocess to install build dependencies did not run successfully\.$",
    )),
    (IMPORT, (r"^ImportError: cannot import name ", r"^ModuleNotFoundError: No module named ")),
    (CLASH, (
        r"^AttributeError: module '[\w.]+' has no attribute ",
        r"^TypeError: [\w.<>]+\(\) got an unexpected keyword argument ",
        r"^TypeError: Descriptors cannot be created directly\.$",  # protobuf's
        # An older Typer with a newer Click.
        r"^TypeError: (?:Secondary flag is not valid for non-boolean flag\.$|\w+\.make_metavar\(\) missing )",
        rf"^AttributeError: '{_A_CLASS}' object has no attribute '[a-z]\w*'",
        # A class with its module's name is one of a compiled package.
        rf"^(?:AttributeError|[Ee]rror): '(?:[a-z_]\w*\.)+{_A_CLASS}' object has no attribute '[a-z]\w*'",
    )),
    (OLD_PYTHON, (
        r"^ERROR: Package '[^'\n]+' requires a different Python: ",
        r"^\W*(?:cause: )?Because [^\n]+ has no wheels with a matching Python (?:ABI|version) tag\b",
    )),
    (LIBRARY, (r"^(?:ImportError|OSError): lib[^\s:]+\.so[.\d]*: cannot open shared object file"
               r"|^OSError: \w+ library not found$",)),
    # GitHub asks who you are for a repository that you can't see, whether it's gone or private.
    (NO_REPO, (_LOGIN,)),
    (LINK, (
        r"^curl: \(22\) [^\n]* 404$|^\S*(?: [\d: -]*)?ERROR 404: Not Found\.$",
        # pip's. Not of a link that an index gave it, and GitLab's API says it of a private project, too.
        r"^ *ERROR: (?:HTTP error 404 while getting |404 Client Error: Not Found for url: )"
        r"(?!\S*/api/v4/|\S+ \(from https?://)",
        r"^fatal: Remote branch [^\n]+ not found in upstream origin$",
        r"^Error: File not found in (?:model|dataset|space) '",
    )),
    (MOVED, (r"^(?:ba|da)?sh: (?:line )?1: Redirecting\b[^\n]*: (?:command )?not found$",)),
    (MISNAMED, (r"^package \S+ is not a main package$",)),
    # Not `cargo install --path .`, where cargo adds the folder: it may be the wrong one.
    (CRATE, (r"^error: there is nothing to install in `[^`\n(]+`, because it has no binaries$",)),
    (BAD_URL, (r"^curl: \(3\) URL rejected: Malformed input to a URL function$",)),  # a space in it
    (LOCKFILE, (
        r"^error: The lockfile at `[^`\n]+` needs to be updated, but `--(?:locked|frozen)` was provided",
        r"^npm (?:ERR!|error) `npm ci` can only install packages when your package\.json and "
        r"package-lock\.json[^\n]* are in sync",
        r"^\W*ERR_PNPM_OUTDATED_LOCKFILE\b",
    )),
    (OPTION, (
        r"^[\w. -]+: error: unrecognized arguments: ",
        r"^Error: No such (?:option|command)\b|^error: (?:unexpected argument|unrecognized subcommand) '",
        r"^no such option: -|^Error: Got unexpected extra argument",
        r"^\u2502 (?:No such (?:option|command)\b|Got unexpected extra argument)",  # typer's, in a box
        r"^error: [^\n]+: too many arguments, expected \d+ arguments?, got \d+$",
        r"^error: too many arguments\. Expected \d+ arguments? but got \d+",
        r"^ERROR: unknown command \"",  # pip's
        r"^error: unknown (?:option|command) '",  # commander's, for Node
        r"^(?:Error: |\u2502 )Unknown option: \"?-",  # cyclopts'
    )),
    (WORDS, (r"^(?:click\.exceptions\.)?UsageError: Got unexpected extra argument",)),  # not caught
    (FLAG, (r"^(?:Error: |Incorrect Usage: )?(?:unknown flag: -|flag provided but not defined: )-[A-Za-z]",
            # Of a parser that the project has written itself.
            r"^(?:ValueError: |[Ee]rror: )?[Uu]n(?:known|recogni[sz]ed) (?:argument|option|flag)(?: or flag)?"
            r":? ['\"`]?--[A-Za-z][\w-]*['\"`]?\.?$")),
    (VALUE, (
        # Only another case ("Fast" for "fast"): the choices themselves can depend on the machine.
        r"^[\w. -]+: error: argument --?[A-Za-z][^\n:]*: invalid choice: '([^'\n]+)' \(choose from "
        r"(?:[^\n]*, )?'?(?i:\1)'?[,)]",
        r"^(?:Error: |\u2502 )Invalid value for '--?[A-Za-z][^\n]*: '([^'\n]+)' is not one of "
        r"(?:[^\n]*, )?'(?i:\2)'[,.]",
    )),
    (REQUIRES_OPTION, (r"^[\w. -]+: error: the following arguments are required: --?[A-Za-z]",)),
    (NEEDS_OPTION, (
        r"^[\w. -]+: error: the following arguments are required: --?[A-Za-z]",
        r"^(?:Error: |\u2502 )Missing option '-",
        # Said by its own code. Not "--key is required if DEMO_KEY isn't set".
        r"^(?:[\w. -]+: )?[Ee]rror: --[A-Za-z][\w-]*(?: or --[\w-]+)* is required(?:$|[.;]"
        r"(?![^\n]*(?:[A-Z][A-Z0-9]*_[A-Z]|\b(?i:env|environment|config\w*|set|log ?in|run|use|or)\b"
        r"|\.(?:toml|ya?ml|json|ini|env)\b)))",
    )),
    (NEEDS_ARGUMENT, (
        r"^[\w. -]+: error: the following arguments are required: [A-Za-z<]",
        r"^(?:Error: |\u2502 )Missing argument '|^error: missing required argument '",
    )),
    (NO_MAIN, (r"^(?:\S*/)?python[\d.]*: No module named ([\w.]+)\.__main__; '\1' is a package and cannot be "
               r"directly executed$",)),
    (SCRIPT, (r"^npm (?:ERR!|error) Missing script: ",)),
    (CRASH, (
        r"^(?:NameError: (?:global )?name|UnboundLocalError: (?:cannot access )?local variable) '",
        r"^AttributeError: 'Namespace' object has no attribute '",  # argparse's: the program asks for its own
        r"^TypeError: [\w.<>]+\(\) missing \d+ required positional arguments?: '|^NotImplementedError$",
    )),
    (CUT, (rf"^{BLOCK_DIR}/[^\n:]*: line \d+: --?[A-Za-z][\w-]*(?:=[^\n:]*)?: command not found$",)),
))
# A bad connection looks like a package that doesn't exist.
_NETWORK = re.compile(
    r"Retrying \(Retry\(|Temporary failure in name resolution|Could not fetch URL|Read timed out"
    r"|\bConnectionResetError\b|\bETIMEDOUT\b|\bECONNRESET\b|\bEAI_AGAIN\b"
    r"|\bCould not establish connection\b(?! to (?:localhost|127\.))"  # cpp-httplib's, so DuckDB's too
    r"|\bCould not resolve (?:host: |'[\w.-]+'$)|\bFailed to download any of the following: \["
    # PyTorch's hides nothing: it says 403 for a folder or a package that it doesn't have.
    r"|\bAn index(?: URL)? \((?!https?://download\.pytorch\.org/)[^)\n]*\) returned a 40[13] ", re.MULTILINE)
# A build that wants NVIDIA's compiler, or a clone inside pip that went wrong.
_NOT_THE_PACKAGE = re.compile(r"\bCUDA_HOME\b|\bnvcc\b|\bnvidia-smi\b|\bhipcc\b|\bROCM_(?:HOME|PATH)\b"
                              r"|\bgit (?:clone|fetch|submodule)\b[^\n]* did not run")
# pip and npm mention their own new version, before or after the error.
_NEWS = re.compile(r"^(?:\[notice\]|npm notice\b)")
_NO_SCRIPT = re.compile(r'^npm (?:ERR!|error) Missing script: "([^"\n]+)"', re.MULTILINE)
_NPM_FOLDER = re.compile(r"^npm (?:ERR!|error) path /([^/\n]+)/package\.json$", re.MULTILINE)
# What webpack 4 and other old bundlers hash with is gone since Node.js 17.
_NODE_TOO_NEW = re.compile(r"^\s+code: 'ERR_OSSL_EVP_UNSUPPORTED'$", re.MULTILINE)
# Also in the next lines or cells of a table, or in a file that says it: rather no blame.
NAMES_NODE = re.compile(
    r"\bnode(?:\.?js)?\b[^\d]{0,200}?(?:\d|package\.json)|\b(?:nvm|nvmrc|fnm|volta|asdf|mise|engines)\b"
    r"|\.(?:node-version|tool-versions)\b|\bopenssl-legacy-provider\b|\bNODE_OPTIONS\b", re.IGNORECASE)
_FOR_ANOTHER = re.compile(r"\s--\s(?:[^\n\\]|\\[\s\S])*")  # `demo exec x -- kubectl get --y`
_FILLS_IN = re.compile(r"\$\((?!\()|`")
_REFUSED = re.compile(r"\b(?:argument|option|command|subcommand)s?:? ['\"`\u2018]?([^\s'\"`\u2019]+)")
_FLAG = re.compile(r"(?:unknown flag: |not defined: |\b[Uu]n(?:known|recogni[sz]ed) (?:argument|option|flag)"
                   r"(?: or flag)?:? ['\"`]?)--?([A-Za-z][\w-]*)")
_MODULE = re.compile(r"^ModuleNotFoundError: No module named ['\"]([\w.]+)", re.MULTILINE)
# `python -m x`, or "x.y" when there is an x, but no y in it.
_RUN_MODULE = re.compile(r"^(?:\S*/)?python[\d.]*: No module named (\w[\w-]*)(?:\.\w+)*$", re.MULTILINE)
_IN_FOLDER = re.compile(r"\b(?:folder|directory|dir|cd)\b|目录|文件夹", re.IGNORECASE)
_GOES = re.compile(r"^[^\S\n]*(?:cd|pushd)\s|&&\s*cd\s", re.MULTILINE)
# A part that is compiled is missing if it wasn't built, for want of a GPU, say (mmcv._ext).
_COMPILED = re.compile(r"_(?:C|ext\w*|cpp\w*|\w*cuda\w*)$")
# They are shared by packages of their own (google-genai, azure-core).
_NAMESPACES = {"google", "azure", "zope", "sphinxcontrib", "backports", "jaraco"}
# A subcommand that isn't there. An option's value may depend on the machine, and `demo export brand` with
# "argument brand" is for a word of the reader's.
_NO_CHOICE = re.compile(
    r"^[\w. -]+: error: argument ([^-\s][^:\n]*): invalid choice: '([^'\n]+)'", re.MULTILINE)
# "Please install pytorch manually": it knows that the README leaves it to the reader.
_TOLD = re.compile(r"\b(?:please|you (?:need|have) to) (?:\w+ )?install\b", re.IGNORECASE)
# In one line. From the first of the two on (`?>`), or a line with thousands of them takes minutes.
_PYTORCH = re.compile(r"^(?>[^\n]*?\bpytorch\b)[^\n]*(?:\d|\binstall)|^(?>[^\n]*?\binstall)[^\n]*\bpytorch\b",
                      re.IGNORECASE | re.MULTILINE)
_NOT_THERE = re.compile(
    r"^(?>[^\n]*?: cd: )[^\n]*: No such file or directory$|^ERROR: Could not open requirements file: "
    r"|^ERROR: (?:File \"setup\.py\"|Directory '[^'\n]*' is not installable"
    r"|[^\n]* does not appear to be a Python project)",
    re.MULTILINE)
_CLONE = re.compile(r"\bgit clone\b")
# The version of Python itself: the image has one, and says so in its own way.
_ONLY_PYTHON = re.compile(
    r"^E: (?:Unable to locate package|Couldn't find any package by \w+) '?python3\.", re.MULTILINE)
_APT = re.compile(r"^E: ", re.MULTILINE)
_NEAR_END = 40  # lines
# pip's own words, as pipx shows them, above "Error installing demo from spec 'demo[x]'."
_IN_PIPX = re.compile(r"^    (?=ERROR: )")
_FROM_PIPX = re.compile(r"Error installing [^\n]+\.$")
_RUNS_UVX = re.compile(r"\b(?:uvx|uv tool run)\b")
_UVX_TAKES = re.compile(r" by package `([^`\n]+)`\.$|^Package `([^`\n]+)`", re.MULTILINE)
_UVX_FROM_FOLDER = re.compile(r"\s--from[= ][\"']?[.~/$]")
# A mirror of the public one has no more than that, and PyTorch's has only what goes with it.
# `pip install demo-x  # currently uninstallable, see its README`
_KNOWN_NOT_TO_WORK = re.compile(
    r"\s#[^\n]*\b(?:uninstallable|(?:currently|still) (?:broken|fails)"
    r"|(?:does(?:n['\u2019]t| not)|won['\u2019]t|can(?:['\u2019]t| ?not)) (?:yet |currently )?"
    r"(?:be installed|install|work))\b",
    re.IGNORECASE)
_PYPROJECT = re.compile(r"^ *ValueError: invalid pyproject\.toml config: `", re.MULTILINE)
_POETRY_ROOT = re.compile(r"No file/folder found for package (\S+)$", re.MULTILINE)
_PRIVATE = r"https?://(?!\S{0,500}?(?:\bpypi\.org|\bnpmjs\.org|\bdownload\.pytorch\.org|mirror|tuna))"
_UV_INDEX = re.compile(r"\[\[(?:tool\.uv\.)?index\]\]"
                       r"|(?:\bUV_\w{0,20}INDEX\w*|--(?:\w+-)?index(?:-url)?)[= ][\"']?(?:\w+=)?"
                       + _PRIVATE)
# "Poetry 1.8", "Poetry (<2)", "version 1.8 of Poetry", or how to do without the command or get it back.
_KNOWS_POETRY_2 = re.compile(
    r"\bpoetry-plugin-shell\b|\bshell plug-?in\b|\bpoetry env activate\b"
    r"|\bpoetry(?! (?:run|add|install|build|version)\b)[^\n]{0,40}(?:(?<![\d.])1(?:\.\d|\b)|< ?=?2)"
    r"|(?<![\d.])1\.[\dx][^\n]{0,20}\bpoetry\b",
    re.IGNORECASE)
_NAMES_GTK = re.compile(r"gtk|webkit|pyside|gobject|python3-gi\b|\b(?:py|lib)?qt"
                        r"|pywebview\S{0,80}/install", re.IGNORECASE)
# Not "Linux support is planned", "- [ ] Linux" or "on a Linux server".
_FOR_LINUX_TOO = re.compile(
    r"^(?![^\n]*(?:n['’]t\b|\[ \]|❌|\b(?:not|no|un(?:supported|tested)|experimental|planned|soon"
    r"|servers?|coming|in progress|headless|docker|containers?|wsl)\b))"
    r"[^\n]*\b(?:linux|ubuntu|debian|fedora)\b",
    re.IGNORECASE | re.MULTILINE)
_WINDOWS_ONLY = re.compile(r"(?:win32\w*|pythoncom|pywintypes|comtypes|winreg|winsound|msvcrt|_winapi)$")
# What Python's own modules have only there.
_WINDOWS_PART = re.compile(
    r"\b(?:module '(?:ctypes|os|signal|asyncio|subprocess)' has no attribute '|cannot import name ')"
    r"(?:WINFUNCTYPE|windll|oledll|WinDLL|OleDLL|WinError|FormatError|HRESULT|startfile|add_dll_directory"
    r"|CTRL_\w+_EVENT|STARTUPINFO|(?:STARTF|SW|CREATE)_[A-Z_]+|Windows\w+Policy|ProactorEventLoop)'")
# "Windows10", too, or between Chinese letters, which count as letters for `\b`.
_SAYS_WINDOWS = re.compile(r"(?<![a-z])win(?:dows|1[01])(?![a-z])", re.IGNORECASE)
# "plugins: demo", in the settings that the README shows for the program. Not `plugins: [react()]`.
_LOADS_PLUGINS = re.compile(
    r"^[ \t]*(?:\{ ?)?\"?plugins\"? ?[:=](?![^\n]*\()|^[ \t]*\[(?:[\w.-]+\.)?plugins[\].]", re.MULTILINE)
_NO_PLUGINS = re.compile(
    r"(?:^[^\S\n]*|(?:&&|;)\s*)(?:sudo )?(?:python\S* -m )?(?:pip\w?|uvx?|pipx|npm|npx|yarn|pnpm"
    r"|bun\w?|conda|apt(?:-get)?|brew|git|docker|cargo|go|make)\s", re.MULTILINE)
# Ubuntu has them ready-made for its own Python; the image's Python has to build them.
_FROM_APT = re.compile(r"\bpython3-(?:gi|gobject|cairo|dbus|pyqt\w{1,20})\b", re.IGNORECASE)
_BUILDS_APTS = re.compile(r"\b(?:pygobject|pycairo|dbus-python|pyqt\w*)\b", re.IGNORECASE)
_IN_AN_ENVIRONMENT = re.compile(
    r"(?<!python3-)\b(?:venv|virtualenv|activate|conda|mamba|pipenv|poetry|pdm|hatch|uv|pipx|tox|nox)\b")
# A module's package has another name often enough to matter here.
PACKAGE_OF = {"cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn"}
_TESTS = re.compile(r"(?:^|[\s/])(?:pytest|unittest|tox|nox|mypy|ruff|pre-commit|tests?/\S+"
                    r"|(?:make|npm|npm run) (?:test|lint|check)\w*)(?=\s|$)")


# "1. Set up the operator's Python virtual environment (>= 3.10)."
_MAKES_A_VENV = re.compile(
    r"^(?![^\S\n]*#)[^\n]*\b(?:set(?:ting)? up|create|make|activate)\b(?:(?! without)[^\n.]){0,40}"
    r"\b(?:virtual ?env(?:ironment)?|venv)\b", re.IGNORECASE | re.MULTILINE)
_FILL_IN = re.compile(r"<\w|\.\.\.|\u2026|[${]|\b[xX]\.[\dxyXY]\b|\bversion\b")
# What OpenAPI's generator writes into each README; no reader has another value for it.
_UNFILLED = re.compile(r"github\.com/GIT_USER_ID/GIT_REPO_ID\b")


_GO_RUN = re.compile(r"\bgo run\b")
_GO_PROGRAM = re.compile(r"^[ \t]*package main\b", re.MULTILINE)


# Python's, before what went wrong while the program handled that.
_WHILE_HANDLING = re.compile(
    r"^FileNotFoundError: \[Errno 2\] No such file or directory: '([^'\n]+)'\s*"
    r"^During handling of the above exception, another exception occurred:$", re.MULTILINE)

# Said by Python's libraries of a site that can't be reached.
_OFFLINE = re.compile(r"\bName or service not known\b|\bTemporary failure in name resolution\b"
                      r"|\bNo route to host\b|\bNetwork is unreachable\b|\bProxyError\b"
                      r"|\bMax retries exceeded with url: ")


def _without_ignored(output: list[str]) -> list[str]:
    """Without "Exception ignored in: ..." at the end, and the traceback below it: that is from cleaning up
    after the error above, if there is one."""
    at = next((n for n, line in enumerate(output) if line.startswith("Exception ignored in")), None)
    if at is None or not any(line.startswith(_HEADER) for line in output[:at]):
        return output
    below = [line for line in output[at + 1:] if line[:1].strip()]  # neither empty nor a frame
    ignored = len(below) == 2 and below[0].startswith(_HEADER)
    return output[:at] if ignored and re.match(r"[A-Za-z_][\w.]*(?:Error|Exception)\b", below[1]) else output


def in_other_folder(lead_in: str, above: str) -> bool:
    """"In the `web` folder, run:", which unrot doesn't follow, right above a block. `above`: its
    commands before the one in question."""
    return _IN_FOLDER.search(lead_in) is not None and _GOES.search(above) is None


_PIPS_OWN = re.compile(r"^no such option: -|^ERROR: unknown command \"lock\"", re.MULTILINE)
# Newer than Ubuntu's: an older one has no option that this machine's pip lacks.
_NAMES_PIP = re.compile(r"\bpip`?(?: version)?[ (]*(?:[>=\u2265~]+ ?)?v?(?:24\.[1-9]|2[5-9]|[3-9]\d)(?!\d)",
                        re.IGNORECASE)
# How a README finds out for which Python to download something. A `python3 --version` alone only shows it.
_ASKS_PYTHON = re.compile(r"(?:\$\(|`|<\()[^\n]{0,200}?(?:\bsys\.version|\bpython_version(?:_tuple)?\("
                          r"|\bpython[\d.]* (?:--version|-V)\b)")
# A link in which the newest version is missing: GitHub's API tells it only so often in an hour.
_NO_VERSION = re.compile(r"^ *ERROR: [^\n]{0,60} https://\S+?/v?(?:null)?/", re.MULTILINE)
_LEADS_TO = r"\b(?:in|inside|within|from|under|into|(?:go|change|switch|move) to) (?:the |your )?"
_LED_TO = re.compile(_LEADS_TO + r"[`'\"*\[]*(?:\./)?([\w.-]*\w(?:/[\w.-]*\w)*)", re.IGNORECASE)


def names_folder(text: str, heading: str, above: str, projects: Collection[str]) -> bool:
    """Whether the text right above a block ("In `web`, run:") or its heading ("Web") names one of the
    folders of the repo's `projects`: in any other, `tests` say, there is nothing to install. Not if the
    block's commands `above` go somewhere."""
    if _GOES.search(above):
        return False
    words = {name.lower() for name in (*_LED_TO.findall(text), *re.findall(r"\w[\w-]*", heading))}
    return any(words & {f.lower(), f.lower().rpartition("/")[2]} for f in projects if f != ".")


_LACKED = re.compile(r'^npm (?:ERR!|error) Missing script: "([^"\n]+)"|^error: (?:Extra|Group) `([^`\n]+)`',
                     re.MULTILINE)


def is_in_named_folder(output: list[str], text: str, heading: str, above: str,
                       folders: Mapping[str, Collection[str]]) -> bool:
    """Whether the script, extra or group that isn't there is in one of the repo's `folders`, by what each
    has, which the README names above the block but no command goes to."""
    lacked = {a or b for a, b in _LACKED.findall("\n".join(error_lines(output)))}
    return any(lacked & {*has} and names_folder(text, heading, above, [folder])
               for folder, has in folders.items())


def _by_a_plugin(command: str, readme: str) -> bool:
    """Whether a plugin that the README's settings load may bring the program's command."""
    return _LOADS_PLUGINS.search(readme) is not None and not _NO_PLUGINS.search(command)


def clear_error(output: list[str], command: str, above: str = "", readme: str = "",
                own: Collection[str] = (), lead_in: str = "", ran: str = "", start: int = 0) -> Kind | None:
    """What went wrong, if the error of a failed command (as screen lines)
    can't be from where or how unrot ran it. `above`: the block's commands
    before it. `own`: the names of the repo's package, which can't be imported
    from inside its unbuilt source. `lead_in`: the text right above the block.
    `ran`: the README's commands that worked before it. `start`: the README line of the block."""
    if _UNFILLED.search(command):
        return TEMPLATE
    if _KNOWN_NOT_TO_WORK.search(command):
        return None
    if any(map(_FROM_PIPX.match, output[-_NEAR_END:])):
        output = [_IN_PIPX.sub("", line) for line in output]
    output = _without_ignored(output)
    text = "\n".join(error_lines([line for line in output if not _NEWS.match(line)]))
    kind = next((kind for kind, pattern in _KINDS if pattern.search(text)), None)
    first = "\n".join(output).rpartition("\nDuring handling of the above exception, another ")[0]
    if kind is not None and _OFFLINE.search(first):
        return None  # its code has a mistake that shows only without a connection
    if kind in (None, BUILD) and _PYPROJECT.search("\n".join(output)):
        kind = PYPROJECT  # what is wrong with it takes more lines than an error has
    if (m := _WHILE_HANDLING.search("\n".join(output))) and m[1] not in f"{ran}\n{above}" and any(
            m[1] in (a, a.rpartition("=")[2]) for _, line in commands_by_line(split_lines(command))
            for c in line for a in c.args()):
        return None  # it fails to say that a file of the reader's isn't there
    near = "\n".join(output[-_NEAR_END:])
    dashes = [word for word in _long_dashes(command) if word in text]
    if _NETWORK.search(near) and not any(f"resolve host: {word}" in text for word in dashes):
        return None
    if dashes:
        return DASH
    if _NO_GO_GET.search(text) and gets_program(command, readme):
        return GO_GET
    if (by_go := _go_refuses(text, command)) is not None:
        return by_go
    if _TESTS.search(not_installs(command)) and not (kind is SCRIPT and "npm" in command):
        return None  # a test that fails says something about the code
    if _CLONE.search(above) and _NOT_THERE.search("\n".join(output[-3:] if not text else [text])):
        # The block says itself where the reader is; "~/code/foo" is a project of theirs.
        return None if re.search(r"\bcd \S*(?<![\w-])(?:foo|bar)(?![\w-])", command) else WRONG_FOLDER
    if _misnames_clone(output, command, above, ran, readme):
        return WRONG_FOLDER
    if _CLONES_INTO.search(above) and _NO_TARGET.search(text) and not any(
            _plain(name) in own for name in _CLONES_INTO.findall(above)):
        return None if re.search(r"\smake\s+-C", command) else NO_TARGET
    if (m := _COMPLETIONS.search(command)) and (folder := re.escape(m[1])) and re.search(
            rf": [^\n:]*{folder}/[^\n:/]*: No such file or directory$", text) and not re.search(
            rf"\bmkdir\b[^\n]{{0,300}}?{folder}", readme):
        return NO_FOLDER
    if (lack := _own_module(text, command, readme, own, f"{ran}\n{above}")) is not None:
        # In the project's folder its source, without its compiled parts, hides what pip brought.
        at = _FRAME.findall(near)[-1:]
        return None if at and at[0].startswith("/") and not _LIBRARY.search(at[0]) else lack
    if kind is MISNAMED and _GO_RUN.search(command) and _GO_PROGRAM.search(readme):
        return None  # `go run .` is for the program that the README shows, not for the repo
    if (m := _NPM_FOLDER.search(near)) and re.search(rf"\s//{re.escape(m[1])}(?=\s|$)", command):
        return NOTE
    if _NODE_TOO_NEW.search(near):
        return None if NAMES_NODE.search(readme) else NEW_NODE
    if kind is FLAG and not any(re.search(rf"(?<!\S)--?{re.escape(name)}(?=[\s=]|$)",
                                          _FOR_ANOTHER.sub("", command))
                                for name in _FLAG.findall(text)):
        return None  # of a program that this one runs
    if kind is OPTION and _FILLS_IN.search(command) and (refused := _REFUSED.findall(text)) and not any(
            name in command for name in refused):
        return None  # what the command in $(...) printed, which may be another thing in a terminal
    if kind is None and (m := _NO_CHOICE.search(text)) and (
            m[2] in command.split() or f'"{m[2]}"' in command or f"'{m[2]}'" in command):
        return None if _IN_WORKSPACE.search(lead_in) and not _GOES.search(above) or (
            _plain(m[1]) == _plain(m[2].strip("<>")) or _by_a_plugin(command, readme)) else OPTION
    if kind is None and (m := _NO_KEYWORD.search(near)) and m[1].replace("_", "-") not in (
            command.lower().replace("_", "-")) and all(
            any(f"{_plain(o)}-".startswith(f"{_plain(program(c)[0].split('.')[0])}-") for o in own)
            for _, line in commands_by_line([command]) for c in line if c.words):
        return CRASH  # said in a sentence, without a traceback
    if kind is None and _asks_for_unnamed(text, readme):
        return NEVER_STARTS if _stops_at_once(near) else IMPORT
    if kind is None and _tells_to_install(text, readme, own):
        return ASKS_FOR
    if kind in (None, VALUE) and _not_a_value(text, near, command, own):
        return NOT_A_VALUE
    if kind is None and (m := _NOT_BESIDE.search(text)) and not _told_to_get(m[1], readme):
        return BESIDE
    if kind is None and _breaks_in_library(text, output, own):
        return CLASH
    if kind is IMPORT and _imports_own_folder(text, near, readme) and (
            _EDITABLE.search(readme) is None or _EDITABLE.search(f"{ran}\n{above}")):
        return ITS_OWN_FOLDER
    if kind is None and _NEVER_FITS.search(text) and _fails_in_own_module(near, own):
        return AT_IMPORT
    if kind is None and _RAISED_IMPORT.search(text) and not _TOLD.search(text) and (
            (at := list(_IN_MODULE.finditer(near))) and _INSTALLED.search(at[-1][1])
            and [f for f in _FRAME.findall(near) if not f.endswith(".pyx")][-1:] == [at[-1][1]]):
        return INSTALLED_IMPORT  # a module that only says why it can't be imported any more
    elsewhere = in_other_folder(lead_in, above)
    if kind is None and (m := _RUN_MODULE.search(text)):
        name = re.escape(m[1])
        if not elsewhere and re.search(rf"(?<![\w./-])(?:\./)?{name}/bin/activate\b", readme) and not (
                _plain(m[1]) in map(_plain, own) or re.search(
                    rf"^(?>[^\n]*?env\b)[^\n]*[ /]{name}(?![\w-])", readme, re.MULTILINE)):
            return NO_MODULE  # `python -m x-venv`, without the `venv`: no folder of the repo
        # A folder or a file of the repo: unrot may be the one that stands in the wrong place.
        local = re.search(rf"(?<![\w-]){m[1]}(?:/|\.py\b)", readme)
        if "-" in m[1]:
            return None if elsewhere or local else NO_MODULE
        return None if elsewhere or local or _provided(m[1], readme, own) or _told_of_extra(
            m[1], command, f"{ran}\n{above}", readme, own, start) else IMPORT
    if kind is NO_REPO and (_SAMPLE_OWNER.match(wants_login(near, command) or "") or _LOGS_IN.search(readme)):
        return None
    if kind in (PACKAGE, BUILD, LIBRARY, IMPORT) and (
            _RESTRICTED.search(command) or _IN_YOUR_INSTALL.search(lead_in)
            or kind is not PACKAGE and _IN_YOUR_PRODUCT.search(f"{lead_in}\n{above}\n{command}")):
        return None
    if kind is NO_VENV and (_MAKES_A_VENV.search(readme) or pip_works(readme, own)):
        return None  # with plain pip a new user has it, and doesn't need uv
    if kind in (PACKAGE, BUILD, LIBRARY, IMPORT, CONFLICT) and _wants_other_system(readme) and not (
            kind is PACKAGE and _OTHER_VERSIONS.search(near)):
        return None  # "Requirements: macOS 26 or newer"
    if kind is BUILD and any(m[0] not in f"{ran}\n{above}\n{command}"
                             for m in _GETS_HEADERS.finditer(readme)):
        return None  # "On Linux, install PortAudio headers before installing the package", further down
    if kind is PACKAGE and _from_another_index(text, command, readme, f"{ran}\n{above}"):
        return None
    if kind is PACKAGE and _APT.search(text) and _only_removes(command):
        return None  # had its install worked, apt would know it
    if kind is PACKAGE and (_APT.search(text) and (_newer_release(lead_in) or _steps_are_for(readme))
                            or _UNPUBLISHED.search(f"{lead_in}\n{above}\n{command}")):
        return None
    if kind is PACKAGE and _APT.search(text) and _other_apt_repo(lead_in, f"{ran}\n{above}\n{command}"):
        return None
    if kind is PACKAGE and any(
            is_readers_package(name) and name in command and _plain(name) not in map(_plain, own)
            for names in _PACKAGE_ASKED.findall(text) for name in names):
        return None  # `pip install myplugin`, for those who will have one
    if kind is PACKAGE and (m := _PIP_FINDS_NONE.search(text)) and _shown_as_yours(
            re.split(r"[^\w.-]", text[m.end():], maxsplit=1)[0], readme, own):
        return None
    if kind is PACKAGE and (m := _CONDA_FINDS_NONE.search(near)) and not (_FOR_LINUX.search(near) and (
            _only_their_channels(command)
            or (lacks := _NOT_FOUND.findall(near, m.end())) and all("::" in name for name in lacks))):
        return None  # Anaconda's own channel, which unrot doesn't use by itself, may have it
    if kind is LINK and "$" in command and (
            _ASKS_PYTHON.search(f"{ran}\n{above}\n{command}") or _NO_VERSION.search(text)):
        return None  # "constraints-$PYTHON_VERSION.txt": there may be one for the reader's Python
    if kind is OPTION and _PIPS_OWN.search(text) and _NAMES_PIP.search(readme):
        return None  # "You need pip 25.1 or newer": this machine's may be older
    if kind is OPTION and not _NO_SUCH_OPTION.search(text) and _by_a_plugin(command, readme):
        return None
    if kind is not OPTION and _WINDOWS_PART.search(text) and _SAYS_WINDOWS.search(readme):
        return None
    if kind is OPTION and _SAMPLE_COMMAND.search(text):
        return None  # `demo COMMAND --help`
    if kind is OPTION and any(map(_NO_FLASK_APP.match, output)) and not (
            uses_repo(f"{ran}\n{above}") and not installs_repo(readme) and not any(
                installs(name, readme) for name in own)):
        return None  # the command is one of the reader's app, unless the project is the app
    if kind is LIBRARY and _PLAYS_SOUND.search(text) and _HAS_SOUND.search(readme):
        return None  # "Requirements: Linux with PipeWire": such a desktop has it, unlike this machine
    if kind is UVX_PROGRAM and (
            not _RUNS_UVX.search(command) or _UV_INDEX.search(readme) or _OTHER_INDEX.search(readme)
            or elsewhere and _UVX_FROM_FOLDER.search(command)
            or any(_shown_as_yours(a or b, readme, own) for a, b in _UVX_TAKES.findall(text))):
        return None
    if kind is POETRY_SHELL and _KNOWS_POETRY_2.search(readme) or kind is NO_WINDOWS and (
            _NAMES_GTK.search(readme) or not _FOR_LINUX_TOO.search(readme)):
        return None
    if kind in (BUILD, LIBRARY) and _named_as_needed("\n".join(output), readme):
        return None
    if kind is NOT_A_NAME and (_FILL_IN.search(command) or _NO_SUCH_PATH.search(near) and not (
            _CLONE.search(above) or _CLONES_INTO.search(ran))):
        return None
    if kind is SCRIPT and (elsewhere or any(
            re.search(rf'"{re.escape(name)}"\s*:\s*"', readme) for name in _NO_SCRIPT.findall(text))):
        return None  # or it is for the reader's own package.json, as the README shows
    if kind is BUILD and _BUILDS_APTS.search(near) and _FROM_APT.search(readme):
        return None  # Ubuntu's own Python has a part ready-made that this one has to build
    if kind is POETRY_ROOT and ("--no-root" in readme or not any(
            name == _plain(mine) for name in map(_plain, _POETRY_ROOT.findall(text)) for mine in own)):
        return None  # the README knows, or it is the reader's own project, which has its code elsewhere
    if kind in (BUILD, PYPROJECT) and "--no-build-isolation" in command:
        return None  # it needs what the README has the reader install first
    if kind is BUILD and _NOT_THE_PACKAGE.search(near):
        return None
    if kind is PACKAGE and _all_ignored(output):
        return OLD_PYTHON
    if kind is PACKAGE and len(_ONLY_PYTHON.findall(text)) == len(_APT.findall(text)) > 0:
        return None
    if kind is IMPORT:
        if _TOLD.search(text) or "partially initialized module" in text and not (
                _LACKS_A_PART.search(text)) or (
                _says_extra(command, f"{ran}\n{above}")):
            return None
        if m := _MODULE.search(text):
            if _WINDOWS_ONLY.match(m[1].split(".")[0]) and _SAYS_WINDOWS.search(readme):
                return None
            if m[1] == "setuptools" and pip_works(readme, own):
                return None  # `python setup.py install`, beside pip: a tool like any other
            if m[1].split(".")[0] == "torch" and _PYTORCH.search(readme):
                return None
            if _provided(m[1], readme, own, command) and not _is_empty(
                    m[1], _FRAME.findall(near), readme, own):
                return None
            if _told_of_extra(m[1], command, f"{ran}\n{above}", readme, own, start):
                return None
    if kind is BAD_URL and not _SPACE_IN_URL.search(command):
        return None  # a script's own curl, or an address that comes from elsewhere
    if kind in (OPTION, FLAG, WORDS, VALUE, NEEDS_OPTION, NEEDS_ARGUMENT, CUT) and re.search(
            r"\s\[-", _QUOTED.sub("", command)):
        return None  # `demo tidy [--all]` only says what there is
    if kind == NEEDS_OPTION and any(
            _names_option(o, readme) for o in re.findall(
                r"(?<![\w-])--?[A-Za-z][\w-]*", "\n".join(_NEEDED_OPTION.findall(text)))[:20]):
        return None
    if kind == NEEDS_OPTION and any(re.search(rf"(?<!\w){name}(?!\w)", readme)
                                    for name in re.findall(r"env var: '(\w+)'", text)):
        return None  # the README says to set it
    if kind is NEEDS_ARGUMENT and _shorthand(command, readme):
        return None
    if kind is NO_MAIN and (m := _MAIN_OF.search(text)) and (elsewhere or re.search(
            rf"(?<![\w-]){re.escape(m[1].replace('.', '/'))}(?:/|\.py\b)", readme)):
        return None  # as below
    if kind in (IMPORT, CLASH, CRASH):
        frames = _FRAME.findall(near)
        if "\nException ignored in" in f"\n{near}":
            return None  # from cleaning up after another error
        if kind is IMPORT and not (frames and _INSTALLED.search(frames[-1])) and (
                _others_installed(lead_in, readme) or _set_up_in_text(readme, f"{ran}\n{above}", own)):
            return None  # "It needs `pip install -r x/requirements.txt`:"
        if frames and frames[-1] == "<string>" and not re.search(r"\s-\w*c(?=[\s'\"$])|<<", command):
            return None  # what a program tried with a Python of its own, before it said what is wrong
        if kind is IMPORT and frames and not _INSTALLED.search(frames[-1]) and (
                m := _FROM_CHECKOUT.search(text)) and _plain(m[1]) in map(_plain, own) and (
                any(pip_installs(name, readme) for name in own)):
            return None  # the checkout's folder, whose parts aren't built, hides the installed package
        if kind is not CRASH and frames and _INSTALLED.search(frames[-1]):
            return INSTALLED_IMPORT if kind is IMPORT else INSTALLED_CLASH
        if kind is CLASH and _OF_OBJECT.search(text):
            # Otherwise it is the reader's code, or the README's.
            return AT_IMPORT if _fails_in_own_module(near, own) else None
        if kind is CRASH and _MISUSE.search(text) and not (
                frames and (m := _PACKAGES_FOLDER.match(frames[-1])) and _plain(m[1]) in map(_plain, own)):
            return None  # another package's, which may have been called that way by anyone
        # Not in a file: code that the README has on its command line.
        if kind is CRASH and (not frames or frames[-1].startswith("<") or _UNBUILT.search(text)):
            return None
    if kind is PACKAGE and _PIP_FINDS_NONE.search(text):
        return NOT_ON_PYPI
    return NO_OPTION if kind is OPTION and _NO_SUCH_OPTION.search(text) else kind


def only_apts_python_has(output: list[str], commands: str, printed: str = "") -> str | None:
    """The module that an import failed for, if the `commands` up to there installed it with apt:
    `sudo apt install python3-bs4`. That is for Ubuntu's own Python, which is `python3` on a reader's
    machine, but not in unrot's image. In an environment it isn't there for a reader either.
    `printed`: their output, which names what apt installed with it ("Setting up python3-numpy")."""
    m = _MODULE.search("\n".join(output[-_NEAR_END:]))
    if m is None or "." in m[1] or (
            _IN_AN_ENVIRONMENT.search(commands) and "--system-site-packages" not in commands):
        return None
    name = {"cv2": "opencv", "tkinter": "tk", "pkg_resources": "setuptools"}.get(
        m[1], m[1].lower().replace("_", "-"))
    # `python3-gi-cairo` needs `python3-gi`.
    installed = re.compile(
        r"(?:^|[;&|#])(?>[^;&|#\n]*?\bapt(?:-get)? )(?>(?:[^;&|#\n]*? )??install )"
        rf"(?:[^;&|#\n]* )?python3-{re.escape(name)}(?!\w)")
    lines = re.sub(r"\\\n\s*", " ", commands).split("\n")
    with_it = re.compile(rf"^Setting up python3-{re.escape(name)}(?::\w+)? \(", re.MULTILINE)
    return m[1] if with_it.search(printed) or any(
        installed.search(ln) for ln in lines if not ln.lstrip().startswith("#")) else None


def _only_their_channels(command: str) -> bool:
    """Whether conda looks only in the channels that a command names. If the
    line has several, it isn't known which of them failed."""
    ran = [c.args() for _, line in commands_by_line(split_lines(command)) for c in line
           if c.name in CONDAS and c.args()[:1] not in (["activate"], ["deactivate"], ["config"])]
    return bool(ran) and all("--override-channels" in args for args in ran)


# "- macOS 26.0+ (Sequoia or later)", in a list of what is needed.
_OTHER_SYSTEM = re.compile(
    r"(?!(?:[^\n.]|\.(?!\s))*(?:\boptional|\brecommended\b|(?<!required )(?<!needed )\bfor\b))"
    r"[ \t]*[-*+] +(?:\*\*)?(?:macOS|Mac OS X|Windows)(?: [\d.]+\+?)?(?:\*\*)?"
    r"(?: or (?:later|newer|higher)\b| with\b| on Apple\b| *\(|[ \t]*$)", re.IGNORECASE)
# "**Note:** This package can only be installed and run on z/OS systems.", "Requires Windows 10 or later."
_ONLY_THERE = re.compile(
    r"^[^\w\n]{0,20}(?:Note[^\w\n]{1,20})?This (?:package|tool|program|project|library|app|software) "
    r"(?:can )?only (?:be )?(?:installed|runs?|works?)(?: and (?:runs?|works?))? on "
    r"(?:macOS|Mac OS X|Windows|z/OS|AIX)(?: systems?)?(?: [\d.]+\+?(?: (?:or|and) (?:later|newer|higher))?)?"
    r"(?:[.!](?=\s|\Z)|\s*(?:\n[ \t]*\n|\Z))"
    r"|^Requires (?:macOS|Mac OS X|Windows)\b(?![^.\n]* for\b)", re.MULTILINE)
# "| Linux | Not supported |", "but Linux is not tested"
_NO_LINUX = re.compile(r"\bLinux\b(?:\*\*)?(?: (?:is|was|has)(?: not|n['\u2019]t)| *\| *(?:\u274c *)?not"
                       r"|:? (?:is )?(?=un)) *(?:yet |been |currently )?(?:un)?(?P<how>supported|tested)\b",
                       re.IGNORECASE)
_OF_ALL = re.compile(r"\b(?:install\w*|set ?up|getting started|quick ?start|platforms?|compatibility)\b",
                     re.IGNORECASE)
# Beside those that `names_ours` knows. "Arch: arm64" isn't one.
_OTHER_LINUX = re.compile(r"\b(?:Linux|Arch(?! ?[:=])|Fedora|CentOS|RHEL|Red Hat|AlmaLinux|Rocky(?= \d)"
                          r"|openSUSE|Manjaro|NixOS|Gentoo|Raspbian|Raspberry Pi OS)\b")
_OTHER_VERSIONS = re.compile(r"\(from versions: (?!none\))")  # it is there for this system, too
_RELEASE = re.compile(r"\bUbuntu (\d\d)\.(\d\d)\b"
                      r"|\bDebian (?:\d+ )?\W*(?:unstable|testing|sid)\b", re.IGNORECASE)
_IMAGE_RELEASE = (24, 4)
_LONG_DASH = re.compile(r"(?<!\S)[\u2013\u2014]+[A-Za-z][\w-]+")  # `conda create \u2013name x`
_CONDA_FINDS_NONE = re.compile(r"^PackagesNotFound", re.MULTILINE)
_NOT_FOUND = re.compile(r"^  - (?!https?://)(\S+)", re.MULTILINE)
_FOR_LINUX = re.compile(r"^Platform: linux-64$", re.MULTILINE)  # there are fewer for ARM
_SAMPLE_COMMAND = re.compile(r"\bNo such command '(?:SUB)?(?:COMMAND|CMD)'")
_NO_GO_GET = re.compile(r"^\W*'?go get'? is no longer supported outside a module\b", re.MULTILINE)
_GO_SAYS = (
    (GO_REPLACES, re.compile(
        r"^go: ([^\s@]+)@[^\s@]+ \(in \S+\):\s+The go\.mod file for the module providing named packages "
        r"contains one or\s+more (?:replace|exclude) directives\b", re.MULTILINE)),
    (GO_LACKS, re.compile(r"^(?:go: )?\S+: module \S+ found(?: \([^)\n]*\))?, "
                          r"but does not contain package (\S+)$", re.MULTILINE)),
    (GO_RENAMED, re.compile(r"^\s*module declares its path as: \S+\n\s*but was required as: (\S+)$",
                            re.MULTILINE)))


def _go_refuses(text: str, command: str) -> Kind | None:
    """What is wrong with the path that a `go install x/demo@latest` names, which Go says to everybody.
    Not if the line goes on with something else then (`|| make install`), which may be what failed."""
    paths = [a.split("@")[0] for c in commands_in(command) if c.name == "go" and c.args()[:1] == ["install"]
             for a in c.args()[1:] if "@" in a]
    if not paths or "||" in command:
        return None
    return next((kind for kind, says in _GO_SAYS for path in says.findall(text)
                 if any(f"{p}/".startswith(f"{path}/") for p in paths)), None)


_NO_SUCH_PATH = re.compile(r"^Hint: It looks like a path\. File '\.\.?/[\w./-]*' does not exist\.$",
                           re.MULTILINE)
_NO_FLASK_APP = re.compile(r"(?:Error: )?Could not locate a Flask application\.")
_FROM_CHECKOUT = re.compile(r"^ImportError: cannot import name '\w+' from '([\w-]+)\.[\w.]+' "
                            r"\((?![^\n]*/(?:site|dist)-packages/)", re.MULTILINE)
_TOML = re.compile(r"^[ \t]*```toml\b[^\n]*\n(.*?)^[ \t]*```", re.MULTILINE | re.DOTALL)


def _long_dashes(command: str) -> set[str]:
    """What a command has with a long dash in front, but not in quotes, a comment or a here-document."""
    bare = set(_LONG_DASH.findall(_QUOTED.sub("", command)))
    return bare and {m[0] for _, line in commands_by_line(split_lines(command)) for c in line
                     for w in c.words[1:] if (m := _LONG_DASH.match(w.text)) and m[0] in bare}


# "Error: Demo.check() got an unexpected keyword argument 'provider'", which may go on in the next line
_NO_KEYWORD = re.compile(r"\w\(\)\s+got\s+an\s+unexpected\s+keyword\s+argument\s+'(\w+)'\.?\s*\Z")
_A_LIBRARY = re.compile(r"\b(?:library|package|module|sdk|api|dependency|import|embed\w*)\b", re.IGNORECASE)
_READY_MADE = re.compile(r"/releases\b|\breleases? page\b|\bbinar(?:y|ies)\b", re.IGNORECASE)


@lru_cache(maxsize=32)
def gets_program(command: str, readme: str) -> bool:
    """Whether a `go get x/demo` is to install a program, as it did up to Go 1.17: the README runs `demo`
    below it, doesn't speak of a library there, and shows no other way to get the program. For a library it
    needs only the reader's own project, and many a project is both."""
    paths = {re.sub(r"@\S*$", "", a) for c in commands_in(command)
             if c.name == "go" and c.args()[:1] == ["get"] for a in c.args()[1:]}
    return any((m := re.fullmatch(r"[\w.-]+\.\w+/(?:[\w.~-]+/)*?([\w.-]*\w)(?:/v\d+)?", path)) is not None
               and m[1] not in KNOWN and _only_by_go_get(m[1], path, readme) for path in paths)


def _only_by_go_get(program: str, path: str, readme: str) -> bool:
    blocks = parse(readme)
    gets = re.compile(rf"\bgo get\b[^\n]*{re.escape(path)}")
    at = next((i for i, b in enumerate(blocks) if gets.search(b.text)), None)
    if at is None or _A_LIBRARY.search("\n".join([*blocks[at].headings[-1:], blocks[at].prose_before or ""])):
        return False
    others = "\n".join(line for line in split_lines(readme) if not re.search(r"\bgo get\b", line))
    if f'"{path}' in others or _READY_MADE.search(others) or installs(program, others) or (
            re.search(rf"\bgit clone\b[^\n]*/{re.escape(program)}\b", others)):
        return False
    return any(c.name == program for b in blocks[at:] if language(b.info) in SHELL_LANGS or not b.info and (
        looks_like_commands(split_lines(b.text), (program,)))
        for c in commands_in(re.sub(r"(?m)^[ \t]*[$%>] ", "", b.text)))


def _newer_release(lead_in: str) -> bool:
    """Whether the text above a command says it is for a newer Ubuntu than
    the image's, or for a Debian that isn't out: "- Ubuntu 26.04 LTS:"."""
    releases = list(_RELEASE.finditer(lead_in))
    return bool(releases) and all(m[1] is None or (int(m[1]), int(m[2])) > _IMAGE_RELEASE for m in releases)


# "These steps install demo on Debian 12 (bookworm, Python 3.11)."
_STEPS_ARE_FOR = re.compile(
    r"\b(?:these|the following|following|all|below) (?:\w+ )?(?:steps|instructions|commands)\b[^.\n]{0,60}"
    r"\b(?:on|for|with|under) (?:an? )?(?:Ubuntu (?P<year>\d\d)\.(?P<month>\d\d)|Debian (?:GNU/Linux )?\d)",
    re.IGNORECASE)


def _steps_are_for(readme: str) -> bool:
    """Whether the README says that its steps are for another release than the image's, and doesn't say
    anywhere that they do for that one, too."""
    said = list(_STEPS_ARE_FOR.finditer(readme))
    ours = r"\bUbuntu\b(?! ?\d)|\bUbuntu 24\.04|\bnoble\b"
    return bool(said) and all(m["year"] is None or (int(m["year"]), int(m["month"])) != _IMAGE_RELEASE
                              for m in said) and re.search(ours, readme, re.IGNORECASE) is None


def _only_removes(command: str) -> bool:
    """Whether all that a command has apt do with packages is to take them away: `sudo apt remove demo`."""
    asks = [set(c.args()) for c in commands_in(command) if c.name in ("apt", "apt-get")]
    return any(a & {"remove", "purge", "autoremove"} for a in asks) and not any("install" in a for a in asks)


# "Follow its repository setup instructions before running:", "Add our PPA, then:"
# Not "Setting up the repository", which is git's, nor "has been added to the official repositories".
_ITS_REPO = (r"(?:\bPPA\b|\bapt sources?\b|\b(?:apt|package|third-party|universe)`? repositor(?:y|ies)\b"
             r"|\b(?:its|their|our) (?:[\w-]+ ){0,2}repositor(?:y|ies)\b"
             r"|\[[^\]\n]{0,60}\brepositor(?:y|ies)\b[^\]\n]{0,60}\]\()")
_SETS_UP_APT = re.compile(
    r"\b(?:set(?:ting)? up|add(?:ing|ed)?|enabl(?:e|ed|ing)|configur(?:e|ed|ing))\b"
    rf"(?:(?! to )[^.\n]){{0,60}}?{_ITS_REPO}"
    rf"|{_ITS_REPO}[^.\n]{{0,20}}\b(?:set-?up|instructions?)\b", re.IGNORECASE)
_ADDS_APT = re.compile(r"\badd-apt-repository\b|\bapt-add-repository\b|/etc/apt/sources\.list|\bextrepo\b")


def _other_apt_repo(lead_in: str, commands: str) -> bool:
    """Whether the text right above `apt install x` has the reader set up another source for apt first,
    which no command did."""
    return _ADDS_APT.search(commands) is None and any(
        _DONT.search(lead_in[lead_in.rfind("\n", 0, m.start()) + 1:m.start()]) is None
        for m in _SETS_UP_APT.finditer(lead_in))


# What pip, npm and uv say they looked for: "'myplugin@*' is not in this registry"
_PACKAGE_ASKED = re.compile(
    r"^ERROR: No matching distribution found for ([\w.-]+)|^npm (?:ERR!|error) 404 +'(@?[\w./-]+)@"
    r"|\bBecause ([\w.-]+) was not found in the package registry\b", re.MULTILINE)
_READERS_PACKAGE = re.compile(
    r"@?(?:[\w.-]+[-_./])?(?:my|your)[-_.]?(?:package|plug-?in|module|lib(?:rary)?|project|tool|extension|app)",
    re.IGNORECASE)


def is_readers_package(name: str) -> bool:
    """Whether a name only stands for a package that the reader may write: `myplugin`, `demo-my-tool`."""
    return _READERS_PACKAGE.fullmatch(name) is not None


_ISNT_IN = re.compile(r"not (?:be )?found|n't exist|not exist|\bhas no\b|\bnot installed\b"
                      r"|\bno (?:such )?(?:module|package|plug-?in|project|distribution|app)\b"
                      r"|\bcould(?: not|n't) (?:find|import)\b", re.IGNORECASE)
_MAKES_ONE = {"init", "new", "create", "add", "make", "generate", "scaffold", "startproject", "startapp",
              "mkdir", "clone"}


def given_readers_package(command: str, output: list[str], before: str, own: Collection[str]) -> str | None:
    """The `my-package` that a failed command was to work on, if its error names it and says that it isn't
    there. Not the project's own, nor after a command that makes something: the README may have its name
    wrong there."""
    calls = commands_in(command)
    if any(not _MAKES_ONE.isdisjoint([c.name, *c.args()[:3]]) for c in [*commands_in(before), *calls]):
        return None
    errors = [line for line in error_lines(output) if _ISNT_IN.search(line[:1000])]
    names = [a.rpartition("=")[2] if a.startswith("-") else a
             for c in calls if c.name != "cd" for a in c.args()]
    return next((name for name in names if is_readers_package(name) and (
        _plain(name) not in own) and any(
        re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", line) for line in errors)), None)


def _shown_as_yours(package: str, readme: str, own: Collection[str]) -> bool:
    """Whether a package is one that the README has the reader make: its
    name is in a `pyproject.toml` that the README shows, as the project's or
    as the module of a plugin. One in `[project.scripts]` is the repo's own."""
    if not package or _plain(package) in map(_plain, own):
        return False
    name = "[-_.]".join(map(re.escape, re.split(r"[-_.]+", package)))
    made = re.compile(rf"^[ \t]*name *= *[\"']{name}[\"']"
                      rf"|^[ \t]*\[project\.entry-points\.[^\n]*\]\n(?:(?![ \t]*\[)[^\n]*\n)*?"
                      rf"[ \t]*{name} *= *[\"']{name}[\"']",
                      re.MULTILINE | re.IGNORECASE)
    return any(made.search(m[1]) for m in _TOML.finditer(readme))


# `demo fit  # needs the [plot] extra`, or the same as a comment on the line above it.
_NEEDS_EXTRA = re.compile(
    r"^(?>[^\n]*?(?:^|\s)#)[^\n]*\b(?:needs?|requires?) (?:the )?[`*]*\[([\w-]+)\][`*]* extra\b",
    re.IGNORECASE | re.MULTILINE)


def _says_extra(command: str, before: str) -> bool:
    """Whether a comment at a command names the extra that it needs, and no
    command before it installed that."""
    above = before.rstrip("\n").rpartition("\n")[2].lstrip()
    m = _NEEDS_EXTRA.search(command) or above.startswith("#") and _NEEDS_EXTRA.search(above)
    return m is not None and m is not False and not _brings_extra(f"{before}\n{command}", m[1])


def _brings_extra(commands: str, extra: str) -> bool:
    """Whether one of these commands asks for an extra, or for all of them."""
    # `demo[plot]`, `demo[all]`, `uv sync --extra plot`, `poetry install -E plot`, `--all-extras`
    asked = re.compile(r"--all-extras\b|(?:\[[^\]\n]{0,200}|(?:--extras?|-E)[ =][^\n]{0,200})"
                       rf"(?<![\w-])(?i:{re.escape(extra)}|all|full)(?![\w-])")
    return asked.search(re.sub(r"(?:^|\s)#.*", "", commands, flags=re.MULTILINE)) is not None


# `demo[web]`, `pip install ".[web]"`, but not `[web](https://...)` nor jq's `.[0]`; and
# `uv sync --extra web`, `poetry install -E web`, but not `grep -E web`.
_OWN_EXTRAS = re.compile(
    r"(?:(?<![\w./-])([\w-][\w.-]{0,99})|(?:\binstall|\s-e|\s--editable) ['\"]?\.)['\"]?"
    r"\[([A-Za-z][\w., -]{0,99})\](?![(:\w])")
_EXTRA_OPTION = re.compile(
    r"(?:(?<=[\s`])--extras?|\bpoetry [^\n`]{0,200}?-E)[ =]['\"]?([A-Za-z][\w-]{0,60})")
# "the `web` extra", "the `web` and `gpu` extras", "install the extra for your model: `openai`, `groq`",
# "Extras: `web`, `gpu`", "optional dependencies (`web`)". Not "it prints no extra output, so use `jq`".
_MARKED = r"[`\[*]{1,4}[A-Za-z][\w-]{0,60}[`\]*]{1,4}"
_SAYS_EXTRAS = re.compile(
    rf"(?:{_MARKED}(?:,? (?:and|or) |, ?| ?/ ?)){{0,20}}{_MARKED} (?:optional )?extras?\b"
    rf"|\b(?:the|an|optional) extra {_MARKED}|\binstall(?:ing)? (?:the|an) extra\b[^.;\n]*"
    r"|\b(?:extras|optional dependenc(?:y|ies))(?: available| are| include| table| list)?[*]{0,2}"
    r"(?:: ?| \(| (?=[`*]))[^.;\n]*", re.IGNORECASE)
_EXTRAS_TITLE = re.compile(r"\bextras\b|\boptional dependenc", re.IGNORECASE)
_EXTRA_COLUMN = re.compile(r"(?>[ \t]*)\|?(?>[*` \t]*)extras?[*` \t]*\|", re.IGNORECASE)
_NAMED = re.compile(r"(?<!\[)[`\[*]{1,4}([A-Za-z][\w-]{0,60})[`\]*]{1,4}(?![(:\]*`])")
_LISTS_ONE = re.compile(r"[ \t]*(?:\||[-*+] )[ \t]*[`\[*]{1,4}([A-Za-z][\w-]{0,60})[`\]*]{1,4}")
# Subcommands that say nothing of what the program then does.
_ANY_WORD = {"add", "app", "build", "create", "example", "file", "get", "help", "init", "install", "list",
             "main", "make", "new", "run", "show", "start", "test", "update", "version"}


def _extras_named(lines: list[str], own: Collection[str]) -> dict[str, list[int]]:
    """The extras of the project's own package that a README names, each with the lines (from 0) that do."""
    names = {*map(_plain, own)}
    found: dict[str, list[int]] = {}
    listed = fenced = False
    for at, line in enumerate(lines):
        line = line[:2000]
        said = [e for m in _OWN_EXTRAS.finditer(line) if m[1] is None or _plain(m[1]) in names
                for e in re.split(r"[\s,]+", m[2])] + _EXTRA_OPTION.findall(line)
        if re.match(r"[ \t]*(?:```|~~~)", line):
            fenced = not fenced
        elif not fenced and re.match(r"#{1,6} ", line):
            listed = _EXTRAS_TITLE.search(line) is not None
        elif not fenced and _EXTRA_COLUMN.match(line):
            listed = True
        elif names_them := [name for m in _SAYS_EXTRAS.finditer(line) for name in _NAMED.findall(m[0])]:
            said += names_them
        elif listed and not fenced and (m := _LISTS_ONE.match(line)):
            said.append(m[1])
        for extra in {e.lower() for e in said if e} - _FOR_THE_DEVELOPER.keys():
            found.setdefault(extra, []).append(at)
    return found


def _extras_left(module: str, commands: str, lines: list[str], own: Collection[str]) -> dict[str, list[int]]:
    """The extras in _extras_named() that none of these commands brought, if a module that isn't there may
    be of one: not if its package is there and has no such part, or if it is a folder of the repo."""
    top, _, below = module.partition(".")
    if below and top not in _NAMESPACES or any(
            re.search(rf"(?<![\w-]){re.escape(top)}/", line) for line in lines):
        return {}
    return {e: where for e, where in _extras_named(lines, own).items() if not _brings_extra(commands, e)}


def may_lack_extra(output: list[str], commands: str, readme: str, own: Collection[str]) -> bool:
    """Whether a module that isn't there may be of an extra that the README names and nobody installed."""
    m = _MODULE.search("\n".join(error_lines(output)))
    return m is not None and bool(_extras_left(m[1], commands, split_lines(readme), own))


def _told_of_extra(module: str, command: str, ran: str, readme: str, own: Collection[str], at: int) -> bool:
    """Whether a module that isn't there may be of an extra of the project's own that no command brought,
    and the README tells of it where it speaks of this command: right beside it, by its subcommand
    ("`demo[web]` for the web UI", then `demo web`), or by the name of the module's package ("FastAPI"); or if
    the command has the extra's own name in it (`--model openai`). An extra elsewhere is only a doubt."""
    lines = split_lines(readme)
    extras = _extras_left(module, f"{ran}\n{command}", lines, own)
    if not extras:
        return False
    top = module.split(".")[0]
    beside = _beside_block(lines, at, own) if at else range(0)
    does = _subcommands(command, own) - _ANY_WORD
    given = {a.lstrip("-") for c in commands_in(command) for a in c.args()} - _ANY_WORD - {"all", "full"}
    package = re.compile(
        rf"(?<![\w-])(?:{re.escape(top)}|{re.escape(PACKAGE_OF.get(top, top))})(?![\w-])", re.IGNORECASE)

    def shared(text: str) -> bool:
        return any(a == b or min(len(a), len(b)) > 3 and (a.startswith(b) or b.startswith(a))
                   for a in re.findall(r"[a-z][a-z\d]+", text.lower()) for b in does) or any(
            # "requests" and "rich" are words, too.
            m[0] != m[0].lower() or text[:m.start()].endswith(("`", "*", "["))
            or re.search(r"\[[\w, -]{1,80}$", text[:m.start()])
            for m in package.finditer(text))
    return any(extra in given or shared(extra) or any(
        line in beside or shared(_around(lines, line)) for line in where) for extra, where in extras.items())


def _subcommands(command: str, own: Collection[str]) -> set[str]:
    """What the project's own program is asked to do: `web`, for `uv run demo web --port 80`."""
    names = {n for name in own for n in (_plain(name), _plain(name).replace("-", "_"))}
    found = set()
    for c in commands_in(command):
        words = [w.text for w in c.words]
        at = next((i for i, w in enumerate(words) if _plain(w) in names), None)
        if at is not None and (after := next((w for w in words[at + 1:] if not w.startswith("-")), None)):
            found |= {*re.findall(r"[a-z][a-z\d]+", after)} if re.fullmatch(r"[a-z][\w-]*", after) else set()
    return found


def _beside_block(lines: list[str], at: int, own: Collection[str]) -> range:
    """The lines (from 0) that speak of the block at a README line (from 1): its section, or if that also
    installs the package without any extra, only the text up to the next block on both sides."""
    fenced, heads, fences = False, [0], []
    for i, line in enumerate(lines):
        if re.match(r"[ \t]*(?:```|~~~)", line):
            fenced = not fenced
            fences.append(i)
        elif not fenced and re.match(r"#{1,6} ", line):
            heads.append(i)
    start, end = max(i for i in heads if i < at), min((i for i in heads if i >= at), default=len(lines))
    if not any("[" not in line and (installs_repo(line) or any(installs(name, line) for name in own))
               for line in lines[start:end]):
        return range(start, end)
    above = [i for i in fences if start <= i < at]
    below = [i for i in fences if at <= i < end]
    return range(above[-2] if len(above) > 1 else start, below[1] if len(below) > 1 else end)


def _around(lines: list[str], at: int) -> str:
    """A line, and if it is an install command alone the comment or the text right above it."""
    line = lines[at][:2000]
    if re.match(r"[ \t]*(?:[$>] )?(?:[\w./-]+ ){1,6}(?:-\S+ )*[\"']?[\w.-]+\[", line) is None:
        return line
    above = next((ln for ln in reversed(lines[max(at - 4, 0):at]) if ln.strip() and "```" not in ln), "")
    return f"{above[:2000]}\n{line}"


def _others_installed(lead_in: str, readme: str) -> bool:
    """Whether the text right above a block says to install a requirements
    file first, which unrot doesn't do from prose."""
    by_pip = re.compile(r"`((?:python3? -m )?pip3? install -r [\w./-]+)[^`\n]*`")
    return any(not any(m[1] in block[0] for block in _FENCED.finditer(readme))
               for m in by_pip.finditer(lead_in))


# "Install the packages from `requirements.txt`", `pip3 install -r requirements.txt`. Not the one of a folder,
# nor `requirements-gpu.txt`, which are for something else.
_LIST_IN_TEXT = re.compile(
    r"\binstall(?:ing)?\b[^.\n]{0,60}[\s`*(\[](?:\./)?requirements\.txt\b", re.IGNORECASE)
_NO_NEED = re.compile(r"\bno need\b|\bdocker(?:file)?\b|\bcontainer\b", re.IGNORECASE)
_ISNT_SO = re.compile(r"[`*) ]*(?:is|are)(?: not\b|n['\u2019]t\b)", re.IGNORECASE)
_REPO_IN_TEXT = re.compile(
    r"`(?:\$ )?(?:(?:python3? -m |uv )?pip3? install (?:-e )?[\"']?\./?(?:\[[\w, -]{1,80}\])?[\"']?"
    r"|uv sync\b[^`\n]{0,80}|(?:poetry|pdm|pipenv) install\b[^`\n]{0,80})`")


def _set_up_in_text(readme: str, ran: str, own: Collection[str]) -> bool:
    """Whether a sentence has the reader install what the repo needs, which unrot doesn't do from prose,
    and no command did so. Not one for contributors. If the package itself is installed, only a
    list of requirements may bring more."""
    if sets_up_repo(ran):
        return False
    ways = [_LIST_IN_TEXT] if any(installs(name, ran) for name in own) else [_LIST_IN_TEXT, _REPO_IN_TEXT]
    team = False
    for line in _FENCED.sub("", readme).split("\n"):
        if line.startswith("#"):
            team = _FOR_THE_TEAM.search(line) is not None
        elif not team and _FOR_THE_TEAM.search(line) is None and any(
                (m := way.search(line)) and _DONT.search(line[:m.start()]) is None
                and _NO_NEED.search(line[:m.end()]) is None and _ISNT_SO.match(line, m.end()) is None
                for way in ways):
            return True
    return False


@lru_cache(maxsize=4)  # asked for each failure
def _wants_other_system(readme: str) -> bool:
    """Whether the README lists macOS or Windows itself as what is needed, or says so in a sentence,
    and never speaks of Linux, or only to say that it isn't supported. That alone is enough, too."""
    text = _FENCED.sub("", readme)
    never = any(m["how"].lower() == "supported" for m in _NO_LINUX.finditer(text))
    readme = _NO_LINUX.sub("", readme)
    listed = any(map(_OTHER_SYSTEM.match, _what_is_needed(text))) or any(
        _about_all(text, m.start()) for m in _ONLY_THERE.finditer(text))
    return (listed or never) and not (
        names_ours(readme.replace("z/OS UNIX", "")) or _OTHER_LINUX.search(readme))


def _about_all(text: str, at: int) -> bool:
    """Whether what a README says there is about the whole project: below its title, or in a
    section such as "Installation", but not in "Tray icon"."""
    heading = re.compile(r"#+ .*").match(text, text.rfind("\n#", 0, at) + 1)
    return heading is None or heading[0].startswith("# ") or any(
        says.search(heading[0]) for says in (_OF_ALL, _NEEDS_TITLE))


# `git clone https://github.com/x/y.git` and `cd y`, right above `make z`.
_CLONES_INTO = re.compile(
    r"\bgit clone (?:--?\S+ (?:\d+ )?){0,5}https://\S{1,200}/([\w.-]+?)(?:\.git)?/?"
    r"\s*(?:\n|&&)\s*cd \1/?(?=\s|$)")
# The same as the last thing that ran.
_ENDS_IN_CLONE = re.compile(
    r"\bgit clone (?:--?\S+ (?:\d+ )?){0,5}https://\S{1,200}/([\w.-]+?)(?:\.git)?/?\s*\Z")
_NO_CD = re.compile(r"^(?>[^\n]*?: cd: )[^\n]*: No such file or directory$")
_NO_TARGET = re.compile(r"^make: \*\*\* No rule to make target '[\w-]+'\.  Stop\.$", re.MULTILINE)
# Folders for a shell's completions that neither the shell nor its package makes.
_COMPLETIONS = re.compile(
    r">\s*(?:~|\$HOME|\$\{HOME\})((?:/\.local/share/bash-completion/completions|/\.bash_completion\.d"
    r"|/\.zfunc|/\.zsh/[\w-]+))/[\w.-]+\s*(?:#.*)?$", re.MULTILINE)
_MISUSE = re.compile(
    r"^(?:TypeError: [^\n]* required positional arguments?: |NotImplementedError$)", re.MULTILINE)
# The first folder below site-packages, or in the checkout: `~/repo/demo/x.py`, `~/repo/src/demo/x.py`.
_PACKAGES_FOLDER = re.compile(r"(?:.*/(?:site|dist)-packages/|/(?:home/)?+[^/]+/[^/]+/(?:src/)?)([^/]+)/")
_INTERPRETER = re.compile(r"(?:\S*/)?(?:python[\d.]*|node|bash|sh|ruby)$")


def _misnames_clone(output: list[str], command: str, above: str, ran: str, readme: str) -> bool:
    """Whether a block begins with a `cd` to the name that the folder in the
    ZIP file has, though the block right before cloned: `git clone
    https://x/demo` and then `cd demo-main`. Not if the README may mean another
    way to get the files."""
    last = next((line for line in reversed(output) if line.strip()), "")
    to = re.match(r"\s*cd ['\"]?([\w.][\w.-]*)-(main|master)/?['\"]?\s*(?:$|&&|;|#)", command)
    clone = _ENDS_IN_CLONE.search(ran[-1000:])
    if to is None or clone is None or not _NO_CD.search(last) or _plain(to[1]) != _plain(clone[1]) or (
            _A_COMMAND.search(above)):
        return False
    start = re.search(rf"^[ \t]*(?:[$%>] )?cd ['\"]?{re.escape(to[1])}-{to[2]}\b", readme, re.MULTILINE)
    before, cloned, since = readme[:start.start() if start else 0].rpartition("git clone ")
    since = since.partition("\n")[2]  # without the URL
    # The rest of the clone's block, the text between the two, and what this one begins with.
    parts = re.split(r"^[ \t]*(?:```|~~~).*\n", since, flags=re.MULTILINE)
    return (bool(cloned) and len(parts) == 3 and not _A_COMMAND.search(f"{parts[0]}\n{parts[2]}")
            and not _OTHER_WAY.search(since) and not re.search(r"\bzip\b", before, re.IGNORECASE))


_A_COMMAND = re.compile(r"^[ \t]*[^#\s]", re.MULTILINE)
_OTHER_WAY = re.compile(r"zip|archive|tarball|download|extract|unpack|\b(?:go(?:ing)? (?:in)?to|or|option"
                        r"|alternative(?:ly)?|rename|mv|tar)\b", re.IGNORECASE)


def _shorthand(command: str, readme: str) -> bool:
    """Whether a command that lacks an argument only names what there is (it
    is the program alone, one in a list of commands, or the README shows it with
    more behind it), or the shell was to fill the argument in."""
    if re.search(r"[$`]|\bxargs\b", command) or _in_a_list(command, readme):
        return True
    words = command.split("#", 1)[0].split()
    ran = [c for _, line in commands_by_line([" ".join(words)]) for c in line if c.words]
    args = next((program(c)[1] for c in ran), [])
    if ran and ran[0].name in ("pipx", "uvx", "npx", "bunx"):
        args = args[2:] if args[:1] == ["run"] else args[1:]
    elif any(_INTERPRETER.match(program(c)[0]) for c in ran[:1]):
        args = args[1:]  # `python train.py`
    said = r"\s+".join(map(re.escape, words))
    return not args or re.search(rf"(?<![\w-]){said}[ \t]+(?!#|&&|\||;)[^\s`]", readme) is not None


def _in_a_list(command: str, readme: str) -> bool:
    """Whether a command stands right beside others of its program that only
    say what there is: two with a comment (`demo show  # show one item`), or three."""
    this = command.split("#", 1)[0].split()
    beside: list[bool] = []  # those in one go, and whether they have a comment
    here = False
    for line in [*split_lines(_PROMPT.sub("", readme)), ""]:
        said, _, why = line.partition(" #")
        if words := said.split()[:200]:
            if words[:1] == this[:1]:
                beside.append(bool(why))
                here = here or words == this
                continue
        if here and len(beside) >= (2 if all(beside) else 3):
            return True
        beside, here = [], False
    return False


# "No module named x.y", where the first is the package that the command asks for.
_WHICH_MODULE = re.compile(
    r"(?:^(?:\S*/)?python[\d.]*: |^ModuleNotFoundError: |\(ModuleNotFoundError: )"
    r"No module named ['\"]?([A-Za-z][\w-]*)(?:\.([\w.]+))?['\"]?\)?$", re.MULTILINE)
# "Error: 'demo mcp' is unavailable: could not import 'demo.mcp.cli' (ModuleNotFoundError: No module ...)"
_LACKS_OWN_PART = re.compile(
    r"^[^\n]*\bcould not import '(\w+)\.([\w.]+)' \(ModuleNotFoundError: No module named '\1\.\2'\)$",
    re.MULTILINE)
_RUNS_PYTHON = re.compile(
    r"(?:^[^\S\n]*|[;&|]\s*)(?:\w+=[^\s;&|]*\s+)*python[\d.]*\s+-[cm]\s", re.MULTILINE)


def _own_module(text: str, command: str, readme: str, own: Collection[str], ran: str) -> Kind | None:
    """What is wrong if `python -m demo.x` or `python -c "import demo"` doesn't
    find the project's own module, though the README's install worked: pip
    has brought no such module, or the only way to install is as a tool
    (`uv tool install`, pipx), which has a Python of its own."""
    if (m := _LACKS_OWN_PART.search(text)) and m[1] in {
            program(c)[0] for c in commands_in(command) if c.words} and not (
            re.match(r"_|version|\w+_pb2|\w*ext$", m[2]) or _COMPILED.search(m[2])) and (
            any(pip_installs(name, readme) for name in own)) and not installs_repo(ran) and not re.search(
            rf"(?<![\w/@-]){re.escape(m[1])}[/_-]{re.escape(m[2].split('.')[0])}(?![\w-])", readme):
        return NOT_IN_PACKAGE  # its own program says so: `demo mcp`, which looks for demo.mcp.cli
    m = _WHICH_MODULE.search(text)
    if (m is None or not _RUNS_PYTHON.search(command) or _plain(m[1]) not in own
            or f"No module named '{m[1]}" in readme  # it says so itself
            or re.match(r"_|version|\w+_pb2|\w*ext$", m[2] or "") or _COMPILED.search(m[2] or "")
            or re.search(rf"(?<![\w/@-]){re.escape('/'.join(filter(None, [m[1], *(m[2] or '').split('.')])))}"
                         r"(?:/|\.py\b)", readme)):
        return None
    pip = _pip_install_of(m[1])
    found = [line for line in ran.split("\n") if pip.search(line) and re.match(_PLAIN_PIP, line)]
    if found and not re.search(r"\b(?:de)?activate\b", ran[ran.rfind(found[-1]):]):
        return NOT_IN_PACKAGE
    if m[2] is None and _tool_install_of(m[1]).search(ran) and not any(
            p.search(readme) for p in (pip, _FROM_SOURCE, _UV_PROJECT)):
        return APART
    return None


_UV_PROJECT = re.compile(r"\buv (?:add|sync|pip)\b")
_PLAIN_PIP = r"\s*(?:\$ )?(?:python[\d.]* -m )?pip3? install\s"


def _tool_install_of(name: str) -> re.Pattern[str]:
    package = re.sub(r"[-_.]+", "[-_.]", name)
    return re.compile(rf"\b(?:uv tool|pipx) install(?:[ ]+[^\s`]+){{0,9}}?[ ]+[\"']?{package}(?![\w-]|\.\w)",
                      re.IGNORECASE)


_NO_SUCH_OPTION = re.compile(
    r"^[\w. -]+: error: unrecognized arguments: |^(?:Error: |\u2502 )?[Nn]o such option\b"
    r"|^error: [^\n]+: too many arguments, expected \d|^error: unknown option '"
    r"|^(?:Error: |\u2502 )Unknown option: \"?-"
    r"|^(?:Error: |\u2502 )Got unexpected extra argument|^error: unexpected argument '"
    r"|^(?:Error: |Incorrect Usage: )?(?:unknown flag: --|flag provided but not defined: -)", re.MULTILINE)
_PIP_FINDS_NONE = re.compile(r"^ERROR: No matching distribution found for ", re.MULTILINE)
# "Demo.old is deprecated since 1.0", from a module that is only there to say so. Not what
# depends on the machine.
_RAISED_IMPORT = re.compile(
    r"^ImportError: (?![^\n]*\b(?:install|CUDA|GPU|driver|platform|Windows|macOS|Linux|Python|support for)\b)"
    r"[^\n]*(?:\b(?:is|was|were|are|has been|have been) (?:deprecated since|removed|moved|renamed)\b"
    r"|\brequires \w+ [\d.]+ or newer, found \d"
    r"|['`\"][\w.]+['`\"][^\n]* no longer (?:available|supported|exists?|part of)\b)",
    re.MULTILINE | re.IGNORECASE)
# curl "http://localhost:8000/?q=a b", and nothing before the space that the shell fills in.
# Up to the next `curl`, which is looked at in its turn: a line can have thousands.
_SPACE_IN_URL = re.compile(r"""(?:^|[\s;&|(])curl\s(?:(?![\s;&|(]curl\s)[^\n|;])*"""
                           r"""(?:"https?://[^"\s$`]*[ ][^"\n]*"|'https?://[^'\s]*[ ][^'\n]*')""")
_NEEDED_OPTION = re.compile(
    r"(?:arguments are required: |Missing option |rror: (?=--[^\n]* is required))([^\n]*)")
_MAIN_OF = re.compile(r": No module named ([\w.]+)\.__main__;")
_IN_MODULE = re.compile(r'^\s+File "([^"\n]+)", line \d+, in <module>$', re.MULTILINE)
_FRAME = re.compile(r'^\s+File "([^"\n]+)", line \d+', re.MULTILINE)
_INSTALLED = re.compile(r"/(?:site|dist)-packages/")
_OF_OBJECT = re.compile(r"^AttributeError: '\w+' object ", re.MULTILINE)
_UNBUILT = re.compile(rf"^NameError: name '\w*{_COMPILED.pattern[:-1]}'", re.MULTILINE)
# Classes that don't fit together, on any machine and for any Python.
_NEVER_FITS = re.compile(
    r"^TypeError: (?:Cannot create a consistent method resolution\b|metaclass conflict: )", re.MULTILINE)
# In an installed package, so no file of the reader's has the name of a module.
_LACKS_A_PART = re.compile(
    r"\bfrom partially initialized module '[^\n]*\(/[^\s()]*/site-packages/[^\s()]*\)$", re.MULTILINE)
_PLAYS_SOUND = re.compile(r"^(?:ImportError|OSError): lib(?:pulse|asound|jack|pipewire)\b", re.MULTILINE)
_HAS_SOUND = re.compile(r"\b(?:pulse ?audio|pipewire|alsa|jack audio)\b", re.IGNORECASE)
_FRAME_IN = re.compile(r'^\s+File "([^"\n]+)", line \d+, in (\S+)$', re.MULTILINE)
# rich draws a box around a traceback, and breaks a long path in it.
_IN_BOX = re.compile(r"^\u2502 ([^\n]*)\u2502$", re.MULTILINE)
_BOX_FRAME = re.compile(r"(/.+?\.py):\d+ ?in ?(\S+)")


def _frames_in(near: str) -> list[tuple[str, str]]:
    """The files and functions of a traceback, also of one that rich drew."""
    if found := _FRAME_IN.findall(near):
        return [(file, name) for file, name in found]
    lines, frames = [line.rstrip() for line in _IN_BOX.findall(near)], []
    for at, line in enumerate(lines):
        if line.startswith("/") and (m := next(filter(None, (
                _BOX_FRAME.fullmatch("".join(lines[at:end])) for end in range(at + 1, at + 5))), None)):
            frames.append((m[1], m[2]))
    return frames


def _fails_in_own_module(near: str, own: Collection[str]) -> bool:
    """Whether the last code that ran is that of a module of the project's own installed package:
    what it does on import, before it knows of any file, key or option."""
    file, name = (_frames_in(near) or [("", "")])[-1]
    m = _PACKAGES_FOLDER.match(file) if _INSTALLED.search(file) else None
    return m is not None and name == "<module>" and _plain(m[1]) in map(_plain, own)


def _stops_at_once(near: str) -> bool:
    """Whether an installed program fails while it still imports its own modules: so do all its commands."""
    frames = _frames_in(near[near.rfind(_HEADER):] if _HEADER in near else "")
    below = [n for n, (file, name) in enumerate(frames) if name == "<module>" or file.startswith("<frozen")]
    return bool(frames) and re.search(r"/bin/[\w.-]+$", frames[0][0]) is not None and (
        len(below) > 1 and below == list(range(len(below))))


_QUOTED = re.compile(r"\"[^\"\n]*\"|'[^'\n]*'")
# `demo-mcp`, in a package for `demo`: the same program. `pytest-demo` isn't pytest.
_SAME_PROGRAM = re.compile(r"-(?:mcp|cli|server|mcp-server|tool|tools|py|app)$")


def misnames(command: str, has: Collection[str]) -> bool:
    """Whether a command that isn't there is meant to be one that the
    installed package has: `my_demo` for `my-demo`, `demo` for `demo-mcp`,
    `demo-text-search` for `search-text`."""
    if command in has or command in COMMON_TOOLS:
        return False
    name, names = _plain(command), {_plain(h) for h in has}
    words = set(name.split("-"))
    if any(len(has_words := set(h.split("-"))) >= 2 and has_words < words for h in names):
        return True
    return name in names or _SAME_PROGRAM.sub("", name) in {_SAME_PROGRAM.sub("", h) for h in names}


def is_apart(command: str, readme: str, ran: str, own: Collection[str]) -> bool:
    """Whether a command that isn't there is of a package of its own, which the README links or gets in
    another place than those that `ran`: `pip install demo-mcp` in a sentence, in the README of `demo`.
    `own`: what the project and its commands are called, which it isn't if only a `-` is a `_` there."""
    names = {command, command.replace("-", "_"), command.replace("_", "-")}
    return _plain(command) not in map(_plain, own) and not any(installs(n, ran) for n in names) and (
        any(installs(n, readme) for n in names)
        or re.search(rf"\[[`*]*{re.escape(command)}[`*]*\]\(https?:", readme) is not None)


def misspells(command: str, has: Collection[str]) -> bool:
    """Whether they differ only in where the words end: `demo-live-stream`, for `demo-livestream`; in one
    letter of a long name: `video-demos` for `videos-demos`; or one is short for the other: `demot` for
    `demo-tool`, but not `demo`, which may be the program that a plugin of its name is for."""
    if command in has or command in COMMON_TOOLS:
        return False
    name = _plain(command)
    short = name.replace("-", "")
    for h in (_plain(h) for h in has if not h.startswith("_")):
        whole = h.replace("-", "")
        if short == whole or len(short) >= 10 and _one_letter_off(short, whole):
            return True
        if "-" not in name and len(short) >= 5 and whole.startswith(short) and len(short) > len(
                h.split("-")[0]) and len(short) not in accumulate(map(len, h.split("-"))):
            return True
    return False


def _one_letter_off(a: str, b: str) -> bool:
    """Whether one has a letter that the other lacks, and they are the same otherwise. Not the last one:
    `demo-streams` may be there beside `demo-stream`."""
    short, long = sorted((a, b), key=len)
    return len(long) == len(short) + 1 and any(
        long[:i] + long[i + 1:] == short for i in range(len(short)))


# "# (this will only work within our network)"
_RESTRICTED = re.compile(
    r"#[^#\n]{0,40}\bonly (?:works?|available|usable) (?:in|with|within|on|from|for|inside|to)\b"
    r"[^#\n]{0,40}\b(?:network|vpn|intranet|employees|staff|internal|members)\b", re.IGNORECASE)
# "Make sure you're in the virtual environment of your Demo Server installation": what is there helps.
_IN_YOUR_INSTALL = re.compile(
    r"\b(?:venv|virtual ?env(?:ironment)?|environment)\b[^.\n]{0,20}\s(?:of|for) your [\w-]+(?: [\w-]+){0,3}?"
    r"\s(?:installation|server|instance|site)\b", re.IGNORECASE)
# "Activate the virtual environment of your Demo Suite, then:", so that is installed, and what it needs.
_IN_YOUR_PRODUCT = re.compile(
    r"\b(?:venv|virtual ?env(?:ironment)?) of your (?!Python\b)[A-Z][\w-]*(?: [A-Z][\w-]*){0,2}"
    r" (?!(?:Project|App|Application|Package|Repo|Repository|Choice|Environment)\b)[A-Z][\w-]*(?=[,.:;\n])"
    # "Activate your Demo Suite virtualenv first"
    r"|\b[Aa]ctivate your (?!(?:Python|Virtual|Conda|New|Own|Project)\b)[A-Z][\w-]*"
    r"(?: [A-Z][\w-]*){0,2} (?:venv|virtual ?env(?:ironment)?)\b")
_SAMPLE_OWNER = re.compile(
    r"https://github\.com/(?:(?:your|my|some|the|git|github)?[-_]?"
    r"(?:user(?:[-_]?(?:name|id))?|name|org|organi[sz]ation|account|company|team|owner)|you|me|foo|acme|x+"
    r"|(?:[\w.]+[-_])*(?:example|user[-_]?name|someone|owner|user[-_]or[-_]org)(?:[-_][\w.]+)*"
    # "user" in Spanish and Portuguese, French, German and Italian, also with "your" (rules._YOURS)
    r"|(?:(?:tu|su|seu|votre|ton|dein|ihr|tuo)[-_]?)?(?:usu[a\u00e1]rio|utilisateur|benutzer(?:name)?|utente)"
    r"|(?:tu|su|seu|votre|ton|dein|ihr|tuo)[-_](?:nombre|nome|nom|name)|placeholder)/",
    re.IGNORECASE)
# The README has its reader log in, so it says that not everyone can see everything.
_LOGS_IN = re.compile(
    r"\bgh auth (?:login|setup-git)\b|\bcredential\.helper\b|\bprivate (?:beta|repo\w*)\b", re.IGNORECASE)
# What a build looked for and didn't find: a program, or one's settings ("gdal-config").
_BUILD_LACKS = re.compile(
    r"No such file or directory: '(?P<run>[A-Za-z][\w+-]*?)(?:-config)?'"
    r"|^[ \t]*[\w./-]*sh: (?:line )?\d+: (?P<sh>[A-Za-z][\w.+-]*?)(?:-config)?: (?:command )?not found",
    re.MULTILINE)


_NEEDS_WORD = re.compile(
    r"\b(?:require[sd]?|requirements?|prerequisites?|dependenc(?:y|ies)|needs?|uses"
    r"|install [^.\n]{1,40} first)\b", re.IGNORECASE)


_GITHUB = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+")


def wants_login(output: str, script: str) -> str | None:
    """The repository that GitHub asked a login for, if it did: the last one
    that git or pip said they get, or the only one in the script."""
    asked = re.search(_LOGIN, output, re.MULTILINE)
    if asked is None:
        return None
    named = _GITHUB.findall(output[:asked.start()])
    found = named[-1:] or list(dict.fromkeys(_GITHUB.findall(script)))
    return found[0] if len(found) == 1 else None


_PIP_404 = re.compile(r"^ *ERROR: (?:HTTP error 404 while getting |404 Client Error: Not Found for url: )"
                      r"https://(?:[^/@\s]*@)?(?:(?:www\.|codeload\.|raw\.)?github(?:usercontent)?\.com"
                      r"|api\.github\.com/repos)/([\w.-]+/[\w.-]+)", re.MULTILINE)


def repo_of_link(output: str) -> str | None:
    """The repository of a file on GitHub that pip didn't find: GitHub says the same of one that it hides."""
    m = _PIP_404.search(output)
    return m and f"https://github.com/{m[1]}"


def _line(text: str, at: int) -> str:
    return text[text.rfind("\n", 0, at) + 1:].split("\n", 1)[0]


_NO_HEADER = re.compile(r"\bfatal error: ([\w./-]{1,80}\.h(?:pp)?)(?=: No such file or directory)"
                        r"|\bError: Unable to find '([\w./-]{1,80}\.h(?:pp)?)'")  # SWIG's


# CMake and setup.py, of a library: "Could NOT find X_INCLUDE_DIR using the following files: x.h".
_NO_LIBRARY = re.compile(
    r"\bCould (?:not|NOT) find ([A-Za-z]\w{2,40}?)_(?:INCLUDE_DIRS?|LIBRAR(?:Y|IES)|LIB_DIR)\b")


# Python's, of one that it wanted to load.
_NOT_LOADED = re.compile(r"^(?:ImportError|OSError): (?:lib([A-Za-z]\w{2,40})[^\s:]*\.so[.\d]*: cannot open"
                         r" shared object file|(\w{3,40}) library not found$)", re.MULTILINE)
# The same in the words of those who look for one thing themselves, and what a README calls that.
_ASKS_FOR_PROGRAM: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = tuple(
    (re.compile(says), names) for says, names in (
        (r"\bpg_config executable not found\b",
         ("pg_config", "PostgreSQL", "Postgres", "libpq", "libpq-dev")),
        (r"\bcan't find Rust compiler\b|\bCargo, the Rust package manager, is not installed\b",
         ("Rust", "rustc", "cargo", "rustup")),
        (r"\bCan not find valid pkg-config name\b|\bmysql_config(?:: | )not found\b",  # mysqlclient's
         ("MySQL", "MariaDB", "mysqlclient", "libmysqlclient", "libmysqlclient-dev",
          "default-libmysqlclient-dev")),
        (r"\bCMake must be installed to build\b", ("cmake", "CMake")),
        (r"\bJAVA_HOME (?:is )?not set\b|\bUnable to find any JVMs\b", ("Java", "JDK", "OpenJDK")),
        (r"\bUnknown compiler\(s\): \[\['gfortran'", ("gfortran", "Fortran"))))
_NOT_RUN = re.compile(r"^[ \t]*error: command '([\w+-]+)' failed: No such file or directory$", re.MULTILINE)
# Meson's, pkg-config's, Pillow's, the linker's and CMake's words for a library. Not "-- Could NOT find x",
# after which CMake goes on.
_LACKS_LIBRARY = re.compile(
    r"\bERROR: Dependency \"([\w.+-]{2,40})\" not found\b"
    r"|\bPackage '?([\w.+-]{2,40}?)'?,? (?:was )?not found in the pkg-config search path\b"
    r"|\bfiles could not be found for (\w{2,40})\b|/ld: cannot find -l([\w.+-]{2,40})\b"
    r"|\bconfiguration file provided by \"(\w{2,40})\""
    r"|(?<!-- )\bCould NOT find ([A-Za-z]\w{2,40})(?=[ ,]|$)", re.MULTILINE)
# lxml's
_LACKS_TWO = re.compile(r"\bmake sure the (lib\w+) and (lib\w+) development packages are installed\b")


def _all_ignored(lines: list[str]) -> bool:
    """Whether pip found no version at all for this Python, but for another one."""
    errors = [line.rstrip() for line in lines if line.startswith("ERROR: ")][-3:]
    if (len(errors) < 3 or "versions that require a different python version:" not in errors[0]
            or not errors[1].endswith("(from versions: none)")):
        return False
    wants = errors[2].rpartition(" for ")[2]
    pin = re.search(r"==([\w.]+)$", wants)
    return not re.search(r"[<>=~!]", wants) or pin is not None and f" {pin[1]} Requires-Python" in errors[0]


# "No Rust toolchain is required", "You don't need Rust", "If you want to use PostgreSQL, ..."
_NEEDS_NO = re.compile(
    r"(?:\b(?:no|zero)|(?:n['\u2019]t|\bnot|\bnever) (?:\w+ )?(?:need|require)"
    r"|\bif you (?:want to )?use|(?:^|\. )to use)"
    r" (?:[\w+-]+ )?[*`\[]*$", re.IGNORECASE)
# "PostgreSQL isn't needed", "PostgreSQL is optional", "PostgreSQL (optional)"
_NOT_NEEDED = re.compile(r"[*`]*(?: (?:is|are))?(?: not\b|n['\u2019]t\b| \(?optional\b)", re.IGNORECASE)


def _named_as_needed(output: str, readme: str) -> bool:
    """Whether a build stops for want of a program that the README's own text,
    not its code, says is needed: "Requires: Python 3.9+, R 4.0+"."""
    # Python says the same of a file that setup.py reads, unless it was starting a program.
    starts = "_execute_child" in output
    lacks = {m["run"] or m["sh"] for m in _BUILD_LACKS.finditer(output)
             if m["sh"] or starts or not _line(output, m.start()).lstrip().startswith("FileNotFoundError")}
    text = _FENCED.sub("", readme)
    # "It also needs the PortAudio library", and portaudio.h isn't there. Python.h isn't Python.
    libraries = {part.lower() for found in _NO_HEADER.findall(output) for header in found
                 for part in re.split(r"[/.]", header)[:-1] if len(part) > 3} - {"python"}
    libraries |= {name.lower() for name in _NO_LIBRARY.findall(output)}
    libraries |= {(a or b).lower() for a, b in _NOT_LOADED.findall(output)}
    libraries |= {name.lower().removeprefix("lib") for found in (_LACKS_LIBRARY, _LACKS_TWO)
                  for names in found.findall(output) for name in names
                  if name and not re.match(r"(?i)python|pybind|threads$", name)}
    lacks |= {*_NOT_RUN.findall(output)}
    asked = {name for says, names in _ASKS_FOR_PROGRAM if says.search(output) for name in names}
    if not lacks and not libraries and not asked:
        return False
    # R is a program, "r" is not; GDAL is gdal.
    forms = {form for name in lacks for form in (name, name.upper(), name.title())}
    names = [re.compile(rf"(?<![\w.+-]){re.escape(form)}(?![\w+-])")
             for form in (forms | {"CMake"} if "cmake" in lacks else forms)]
    # Not "- PostgreSQL: `psycopg2`": that is the package for it.
    names += [re.compile(rf"(?<![\w.+-]){re.escape(name)}(?![\w+-])(?!\**:\** *`[a-z][a-z\d_-]+`\s*$)")
              for name in sorted(asked)]
    # G2C is the end of NCEPLIBS-g2c.
    names += [re.compile(rf"(?<!\w)(?:lib)?{re.escape(name)}(?:-dev|-devel)?(?![\w-])", re.IGNORECASE)
              for name in sorted(libraries)[:20]]
    listed = False  # below "Requirements", or "It uses:"
    for line in text.split("\n"):
        needs = _NEEDS_WORD.search(line) is not None
        if line.startswith("#"):
            listed = needs
        elif needs or listed:
            listed = listed or line.rstrip().endswith(":")
            if any(_NEEDS_NO.search(line[max(m.start() - 80, 0):m.start()]) is None
                   and _NOT_NEEDED.match(line, m.end()) is None
                   for name in names for m in name.finditer(line)):
                return True
    return False


# Programs whose names say something else in most sentences.
_ALSO_WORDS = {"code", "convert", "dot", "expect", "file", "find", "go", "helm", "just", "make", "module",
               "node", "open", "parallel", "play", "screen", "script", "sort", "task", "time", "timeout",
               "tree", "watch"}


_COMPARES = re.compile(r"(?i)\b(?:(?:un)?like|than|as|alternatives? to|replac\w+(?: for)?|instead of|vs\.?"
                       r"|(?:built|based) (?:on|with)(?: top of)?|powered by|comes with|installs"
                       r"|\w+n['\u2019]t need|inspired by|similar to|without|no need (?:for|of)|no|not)"
                       r" [*`\[]*$")


def names_program(name: str, readme: str) -> bool:
    """Whether the README's text, and not only its code, speaks of a program,
    and not only to compare: "faster than `rg`"."""
    word = "postgres(?:ql)?" if name == "PostgreSQL" else re.escape(name)
    start = r"(?<=[*`\[])" if name in _ALSO_WORDS else r"(?<![\w-])"
    text = _FENCED.sub("", readme)
    return any(_COMPARES.search(text[max(0, m.start() - 40):m.start()]) is None
               for m in re.finditer(rf"{start}{word}(?![\w-])", text, re.IGNORECASE))


# A tool may offer other commands inside a project that it has set up.
_IN_WORKSPACE = re.compile(
    r"\b(?:from|in|inside|within) (?:the|your|an?) (?:[\w-]+ )?(?:workspace|project)"
    r"(?: root| folder| directory)?\b",
    re.IGNORECASE)


# "`click` is required to use the foo CLI. Please install it with `pip install click`"
_ASKS_FOR = re.compile(
    r"^(?:ImportError|ModuleNotFoundError|RuntimeError): [^\n]*"
    r"\binstall (?:it|them|this) (?:with|via|using|by running):? [`'\"]*"
    r"pip3? install (?:-\S+ )*[`'\"]*(?P<name>\w[\w.-]*(?<![.-]))(?:\[(?P<extra>[\w-]+)\])?"
    # What a dependency of the package's says, since it has left another one out.
    r"|^ImportError: [^\n]*\brequires that the Python '(?P<library>\w[\w.-]*)' library is installed\b",
    re.MULTILINE | re.IGNORECASE)


def _asks_for_unnamed(text: str, readme: str) -> bool:
    """Whether a program says which package or extra it lacks, and the README
    never names that."""
    m = _ASKS_FOR.search(text)
    if m is None:
        return False
    name = re.sub(r"[-_.]+", "[-_.]", m["extra"] or m["name"] or m["library"])
    return re.search(rf"(?<![\w-]){name}(?![\w-])", readme, re.IGNORECASE) is None


# "Error: Streamlit is not installed. Install it with: pip install "demo[dashboard]"", in the last lines.
_TELLS_TO_INSTALL = re.compile(
    r"(?<![\w.-])(?P<what>[\w.-]{1,60})['\"`]? (?:is|are) (?:not installed|required)\b"
    r"(?:(?!\b(?:or|if|unless|but|else)\b)[^\n]){0,120}?"
    r"(?<![\w-])(?:(?:pip3?|pipx) install|uv add) (?:-\S+ ){0,5}['\"`]*"
    r"(?P<name>[A-Za-z][\w.-]*(?<![.-]))(?:\[(?P<extra>[\w-]+)\])?(?![\w/=<>~-])",
    re.IGNORECASE | re.MULTILINE)
_ALL_EXTRAS = re.compile(r"\[(?:[\w -]+,)*[ ]?(?:all|full|complete)[],]")
# "ImportError: Please install demo-parts from conda-forge to enable support for ..."
_PLEASE_INSTALL = re.compile(
    r"^(?:ImportError|ModuleNotFoundError): Please install [`'\"]?(?P<name>[a-z][\w.]*-[\w.-]*\w)[`'\"]?"
    r"(?=[\s.,]|$)",
    re.MULTILINE)


# "Set `DEMO_API_KEY`", "see the optional dependencies"
_WITH_SETTINGS = re.compile(
    r"(?<![A-Za-z0-9_])[A-Z][A-Z0-9]+_[A-Z0-9_]*[A-Z0-9](?![A-Za-z0-9_])|\.env\b"
    r"|(?i:\bapi[ -]?keys?\b|\boptional (?:dependenc|extra|package|feature)|\bextras\b"
    r"|^ *(?:```|~~~) *(?:toml|ya?ml|ini|env)\b)", re.MULTILINE)
_ONLY_A_TIP = re.compile(r"\W{0,20}(?:tip|hint|note)\b", re.IGNORECASE)


def _tells_to_install(text: str, readme: str, own: Collection[str]) -> bool:
    """Whether the last thing that a program says is which package or extra to install, and the README
    never names it. Not its own package: that is there."""
    if _WITH_SETTINGS.search(readme) or _wants_other_system(readme):
        return False  # it may only fall back on this
    last = "\n".join(line for line in [line for line in text.split("\n") if line.strip()][-2:]
                     if not _ONLY_A_TIP.match(line))
    m = _TELLS_TO_INSTALL.search(last) or _PLEASE_INSTALL.search(text)
    if m is None or _INSTALL_PAGE.search(readme):
        return False
    found = m.groupdict()
    if found.get("extra"):
        if _ALL_EXTRAS.search(readme):
            return False
    elif _plain(m["name"]) in {"install", *map(_plain, own)}:
        return False
    what = re.sub(r"\W|_", "", found.get("what") or "").lower()
    if what and not found.get("extra") and what[:4] not in re.sub(r"\W|_", "", m["name"]).lower():
        return False  # "CUDA is required. For the CPU: pip install demo-cpu"
    # "OpenCV is required: pip install opencv-python"
    names = [re.sub(r"[-_.]+", "[-_.]?", n) for n in (found.get("extra") or m["name"], found.get("what"))
             if n and n.strip("-_.")]
    return not any(re.search(rf"(?<![\w-]){n}(?![\w-])", readme, re.IGNORECASE) for n in names)


# Python's own words for a text that is no date or number.
_NO_VALUE = re.compile(
    r"^ValueError: (?:Invalid isoformat string: |invalid literal for int\(\) with base \d+: "
    r"|could not convert string to float: |time data )(?P<q>['\"])(?P<value>[^'\"\n]+)(?P=q)", re.MULTILINE)


_OTHER_ERROR = re.compile(r"^(?!ValueError\b)[\w.]*(?:Error|Exception|Exit)\b", re.MULTILINE)


def _not_a_value(text: str, near: str, command: str, own: Collection[str]) -> bool:
    """Whether the project's installed program stops at a word of the command itself: `demo 1473305798`,
    for a program that only reads other dates. Not one that the shell or the reader fills in."""
    m = _NO_VALUE.search(text)
    words = [w.text for c in commands_in(command) for w in c.words[1:]]
    files = [file for file, _ in _frames_in(near)]
    return (m is not None and not _OTHER_ERROR.search(near)  # a `KeyError`: it was looked for first
            and m["value"] in {w.rpartition("=")[2] if w.startswith("-") else w for w in words}
            and re.fullmatch(r"(?=.*\d)[\d.:/+-]+", m["value"]) is not None  # not a name, nor "2025-MM-DD"
            and _FILLS_IN.search(command) is None
            and any((at := _PACKAGES_FOLDER.match(f)) and _INSTALLED.search(f) and _plain(at[1]) in map(
                _plain, own) for f in files))


_TELLS_TO_GET = re.compile(
    r"(?i)\bclon(?:e|ing)\b|\brepositor|\bdownload|\bunpack|\bparent\b|\.\./|\bcheck(?:ed|ing)? ?out\b"
    r"|\b(?:beside|next to|sibling|alongside)\b|\bsame (?:folder|directory)\b|\bside by side\b")


def _told_to_get(name: str, readme: str) -> bool:
    """Whether the README may have its reader get that project, by what it says where it names it."""
    lines = readme.split("\n")
    return any(name in line and _TELLS_TO_GET.search("\n".join(lines[max(0, n - 4):n + 1]))
               for n, line in enumerate(lines))


# uv's, of a path outside the project's own folder.
_NOT_BESIDE = re.compile(r"^\W*(?:(?:cause|Caused by): )?Distribution not found at: file:///home/[^/\n]+/([\w.-]+)$",
                         re.MULTILINE)


# What only the code can be wrong about. Not "string indices must be integers": a server's answer.
_NOT_THAT_TYPE = re.compile(r"^TypeError: (?:Unknown option '|expected (?:bytes, str|str, bytes) found)",
                            re.MULTILINE)


def _breaks_in_library(text: str, output: list[str], own: Collection[str]) -> bool:
    """Whether the project's installed program hands another package something of a type that it doesn't
    take (any more). Not nothing at all, which may be a setting that isn't there."""
    frames = [(file, m[1]) for file, _ in _frames_in("\n".join(output[-200:]))
              if (m := _PACKAGES_FOLDER.match(file))]
    names = {*map(_plain, own)}
    return (bool(frames) and _NOT_THAT_TYPE.search(text) is not None
            and all(_INSTALLED.search(file) for file, _ in frames[-2:])
            and any(_plain(name) in names or any(f"/pipx/venvs/{o}/" in file for o in names)
                    for file, name in frames)
            and _plain(frames[-1][1]) not in names)


_EDITABLE = re.compile(r"\binstall\b[^\n]{0,100}\s(?:-e|--editable)\s")  # its folders are found then, mostly


def _imports_own_folder(text: str, near: str, readme: str) -> bool:
    """Whether `examples/more.py` has `from examples.basic import x`: Python looks in the script's folder
    and where packages are, not beside the folder, wherever the command runs."""
    m, files = _MODULE.search(text), _FRAME.findall(near)
    return (m is not None and "." not in m[1] and len(files) == 1 and not _INSTALLED.search(files[0])
            and files[0].startswith("/") and files[0].split("/")[-2] == m[1]
            and re.search(r"(?i)\bpython[ -]?path\b|\bsys\.path\b", readme) is None)


_FROM_SOURCE = re.compile(
    r"\binstall (?:-\S+ ){0,20}(?:-e|--editable|[\"']?\.)|\b(?:uv sync|(?:poetry|pdm) install)\b")


def _names_option(option: str, readme: str) -> bool:
    """Whether the README has an option that a command lacks, or DEMO_API_KEY
    for its --api-key."""
    if re.search(rf"(?<![\w-]){re.escape(option)}(?![\w-])", readme):
        return True
    words = "[-_ ]?".join(map(re.escape, option.strip("-").split("-")))
    return (re.search(r"key|token|secret|passw|user|account", option) is not None
            and re.search(rf"(?<![^\W_]){words}(?![^\W_])", readme, re.IGNORECASE) is not None)


def _is_empty(module: str, frames: list[str], readme: str, own: Collection[str]) -> bool:
    """Whether the command that a package from PyPI installed doesn't find
    the package's own code: it was published without it."""
    return (len(frames) == 1 and re.search(r"/bin/[\w.-]+$", frames[0]) is not None and "." not in module
            and module.replace("_", "-").lower() in own
            and any(pip_installs(name, readme) for name in own)
            and _FROM_SOURCE.search(readme) is None)


def _provided(module: str, readme: str, own: Collection[str], command: str = "") -> bool:
    """Whether the README or the repo itself brings a missing module, so that
    it's unclear why it isn't there."""
    top, _, below = module.partition(".")
    if top.replace("_", "-").lower() in own:
        return True
    if re.search(r"_pb2(?:_grpc)?$", top) and re.search(r"\bprotoc\b|\bgrpc_tools\b", readme):
        return True  # what another step makes from a .proto file
    if re.search(rf"(?<![\w/-])(?<!─ ){re.escape(top)}\.py\b", readme) or f"/{top}.py" in command:
        return True  # a file, which may be the reader's or only in the repo
    names = {top, top.replace("_", "-"), PACKAGE_OF.get(top, top)}
    if below and top not in _NAMESPACES and not _COMPILED.match(below.split(".")[0]):
        # The package has no such module (any more), however it's installed,
        # unless that is a package of its own (ruamel.yaml).
        own_name = ".".join([top, below.split(".")[0]])
        names = {own_name, own_name.replace(".", "-").replace("_", "-")}
    # "Install FastAPI, Uvicorn or any other framework separately."
    named = re.compile(rf"(?<![\w-])(?:{'|'.join(map(re.escape, names))})(?![\w-])", re.IGNORECASE)
    # `pip install demo[web]` doesn't say that it brings a module called `web`.
    plain = _OWN_EXTRAS.sub(lambda e: e[1] if _plain(e[1] or "") in map(_plain, own) else e[0], readme)
    return (_INSTALL_PAGE.search(readme) is not None and _INSTALLS_SOME.search(readme) is None
            or any(installs(name, plain) for name in names)
            or any(map(named.search, _SEPARATELY.findall(_FENCED.sub("", readme)))))


# "The installation instructions are in [INSTALL.md](INSTALL.md)": a page of its own, in a README
# that installs nothing.
_INSTALL_PAGE = re.compile(r"\]\((?:\./)?(?:[\w.-]+/){0,5}install[\w-]*\."
                           r"(?:md|rst|txt|html)(?:#[^)\s]{0,200})?\)", re.IGNORECASE)
_INSTALLS_SOME = re.compile(
    r"\b(?:pip[\d.]*|pipx|pipenv|pdm|pixi|uv(?: pip| tool)?|poetry|\w{0,9}conda|\w{0,9}mamba)(?: env)?"
    r"(?: -\S+){0,5} (?:install|add|sync|run|create)\b|\b(?:uvx |(?:setup\.py|make) install\b)")
_SEPARATELY = re.compile(
    r"\binstall (?:[^.\n]|\.(?=\S)|\n(?=[ \t]*\S)){0,200}?\b(?:separately|yourself|manually)\b",
    re.IGNORECASE)


# What a README calls a tool that it links to.
_CONDAS = r"(?:(?:mini|ana)?conda|mamba|miniforge)\d?"
_LINKED_AS = {
    "uvx": "uv", "bunx": "bun", "conda": _CONDAS, "mamba": _CONDAS, "gh": "(?:gh|github cli)",
    "cargo": "(?:cargo|rust|rustup)", "rustc": "(?:rustc|rust|rustup)",
    "npm": "(?:npm|node)", "npx": "(?:npx|npm|node)"}


# A line with a language only opens one: "```python" inside "```markdown" ends nothing.
_FENCED = re.compile(r"^[ \t]*(`{3,}+(?![^\n]*`)|~{3,}).*?(?:^[ \t]*\1[`~]*[ \t\r]*$|\Z)",
                     re.MULTILINE | re.DOTALL)
_YOU_NEED = (r"\b(?:you(?:'ll| will)?(?: also)? need(?: to have|(?! to\b))|you must have"
             r"|(?:make sure|assuming)(?: that)? you have"
             r"|(?:this|the|it|building|\w+ project)[ *`]+(?:also )?requires"
             r"|if you (?:used?|installed|have(?=[ *`]+[\w-]+[ *`]+installed\b)))")


_PIP_TOO = re.compile(r"(?<![\w-])(?<!uv )pip3?(?![\w-])", re.IGNORECASE)
# "Don't use pip or conda", "much faster than pip or poetry"
_NOT_PIP = re.compile(r"\b(?:not|never|than|instead of|unlike|without|no)\b[^.\n]{0,60}?\bpip\b"
                      r"|n['\u2019]t\b[^.\n]{0,60}?\bpip\b", re.IGNORECASE)


def pip_does_it_too(line: str, lead_in: str) -> bool:
    """Whether the README says right at a command that pip does the same:
    "Install this via pip or pipx", `uv add x  # or: pip install x`."""
    beside = re.search(r"\s#+\s*(.+)", line)
    if beside and re.match(r"or\b", beside[1], re.IGNORECASE) and _PIP_TOO.search(beside[1]):
        return True
    sentence = re.split(r"[.!?]\s+|\n", lead_in.strip())[-1]
    return (re.search(r"\bor\b", sentence) is not None and _PIP_TOO.search(sentence) is not None
            and _NOT_PIP.search(sentence) is None)


def _pip_install_of(name: str) -> re.Pattern[str]:
    # It may be the name of a folder, which can have any character: `demo(1`.
    package = "[-_.]".join(map(re.escape, re.split(r"[-_.]+", name)))
    return re.compile(
        rf"(?<!uv )\bpip3? install(?:[ ]+[^\s`]+){{0,20}}?[ ]+[\"']?{package}(?![\w-]|\.\w)", re.IGNORECASE)


def pip_installs(name: str, readme: str) -> bool:
    """Whether the README shows a `pip install` of this package, anywhere."""
    return _pip_install_of(name).search(readme) is not None


_PIP_BY_PATH = re.compile(
    r"^[ \t]*+(?:\$ )?(?:[^#\n]*&& *)?(\S{1,300})/bin/(?:python[\d.]* -m )?pip[\d.]* install "
    r"(?:-U |--upgrade )?[\"']?([\w.-]+)", re.MULTILINE)


# `./.venv` is `.venv`, and `~/.demo` is `$HOME/.demo`.
_HERE_OR_HOME = re.compile(r"[\"']?(?:\./|~/|\$\{?(?:HOME|PWD)\}?/|\$\(pwd\)/)?")
_SAYS_WHERE = re.compile(r"(?i:activat|\bdirenv\b|\buv run\b|\binterpreter\b"
                         r"|\b(?:on|in|to) (?:your|the) path\b(?! of\b))"
                         r"|\bPATH\b|\bln -s|\balias\b|/bin/?(?![\w/-])")
# Below the install, whatever it says of the environment may be how to get into it.
_OF_THE_VENV = re.compile(r"\bvenv\b|\bvirtual ?env|\benvironment\b(?! variable)", re.IGNORECASE)
_GETS_IT = re.compile(r"\b(?:download|get|grab|install|binar|executable|package)", re.IGNORECASE)


def not_activated(tool: str, readme: str, ran: str) -> bool:
    """Whether the README's only install of the package with this command
    is by the path of a virtual environment's own pip (`.venv/bin/pip install demo`), and it
    then never speaks of that environment again, or says where the command is."""
    paths = {_HERE_OR_HOME.sub("", m[1]) for m in _PIP_BY_PATH.finditer(ran) if _plain(m[2]) == _plain(tool)}
    if not paths or _SAYS_WHERE.search(readme):
        return False
    first = _PIP_BY_PATH.search(readme)
    below = "\n".join(line for line in readme[first.end() if first else 0:].split("\n")
                      if not re.search(r"/bin/(?:python|pip)|\\Scripts\\", line))
    rest = "\n".join(line for line in _PIP_BY_PATH.sub("", readme).split("\n") if "\\Scripts\\" not in line)
    # Not a badge of the releases, or a link to them in the menu.
    ways = "\n".join(line for line in _IMAGE.sub("", _BADGE_LINK.sub("", rest)).split("\n")
                     if "/releases" not in line or _GETS_IT.search(line))
    return not any(re.search(rf"{re.escape(path)}/bin/(?!python|pip)", rest) for path in paths) and not (
        _OF_THE_VENV.search(below) or pip_installs(tool, rest) or _tool_install_of(tool).search(rest)
        or comes_otherwise(tool, ways))


# "The CLI is a separate download", a link to the releases, a build.
_ANOTHER_WAY = (
    r"\b(?:separate|standalone|stand-alone|pre-?built|pre-?compiled) (?:[\w-]+ ){0,2}"
    r"(?:binar(?:y|ies)|executables?|downloads?|packages?|CLI|programs?)\b|/releases\b"
    r"|\b(?:cargo|go|make) (?:build|install)\b")


def comes_otherwise(tool: str, readme: str, ran: str = "") -> bool:
    """Whether a README may bring a command in another way than by the pip
    package of its name, which has none: another installer, package or extra, a
    download, a build, an alias. `ran`: its commands that worked, and didn't bring it."""
    name = re.sub(r"[-_.]+", "[-_.]", tool)
    by_pip = re.compile(
        rf"\b(?:pip3?|pipx|uv(?: pip| tool)?) (?:install|add)(?: -\S+){{0,5}} [\"']?{name}"
        r"(?:[=<>~!][\w.*,<>=!]*)?(?![\w\[/@-]|\.\w)", re.IGNORECASE)
    done = {line.strip() for line in ran.split("\n") if re.match(_PLAIN_PIP, line)}
    rest = "\n".join(by_pip.sub("", line) for line in readme.split("\n")
                     if line.strip().removeprefix("$ ") not in done)
    installer = "|".join(sorted(_INSTALLERS | {"apk", "dnf", "nix-env", "pacman", "snap", "yum"}))
    by_other = (rf"\b(?:{installer})(?: (?:-\S+|global|tool|pip)){{0,3}} (?:install|add|i|-S\w*)\s"
                rf"[^\n]{{0,200}}?(?<![a-z0-9]){name}(?![a-z0-9])")
    defined = (rf"\balias {name}=|\bfunction {name}\b|(?<![\w.-]){name} ?\(\) ?\{{"
               rf"|/bin/{name}(?![\w-])|\s-\w*o ?\S{{0,100}}{name}(?![\w.-])")
    return installs(tool, rest) or re.search(
        f"{_ANOTHER_WAY}|{by_other}|{defined}", rest, re.IGNORECASE) is not None


# What `.npmrc` and pip.conf say: "@demo:registry=https://npm.pkg.github.com", "extra-index-url = https://...".
_OTHER_INDEX = re.compile(
    r"(?:(?<![\w.-])(?P<scope>@[\w.-]+):registry|^[ \t]*(?:(?P<npm>registry)|(?:extra-)?index-url))"
    rf" ?= ?[\"']?{_PRIVATE}", re.MULTILINE)
_PYTORCH_INDEX = re.compile(r"^[ \t]*(?:extra-)?index-url ?= ?[\"']?https?://download\.pytorch\.org",
                            re.MULTILINE)
# "torch==2.1.0+cu121", which only PyTorch's index has.
_PYTORCHS = re.compile(r"No matching distribution found for [^\n]*\+(?:cu\d|cpu\b|rocm|xpu\b)")
_NPM_FINDS_NONE = re.compile(r"^npm (?:ERR!|error) code E404$", re.MULTILINE)


def _from_another_index(text: str, command: str, readme: str, ran: str) -> bool:
    """Whether npm or pip may not find a package because the README shows a setting for them, with the
    index that has it, that none of the commands which `ran` has made."""
    by_npm = _NPM_FINDS_NONE.search(text)
    if by_npm is None and _PIP_FINDS_NONE.search(text) is None:
        return False
    if by_npm is None and _PYTORCHS.search(text) and any(
            m[0] not in ran for m in _PYTORCH_INDEX.finditer(readme)):
        return True
    return any(m[0] not in ran and (f"{m['scope']}/" in f"{command}\n{text}" if m["scope"]
                                    else (m["npm"] is None) == (by_npm is None))
               for m in _OTHER_INDEX.finditer(readme))


_GETS_HEADERS = re.compile(r"\bapt(?:-get)? (?:-\S+ ){0,3}install [^\n;&|`]{0,300}-dev\b")
_ISNT = r"(?:\bnot|n['\u2019]t)"
_ON_PYPI = r"(?:on|to|from) (?:the )?(?:public )?PyPI\b"
# Not "the Docker image", nor "published on conda-forge".
_IT = r"(?:\b(?:it|this|(?:the|this) (?:package|project|library|tool|cli))|`[\w.-]+`)"
_UNPUBLISHED = re.compile(
    rf"{_ISNT} (?:(?:yet|been|currently) )*(?:(?:available|published|released) )?{_ON_PYPI}"
    r"|\bnot (?:yet )?published\b"
    rf"|{_IT} (?:is|has|was)(?: ?{_ISNT}) (?:(?:yet|been|currently) )*(?:published|released)"
    r"(?! (?:yet )?(?:on|to|for|as|in|with)\b)"
    r"|\bnot yet released\b|\bunreleased\b(?! [a-z])|\bcoming soon\b"
    r"|\bonce (?:it['\u2019]s |it is |the package is )?(?:published|released)\b"
    rf"|\b(?:once|when) (?:it['\u2019]s|it is|the package is) (?:available )?{_ON_PYPI}"
    rf"|\bwill be (?:published|released|available) {_ON_PYPI}"
    rf"|\bafter (?:the|its|our) (?:first|initial) (?:public |stable )?release(?: {_ON_PYPI})?"
    r"(?=\s*(?:[:.,(]|$))", re.IGNORECASE | re.MULTILINE)


# "Or `pip install` inside a venv": of what the line is about.
_PIP_IN_VENV = re.compile(
    r"^(?![^\n]*(?i:n't\b|\bnever\b|\bnot\b|\bcontribut|\bdevelop))[^\n]*?"
    r"\b[Oo]r (?:just |use |plain )?`?pip3? install`? (?:it )?(?:in|into|inside) (?:a|your) "
    r"(?:venv|virtual ?env(?:ironment)?)\b", re.MULTILINE)


# The copy of a new user. "-e ." and "[dev]" are how people work on it.
_PIP_FROM_HERE = re.compile(
    r"(?:^[ \t]*(?:\$ )?(?:cd (?!\.\.)\S+ && )?|`)(?:python3? -m )?pip3? install[ ]+\./?(?=[ \t]*(?:`|#|$))",
    re.MULTILINE)
_DONT = re.compile(r"(?:n['\u2019]t|\bnot|\bnever|\binstead of)\b[^\n]*$", re.IGNORECASE)
_FOR_THE_TEAM = re.compile(r"contribut|develop|hacking", re.IGNORECASE)


def pip_works(readme: str, own: Collection[str]) -> bool:
    """Whether the README shows how to install its own package with plain pip,
    and doesn't say in the line or right above the block that it isn't there yet."""
    def published(at: int) -> bool:
        return _UNPUBLISHED.search("\n".join([_line(readme, at), *_above(readme, at)])) is None

    def for_users(at: int) -> bool:
        title = re.findall(r"^#+ .*", readme[:at], re.MULTILINE)[-1:]
        return (_DONT.search(readme[readme.rfind("\n", 0, at) + 1:at]) is None
                and not any(map(_FOR_THE_TEAM.search, title)))
    return (any(published(m.start()) for says in (_PIP_IN_VENV, *map(_pip_install_of, own))
                for m in says.finditer(readme))
            or any(published(m.end()) and for_users(m.start()) for m in _PIP_FROM_HERE.finditer(readme)))


def _above(text: str, at: int) -> list[str]:
    """The last line of text before this place, past the start of its block."""
    lines = text[max(0, at - 400):at].split("\n")[:-1]
    return [ln for ln in lines if ln.strip() and not ln.startswith("```")][-1:]


_LINK_LABEL = re.compile(r"^ {0,3}\[([^\]\n]{1,100})\]: *<?http", re.MULTILINE | re.IGNORECASE)


def left_to_reader(tool: str, readme: str) -> bool:
    """Whether the README lets a new user know that they need a tool, or that
    they don't: it links to it ("Prerequisites: [Poetry](...)"), says it ("You
    need CMake 3.22 or newer", "If you used pipx to install Poetry"), what to
    do without it ("No uv? Use pip"), or conda is one way to install and pip
    another. A list of what is needed tells, too, and so does "into an existing
    conda environment"."""
    name = _LINKED_AS.get(tool) or re.escape(tool)
    if tool in CONDAS and re.search(r"\bpip3? install\b", readme):
        return True
    text = _FENCED.sub("", readme)
    if tool in CONDAS and _HAS_CONDA.search(text) or _listed(name, tool in _ALSO_WORDS, text):
        return True
    # Not a badge, which is a picture that may link to it: "[![uv](https://...)](https://...)".
    link = (rf"(?<!!)\[(?:(?!!\[)[^\]\n]){{0,200}}(?<![\w-]){name}(?![\w-])[^\]\n]{{0,200}}\]\(http"
            rf"|^ {{0,3}}\[`?{name}`?\]: *<?http")
    plain = r"(?<=[*`])" if tool in ("just", "task") else ""  # "You need just one command"
    said = (rf"{_YOU_NEED}[ *`]+(?:(?!uv pip|(?:pip3?|not?|neither|without)\b)[\w-]+[ *`]+){{0,2}}"
            # "You need [Git](https://git-scm.com) and conda"
            rf"(?:\[[^\]\n]{{1,40}}\]\([^)\s]{{1,300}}\) and [*`]*)?{plain}{name}(?![\w-])"
            rf"|(?:^|[，,。；;：:、\s])[请請]?(?:先装|先裝|先安装|先安裝)[ *`]*{plain}{name}(?![\w-])"
            rf"|(?<!不)(?:需要|必须|必須)(?:先)?(?:已)?(?:安装|安裝)?(?:的)?[ *`]*{plain}{name}(?![\w-])"
            rf"|(?<![\w-]){name}[*`]* ?(?:が必要|をインストール)"
            rf"|<img [^>\n]{{0,300}}\balt=[\"']install {name}[\"']|!\[install {name}\]"
            rf"|\binstalling [*`]*{name}[*`]*[^\w\n]{{1,3}}\w*\]\(http"
            rf"|\binstall [*`]*{name}[*`]*(?::| from| at)? *<?https?://")
    built = rf"\b(?:built|compiled) with[ *`]+{name}[*`]* \(?[>=]*\s?\d"
    if _told_to_install(name, plain, text):
        return True
    # "No `uv`? Use pip", "omit `uv run` from the commands below", "`uv: command not found`"
    lacks = (rf"\b(?:no[ *`]+{name}[*`]*\?"
             rf"|(?:do not|don['\u2019]t) have[ *`]+{name}[*`]*(?: installed| yet)?[?,:]"
             rf"|(?:omit|drop|skip|leave out|remove)(?: the)? `{name}(?: run)?`)"
             rf"|`{name}x?: command not found")
    return (re.search(f"{link}|{built}|{lacks}", readme, re.IGNORECASE | re.MULTILINE) is not None
            or re.search(said, text, re.IGNORECASE) is not None)


_NOT_SO = re.compile(r"n['\u2019]t\b|\b(?:not?|nor|never|without|unlike|than|instead of)\b", re.IGNORECASE)
# "To work on demo, first install uv.", "On Windows, first install uv."
_FOR_SOME = re.compile(r"contribut|develop|\bhack|\b(?:work on|maintainers?|CI|Windows|macOS)\b",
                       re.IGNORECASE)
# "For the docs, make sure uv is installed.", "uv is needed to run the benchmarks.", "For GPU support, uv is
# required."
_FOR_MORE = re.compile(
    r"\b(?:for (?:(?:runn|build)ing )?|to (?:run|build) )(?:the |our |your )?(?:unit |integration )?"
    r"(?:docs|documentation|tests?|testing|benchmark(?:s|ing)?)\b|\bmac\b"
    r"|^\W*(?:optional(?:ly)?\b|if you want (?!to )|for (?:[\w-]+ ){1,3}support\b)", re.IGNORECASE)
# What may stand between "requires" and a tool ("Python 3.12 and"), and after the tool.
_NEEDED_TOO = r"(?:(?!(?:no|not|only)\b)(?:[\w.+>=<~*`-]+,? ){1,5}(?:and|or|&|\+) [*`]*)?"
_SINCE = r"(?: (?:version )?[>=~^]*(?: ?v?\d[\w.]*\+?)(?: or (?:later|newer|higher|above))?)?"
_SENTENCE_END = re.compile(r"[.!?:;]\s|\n[ \t]*\n|\n(?=[ \t]*[-*+#>|])")


_NOT_FOR_ALL = r"(?:n['\u2019]t\b|\b(?:not?|without|optional\w*)\b|contribut|develop)"
# "- **Requirements (Linux)**: Ubuntu 24.04 or later, ffmpeg", but not one for Windows.
_NEEDS_LINE = re.compile(
    rf"^([ \t>*_-]*(?:requirements?|prerequisites?)[*_]*)(?: \([^()\n]*\b(?:Linux|Ubuntu)\b[^()\n]*\)[*_]*)?:"
    rf"(?![^\n]*{_NOT_FOR_ALL})[^\n]*", re.IGNORECASE | re.MULTILINE)
_INLINE_LINK = re.compile(r"\[([^\[\]\n]{1,200})\]\([^()\s]{1,500}\)")
# "tmux 3.3a or later", "ffmpeg (>= 6)", "jq (see [Setup](...))"
_ITS_VERSION = re.compile(
    r"(?<=[\w`*])(?: \((?:[v>=\u2265~ ]{0,40}\d|see\b)[^()\n]{0,200}\)"
    r"| [v>=\u2265~ ]{0,40}\d[\w.+]*(?: or (?:later|newer|higher|above))?(?=[,.]?(?:\s|$)))", re.IGNORECASE)


def _plain_needs(m: re.Match[str]) -> str:
    """A line of what is needed, with the names alone: no links, no versions."""
    return f"{m[1]}:{_ITS_VERSION.sub('', _INLINE_LINK.sub(lambda link: link[1], m[0].partition(':')[2]))}"


def _told_to_install(name: str, plain: str, text: str) -> bool:
    """Whether the text tells its users to get a tool: "The easiest way is to use
    [`uv tool`][uvtool]", with "[uvtool]: https://..." below, or "The best way is to just
    install `uv` and run:". Or to have it: "Requires uv 0.5 or later", "Make sure uv is
    installed", "uv is required", "Prerequisites: [git](https://...), tmux 3.3 or later"."""
    kept: list[str] = []  # what isn't for people who work on the project
    team, first = 0, True
    for line in text.split("\n"):
        if m := re.match(r"(#+) (.*)", line):
            if not team or len(m[1]) <= team:
                title = "" if first and m[1] == "#" else m[2]
                team = len(m[1]) if _FOR_THE_TEAM.search(title) else 0
            first = False
        if not team:
            kept.append(line)
    text = _NEEDS_LINE.sub(_plain_needs, "\n".join(kept))
    labels = {label.lower() for label in _LINK_LABEL.findall(text)}
    tells = re.compile(
        rf"\b(?:just|simply|first|please|you must|(?:need|have) to) install [*`]*{plain}{name}[*`]*"
        rf"(?=[.,:]?(?:\s+(?:and|then|first)\b|\s*$))"
        # "Prerequisites: git, uv", "Requires conda or mamba"
        r"|^[ \t>*_-]*(?:(?:requires|needs|you(?:'ll)? need)\b|(?:require(?:s|ments?)|prerequisites?)[*_]*:)"
        rf"(?![^\n]*{_NOT_FOR_ALL})"
        rf"(?:[^\n.:;()]|\.(?=\d)){{0,60}}?(?<![\w-]){plain}{name}(?![\w-])[*`]*(?: [\d.+>=]+)?"
        rf"(?=\.?[ \t]*$|\. |,(?! which\b)| and\b| or\b)"
        rf"|(?:\b(?:to use|need) \[[*`]*|(?<!!)\[install [*`]*){plain}{name}(?![\w-])[^\]\n]{{0,200}}"
        rf"\]\[(?P<label>[^\]\n]{{1,100}})\]"
        rf"|(?P<have>\binstall [*`]*{plain}{name}[*`]* (?:first\b|if you (?:don|haven)['\u2019]t\b)"
        rf"|(?:(?:^|(?<=[.!?] ))[*_]*|\bproject |\b(?:it|this|which) (?:also )?)(?:requires|needs) [*`]*"
        rf"{_NEEDED_TOO}{plain}{name}[*`]*{_SINCE}(?=[*`]*(?:[.,;)]|\s*$|\s+(?:and|or|to|installed)\b))"
        rf"|\b(?:make sure|be sure|ensure|assum(?:es|ing))(?: that)? "
        rf"(?:(?:you(?:['\u2019]ve| have) )?installed [*`]*{plain}{name}(?![\w-])"
        rf"|(?:you have )?{_NEEDED_TOO}[*`]*{plain}{name}[*`]*{_SINCE} (?:is |are )?installed\b"
        rf"(?! (?:by|with|via|using|along)\b))"
        rf"|(?<!if )(?<!when )(?<![\w`*-])[*`]*{plain}{name}[*`]*{_SINCE} "
        rf"(?:is (?:also )?(?:required|needed)|(?:must|needs to|has to) be installed)\b)",
        re.IGNORECASE | re.MULTILINE)
    for m in tells.finditer(text):
        item = re.match(r"[ \t]*[-*+>|]", m[0])  # which ends what the line above says
        start = m.start() + (item.end() if item else 0)
        said = _SENTENCE_END.split(text[max(0, m.start() - 300):start])[-1]
        # "You need no pip, just install uv."
        clause = said if m["label"] else said.rpartition(",")[2]
        if m["have"]:  # "uv is required only for development"
            clause, said = said, said + _SENTENCE_END.split(text[m.end():m.end() + 200])[0]
            # "The installer will make sure uv is installed."
            if _FOR_MORE.search(said) or re.search(r"\bwill (?:also )?$", clause):
                continue
        if not (_NOT_SO.search(clause) or _FOR_SOME.search(said)) and (
                m["label"] is None or m["label"].lower() in labels):
            return True
    return False


@lru_cache(maxsize=32)  # asked for each block
def told_to_have(tool: str, readme: str) -> bool:
    """left_to_reader(), for any program but Python's own: one that has a common word for its
    name counts only if the README's text marks it as code or links it, and so does one that few
    READMEs name ("You need a server"), unless it is written just as the command. A link counts
    only if its text is the name alone, an image only as a badge that leads to the tool's own
    page, and nothing does that only compares, or says what the project is built on."""
    if _WITH_PYTHON.fullmatch(tool):
        return False
    name = _LINKED_AS.get(tool) or re.escape(tool)
    alone = re.compile(rf"[*`]*{name}[*`]*", re.IGNORECASE)
    page = re.compile(rf"https?://[^\s)]*/{name}/?", re.IGNORECASE)
    text = _BADGE_LINK.sub(lambda m: f"[{m[1]}]({m[2]})" if alone.fullmatch(m[1]) and page.fullmatch(m[2])
                           else "", readme)
    text = _LINK_TEXT.sub(lambda m: m[0] if alone.fullmatch(m[1]) else f"{m[0]}#", _IMAGE.sub("", text))

    def tells(m: re.Match[str]) -> bool:
        above = text[max(0, m.start() - 40):m.start()]
        # "No uv? Use pip"
        return (_COMPARES.search(above) is None or re.match(r"[*`]*\?", text[m.end():m.end() + 9]) is not None
                ) and (tool in COMMON_TOOLS or above.endswith(("`", "*", "["))
                       or m[0] == tool.lower() and (_ARTICLE.search(above) is None
                                                    or _A_PROGRAM.match(text, m.end()) is not None))
    text = re.sub(rf"(?<![\w-]){name}(?![\w-])", lambda m: m[0] if tells(m) else "#", text,
                  flags=re.IGNORECASE)
    return left_to_reader(tool, text) and (tool not in _ALSO_WORDS or names_program(tool, text))


# "You need a server", but not "the demo CLI".
_ARTICLE = re.compile(r"\b(?:an?|the|your|any|some)(?: [\w-]+)? $", re.IGNORECASE)
_A_PROGRAM = re.compile(r" (?:cli|command|tool|binary|executable)\b", re.IGNORECASE)


_WITH_PYTHON = re.compile(r"(?:python|pip|pydoc|idle)[\d.]*|2to3")
_BADGE_LINK = re.compile(r"\[!\[([^\]\n]{0,99})\]\([^)\n]{0,500}\)\]\(([^)\s]{0,500})\)")
_IMAGE = re.compile(r"!\[[^\]\n]{0,300}\](?:\([^)\n]{0,500}\)|\[[^\]\n]{0,99}\])?|<img\b[^>\n]{0,500}>",
                    re.IGNORECASE)
_LINK_TEXT = re.compile(r"\[([^\[\]\n]{0,200})\][(\[]")


# "It can be installed into an existing conda environment"
_HAS_CONDA = re.compile(r"\b(?:existing|current|activated) (?:conda|mamba) env", re.IGNORECASE)
_NEEDS_TITLE = re.compile(
    r"\b(?:requirements?|prerequisites?|what you(?:'ll)? need)\b|前提|必要な|环境要求|系统要求|環境要求"
    r"|\b(?:requisitos|pré-requisitos|prérequis|voraussetzungen|требования)\b", re.IGNORECASE)


# "**Install**" on a line of its own, which ends a list as a heading does.
_STEPS_TITLE = re.compile(
    r"[ \t]*(?:\*\*|__)(?=[^\n]*\b(?:install\w*|set ?up|usage|quick ?start|getting started)\b)"
    r"[^*_\n]+(?:\*\*|__):?[ \t]*$", re.IGNORECASE)


# "**Prerequisites**" on a line of its own, right above a list or a table.
_NEEDS_LABEL = re.compile(
    rf"[ \t]*(?:\*\*|__)(?!No\b)(?=[^\n]*(?:{_NEEDS_TITLE.pattern}))[^*_\n]+(?:\*\*|__):?[ \t]*$",
    re.IGNORECASE)
# The same as "Requirements:", with nothing behind it.
_NEEDS_ABOVE = re.compile(
    r"[ \t]*[*_]*(?:(?:system )?requirements|prerequisites|requires|dependencies|what you(?:'ll)? need)"
    r"(?::[*_]*|[*_]+:)[ \t]*$", re.IGNORECASE)
# Titles that are also about other things: only a list below them counts, by its first words.
_MAYBE_NEEDS_TITLE = re.compile(r"[\W\d]*(?:dependencies|before (?:you )?(?:start|begin)(?:ning|ing)?)\W*",
                                re.IGNORECASE)
_FIRST_WORDS = re.compile(r"[ \t]*[-*+][ \t]+(?:install )?[*`]*[\w.+-]+", re.IGNORECASE)
_IN_A_LIST = re.compile(r"[ \t]*(?:$|[-*+][ \t]|\d+[.)][ \t]|\|)|[ \t]{2}")


def _what_is_needed(text: str) -> Iterator[str]:
    """The lines below a README's headings such as "Requirements", but for
    what only people who work on the project need."""
    titles: list[tuple[int, str]] = []  # the headings that a line is under
    first, listed = True, False
    for line in text.split("\n"):
        if _NEEDS_ABOVE.match(line) or _NEEDS_LABEL.match(line):
            listed = not any(_FOR_THE_TEAM.search(title) for _, title in titles)
            continue
        listed = listed and _IN_A_LIST.match(line) is not None
        if listed and not _FOR_THE_TEAM.search(line):
            yield line
            continue
        if m := re.match(r"(#+) (.*)", line):
            # The first one is the project's name: "# requirements-tidy".
            title = "" if first and m[1] == "#" else m[2]
            titles = [t for t in titles if t[0] < len(m[1])] + [(len(m[1]), title)]
            first = False
        elif titles and _STEPS_TITLE.match(line) and not _NEEDS_TITLE.search(line):
            titles[-1] = (titles[-1][0], "")
        elif titles and _NEEDS_TITLE.search(titles[-1][1]) and not (
                any(_FOR_THE_TEAM.search(title) for _, title in titles) or _FOR_THE_TEAM.search(line)):
            yield line
        elif titles and _MAYBE_NEEDS_TITLE.fullmatch(titles[-1][1]) and (item := _FIRST_WORDS.match(line)):
            if not any(_FOR_THE_TEAM.search(said) for said in (line, *(title for _, title in titles))):
                yield item[0]


# An item of a list or table up to where it explains itself: "`uv` (or pip)", "**uv**: runs it".
_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d+[.)]|\|)[ \t]+((?:[^\n.:;(|\u2014\u2013]|[.:](?=\S)){1,120})")
_NEED = re.compile(r"\b(?:needs?|requires?)\b((?:[^\n.:;(|\u2014\u2013]|[.:](?=\S)){1,80})", re.IGNORECASE)
# "Run it with uv", "Works with uv", "Install the package with uv", but not "Install uv".
_STEP = re.compile(r"[*_`]*(?:(?:runs?|works?)\b|install\w*\b[^\n]*\b(?:with|via|using|through|by)\b)",
                   re.IGNORECASE)


def _listed(name: str, backticks: bool, text: str) -> bool:
    """Whether a README's text (without its code blocks) names a tool in its
    list of what is needed: "## Requirements", then "- `uv` (package manager)" or
    "Python 3.12 and uv.". A step there only uses it: "- Install with uv:"."""
    named = re.compile(rf"{'(?<=[*`])' if backticks else ''}(?<![\w-]){name}(?![\w-])"
                       r"(?![*`]* (?:is |are )?(?:not|optional)\b)", re.IGNORECASE)
    for line in _what_is_needed(text):
        if re.search(r"\|[ \t*]*(?:optional|no)\b", line, re.IGNORECASE):
            continue
        line = re.sub(r"`[^`]*\s[^`]*`", "``", line)  # `uv sync` only uses it
        parts = re.split(r",| and | or | & ", line.strip().rstrip("."))
        if any(re.fullmatch(rf"\W*{name}[*`]*{_SINCE}", part.strip(), re.IGNORECASE)
               and (not backticks or "`" in part) for part in parts):
            return True
        item = _ITEM.match(line) or _NEED.search(line)
        if item and any(_COMPARES.search(item[1][max(0, m.start() - 40):m.start()]) is None
                        and not _STEP.match(item[1][:m.start()]) for m in named.finditer(item[1])):
            return True
    return False


# -- what a command that wasn't run would have done -----------------------------------

_INSTALLERS = {"pip", "pip3", "pipx", "uv", "conda", "mamba", "micromamba", "apt", "apt-get", "npm", "yarn",
               "pnpm", "bun", "cargo", "go", "gem", "poetry", "pdm", "pipenv", "brew", "dpkg"}
# They bring nothing that Python would import, but for Ubuntu's own python3-x.
_NOT_FOR_PYTHON = {"apt", "apt-get", "brew", "cargo", "go", "gem", "dpkg"}
# They run something else, or install it: what they did says nothing about their next command.
_RUNS_OTHERS = re.compile(
    rf"(?:python|pip|pypy)[\d.]*|{'|'.join(sorted(_INSTALLERS))}|bash|sh|zsh|sudo|env|source|\.|make|just|npx|uvx|node"
    r"|cd|git|pixi|hatch|rye|tox|nox|mise|docker|podman|pytest")
_ADDS = {"install", "add", "plugin", "plugins", "extension", "extensions", "pip", "setup", "update",
         "upgrade"}
_INSTALLS = {"install", "add", "sync", "lock", "i", "ci", "update", "upgrade", "create", "get", "-i",
             "inject"}
# What these install is for one app or assistant; later commands don't see it.
_APART = {"snap", "flatpak", "gh", "claude", "codex", "gemini"}
# Whoever logs in there gets images, models or answers from it.
_HAS_NO_PACKAGES = {"docker", "podman", "helm", "hf", "huggingface-cli", "wandb", *_APART}
_SETS_UP = re.compile(r"(?:^|[-_./:])(?:set-?up|install(?:er)?|init|bootstrap|configure|deps|dependencies"
                      r"|build|sync|update|upgrade|activate|env)(?=$|[-_./:])", re.IGNORECASE)
_OLD_PYTHON = re.compile(r"python[23]?\.\d+$|python2$|pyenv$")
_SETTINGS = re.compile(r"(?:PATH|PYTHON\w*|PIP_\w+|UV_\w+|CONDA\w*|LD_\w+|\w*(?:FLAGS|_HOME))$")
# Where pip, npm or apt look: `pip config set global.index-url x`, `aws codeartifact login`.
_SETS_SOURCES = re.compile(
    r"sources\.list|/apt/|index-url|registry|codeartifact|\.npmrc|\.pypirc|\bpip\.conf\b"
    r"|\.netrc|^(?:pip|npm)-config$")
_WITH_ITS_REPO = re.compile(
    r"\b(?:release|repo|config|prod|keyring|sources?)(?![a-z])[^/]{0,255}\.deb$|(?:^|/)get[-_][^/]*$")
# With the empty lines above it, so not from each of them on: only from the first.
_PROMPT = re.compile(r"^(?<!\n\n)\s*(?:\([\w.-]+\) ?)?[$%] ", re.MULTILINE)
# uv's and Poetry's own installers bring uv or Poetry, and nothing that Python would import.
_APART_FROM_ALL = re.compile(r"\s*(?:uvx|uv tool run|pipx run) (?!.*(?:[\s'\"=]\.|[/$;&|]))")
_FOR_UV = re.compile(r"\bUV_\w+=|\b(?:tool|pipx) install\b")  # which Python, or the installed tool itself
_GETS_A_TOOL = re.compile(
    r"\b(?:curl|wget)(?: -[\w-]+){0,20} ['\"]?https://"
    r"(?:astral\.sh/uv/(?:[\d.]+/)?install\.sh|install\.python-poetry\.org)/?"
    r"['\"]?(?: -[\w-]+)* *\| *(?:[A-Z_]+=\S* )*(?:sh|bash|python3?)\b(?: -(?=\s|$))?")


def effects(script: str, but: Collection[str] = ()) -> frozenset[str]:
    """What these commands, had they run, could have changed for later ones,
    except for those of the programs in `but` that don't install anything.
    Running a program (`demo "ask it something"`) or a container, logging in
    or setting a key changes nothing that an error above is about."""
    return _effects_but(script, frozenset(but))


@lru_cache(maxsize=5000)  # asked of every step that wasn't run, for each failure after it
def _effects_but(script: str, but: frozenset[str]) -> frozenset[str]:
    script, tools = _GETS_A_TOOL.subn("true", script)
    found = {_TOOL} if tools else set()
    for _, commands in commands_by_line(split_lines(_PROMPT.sub("", script))):
        for c in commands:
            if c.name == "uvx" and "uvx" in but and not _INSTALLERS.intersection(c.args()[:1]):
                continue  # in an environment of its own
            if not c.words or program(c)[0] not in but or _adds(c.args()):
                found |= _effects(c)
    return frozenset(found)


def _adds(args: list[str]) -> bool:
    """Whether a program gets itself more of its own: `demo plugin add x`,
    `demo install-deps`, `demo update` or `demo self update`, but not `demo task update 3`
    or `demo update task 3`."""
    if args[1:2] == ["install"] and (args[0] in _TELLS_OTHERS or args[0] in ("skill", "skills") and (
            _AI_APP.match("".join(args[2:3])))):
        return False
    if args[:1] in (["update"], ["upgrade"]) and args[2:] and (
            re.fullmatch(r"[a-z]+", args[1]) and args[1] not in _ADDS | _PARTS_OF_IT):
        return False  # `demo update status 3 done`: that is about the reader's data
    return bool(_ADDS.intersection(args[:1]) or re.match(r"install[-_:]", "".join(args[:1]))
                or _UPDATES_ITSELF.match(" ".join(args[:2]))
                or (_ADDS - {"setup", "update", "upgrade"}).intersection(args[1:3]))


_PARTS_OF_IT = {"self", "all", "deps", "dependencies", "package", "packages", "tool", "tools", "model",
                "models"}
# `demo mcp install claude-code` and `demo hooks install` write another program's settings.
_TELLS_OTHERS = {"mcp", "hook", "hooks", "completion", "completions"}
_AI_APP = re.compile(r"(?:claude|codex|cursor|copilot|gemini|opencode|windsurf)(?:-\w+)?\Z")
_UPDATES_ITSELF = re.compile(r"self[- ]?(?:update|upgrade)\b")
_RUNNERS = {"uv", "poetry", "pdm", "pipenv", "hatch", "rye", "pixi"}
_WITH_VALUE = {"--with", "--extra", "--group", "--python", "-p", "--directory", "--project",
               "--env-file", "-e"}


def program(c: Simple) -> tuple[str, list[str]]:
    """What a command runs, and its arguments: `demo`, in `uv run demo x`
    and `python -m demo x`."""
    name, args = c.name, c.args()
    if name.rsplit("/", 1)[-1] in _RUNNERS and args[:1] == ["run"]:
        rest = args[1:]
        while rest and rest[0].startswith("-"):
            rest = rest[2 if rest[0] in _WITH_VALUE else 1:]
        if rest:
            name, args = rest[0], rest[1:]
    if re.fullmatch(r"(?:\S*/)?python[\d.]*", name) and args[:1] == ["-m"] and len(args) > 1:
        name, args = args[1], args[2:]
    return name, args


# Verbs that only tell something, for most programs that have them.
_ONLY_TELLS = {"count", "list", "ls", "show", "info", "status", "stats", "check", "validate", "view",
               "inspect", "describe", "search", "find", "version", "help", "print", "diff", "explain", "lint",
               "query", "preview", "tree", "lookup", "--help", "-h", "--version", "-V"}
_READS = {"ls", "cat", "head", "tail", "grep", "wc", "jq", "tree", "which", "less", "file", "diff", "open",
          "xdg-open"}
_SAVES = re.compile(r"-o|--?(?:out|save|write|export|fix|apply|init|in-place|cache|download)")


def only_tells(script: str) -> bool:
    """Whether these commands leave nothing behind that a later one could
    need: `demo count path/to/file.txt`, but not `demo build path/to/dir`."""
    commands = [c for _, line in commands_by_line(split_lines(_PROMPT.sub("", script))) for c in line]
    for c in commands:
        name, args = program(c)
        name = name.rsplit("/", 1)[-1]
        tells = name in _READS or not _RUNS_OTHERS.fullmatch(name) and _ONLY_TELLS.intersection(args[:1])
        if not c.words or c.writes or any(map(_SAVES.match, args)) or not tells:
            return False
    return bool(commands)


_INSTALL_TARGET = re.compile(r"(?:--)?install(?:[-_:](?:bin|local|user|strip|exec|all|system))?")
_BIN = re.compile(r"(?:.*/)?s?bin/?")


@lru_cache(maxsize=4096)
def installs_build(script: str, tool: str) -> bool:
    """Whether these commands put what was built, or a package file, in its place: `sudo make install`,
    `sudo apt install ./demo_1.0_arm64.deb`, `cp build/demo ~/.local/bin/`."""
    for _, line in commands_by_line(split_lines(_PROMPT.sub("", script))):
        for c in line:
            words = [w.text for w in c.words]
            if words[:1] in (["sh"], ["bash"]):
                words = [*dropwhile(lambda w: w.startswith("-"), words[1:])]
                words[:1] = [f"./{w.removeprefix('./')}" for w in words[:1]]
            if not words:
                continue
            name, args = words[0], words[1:]
            packages = [a.rsplit("/", 1)[-1] for a in args if a.endswith((".deb", ".rpm"))]
            last = args[-1].rstrip("/").rsplit("/", 1)[-1] if args else ""
            if (name in ("make", "gmake", "ninja", "just", "task", "meson", "cmake")
                    and any(map(_INSTALL_TARGET.fullmatch, args)) and not any(
                        a in ("-n", "--dry-run") or a == "-C" and "make" in name or "/" in a and "=" not in a
                        for a in args)
                    or name in ("./install", "./install.sh") and not any(
                        a.startswith(("--un", "--help", "-h")) for a in args)
                    # The other programs of the project have folders of their own.
                    or name == "cargo" and args[:2] == ["install", "--path"] and last in (".", tool)
                    or name == "go" and args[:1] == ["install"] and args[-1].startswith(".") and (
                        last in (".", "...", tool))
                    or name in ("dpkg", "rpm", "apt", "apt-get", "dnf", "yum") and any(
                        p.startswith("*") or re.match(rf"{re.escape(tool)}(?:[_.]|-\d)", p) for p in packages)
                    or name in ("install", "cp", "mv", "ln") and len(args) > 1 and (
                        _BIN.fullmatch(args[-1].removesuffix(f"/{tool}")) is not None)
                    and any(a.rsplit("/", 1)[-1] == tool for a in args)):
                return True
    return False


def _other_version(arg: str) -> bool:
    """`--python=3.10`, `python=3.8`; `--python=python3` is the one that is there."""
    return re.match(r"(?:--)?python=(?!python3?$)", arg) is not None or arg == "--python"


_P_PYTHON = r"\s-p ?(?:\S*python)?[23]\.\d"  # `virtualenv -p python3.8 x`, `uv venv -p 3.9`


# `../config/env_<name>.hcl` alone on a line, in a list of files.
_A_FILE = re.compile(r"/[^/]+\.(?:hcl|tf|json|ya?ml|toml|ini|cfg|md|txt|csv)$")


def _effects(c: Simple) -> set[str]:
    name, args = c.name.rsplit("/", 1)[-1], c.args()
    if _A_FILE.search(c.name):
        return set()
    if name in ("python", "python3") and args[:1] == ["-m"]:
        name, args = (args[1] if len(args) > 1 else ""), args[2:]
        if name in ("venv", "virtualenv"):
            return {_VENV}
    found = {_SETUP, _SOURCES} if any(_SETTINGS.match(var) for var, _ in c.assigns) else set()
    logs_in = name in ("npm", "yarn", "pnpm", "aws", "gcloud", "gh") and (
        "login" in args or args[:1] in (["adduser"], ["add-user"]))
    if logs_in or any(map(_SETS_SOURCES.search, (*c.writes, *args))) or args[:2] == ["source", "add"]:
        found.add(_SOURCES)
    if (_OLD_PYTHON.match(name) or args[:1] == ["python"]
            or any(map(_other_version, args)) or re.search(_P_PYTHON, " ".join([name, *args]))):
        found |= {_PYTHON, _VENV}
    if name in ("virtualenv",) or (name, *args[:1]) == ("uv", "venv"):
        found.add(_VENV)
    elif name in ("cd", "pushd") or name == "git":
        found |= {_FOLDER, _SETUP} if args[:1] == ["submodule"] else {_FOLDER}  # code that a build needs
    elif name in ("add-apt-repository", "apt-add-repository"):
        found.add(_SOURCES)
    elif name in CONDAS:
        found |= {_PYTHON, _VENV, _PACKAGES}
    elif name in _INSTALLERS:
        if any(a in _INSTALLS for a in args):
            found.add(_NODE if name in ("npm", "yarn", "pnpm", "bun")
                      else _SYSTEM if name in _NOT_FOR_PYTHON and not any("py" in a for a in args)
                      else _PACKAGES)
            if _from_a_list(name, args):
                found.add(_LISTED)
    elif name in ("source", "."):
        found |= {_VENV} if any("activate" in a for a in args) else {_SETUP, _SOURCES}
    elif name in ("docker", "docker-compose", "podman", "export", "echo", "mkdir", "touch",
                  "cat", "ls", "helm", "kubectl", *_APART):
        pass
    elif name in ("cp", "mv") and args and args[-1].rsplit("/", 1)[-1].startswith(".env"):
        pass  # settings
    elif (name in ("sh", "bash", "zsh", "make", "just", "eval") or name.endswith(".sh")
          or _SETS_UP.search(c.name) or any(map(_SETS_UP.search, _without_env(args)[:2]))):
        found.add(_SETUP)
        # `python setup.py install`, `demo init` or `./start.sh` don't change where packages come from.
        shell = name in ("sh", "bash", "zsh")
        script = next((a for a in args if not a.startswith("-")), "") if shell else c.name
        if name in ("make", "just", "eval") or shell and not script.endswith(".sh") or (
                "/" in script or script.endswith(".sh")) and _SETS_UP.search(script):
            found.add(_SOURCES)
    run, does = program(c)
    by_path = "/" in c.name and re.search(r"(?:^|/)\.?bin/", c.name) is None
    if by_path or c.name.endswith(".sh") or (
            name in ("sh", "bash", "zsh") and any(a.endswith(".sh") for a in args)) or (
            does[:1] in (["configure"], ["login"], ["auth"]) and run not in _HAS_NO_PACKAGES):
        found.add(_SOURCES)  # it may add a repository, or be the way in to one
    if any(map(_WITH_ITS_REPO.search, args)):
        found.add(_SOURCES)
    return found


def _without_env(args: list[str]) -> list[str]:
    """Without `--env prod`, which only says where `demo --env prod deploy` is to work."""
    return [a for before, a in zip(["", *args], args, strict=False)
            if "--env" not in (before, a) and not a.startswith("--env=")]


def _from_a_list(name: str, args: list[str]) -> bool:
    """Whether an install doesn't say what it brings: `pip install -r x.txt`,
    `pip install -e .[dev]`, `uv sync`, `npm install`."""
    if name in ("apt", "apt-get", "brew", "dpkg"):
        return False
    verb = next(i for i, a in enumerate(args) if a in _INSTALLS)
    rest = args[verb + 1:]
    return (name in ("poetry", "pdm", "pipenv") or args[verb] in ("sync", "ci")
            or any(re.match(r"\.|-r|--(?:requirement|file)\b", a) or a.endswith("]") for a in rest)
            or all(a.startswith("-") for a in rest))


def may_come_from(kind: Kind, undone: Iterable[str], command: str = "",
                  own: Collection[str] = (), ran: str = "", for_team: Collection[str] = (),
                  commands: Collection[str] = ()) -> bool:
    """Whether commands that weren't run (their scripts) could be the cause
    of what went wrong with this one. A program that doesn't even start, or
    knows no such option, wouldn't after `demo build` or `demo init` either.
    `own`: the names of the project's own package and programs. `ran`: the commands that worked.
    `for_team`: those of the scripts that only people who work on the project run.
    `commands`: what the project's own files call its programs."""
    undone, known = list(undone), {*own, *commands}
    if kind in (INSTALLED_IMPORT, INSTALLED_CLASH, AT_IMPORT, NEVER_STARTS) and (
            _APART_FROM_ALL.match(command) and not any(map(_FOR_UV.search, undone))):
        return False  # in an environment that it makes for this one run
    if undone and kind in (LINK, NO_REPO, PACKAGE, NOT_ON_PYPI) and _ON_THIS_MACHINE.search(command):
        return True  # a server that one of them starts, or what it is to serve
    programs: set[str] = set()
    if kind in (INSTALLED_IMPORT, INSTALLED_CLASH, AT_IMPORT, NEVER_STARTS, OPTION, NO_OPTION, FLAG, WORDS,
                VALUE, NEEDS_OPTION, NEEDS_ARGUMENT, CRASH, COMMAND, NO_COMMAND, MISSPELT, NOT_ACTIVATED):
        programs = {program(c)[0] for _, line in commands_by_line([command]) for c in line if c.words}
        programs = {name for name in programs if not _RUNS_OTHERS.fullmatch(name.rsplit("/", 1)[-1])}
    if kind is NEVER_STARTS or kind is NEEDS_ARGUMENT:
        undone = [_without_setup(script, programs) for script in undone]
    if kind is MISSPELT:
        programs |= known  # the one that it has doesn't bring the other
    had = None
    crashes = kind in (INSTALLED_IMPORT, INSTALLED_CLASH, AT_IMPORT, NEVER_STARTS, CRASH)
    if (crashes
            or kind in (OPTION, NO_OPTION, FLAG, WORDS, VALUE, NEEDS_OPTION, NEEDS_ARGUMENT)
            and runs_only(command, known)
            ) and (had := _own_installed(ran, own)) is not None:
        extras = had[1] if crashes or kind is OPTION else None
        runs_own = {*map(_plain, programs)} <= {*map(_plain, known)}
        dev = _only_developers(command) if runs_own else frozenset[str]()
        undone = [_without_other_ways(script, frozenset(own), had[0], extras,
                                      dev if script in for_team else frozenset()) for script in undone]
    if kind in (INSTALLED_IMPORT, INSTALLED_CLASH):
        programs.add("uvx")
        undone = list(undone)
        programs |= {name for script in undone for name in _only_configured(script)}
    if kind is REQUIRES_OPTION and any({_SETUP, _VENV} & effects(_without_setup(script, programs), programs)
                                    for script in undone):
        return True  # `source <your-settings>`: it may look for a variable first
    if any(kind is k for k in (NO_OPTION, FLAG, REQUIRES_OPTION)) and runs_only(command, known):
        # It is installed, and says itself what it knows. Only another version would know more.
        return any((_PYTHON in effects(script, programs) if had is None else _NAMES_PYTHON.search(script))
                   or _ANOTHER_VERSION.search(script) for script in undone)
    undone = list(undone)
    if kind in (IMPORT, INSTALLED_IMPORT) and any(map(_gets_code, undone)):
        return True
    causes = kind.causes
    if kind in (OPTION, WORDS) and runs_only(command, known) and not any(
            re.search(rf"(?<![\w-]){re.escape(p)}[-_]", script) for p in programs for script in undone):
        causes -= {_SYSTEM, _SOURCES}  # it runs, and says what it knows; apt has no plugin for it
    from_folder = kind in (PACKAGE, NOT_ON_PYPI) and _FROM_FOLDER.search(command) is not None
    if from_folder:
        causes |= {_SETUP}  # `sh release.sh` may build what pip looks for there
    return any(causes & effects(script, programs)
               or from_folder and _BUILDS_PACKAGE.search(script)
               or kind is OPTION and _names_plugin(script)
               or kind is NOT_IN_PACKAGE and (_ANOTHER_VERSION.search(script) or any(re.search(
                   rf"\binstall\b[^\n]*(?<![\w-]){re.escape(_plain(name))}[-_]\w", script) for name in own))
               for script in undone)


def _without_setup(script: str, programs: Collection[str]) -> str:
    """Without `demo setup`, for a `demo` that can't do that either."""
    lines = split_lines(_PROMPT.sub("", script))
    found = list(commands_by_line(lines))
    ends = [*(at for at, _ in found[1:]), len(lines)][:len(found)]  # none of only comments
    return "\n".join("\n".join(lines[at:end]) for (at, line), end in zip(found, ends, strict=True)
                     if not line or not all(c.words and program(c)[0] in programs for c in line))


_GETS_CODE = re.compile(r"(?:setup|bootstrap|download|generate|develop)(?=$|[-_:][a-z])")


@lru_cache(maxsize=5000)  # asked of every step that wasn't run, for each failure after it
def _gets_code(script: str) -> bool:
    """Whether a program may have been to fetch or write what is imported: `demo bootstrap`,
    `engine download`, `buf generate`, `maturin develop`; not `demo init`, which writes settings."""
    return any(any(map(_GETS_CODE.match, program(c)[1][:2]))
               for _, line in commands_by_line(split_lines(_PROMPT.sub("", script))) for c in line
               if c.words and c.name != "git")


_ON_THIS_MACHINE = re.compile(r"//(?:[^/\s@]*@)?(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])(?![\w.-])")
_FROM_FOLDER = re.compile(r"\bpip[\d.]* [^;&|]{0,500}\s(?:--find-links|--no-index|-f)")
_BUILDS_PACKAGE = re.compile(r"(?:\b(?:uv|poetry|hatch|pdm|flit)|\s-m) build\b"
                             r"|\bpip[\d.]* (?:wheel|download)\b")
_NAMES_PYTHON = re.compile(r"\bpython ?(?:[<>=]=?)? ?3\.\d|\bpython(?:=|2)|--python\b|\bpyenv\b|" + _P_PYTHON)
_BRANCH = re.compile(r"\bgit (?:checkout|switch)\b|^(?>[^\n]*?\bgit clone\b)[^\n]*\s(?:-b|--branch)\b",
                     re.MULTILINE)
_FOR_THE_DEVELOPER = {"dev": "dev", "devel": "dev", "develop": "dev", "development": "dev", "test": "test",
                      "tests": "test", "testing": "test", "doc": "doc", "docs": "doc", "lint": "lint",
                      "linting": "lint"}
_DEV_LIST = re.compile(r"(?=.*\.(?:txt|in)\Z)(?:.*[/_.-])?(dev|develop|development|tests?|docs?)"
                       r"(?:[_.-].*)?\.(?:txt|in)", re.IGNORECASE)
_FROM_WHERE = ("--extra-index-url", "--index-url", "-i", "--index")  # a mirror, for the same package
_CHANGE_NOTHING = {"-e", "--editable", "-U", "--upgrade", "-q", "--quiet", "-y", "--user", "--force",
                   "--force-reinstall", "--no-cache-dir"}
_BUILT = re.compile(r"(?:\./)?dist/([\w.]+)-\d[^/\s]*\.whl")  # by the line above it
_ONE_PACKAGE = re.compile(r"(?P<name>[A-Za-z][\w.-]*|\./?)(?:\[(?P<extras>[\w., -]*)\])?")


def _only_developers(command: str) -> frozenset[str]:
    """The extras that a user of the project runs this command without:
    `docs`, but not for `demo docs`."""
    return frozenset(extra for extra, stem in _FOR_THE_DEVELOPER.items() if not re.search(
        rf"(?<![A-Za-z]){stem}(?:s|ing)?(?![A-Za-z])", command, re.IGNORECASE))


def _again(c: Simple, own: Collection[str], dev: Collection[str]) -> tuple[set[str], set[str]] | None:
    """The names (`.`: from the source) and the extras by which a command
    installs the project's own package; None if it does anything else, or
    wants a certain version. `dev`: what a list may be for and not count."""
    name, args = c.name.rsplit("/", 1)[-1], c.args()
    if re.fullmatch(r"python[\d.]*", name) and args[:1] == ["-m"]:
        name, args = args[1] if len(args) > 1 else "", args[2:]
    if name == "uv" and args[:1] in (["pip"], ["tool"]):
        args = args[1:]
    elif name not in ("pip", "pip3", "pipx", *CONDAS):
        return None
    if args[:1] not in (["install"], ["upgrade"]):
        return None
    found, extras, names, listed = set[str](), set[str](), {_plain(o) for o in own}, ""
    for arg in args[1:]:
        if arg in ("-r", "--requirement", "-c", "--channel"):
            listed = arg
        elif listed:
            if listed in ("-r", "--requirement") and not (
                    (m := _DEV_LIST.fullmatch(arg)) and m[1].lower() in dev) or (
                    listed == "-c" and name not in CONDAS):
                return None
            listed = ""
        elif arg in _FROM_WHERE:
            listed = arg
        elif arg.startswith("-"):
            if arg not in _CHANGE_NOTHING and not arg.startswith(("-C", *(f"{o}=" for o in _FROM_WHERE))):
                return None
        elif (m := _ONE_PACKAGE.fullmatch(arg)) and (m["name"].startswith(".") or _plain(m["name"]) in names):
            found.add("." if m["name"].startswith(".") else _plain(m["name"]))
            extras |= {_plain(x) for x in re.split(r"\s*,\s*", m["extras"] or "") if x}
        elif (m := _BUILT.fullmatch(arg)) and _plain(m[1]) in names:
            found.add(".")
        else:
            return None
    return found, extras


def _own_installed(ran: str, own: Collection[str]) -> tuple[frozenset[str], frozenset[str]] | None:
    """The names (`.`: from the source) and the extras by which these commands
    installed the project's own package, or None if they didn't."""
    names, extras = set[str](), set[str]()
    elsewhere = False
    for _, line in commands_by_line(split_lines(_PROMPT.sub("", ran))):
        for c in line:
            if c.name == "cd":
                elsewhere = _leaves(c, own)
            elif c.words and (again := _again(c, own, _FOR_THE_DEVELOPER)) and not (
                    "." in again[0] and elsewhere):
                names |= again[0]
                extras |= again[1]
    return (frozenset(names), frozenset(extras)) if names else None


def _leaves(cd: Simple, own: Collection[str]) -> bool:
    """Whether a `cd` goes to a folder that may be of another package: to
    `web` or `demo/server`, but not to `demo` or `demo/python`."""
    names, to = {_plain(o) for o in own}, [_plain(p) for p in "".join(cd.args()[:1]).rstrip("/").split("/")]
    if re.fullmatch(r"<(?![^<>]*(?:other|plugin|your|my))[^<>]*(?:repo|project)[^<>]*>",
                    "".join(cd.args()[:1]), re.IGNORECASE):
        return False  # `cd <repo-folder>`
    return names.isdisjoint(to) or to[-1] not in names | {"python", "py", "src"}


_CD = re.compile(r"(?:^|&&|;)[ \t]*(?:\$ )?(cd +[^\s;&|]+)", re.MULTILINE)


def may_be_elsewhere(kind: Kind | None, before: str, own: Collection[str]) -> bool:
    """Whether an error may only come from the folder that a new shell has from the one where
    `before` ran (`cd web`). In a second terminal of theirs, a reader is in the project."""
    return kind is not None and _FOLDER in kind.causes and any(
        c.name in ("cd", "pushd") and not c.subshell and _leaves(c, own)
        for _, line in commands_by_line(split_lines(_PROMPT.sub("", before))) for c in line)


def last_cd(script: str) -> str:
    """The last `cd` of these commands, if they have one."""
    return str((_CD.findall(script) or [""])[-1])


def after_cd(kind: Kind | None, cd: str, undone: str) -> str:
    """Commands that weren't run, and the `cd` that was before them: whose
    package `pip install .` installs. Not if the folder itself could be the cause."""
    return f"{cd}\n{undone}" if cd and kind is not None and _FOLDER not in kind.causes else undone


@lru_cache(maxsize=5000)  # asked of every step that wasn't run, for each failure after it
def _without_other_ways(script: str, own: frozenset[str], had: frozenset[str], extras: frozenset[str] | None,
                        dev: frozenset[str]) -> str:
    """A script without another way to get the project's own package than the
    one that worked: `pip install -e .` with all that leads there, an
    update, a virtual environment for it. `had`: the names it was installed by.
    `extras`: those that are there already, or None if they don't matter.
    `dev`: those that only the project's developers need."""
    lines = split_lines(_PROMPT.sub("", script))
    found = [(at, [c for c in line if c.words]) for at, line in commands_by_line(lines)]
    left: list[str] = []  # since the last install from the source
    elsewhere = False  # in a folder that may be of another package
    for (at, line), (end, _) in zip(found, [*found[1:], (len(lines), [])], strict=False):
        text = "\n".join(lines[at:end])
        for c in line:
            if c.name == "cd":
                elsewhere = _leaves(c, own)
        again = [_again(c, own, dev) for c in line]
        source = any(a and "." in a[0] for a in again)
        # Another version of it, or a package beside it, would be another matter.
        other = (source and (elsewhere or any(
            _NAMES_PYTHON.search(t) or _BRANCH.search(t) for t in [*left, text]))
                 or (had != {"."} or len(own) > 1) and any(a and a[0] - {"."} - had for a in again)
                 or extras is not None and any(
                     e for a in again if a for e in a[1] - dev - extras
                     if "all" not in extras or _FOR_A_GPU.match(e)))
        if other or not all(a or _effects(c) == {_VENV} for a, c in zip(again, line, strict=True)):
            left.append(text)
        elif source and "." not in had:
            left = []  # that is what those steps were for; the source that is there did without them
    return "\n".join(left)


def _only_configured(script: str) -> set[str]:
    """The programs that these commands only ask for their settings: `demo init`."""
    return {c.name for _, line in commands_by_line(split_lines(_PROMPT.sub("", script))) for c in line
            if c.args()[:1] in (["init"], ["configure"], ["config"]) and "/" not in c.name
            and not c.name.endswith(".sh") and not _RUNS_OTHERS.fullmatch(c.name) and c.name not in CONDAS}


_PLUGIN = re.compile(r"(?<![^\W_])(?:plugin|extension)s?(?![^\W_])", re.IGNORECASE)  # DEMO_PLUGINS, too
_COMMENT = re.compile(r"(?<!\S)#.*")


def _names_plugin(script: str) -> bool:
    """Whether these commands, or a file that they write, name one, and not only a comment."""
    return _PLUGIN.search(_COMMENT.sub("", script)) is not None


_FOR_A_GPU = re.compile(r"gpu|cu(?:da|\d)|rocm|metal|mlx|tpu", re.IGNORECASE)  # not in `demo[all]`, mostly
_ANOTHER_VERSION = re.compile(r"\s(?:-U|--upgrade|--pre|(?:self[- ]?)?upgrade|self[- ]?update)(?=\s|$)"
                              r"|^(?>[^\n]*?\binstall\b)[^\n]*(?:[=<>]=|git\+|-\d[^/\s]*\.whl)",
                              re.MULTILINE)


def runs_only(command: str, own: Collection[str]) -> bool:
    """Whether nothing else runs in this line that could have printed the error."""
    names = {_plain(c.name.rsplit("/", 1)[-1]) for _, line in commands_by_line([command]) for c in line
             if c.words} - {"cd"}
    return bool(names) and names <= {*map(_plain, own)}


def unknown_option(output: list[str]) -> bool:
    """Whether the error says that a program has no such option."""
    return _NO_SUCH_OPTION.search("\n".join(error_lines(output))) is not None


_NEEDS_PYTHON = re.compile(
    r"^ERROR: Package '[^'\n]+' requires a different Python: "
    r"|^\W*(?:cause: )?Because [^\n]+ has no wheels with a matching Python (?:ABI|version) tag\b"
    r"|^The currently activated Python version [\d.]+ is not supported by the project"
    r"|^ModuleNotFoundError: No module named '(?:imp|distutils)(?:\.[\w.]+)?'$", re.MULTILINE)


def needs_python(output: list[str]) -> bool:
    """Whether the error says that the project is for another Python version."""
    return _NEEDS_PYTHON.search("\n".join(output[-_NEAR_END:])) is not None


_NO_PYTHON = re.compile(r"^(?:npm (?:ERR!|error) |E: |error: could not find `)", re.MULTILINE)


def not_pythons(output: list[str]) -> bool:
    """Whether the error is npm's, apt's or cargo's, which another Python wouldn't change."""
    return _NO_PYTHON.search("\n".join(error_lines(output))) is not None


# -- an error in spite of exit code 0 ------------------------------------------------------------

_HEADER = "Traceback (most recent call last):"
_EXCEPTION = re.compile(r"[A-Za-z_][\w.]*(?:: .*)?$")
# Messages that say a command of the block didn't do its work, though the block
# exits 0. Short and literal on purpose: most lines with "error" in them are harmless.
_NO_SESSION = re.compile(r"nox > Session \S+ skipped: Python interpreter \S+ not found")
# pip's words and uv's, which says `demo @ file:///x` of one that isn't from an index. The one that
# pipx hides says unrot in pip's words (retry.py).
_WITHOUT_EXTRA = re.compile(
    r"\s*(?:(?:WARNING: )?(?P<name>[\w.-]+) (?P<version>\S+) does not provide the extra '(?P<extra>[\w.-]+)'"
    r"|warning: The package `(?P<name2>[\w.-]+)(?:==(?P<version2>[^`\s]+)| @ [^`\n]+)` does not have an "
    r"extra named `(?P<extra2>[\w.-]+)`)")
# "pip install demo[extra]" stands for any of them, and "all" may have nothing left to add.
_ANY_EXTRA = re.compile(r"x+|(?:your|my|some)[-_]\w+|(?:extra|name|option|feature|provider|backend)s?\d*"
                        r"|plugins?|(?:extra|option)s?[-_]?(?:list|names?)|foo|bar|all|full", re.IGNORECASE)
# Of these, the ones that are nothing but a sample: the package is there, and no more was meant.
_SAMPLE_EXTRA = re.compile(r"x+|(?:your|my|some)[-_]\w+|extra\d*|(?:extra|option)s?[-_]?(?:list|names?)",
                           re.IGNORECASE)
# `demo[gui]`, `--with=demo[gui]`, `.[gui]`, `dist/demo-1.0.whl[gui]`, `"$PWD"[gui]`, `demo[gui] @ git+https://...`
_ASKS_EXTRAS = re.compile(r"(?<![^\s'\"\[\]\\])([^\s'\"\[\]\\]+)['\"]?\\?\[([\w., -]+)\\?\](\s*@\s)?")
_A_PLACE = re.compile(r"\.|\S*/|\$(?:\w+|\{\w+\})$|\S+\.(?:whl|zip|tar\.gz)$")
# `Collecting typer[all] (from demo==1.0)`, not `(from -r requirements.txt (line 1))`
_BY_ANOTHER = re.compile(
    r"\s*(?:Collecting|Requirement already satisfied:) ([\w.-]+)\[([\w., -]+)\].* \(from (?!-[rc] )")
_NO_FILE = re.compile(r"(?:cat:|find:|sort: cannot read:|(?:head|tail): cannot open) "
                      r"['\u2018]?(.+?)['\u2019]?(?: for reading)?: No such file or directory$")
_FATAL = re.compile(r"fatal: ")
# What Express, FastAPI and Go's net/http say by themselves of a route that isn't there.
NO_ROUTE = re.compile(r"<pre>Cannot (?:GET|POST|PUT|PATCH|DELETE) /[^<]*</pre>$"
                      r'|\{"detail": ?"Not Found"\}|404 page not found$')
# With curl in the block: its own message, a page's title, GitHub's plain "404: Not Found".
_HTTP_ERROR = re.compile(r"curl: \(22\) |\s*(?:<head>\s*)?<title>[45]\d\d\b|404: Not Found$"
                         rf"|{NO_ROUTE.pattern}")
_CURL = re.compile(r"(?:^|[\s|;&(])curl\s", re.MULTILINE)
# curl and wget where nobody is at an address. What they are piped into then runs nothing, and exits 0.
_NO_HOST = re.compile(r"curl: \([67]\) (?:Could not resolve host: |Failed to connect to )(\S+)"
                      r"|wget: unable to resolve host address ['\u2018]([^'\u2019\s]+)")
_METER = re.compile(r"[\s\d:.kMGTP-]+(?=curl: \()")  # curl's own, without `-s`: its error is on the same line
_WGET_ASKS = re.compile(r"--\d{4}-\d\d-\d\d \d\d:\d\d:\d\d--\s+(?:https?://)?(\S+)")
_WGET_FAILS = re.compile(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d ERROR \d{3}: ")
_TRIES_AGAIN = re.compile(r"\s--retry\b|\bbreak\b")
# What pnpm says when it did nothing. With `--filter "[main]"` that may only mean that nothing changed.
_NO_PROJECTS = re.compile(r"No projects matched the filters in \"")
_FILTERS = re.compile(
    r"\bpnpm\s(?:(?:(?!\bpnpm\s)[^\n;&|])*\s)?(?:--filter|-F)[\s=]+['\"]?(?![^\s;&|]*\[)")


@dataclass(frozen=True)
class MissingExtra:
    package: str
    version: str
    """"" if uv doesn't say it."""
    extra: str
    by_name: bool
    """The script asks for it as `demo[gui]`, which comes from PyPI, not as `.[gui]`."""


def _lacking(output: list[str], script: str) -> Iterator[tuple[str, MissingExtra]]:
    """The lines that say so of an extra that the script itself asks for, not of one that another
    package asks for (`demo[gui]`, which needs `demo-qt[gui]`)."""
    for line in output:
        if (m := _WITHOUT_EXTRA.match(line)) is None:
            continue
        name, version, extra = (m[key] or m[f"{key}2"] or "" for key in ("name", "version", "extra"))
        ways = {named for text in script.split("\n") for named in _asks(text, name, extra)}
        if True not in ways and (m["name2"] and version or any(
                _plain(by[1]) == _plain(name) and _plain(extra) in _extras(by[2])
                for by in map(_BY_ANOTHER.match, output) if by)):
            continue
        if ways and not _SAMPLE_EXTRA.fullmatch(extra):
            yield line.strip(), MissingExtra(name, version, extra, True in ways)


def missing_extras(output: list[str], script: str) -> list[tuple[str, MissingExtra]]:
    """Each extra that the script asks for and an installer says isn't there, with its line."""
    return [(line, lack) for line, lack in _lacking(output, script) if not _ANY_EXTRA.fullmatch(lack.extra)]


def beside_extras(output: list[str], script: str, line: str) -> str:
    """What to say of a line that asks for several extras of a package that has only some of them, so that
    pip installs the rest; "" if it has none of them. `line`: what the installer says of the first one."""
    said = [lack for _, lack in _lacking(output, script)]
    first = next((lack for at, lack in _lacking([line], script)), None)
    if first is None:
        return ""
    lacks = {_plain(lack.extra) for lack in said if _plain(lack.package) == _plain(first.package)}
    asked = [_extras(m[2]) for text in script.split("\n") for m in _ASKS_EXTRAS.finditer(text)
             if _plain(first.extra) in _extras(m[2])]
    if _plain(first.extra) not in lacks or not asked or not all(extras - lacks for extras in asked):
        return ""
    gone = sorted(lacks.intersection(*asked))
    return (f"{first.package} has no extra{'s' * (len(gone) > 1)} {', '.join(f'`{e}`' for e in gone)}: the "
            "installer only warns, and brings the others")


def has_it_anyway(output: list[str], script: str, line: str) -> str:
    """What to say if every install gets what its missing extra is called after: `demo[rdf]`, where demo needs
    rdflib by itself. "" if not. `line`: what the installer says of the first one."""
    lack = next((lack for _, lack in _lacking([line], script)), None)
    if lack is None or len(lack.extra) < 3 or len({x.extra for _, x in _lacking(output, script)}) > 1:
        return ""
    needs = re.compile(r"\s*(?:Collecting|Requirement already satisfied:) ([\w.-]+).* "
                       rf"\(from {re.escape(lack.package)}(?:\[[^\]]*\])?(?:==[^)\s>]*)?\)", re.IGNORECASE)
    for m in map(needs.match, output):
        if m and _plain(m[1]).startswith(_plain(lack.extra)):
            return (f"{lack.package} has no extra `{lack.extra}`: the installer only warns, and {m[1]} is "
                    "there anyway")
    return ""


def no_such_extra(output: list[str], script: str) -> str | None:
    """The README's own `x[extra]` that an installer says isn't there, not one
    that a dependency asks for."""
    return next((lack.extra for _, lack in _lacking(output, script)), None)


def _extras(listed: str) -> set[str]:
    return {_plain(extra.strip()) for extra in listed.split(",") if extra.strip()}


def _asks(text: str, name: str, extra: str) -> Iterator[bool]:
    """For each time that a line asks for this extra of this package, whether it does so by name:
    of `.[gui]` it doesn't say what the package is called."""
    for asked in _ASKS_EXTRAS.finditer("" if text.lstrip().startswith("#") else text):
        if _plain(extra) not in _extras(asked[2]):
            continue
        what = asked[1].rpartition("=")[2].lstrip("(")  # `--with=x`, `...#egg=x`
        if _A_PLACE.match(what):
            yield False
        elif _plain(what) == _plain(name):
            yield asked[3] is None and _A_PLACE.match(asked[1]) is None


_LACKS_EXTRA = re.compile(r"does not (?:provide the extra|have an extra named) ['\"`]?([\w.-]+)")
_NOT_OUT_YET = re.compile(
    r"\b(?:(?:next|upcoming|future|coming) (?:release|version)|coming soon|(?:is|are|still) unreleased)\b"
    r"|(?:\bnot|n['\u2019]t) (?:(?:yet |been )*(?:released|published)|yet available)\b", re.IGNORECASE)


def expects_no_extra(extra: str, beside: str, below: str, section: str) -> bool:
    """Whether the README knows that this extra isn't there: `below` the command it shows what the
    installer says of it, `beside` the command it speaks of the next release, or there or in the rest
    of the `section` it calls the name a sample ("Replace `gui` with ...")."""
    name = re.sub(r"[-_.]+", "[-_.]+", re.escape(_plain(extra)).replace(r"\-", "-"))
    named = rf"[`'\"*\[\]<>]{{0,4}}{name}[`'\"*\[\]<>]{{0,4}}"
    return (any(_plain(m[1]) == _plain(extra) for m in _LACKS_EXTRA.finditer(below))
            or _NOT_OUT_YET.search(beside) is not None
            or re.search(rf"\b(?:replac|substitut|swap|chang)(?:e|ing) (?:the )?{named} (?:with|by|for|to)\b"
                         rf"|`{named} (?:stands for|is (?:only |just )?(?:an example|a placeholder))\b",
                         f"{beside}\n{section}", re.IGNORECASE) is not None)


def asks_extra(text: str, lack: MissingExtra) -> bool:
    """Whether this line does."""
    return next(_asks(text, lack.package, lack.extra), None) is not None


def pipx_extras(script: str) -> list[tuple[str, str]]:
    """The extras that `pipx install` is to bring, as it doesn't show pip's warning, each with its
    package: "" for that of a folder."""
    return [("" if _A_PLACE.match(asked[1]) or asked[3] else asked[1], extra.strip())
            for _, line in commands_by_line(split_lines(script)) for c in line if c.words
            for name, args in [program(c)] if name == "pipx" and args[:1] == ["install"]
            for asked in map(_ASKS_EXTRAS.match, args) if asked
            for extra in asked[2].split(",") if not _ANY_EXTRA.fullmatch(extra.strip())]


def _dead_link(output: list[str], script: str) -> str | None:
    """The line with which curl or wget says that nobody is at an address of
    the script's own, not at one that an installer tries, nor on this machine,
    where a server may only need more time."""
    if _TRIES_AGAIN.search(script):
        return None
    asked = False  # whether wget is at an address of the script's
    for above, line in pairwise(["", *output]):
        if m := _METER.match(line):
            line = line[m.end():]
        if m := _NO_HOST.match(line):
            host = m[1] or m[2]
            if re.search(r"\.[A-Za-z]", host) and (
                    re.search(rf"(?<![\w.-]){re.escape(host)}(?![\w-])", script)):
                return line.strip()
        elif m := _WGET_ASKS.match(line):
            asked = m[1].rstrip("/") in script or asked and above.startswith("Location: ")
        elif asked and _WGET_FAILS.match(line):
            return line.strip()
    return None


_GOES_ON = re.compile(r":\s*$|: \d+ validation errors? for ")


def _last_traceback(output: list[str]) -> tuple[list[str], str] | None:
    """If the last thing printed is a Python traceback: its lines up to the exception, and that one.
    Its message may have more lines, if the first one says so ("1 validation error for M", "bad call:"), which
    stand right below it, and the last one is indented. Anything else is of a program that goes on."""
    start = next((i for i in reversed(range(len(output))) if output[i] == _HEADER), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(output))
                if output[i].strip() and not output[i].startswith("  ")), None)
    if end is None or end == start + 1 or not _EXCEPTION.match(output[end]):
        return None
    more = "\n".join(output[end + 1:]).rstrip().split("\n")
    if more != [""] and not (_GOES_ON.search(output[end]) and all(map(str.strip, more))
                             and more[-1].startswith("  ")):
        return None
    return output[start:end], output[end]


class Place(NamedTuple):
    file: str
    """Seen from the repo's top folder, or from site-packages if `installed`."""
    line: int
    installed: bool = False
    """In the package as it was installed, which may be another version than the repo's."""


_FRAME_AT = re.compile(r'^  File "([^"\n]+)", line (\d{1,9})\b')
_LIBRARY = re.compile(r"/(?:site|dist)-packages/|/lib(?:64)?/python\d|^<frozen ")
# Errors that a mistake in code raises. Most others are about what the code was given, or where it
# ran: a missing file, a value it doesn't know, no network, a class of the project's own.
_A_BUG = re.compile(
    r"(?:Type|Attribute|Name|UnboundLocal|Index|ZeroDivision|Assertion|Recursion|FileExists)Error(?::|$)")


def raised_in(output: list[str], in_repo: Callable[[str], str | None],
              own: Collection[str]) -> Place | None:
    """The place in the project's own code that a traceback at the end of the output (as
    screen lines) comes from: the last frame that is no library's. `in_repo` says which
    file of the repo a path is, if any, and `own` are the names of its package. None for an error
    that says no more than that the code was given something wrong."""
    if (last := _last_traceback(output)) is None or not _A_BUG.match(last[1]):
        return None
    modules = {_plain(name) for name in own}
    for m in reversed([m for line in last[0] if (m := _FRAME_AT.match(line))]):
        path, line = m[1], int(m[2])
        if installed := re.search(r"/(?:site|dist)-packages/(([^/]+?)(?:/.+|\.py))$", path):
            if _plain(installed[2]) in modules:
                return Place(installed[1], line, installed=True)
        elif file := in_repo(path):
            return Place(file, line)
        elif not _LIBRARY.search(path):
            return None
    return None


def bad_line(output: list[str], script: str, whole: bool = True) -> str | None:
    """The line in the output (as screen lines) of a block that exits 0 that
    shows that one of its commands failed all the same: the exit code is only
    the last command's, or the tool just warns. `script` is without the
    commands that expect to fail (`cat x || touch x`), and `whole` if there
    are none: a traceback doesn't say whose it is."""
    curl, clone, filters = _CURL.search(script), _CLONE.search(script), _FILTERS.search(script)
    lacks = {line for line, _ in _lacking(output, script)}
    for line in output:
        if (line.strip() in lacks or _NO_SESSION.match(line) or curl and _HTTP_ERROR.match(line)
                or clone and _FATAL.match(line) or filters and _NO_PROJECTS.match(line)
                or (m := _NO_FILE.match(line)) and m[1] in script):
            return line.strip()
    if dead := _dead_link(output, script):
        return dead
    last = _last_traceback(output) if whole else None
    return last and last[1].strip()


# "Error: no API key", "[ERROR] File x not found.", "2026-01-01 10:00:00 - ERROR - ...", but not
# "Error: 0.02" or "Errors: none".
_SAYS_ERROR = re.compile(
    r"(?:\W*\d{4}-\d\d-\d\d[T ][\d:.,Z ]*(?:[AP]M\b)?[\d:., ]*)?(?:[\w.]+ *[:|-] *)?[^\w\s{]*\s?"
    r"(?:ERROR|Error|error|CRITICAL|FATAL|Fatal|fatal)(?: error)?\b"
    # "Error:", "[ERROR]", "Error -> x", "ERROR [demo] x", and Python's rich: "ERROR    x.py: ...".
    r"(?:\s*[:\]]+\s*|\s+-+>?\s+|\s\[[\w.-]+\]\s+|\s{2,}(?=[\w.]+\.py: ))"
    r"(?!\s*(?i:none|no|true|false|null|nan|n/a)\W*$)(?!\W*(?i:no (?:\w+ )?errors?)\b)(?=\D*[A-Za-z])")


def last_error(output: list[str]) -> str | None:
    """The error that the output (as screen lines) of a command that exits 0 ends with: whatever
    it was to do, it says that it didn't."""
    line = next((line for line in reversed(output) if line.strip()), "")
    return line.strip() if _SAYS_ERROR.match(line[:500]) else None


# -- the Python that a README asks for -----------------------------------------------------

# "Python" and what follows it in the same clause.
_ASKS = re.compile(r"\bpython(?=[^a-z\n]|\s*versions?\b)[^\n;]{0,80}", re.IGNORECASE)
_CLAUSE_END = re.compile(r"\.(?=\s|$)|(?<=.)\bpython\b", re.IGNORECASE)
_NOT = (r"(?:\b(?:not|never|no longer)|n['\u2019]t) (?:\w+ ){0,2}?"
        r"(?:support\w*|compatible|work\w*|available)\b"
        r"|\b(?:unsupported|incompatible|drop(?:s|ped|ping)?|removed? support)\b")
# Which part of "3.8 - 3.11 (3.12 isn't supported)" says so, and "We dropped support for" in front.
_SAYS_NOT = re.compile(_NOT, re.IGNORECASE)
_PARTS = re.compile(r"(\([^()\n]*\)?|,|\bbut\b|\band\b(?!\s*(?:python\s*)?v?\d))", re.IGNORECASE)
# "Windows is not supported and Python 3.9 - 3.11 is needed" is about Windows.
_NOT_BEFORE = re.compile(
    rf"(?:{_NOT})(?:(?!\b(?:and|but|without|unless|except|outside|only|needs?|requires?)\b)[^.,;:()\n])*$",
    re.IGNORECASE)
_TESTED = re.compile(r"\b(?:pytest|tox|nox)\b[^\n.;|]*$")
_REQUIRES = re.compile(r"\b(?:requires?|needs?) (?:at least )?$", re.IGNORECASE)
# "* Install Python version 3.14 on your computer.", a step of its own.
_HAS_INSTALL = re.compile(r"^[ \t>]*(?:[-+]|\d{1,2}[.)])? *(?:first,? )?(?:download and )?install $",
                          re.IGNORECASE)
_NOT_ALL = re.compile(
    r"n['\u2019]t\b|\b(?:not?|never|optional\w*|extras?|plugins?|if|for|to)\b", re.IGNORECASE)
_LONE = re.compile(r"python (?:versions? )?v?3\.(\d{1,2})(?!\d)", re.IGNORECASE)
_VERSION = re.compile(
    r"(?P<before>[<>≥≤]=?|[-–—~]"
    r"|\b(?:less than|lower than|below|under|up to|at least|newer than|to|through|until)\b)?"
    r"\s*v?(?<![\d.])3\.(?P<minor>\d{1,2})(?:\.(?:\d+|x|\*))?(?![\d.]*\d)"
    r"(?P<after>\+|\s*(?:or|and) (?:later|newer|higher|above|up|greater|lower|below|earlier|older)\b)?",
    re.IGNORECASE)


# A badge that says "python 3.13+"; the last part of its address is the color.
_BADGE = re.compile(
    r"img\.shields\.io/badge/python(?:_versions?)?-((?:[^-\s)\"'/]|--){3,80})-[\w%]+", re.IGNORECASE)
# "Minimum Python remains 3.14"
_MINIMUM = re.compile(
    r"\bminimum(?: supported)? Python(?: version)?(?: is|:| remains)? (3\.\d+)\b(?! or)", re.IGNORECASE)


# "It can be installed in an existing Python 3.8 environment": that one, if its paragraph names no other.
_IN_A_PYTHON = re.compile(
    r"\bcan (?:only |also )?be installed in(?:to)? an existing Python (3\.\d+)(?:\.\d+)? "
    r"(?:virtual |conda )?env(?:ironment)?\b(?! ?\(?(?:or|and)\b)"
    r"(?!(?:[^\n]|\n(?![ \t]*\n)){0,500}?\b3\.\d)", re.IGNORECASE)


def wants_other_python(readme: str, minor: int) -> bool:
    """Whether the README says which Python 3 versions it is for, and 3.`minor`
    never is one of them. A lone "Python 3.10" is mostly a minimum, so it
    says nothing here, unless it is above 3.`minor` and "required", or one to install."""
    said = []
    badges = (unquote(m[1]).replace("--", "-").replace("_", " ") for m in _BADGE.finditer(readme))
    text = re.sub(r"[`*_]|https?://\S+", "", "\n".join([readme, *(f"Requires Python {b}" for b in badges)]))
    text = _MINIMUM.sub(r"Python \1 or newer", text)
    text = _IN_A_PYTHON.sub(r"Python \1 - \1\n", text)  # what comes next is a clause of its own
    for m in _ASKS.finditer(text):
        before = text[max(text.rfind("\n", 0, m.start()) + 1, m.start() - 200):m.start()]
        if _NOT_BEFORE.search(before) or _TESTED.search(before):
            continue  # what it isn't for, or `tox  # runs pytest on Python 3.10 and 3.11`
        clause = m.group()
        end = _CLAUSE_END.search(clause, 6)
        parts = _PARTS.split(clause[:end.start()] if end else clause)
        clause = "".join(part for part in parts if not _SAYS_NOT.search(part))
        found = _versions(clause)
        if (found is None and (_REQUIRES.search(before) and not _NOT_ALL.search(before)
                               or _HAS_INSTALL.match(before)) and (one := _LONE.match(clause))):
            low = int(one[1])
            found = (low, 99) if low > minor else None
        if found is not None:
            said.append(found)
    return bool(said) and not any(low <= minor <= high for low, high in said)


def python_for(readme: str, requires: str, minor: int) -> int | None:
    """The minor version of the Python that a reader gets first, if not
    3.`minor`: the README says that it isn't for that one, and so does the
    `requires-python` of its package. The nearest that both allow."""
    asks = _versions(requires)
    if asks is None or asks[0] <= minor <= asks[1] or not wants_other_python(readme, minor):
        return None
    good = [n for n in range(8, 30) if asks[0] <= n <= asks[1] and not wants_other_python(readme, n)]
    return min(good, key=lambda n: abs(n - minor), default=None)


def allows(requires: str, minor: int) -> bool:
    """Whether a `requires-python`, or what Poetry has for it, allows every
    Python 3.`minor`. Not if it can't be read."""
    return any(all(_clause_allows(clause, minor) for clause in re.split(r",|\s+(?=[<>=!~^])", either.strip()))
               for either in re.split(r"\|\|?", requires))


_CLAUSE = re.compile(r"(?P<op>[<>=!~^]*)\s*v?(?P<major>\d+)(?:\.(?P<minor>\d+))?(?P<rest>\.[\d.]*\*?)?")


def _clause_allows(clause: str, minor: int) -> bool:
    clause = clause.strip()
    if clause in ("", "*"):
        return True
    if (m := _CLAUSE.fullmatch(clause)) is None:
        return False
    op, asked, rest = m["op"], (int(m["major"]), int(m["minor"] or 0)), m["rest"] or ""
    if (3, minor) == asked and re.search("[1-9]", rest):
        return op == "!="  # it depends on the patch version
    if op in ("<", "<="):
        return (3, minor) < asked
    if op == "!=":
        return (3, minor) != asked
    if op in (">", ">="):  # 3.12.3 is above 3.12 (PEP 440), only 3.12.0 isn't
        return (3, minor) >= asked
    if op == "^" or op == "~=" and not rest:
        return asked[0] == 3 and minor >= asked[1]
    if op in ("~", "~=") or op in ("", "=", "==") and rest.endswith("*"):
        return asked[0] == 3 and (m["minor"] is None or minor == asked[1])
    return False


def _versions(clause: str) -> tuple[int, int] | None:
    """The first and last minor version that will do, going by a clause."""
    low, high = 0, 99
    plain: list[int] = []
    ranges: list[tuple[int, int]] = []
    for m in _VERSION.finditer(clause):
        n, before, after = int(m["minor"]), (m["before"] or "").lower(), (m["after"] or "").lower()
        if before in ("<", "less than", "lower than", "below", "under", "until"):
            high = n - 1
        elif before in ("<=", "≤", "up to") or after.endswith(("lower", "below", "earlier", "older")):
            high = n
        elif before in ("to", "through", "-", "–", "—", "~") and plain:
            ranges.append((plain.pop(), n))
        elif after or before in (">=", "≥", ">", "at least", "newer than"):
            low = n
        else:
            plain.append(n)
    if ranges:  # "3.12 - 3.14 | 3.10 - 3.11": any of them will do
        low, high = max(low, min(a for a, _ in ranges)), min(high, max(b for _, b in ranges))
    if len(plain) > 1:  # "3.9, 3.10 or 3.11"
        return min(plain), max(plain)
    if plain and (low, high) != (0, 99):
        low = max(low, plain[0]) if not low else low
    return None if (low, high) == (0, 99) or low > high else (low, high)
