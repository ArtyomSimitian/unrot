"""What a failed command said it needs that this machine doesn't have.

The planner stops at commands that visibly need an API key or a GPU, but
often nothing in the README shows it, and only the error does. Such a block
is `couldn't-verify`, not `fail`: the README may work for someone who has
the key (docs/design.md, section 4).

A wrong match hides a real failure, so only errors that name the need count,
and only where the reason for a failure is: the end of the output, or the
last exception of a Python traceback. When in doubt it stays a `fail`.

Pure functions only; report.py wires them in.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from functools import lru_cache
from itertools import pairwise, takewhile
from textwrap import dedent

from unrot.commands import KNOWN
from unrot.rules import (DOCKER, EDITOR, GPU, PLACEHOLDER, SECRET, YOUR_FILE, Simple, commands_by_line,
                         given_to_tool, writes_to, written_by)
from unrot.script import split_lines, statements

DISPLAY, PROMPT, RATE_LIMIT = "display", "prompt", "rate limit"
DISK = "out of disk space"  # the container's limit, or the machine's
ROOT, SYSTEMD = "root", "systemd"  # a README for a server, where you are root
DEVICE = "needs your device"
GIT_REPO, YOUR_PROJECT = "needs your Git repository", "needs your project"
YOUR_ENV = "needs your conda environment"
PRODUCT, PYTHON_VERSION = "another product", "another Python version"
NODE_VERSION = "another Node.js version"
ALREADY_THERE = "folder already there"
# A watcher, a full-screen program: it started, and its user ends it.
STAYS = "runs until stopped"
NETWORK = "no network"
NO_BUILD = "no build for this machine"  # it has one for another processor or system

# What a README adds to but doesn't install: the reader has it already, or
# wouldn't read on ("add this skill to Claude Code").
_PRODUCTS = {
    "adb", "agy", "claude", "code", "codex", "copilot", "cursor", "cursor-agent", "dotnet", "emacs",
    "flatpak", "gedit", "gemini", "helm", "kubectl", "minikube", "nb", "nvim", "ollama", "openclaw",
    "opencode", "snap", "vim"}
_DOCKER = {"docker", "docker-compose", "podman"}
_PYTHON = re.compile(r"python3\.\d{1,2}")


_STAY = {"watch", "monitor", "daemon", "tui"}
_SAYS_IT_STAYS = re.compile(r"\bctrl[-+ ]?c\b.{0,20}\b(?:stop|quit|exit|end)\b|"
                            r"\b(?:stop|quit|exit|end)\b.{0,20}\bctrl[-+ ]?c\b"
                            # tsc, rollup and `node --watch`; not nodemon's "app crashed - waiting for ..."
                            r"|^(?!.*\bcrash).*\b(?:watch|wait)ing for (?:file )?changes\b", re.IGNORECASE)
# A command that hangs often says for what.
_WENT_WRONG = re.compile(
    r"\b(?:error|exception|traceback|fatal|failed|failure|cannot|can't|could not|unable|not found|no such"
    r"|denied|refused|crashed|exited with code [1-9]\d*|retry\w*|(?:re)?connecting|time(?:d )?out"
    r"|wait(?:ing)? (?:for|on|until|to)\b(?! (?:(?:file|more|new) )?changes))\b", re.IGNORECASE)


_NAMES_ERROR = re.compile(r"\w(?:Error|Exception)\b")


def went_wrong(output: list[str]) -> bool:
    """Whether there is any word of an error in a command's output."""
    return any(_WENT_WRONG.search(ln[:500]) or _NAMES_ERROR.search(ln[:500]) for ln in output)


def stays(script: str, at: int | None, output: list[str], full_screen: bool) -> bool:
    """Whether the command from 1-based script line `at` on, which was still
    running when its time was up, is meant to: a full-screen program, a
    watcher, or one that says how to stop it. Not if there is a word of
    anything that went wrong, if it may be another command that runs, or
    that said so, or if commands come after it: nobody tried those."""
    found = command_from(script, at)
    if found is None or any(_WENT_WRONG.search(ln[:500]) for ln in output):
        return False
    first, end = found
    lines = script.split("\n")
    *before, last = commands_in("\n".join(lines[first:end]))
    if prepares(last) or not all(map(prepares, before)) or commands_in("\n".join(lines[end:])):
        return False
    return full_screen or _goes_on(last) or all(map(prepares, commands_in("\n".join(lines[:first])))) and any(
        _SAYS_IT_STAYS.search(ln[:500]) for ln in output)


_FEW_SECONDS = re.compile(r"(?:[1-5]?\d|60)(?:\.\d+)?s?")
# What should be done by then, or waits for something that didn't come.
_SHOULD_END = re.compile(r"wait|\b(?:until|ready|health\w*|tests?|\w*test|build|make|install|check|lint|git"
                         r"|curl|wget|ssh|nc|docker|ping)\b", re.IGNORECASE)


# What pip, npm and apt end with: the program after them printed nothing.
_INSTALLED = re.compile(r"\s*(?:Successfully installed |Requirement already satisfied|\[notice\] |npm notice"
                        r"|(?:added|changed|up to date)\b.{0,60}\bin \d|found 0 vulnerab|run `npm fund`"
                        r"|(?:Setting up|Processing triggers for) )")


def ended_as_asked(script: str, at: int | None, output: list[str]) -> bool:
    """Whether the command on 1-based script line `at`, which ended with 124, is one that the README
    itself stops after some seconds: `timeout 5 demo`. As in stays(), it must have started, with no
    word of anything that went wrong, and no commands may come after it."""
    found = command_from(script, at)
    if found is None or went_wrong(output):
        return False
    first, end = found
    lines = script.split("\n")
    *before, last = commands_in("\n".join(lines[first:end]))
    args = last.args()
    limit = next((i for i, arg in enumerate(args) if not arg.startswith("-")
                  and args[max(i - 1, 0)] not in ("-k", "-s")), 0)
    timed = Simple(words=last.words[limit + 2:])
    if last.name != "timeout" or not timed.words or not _FEW_SECONDS.fullmatch(args[limit]) or (
            _SHOULD_END.search(" ".join(w.text for w in timed.words))) or not all(map(prepares, before)) or (
            commands_in("\n".join(lines[end:]))):
        return False
    said = next((ln for ln in reversed(output) if ln.strip()), None)
    return runs_server([timed]) or said is not None and _INSTALLED.match(said) is None and all(
        map(prepares, commands_in("\n".join(lines[:first]))))


def _goes_on(c: Simple) -> bool:
    """`demo watch`, `npm run watch`, `demo --watch`, `tail -f log`; not
    `demo daemon status` or `git checkout watch`."""
    if {"--watch", "--tui"}.intersection(c.args()):
        return True
    if c.name in ("tail", "journalctl"):
        return any(re.fullmatch(r"-\w*[fF]\w*|--follow", a) for a in c.args())
    words = starts(c)
    return len(words) > 1 and words[-1] in _STAY and words[1:-1] in ((), ("run",))


def command_from(script: str, at: int | None) -> tuple[int, int] | None:
    """The 0-based first line of the command on 1-based script line `at`, and
    the line after it; None if there is none."""
    return next(((a, b) for a, b in statements(script) if at is not None and a < at <= b
                 and commands_in("\n".join(script.split("\n")[a:b]))), None)


def commands_in(script: str) -> list[Simple]:
    """A script's simple commands, in order."""
    return [c for _, line in commands_by_line(split_lines(script)) for c in line]


def prepares(c: Simple) -> bool:
    """Whether this only gets something ready for the next commands."""
    return bool(c.words) and (c.name in ("cd", "export") or "install" in c.args()[:3]
                              or c.name in ("source", ".") and "activate" in "".join(c.args()[:1]))


_RUNS_ANOTHER = re.compile(r"python[\d.]*|uvx?|pipx|npx|run|node|bash|sh|poetry|pdm|hatch")


def starts(c: Simple) -> tuple[str, ...]:
    """The program and its subcommand: `demo` and `serve` for `demo serve
    --port 9000`, and with `uvx`, `uv run` or `python -m` before them."""
    words = [w.text for w in c.words]
    while words and (words[0].startswith("-") or _RUNS_ANOTHER.fullmatch(words[0])):
        words = words[1:]
    if not words:
        return ()
    return words[0].replace("_", "-"), *takewhile(lambda w: not w.startswith("-"), words[1:])


# Commands that set names for their own shell, and those that may set anything there.
_SETS_NAMES = {"alias", "read", "declare", "typeset", "readonly", "mapfile", "readarray"}
_SETS_ANYTHING = {"source", ".", "eval", "shopt"}
_ONLY_EXPORTS = re.compile(r"\bactivate\b|/\.cargo/env$|/\.local/bin/env$")
_FUNCTION = re.compile(r"^[^\S\n]*(?:function\s+([\w.:+-]+)|([\w.:+-]+)[ \t]*\([ \t]*\))", re.MULTILINE)
# It reads ~/.bashrc again (runner.py), which may set anything too.
_NEW_SHELL = re.compile(
    r"^(?:.*[;&|]\s*|[^\S\n]*)exec\s+(?:-l\s+)?(?:\"?\$\{?SHELL\b|(?:/\S*/)?bash\b)", re.MULTILINE)
_FIRST_SHELL = re.compile(r"(?:deactivate|popd|fg|bg|jobs|wait|disown)(?: |$)|cd -$|kill (?:-\S+ )*%")


def needs_first_shell(script: str, before: str) -> bool:
    """Whether commands may go wrong only because they run in a new shell, as
    in a second terminal, and not in the one where `before` ran. That has
    variables that aren't exported, aliases, functions and jobs of its own."""
    commands = commands_in(script)
    if "$!" in script or any(_FIRST_SHELL.match(" ".join(w.text for w in c.words)) for c in commands):
        return True
    if _NEW_SHELL.search(before):
        return True
    names, exported = {a or b for a, b in _FUNCTION.findall(before)}, set()
    for c in commands_in(before):
        words = {a.partition("=")[0] for a in c.args()}
        if c.name in _SETS_ANYTHING and not _ONLY_EXPORTS.search("".join(c.args()[:1])):
            return True
        if c.name == "export":
            exported |= words
        elif c.name in _SETS_NAMES:
            names |= words
        elif c.name == "for" or c.args()[:1] == ["-v"]:  # `printf -v x`
            names.update(c.args()[c.name != "for":][:1])
        elif not c.words:
            names |= {name for name, _ in c.assigns}
    names -= exported
    return bool(names.intersection(re.findall(r"\$\{?[#!]?(\w+)", script))
                or names.intersection(c.name for c in commands))


def assumed_product(tool: str) -> str | None:
    """Why a command that isn't there says nothing about the README, if so."""
    if _PYTHON.fullmatch(tool):
        return PYTHON_VERSION  # `python3.10 -m venv x`: it says which one you need
    return DOCKER if tool in _DOCKER else PRODUCT if tool in _PRODUCTS else None


# What only the reader has, so no run of unrot can tell how such a step goes.
ONLY_THE_READER = frozenset({PLACEHOLDER, SECRET, GPU, DOCKER, YOUR_FILE, PRODUCT, PROMPT, DISPLAY, SYSTEMD,
                             DEVICE, GIT_REPO, YOUR_PROJECT, YOUR_ENV, STAYS, EDITOR})

_ISNT_THERE = re.compile(
    r"no such (?:file|folder|directory|path)|not found|n't exist|not exist|not a (?:file|folder|directory)"
    r"|cannot (?:find|stat|open|read)|failed to open|can(?:'|\u2019)t (?:find|open|read)|FileNotFound"
    r"|could not (?:be )?(?:find|open|read)|\bno file at\b", re.IGNORECASE)
# Data by its name. A script, a template or a settings file is as likely part
# of the project, moved or never added.
_DATA = re.compile(
    r"[\w+-][\w.+-]*\.(?:csv|tsv|xlsx?|parquet|jsonl|ndjson|npy|npz|h5|hdf5|mat|pkl|pdf|docx?|pptx?|epub"
    r"|png|jpe?g|gif|webp|tiff?|bmp|svg|heic|mp[34]|wav|flac|ogg|m4a|mov|mkv|webm|avi|srt"
    r"|vcf|bcf|bam|sam|cram|bed|gtf|gff3?|fa|fasta|fna|faa|fai|fastq|fq|gb|gbk|pdb|cif|sdf|mol2?|smi|xyz"
    r"|nii|dcm|fits|mrc|las|laz|ply|stl|obj|step|dxf|shp|geojson|kml|gpx|nc|grib|tle|pcap|dump|lime|evtx|bak"
    r"|pth?|onnx|safetensors|gguf|ckpt|bib|eml|mbox|ics|ifc|h?26[45])"
    r"(?:\.(?:gz|bz2|xz|zst))?$", re.IGNORECASE)
_MAKES_IT = r"\b(?:writes?|creates?|generates?|saves?|saved|produces?|outputs?|exports?)\b[^\n]{0,80}"


# `cd my-app`: a project that the reader has.
_THEIR_FOLDER = re.compile(r"(?i)(?:my|your|existing|legacy)[-_][\w.-]+/?")
# Where a system puts disks and people's folders (not ours): no project has that.
_THEIR_DISK = re.compile(r"/(?:mnt|media|run/media|Volumes|Users|home(?!/ubuntu\b))/[^\s*]+")
# Folders that a project has itself: `demo run examples/a.md` may have been moved.
_OF_THE_REPO = re.compile(
    r"(?i)\.|(?:examples?|samples?|demos?|test\w*|fixtures?|scripts?|tools?|docs?|src|configs?|conf|data"
    r"|assets?|resources?|templates?|bench\w*|skills?|packages?|plugins?|tutorials?|notebooks?|recipes?"
    r"|golden|models?|out|outputs?|results?|reports?|build|dist|agents?|prompts?|workflows?|tasks?|schemas?"
    r"|specs?|evals?|commands|rules|apps?|lib|bin|static|public|migrations|deploy)(?![\w-])")
# What a tool may be given to work on: `demo build talk.md`. Not code or settings, nor what repos have.
_THEIRS = re.compile(
    r"(?!README|LICENSE|CHANGELOG|requirements)[A-Za-z][\w+-]*(?:\.[\w+-]+)*"
    r"\.(?!(?:py[cw]?|ipynb|[cm]?[jt]sx?|sh|bash|zsh|fish|ps1|bat|rb|rs|go|java|kts?|scala|clj|swift|dart|cs|fs"
    r"|[ch](?:pp|c|h|xx)?|lua|php|pl|zig|nix|jl|exs?|erl|hs|ml|sol|vue|svelte|s?css|proto|graphql|sql|hcl|tf"
    r"|ya?ml|toml|json|ini|cfg|conf|properties|env|lock|in|example|sample|template|tmpl|j2|service|db|sqlite3?"
    r"|log|out|com|org|net|io|dev|ai|app)$)"
    r"(?:[A-Za-z]\w{1,9}|\d{3})$")
# Code: `demo -w script.sh`.
_SOURCE = re.compile(r"(?!test_|(?:\w*[_.-])?(?:examples?|samples?|demo|test|setup|config|settings|manage)\b)"
                     r"[A-Za-z][\w-]*\.(?:sh|bash|py|[jt]sx?|c|cc|cpp|h|hpp|cs|rs|go|java|kt|rb|php|pl|lua|swift|asm|s|v|sv)")
# Whatever the project has, it wouldn't call a file of its own that: `demo -w script.sh`.
_ANY_SOURCE = re.compile(r"(?:script|snippet|source|code|program|input|file)\d*\.\w+")
# JSON, XML and SQL hold data as often as settings: `demo import trace.json`.
_RECORDS = re.compile(r"(?!(?:\w*[_.-])?(?:config\w*|conf|settings?|package|manifest|schema|tsconfig|spec"
                      r"|examples?|samples?|demo|test)\b)[A-Za-z][\w-]*\.(?:json|xml|sql)", re.IGNORECASE)
# `demo convert IMAGE OUT_DIR`: words that say what they stand for. `BUILD` or `AAPL` may be meant.
_BLANK = re.compile(r"FILE(?:NAME)?|PATH|FOLDER|DIR(?:ECTORY)?|INPUT|IMAGE|VIDEO|AUDIO|DOCUMENT"
                    r"|DATASET|SNAPSHOT|[A-Z]+(?:_[A-Z]+)*_(?:FILE|PATH|FOLDER|DIR|LIST|IMAGE)")
# `curl -F "file=@report.pdf"`, whose error doesn't name the file
_CURL_CANT_READ = "curl: (26) Failed to open/read local data"
_UPLOAD = re.compile(r"[\w.-]+=@(?:\./)?([^;/]+)(?:;.*)?")
_SAMPLE = re.compile(r"example|sample|demo|test|toy", re.IGNORECASE)
_RUNS_IT = {"run", "start", "serve", "up", "launch", "deploy", "train", "build", "new", "init", "create"}
# What a program says of a file or folder that it was given and can't use, but not of one that it writes,
# nor of a word that it doesn't expect.
_NO_USE = re.compile(r"(?!.*(?:\b(?:writ\w*|creat\w*|sav(?:e|ing)|already|denied|permissions?"
                     r"|unexpected|unknown|unrecogni[sz]ed|(?:un)?support(?:ed)?|options?|command)\b"
                     r"|(?<!not )\bexists?\b)).*(?:\b(?:error|no|not|cannot|invalid)\b|n['\u2019]t\b)",
                     re.IGNORECASE)
_OF_A_FILE = re.compile(r"file|path|director|folder|open|read", re.IGNORECASE)


_GO_MAIN = re.compile(r"^[ \t]*package main\b", re.MULTILINE)


def _go_program(c: Simple, errors: list[str]) -> str | None:
    """The folder of a Go program that go didn't find: `go run ./cmd/app`."""
    folders = [a.removeprefix("./").rstrip("/") for a in c.args() if a.startswith("./")]
    return next((f for f in folders if c.name == "go" and any(
        f"/{f}: directory not found" in line for line in errors)), None)


def readers_file(command: str, output: list[str], in_repo: bool = True, above: str = "") -> str | None:
    """The file of the reader's own that a failed command didn't find: data
    by its name (`demo run scan.vcf`), something in their home folder
    (`cd ~/projects/app`) or on a disk of theirs (`/media/x/y`), a project of
    theirs (`cd my-app`), or what an installed tool is to work on (`demo build
    talk.md`, `demo check ./site`, `demo show IMAGE`), unless it is code or settings. The error has to
    name it, but curl's doesn't. `in_repo`: the README's reader has a copy of the project. Of Go code
    only a program, if the README shows one `above`, for the reader to write."""
    errors = [line[:_LINE_CHARS] for line in output[-_LAST_LINES:] if _ISNT_THERE.search(line[:_LINE_CHARS])]
    last = next((line.rstrip(" .'\"/") for line in reversed(output) if line.strip()), "")[:_LINE_CHARS]
    if not errors and not _NO_USE.match(last):
        return None
    for _, commands in commands_by_line(split_lines(command)):
        for c in commands:
            for flag, word in pairwise(["", *c.args(), *(value.text for _, value in c.assigns)]):
                word = word.replace("$HOME/", "~/")
                path = (word.rpartition("=")[2] if word.startswith("-") or "=~/" in word else word
                        ).removeprefix("./")
                if upload := c.name == "curl" and errors and _CURL_CANT_READ in errors[-1] and (
                        _UPLOAD.fullmatch(word)):
                    path = upload[1]
                home = re.match(r"~/[^\s.]", path) is not None
                name = path[2:] if home else path
                theirs = _DATA.match(name) or _THEIR_DISK.fullmatch(name) or (
                    re.fullmatch(_DEVICE_FILE, name)) or (c.name == "cd" and _THEIR_FOLDER.fullmatch(name))
                if (home or theirs) and (upload or any(name in line for line in errors)):
                    return path
                # "demo: error: /home/x/plugins", whatever else it says
                if home and last.endswith(f"/{name.rstrip('/')}") and _NO_USE.match(last) and not (
                        writes_to(flag, word)):
                    return path
            if _GO_MAIN.search(above) and (program := _go_program(c, errors)):
                return program
            for path in given_to_tool(c):
                name = path.removeprefix("./").rstrip("/")
                base = name.rpartition("/")[2]
                # After a `git clone`, `demo import flow.json` or `psql -f init.sql` is likely the project's.
                data = _DATA.match(base) or name == base and (
                    not in_repo and _RECORDS.fullmatch(name)
                    or _SOURCE.fullmatch(name) and (not in_repo or _ANY_SOURCE.fullmatch(name))) and (
                    not _RUNS_IT.intersection(starts(c)))
                # `demo train data/x.csv` may be a file that the project has moved.
                if (in_repo or not data or name != f"data/{base}" or _SAMPLE.search(base)) and (
                        _OF_THE_REPO.match(name) if "/" in path
                        else not (data or _THEIRS.match(name) or _BLANK.fullmatch(name))):
                    continue
                if "." in base and not (data or _THEIRS.match(base)):
                    continue
                named = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
                # "x.xlsx not found", "./site does not exist": its name says that it is a file.
                a_file = path[0] in "./" or _DATA.match(base)
                if any(named.search(line) and (a_file or _OF_A_FILE.search(line)) for line in errors):
                    return path
    return None


# Records and settings that a tool is given, by a name that a project wouldn't have: `demo lint jobs.yaml`.
_ANY_RECORDS = re.compile(
    r"(?!(?:[\w-]*[_.-])?(?:config\w*|conf|settings?|package|manifest|schema|\w*project|tsconfig|spec"
    r"|requirements)\b)[A-Za-z][\w.-]*\.(?:json|ya?ml|toml|xml|sql|properties)", re.IGNORECASE)


# Subcommands that may leave a file by a name that the README doesn't tell.
_MAKES_SOME = {"init", "new", "create", "make", "export", "generate", "record", "dump", "save", "setup",
               "scaffold", "build", "download"}


def may_have_made(path: str, command: str, before: str) -> bool:
    """Whether one of the commands `before` may have left the `path` that a failed command didn't
    find, by another name: a `git clone`, a `mkdir`, or the same tool, if it makes something (`demo
    init`, `demo scan -o x.yaml`). Then the README may have the wrong name. In the reader's home
    folder a clone or a folder has to be there too, and a tool keeps folders, not `~/talk.md`."""
    earlier = commands_in(re.sub(r"(?m)^[ \t]*[$%>] ", "", before))
    home = path.startswith("~/")
    here = not home or any(c.name == "cd" and c.args() in ([], ["~"], ["$HOME"]) for c in earlier)
    tools = {starts(c)[:1] for c in commands_in(command)} if not home or "." not in path else set()
    return any((c.name == "mkdir" or c.name == "git" and "clone" in c.args()) and (
                   here or any(a.startswith(("~/", "$HOME/")) for a in c.args()))
               or (words := starts(c))[:1] in tools and (
                   not _MAKES_SOME.isdisjoint(words[1:3]) or bool(written_by(c)))
               for c in earlier)


def only_given(command: str, output: list[str], readme: str) -> str | None:
    """The file or folder that a failed command didn't find, if all that the README does with it
    is to give it to that tool (`demo lint jobs.yaml`, `demo scan ./photos`): nothing says where it
    would come from, so it is the reader's. Not code, nor what a project has itself."""
    errors = [line for ln in output[-_LAST_LINES:] if _ISNT_THERE.search(line := ln[:_LINE_CHARS])
              and _OF_A_FILE.search(line)]
    for c in commands_in(command) if errors else ():
        for path in given_to_tool(c, generates=True):
            name = path.removeprefix("./").rstrip("/")
            base = name.rpartition("/")[2]
            if _SAMPLE.search(base) or (_OF_THE_REPO.match(name) if "/" in path else "." not in name):
                continue
            if "." in base and not (_DATA.match(base) or _THEIRS.match(base) or _ANY_RECORDS.fullmatch(base)
                                    and not _RUNS_IT.intersection(starts(c))):
                continue
            named = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
            if any(map(named.search, errors)) and all(
                    _only_gives(line, base, starts(c)[:2])
                    for line in readme.replace("\\\n", " ").split("\n") if base in line):
                return path
    return None


def _only_gives(line: str, base: str, called: tuple[str, ...]) -> bool:
    """Whether a line of a README names a file only where a command gives it to the tool that was
    `called`, by an option if by another subcommand (`demo make jobs.yaml`), and not in the text
    around `code`."""
    named = re.compile(rf"(?<![\w-]){re.escape(base)}(?![\w-]|\.\w)")
    code = re.findall(r"`([^`\n]+)`", line)
    for part in [*code, re.sub(r"`[^`\n]+`", "", line)] if code else [re.sub(r"^\s*[$%>] ", "", line)]:
        if not named.search(part):
            continue
        times = 0
        for c in commands_in(part):
            given = [a.rstrip("/").rpartition("/")[2] for a in given_to_tool(c, generates=True)]
            if base not in given or starts(c)[:1] != called[:1]:
                continue
            if starts(c)[:2] != called and not any(
                    b.rstrip("/").endswith(base) and (a.startswith("-") or b.startswith("-"))
                    for a, b in pairwise(["", *c.args()])):
                return False
            times += given.count(base)
        if times != len(named.findall(part)):
            return False
    return True


# What a file that the README shows leaves to fill in: `open("PATH_TO_FILE")`
_TO_FILL_IN = re.compile(r"(['\"])((?:PATH_TO|YOUR)_[A-Z_]+)\1")
# `demo list DATABASE`, but `demo quote AAPL` and `demo --level ERROR` may mean just that.
_CAPS = re.compile(r"[A-Z]{3,}(?:[-_][A-Z]+)*")
_OF_WHAT = re.compile("[-_](?:id|name|key)$")
_ISNT_KNOWN = re.compile(rf"{_ISNT_THERE.pattern}|\bunknown\b|\bno such\b", re.IGNORECASE)


def stand_in(command: str, output: list[str]) -> str | None:
    """The word in capitals that a failed command was given as it is, for the reader's own
    ("No such command 'COMMAND'", "unknown step type 'TYPE'"), and that its error says isn't
    there. The error or the command has to say before it what it stands for, and the command's own
    name doesn't. Or `PATH_TO_FILE` in quotes, from wherever it is."""
    last = next((line[:_LINE_CHARS] for line in reversed(output) if line.strip()), "")
    if (m := _TO_FILL_IN.search(last)) and _ISNT_THERE.search(last):
        return m[2]
    errors = [line[:_LINE_CHARS] for line in error_lines(output) if _ISNT_KNOWN.search(line[:_LINE_CHARS])]
    for c in commands_in(command):
        for n, word in enumerate(c.words[1:], 1):
            if word.quoted or not _CAPS.fullmatch(word.text) or c.words[n - 1].text.startswith("-"):
                continue
            before = " ".join(w.text for w in c.words[:n] if not w.text.startswith("-"))
            whole = word.text.lower()  # `TASK-ID` is a task's, but `TASK-ALPHA` is one
            says = {whole, *(re.split("[-_]", whole) if _OF_WHAT.search(whole) else ())} - {c.name.lower()}
            for line in errors:
                m = re.search(rf"(?<![\w-]){re.escape(word.text)}(?![\w-])", line)
                if m and says.intersection(re.findall(r"[a-z]{3,}", f"{before}\n{line[:m.start()]}")):
                    return word.text
    return None


_LACKS_CONFIG = re.compile(r"\bconfig(?:uration)?(?: file)?\b", re.IGNORECASE)
_CONFIG_FILE = r"[\w./~-]*\.(?:ini|ya?ml|toml|json|cfg|conf)\b"
# "Create `~/.config/demo.yaml`.", "It will generate a `demo.ini`", and a block that starts with its name
_HAS_CONFIG = re.compile(
    rf"\b(?i:(?:creat|generat|sav|writ)(?:e[sd]?|ing))\b(?:(?!\.\s|\bfrom\b|\breads?\b)[^\n]){{0,60}}?"
    rf"(?<![\w./~-])({_CONFIG_FILE})"
    rf"|^[^\w\n]{{0,9}}#[ \t]*({_CONFIG_FILE})[ \t]*$", re.MULTILINE)
# "Create x", "you need to create x", but not "it will create x"
_TELLS_READER = re.compile(
    r"(?:\b[Yy]ou(?:['\u2019]ll| (?:will|can|must|should|may|also|(?:need|have|want) to))+ "
    r"|\b(?:[Pp]lease|(?:Then|First|Now),?) )(?:create|generate|save|write)\Z"
    r"|(?:Create|Generate|Save|Write)\Z")
_DOESNT = re.compile(r"(?:\b(?:no|not|never|without)\b|n['\u2019]t\b)[^.,;:\n]*\Z", re.IGNORECASE)
_BY_ITSELF = re.compile(r"\bfirst (?:run|start|use|time|launch)\b|\bautomatically\b", re.IGNORECASE)
_WITH = re.compile(r"[^\w\n]*(?:with|using|via|by running)(?: the)? (`[^`\n]+`)")


def _programs(prose: str) -> list[str]:
    """The programs in backticks, each with the word after it: `demo login --all` is "demo login"."""
    plain = re.compile(r"[A-Za-z][\w./-]*").fullmatch
    return [" ".join(takewhile(plain, code.split()[:2])) for code in re.findall(r"`([^`\n]+)`", prose)
            if not re.fullmatch(_CONFIG_FILE, code)]


def _left_to_make(m: re.Match[str], prose: str, ran: str) -> bool:
    """Whether the text tells its reader to make the settings file that `m` found, or names in
    the same paragraph the program that makes it, and that isn't in the commands that `ran`."""
    if m[2]:
        return True
    verb = re.match(r"\w+", m[0])
    before = prose[max(m.start() - _LINE_CHARS, 0):m.start()].rpartition("\n\n")[2]
    if verb is None or _DOESNT.search(before[-80:]):
        return False
    makers = _programs(before)
    if told := _TELLS_READER.search(before[-80:] + verb[0]) is not None:
        by = _WITH.match(prose, m.end())
        makers = _programs(by[1]) if by else []
    elif _BY_ITSELF.search(before.rpartition(". ")[2] + prose[m.start():m.end() + 80].partition("\n")[0]):
        return False
    return (told or makers != []) and all(
        p and not (p in ran and re.search(rf"(?<![\w-]){re.escape(p)}(?![\w-])", ran)) for p in makers)


def lacks_config(command: str, output: list[str], prose: str, before: str) -> str | None:
    """The settings file that the README's text above has its reader make, or a program that
    isn't in the commands `before` ("run `demo-login`, which will generate a `demo.ini`"), if
    the last thing a failed command says is that it has no configuration. Not one that it names."""
    end = [line[:_LINE_CHARS] for line in output if line.strip()][-4:]  # it may list where it looked
    at = next((n for n, ln in enumerate(end) if _LACKS_CONFIG.search(ln) and _ISNT_THERE.search(ln)), None)
    last = "" if at is None else "\n".join(end[at:])
    if not last or _SETS_UP.search(before) or any(
            re.search(rf"(?<![\w-]){re.escape(a)}(?![\w-])", last) for c in commands_in(command)
            for a in c.args() if "." in a):
        return None
    ran = f"{before}\n{command}"
    said = {path.rpartition("/")[2] for path in re.findall(rf"{_CONFIG_FILE}|[\w.~-]*/[\w./~-]+", last)
            if not re.fullmatch(r"/home/ubuntu/[\w.-]+", path)}  # where it runs
    return next((name for m in reversed([*_HAS_CONFIG.finditer(prose)]) if (
        base := (name := m[1] or m[2]).rpartition("/")[2]) not in before and (not said or base in said)
        and _left_to_make(m, prose, ran)), None)


# Python's modules for Windows' own functions, and the packages that have them
_WINDOWS_MODULE = re.compile(r"\bNo module named '(?:pythoncom|pywintypes|win32\w+|winreg|_winapi|msvcrt)'")
_WINDOWS_PACKAGE = re.compile(
    r"\b(?:no matching distributions available for your environment:\s+|No matching distribution found for )"
    r"(pywin32|pypiwin32|pywinpty)\b")
_FOR_WINDOWS = re.compile(
    r"\b(?:[Oo]nly (?:works|runs|available|supported)(?: on)?|(?:works|runs|supported|available) only on"
    r"|[Rr]equires(?: Microsoft)?) Windows\b(?! or\b)|\bWindows[- ]only\b")
# "Demo is not a Windows-only tool", "it no longer requires Windows"
_NOT_NOW = re.compile(r"(?:\b(?:not|never|no longer)|n['\u2019]t)(?: \w+){0,2} \Z", re.IGNORECASE)


def for_windows(output: list[str], readme: str) -> bool:
    """Whether a command lacks what only Windows has, and the README says that it is for Windows.
    A module has to be the last thing that it lacks. A package may be for a part of the project,
    so the README has to name it on the same line."""
    last = next((line[:_LINE_CHARS] for line in reversed(output) if line.strip()), "")
    package = _WINDOWS_PACKAGE.search("\n".join(output))
    if package is None and not _WINDOWS_MODULE.search(last):
        return False
    return any((package is None or re.search(rf"(?<![\w-]){package[1]}(?![\w-])", line)) and any(
        not _NOT_NOW.search(line[max(m.start() - 40, 0):m.start()]) for m in _FOR_WINDOWS.finditer(line))
        for line in readme.split("\n"))


_IS_THERE = re.compile(r"(?<![\w./-])([\w-][\w.-]*\.\w+)[`'\"]? already exists\b", re.IGNORECASE)


def starts_own_project(command: str, output: list[str], before: str) -> bool:
    """Whether `uv init` failed because it ran in the project's copy, which has the file that it
    makes: a reader starts a project of theirs. Not if `before`, the commands above, has it too,
    or goes to a clone."""
    first = next((c for c in reversed(commands_in(command))), None)
    if first is None or first.name != "uv" or first.args()[:1] != ["init"] or re.search(
            r"\bcd ", before.partition("git clone ")[2]) or re.search(r"(?<![\w./-])uv init\b", before):
        return False
    made = [m[1] for line in error_lines(output) if (m := _IS_THERE.search(line[:_LINE_CHARS]))]
    return any(name not in before for name in made)


# A program as a project's releases have it: `demo-linux-amd64`, `demo-1.2-x86_64.AppImage`.
_RELEASED = re.compile(
    r"[\w+-][\w.+-]*?(?:[-_](?:linux|manylinux)\w*(?:[-_.](?:x86_64|x64|amd64|aarch64|arm64|musl|gnu))?"
    r"(?:\.(?:tar\.\w+|tgz|zip|deb))?|\.AppImage)", re.IGNORECASE)
_BY_HAND = re.compile(r"\bdownload(?:ed|ing|s)?\b|\breleases\b|\b(?:latest|get the) release\b", re.IGNORECASE)
_GETS = re.compile(r"\b(?:curl|wget|aria2c)\b")


def by_hand(command: str, output: list[str], prose: str, commands: str = "") -> str | None:
    """The release file (`chmod +x demo-linux-amd64`) that a failed command didn't find, if the
    `prose` above it has the reader download it. If one of the `commands` so far gets a release,
    one of the two names may be wrong."""
    errors = [line for line in output[-_LAST_LINES:] if _ISNT_THERE.search(line[:_LINE_CHARS])]
    gets = any("gh release download" in line or _GETS.search(line) and (
        "/releases/" in line
        or any(_RELEASED.fullmatch(w.strip("\"'").rpartition("/")[2]) for w in line.split()))
               for line in commands.replace("\\\n", " ").split("\n"))
    if gets or not _BY_HAND.search(prose):
        return None
    return next((name for _, commands in commands_by_line(split_lines(command)) for c in commands
                 for w in c.words if len(name := w.text.removeprefix("./")) < 200
                 and _RELEASED.fullmatch(name) and any(name in line for line in errors)), None)


# "Unknown theme: 'night'"
_UNKNOWN = re.compile(rf"{_ISNT_THERE.pattern}|\bunknown\b", re.IGNORECASE)
_NOT_A_THING = re.compile(r"\b(?:command|subcommand|option|argument|flag|module|package)s?\b", re.IGNORECASE)
# "Run `", "Please initialize it by running", but not after what went wrong ("Next: run"), nor in passing.
_TELLS_TO = (r"^(?!\W*(?:info|debug|tip|hint|next)\b)[^\n]*\b(?:run|running|first|start with)\b:?"
             r"(?: (?!or\b)\w+){0,2}[\s`'\"]{1,4}(?:\$ )?")
_CALLED = re.compile(r"-n|--(?:\w+-)?name")
_ADDS = re.compile(r"(?:add|create|init|new)(?:-[a-z]+)*")
_NAMES = re.compile(r"[A-Za-z][\w-]{2,}")
_NOBODY_ANSWERS = re.compile(
    r"\bconnection refused\b|\bcouldn't connect to server\b|\berror 111\b", re.IGNORECASE)
_HERE_AT = re.compile(r"\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0)\b(?:[:, ]|port[ =])*(\d{2,5})\b")
_SERVES = re.compile(r"(?:serve|start|runserver)\b")
_NAMED_SERVER = re.compile(r"http\.server|[\w.-]+-server")
# "npm notice To update run: npm install -g npm@11": of the installer, not of what failed.
_NOTICE = re.compile(r"\s*(?:\[notice\]|npm notice\b)")
_INSTALLERS = {"pip", "pip3", "npm", "pnpm", "yarn"}
_GIVES_PORT = re.compile(  # in "6380:6379" the first, which is this machine's
    r"(?<![\w.])(?<!\d:)(?:\d{1,3}(?:\.\d{1,3}){3}:)?(\d{4,5})(?=:\d|\s|$)|--port[ =](\d+)")


def _starts_server(c: Simple) -> bool:
    """`demo serve`, `npm run start`, `docker compose up -d`; not `demo login # sign up`."""
    words, args = starts(c), c.args()
    if c.name == "docker-compose" or c.name in ("docker", "podman") and args[:1] == ["compose"]:
        return "up" in args
    if c.name in ("docker", "podman") and args[:1] == ["run"]:
        return True
    if words[1:2] == ("run",):
        words = words[1:]
    return words[:1] in (("uvicorn",), ("gunicorn",)) or any(map(_SERVES.match, words[1:3])) or (
        re.match(r"(?:up|server)\b", "".join(words[1:2])) is not None)


def _is_reached(c: Simple) -> bool:
    """Whether what a container serves is for this machine: not `docker run -d redis`, which opens
    no port here, nor `docker compose up -d db`, which may be another one than what is asked."""
    args = c.args()
    if c.name not in ("docker", "podman", "docker-compose"):
        return True
    if "up" in args:
        return all(a.startswith("-") for a in args[args.index("up") + 1:])
    return any(re.match(r"-[a-zA-Z]*[pP]|--publish|--net", a) for a in args)


def runs_server(commands: list[Simple]) -> bool:
    """Whether one of these may be a server, which `demo-server --port 80` also is."""
    return any(_starts_server(c) or _NAMED_SERVER.fullmatch("".join(starts(c)[:1])) for c in commands)


@lru_cache(maxsize=1000)  # asked of every step that wasn't run, for each failure after it
def _would_leave(undone: str) -> tuple[list[tuple[str, ...]], set[str], str | None]:
    """What commands that weren't run would have left: the commands as an error names them
    (`demo init`), the files and what has a name, and the commands that start servers."""
    names, made = [], set[str]()
    missed = commands_in(undone)
    for c in missed:
        words = starts(c)
        called = words[:3 if words[1:2] == ("compose",) else 2]
        if len(called) > 1 and all(map(_NAMES.fullmatch, called)) and called[0] not in _INSTALLERS:
            names.append(called)
        adds = next((i for i, word in enumerate(words[1:4], 2) if _ADDS.fullmatch(word)), len(words))
        named = {*words[adds:], *(b.text for a, b in pairwise(c.words) if _CALLED.fullmatch(a.text))}
        made |= {a for a in named if _NAMES.fullmatch(a) and not _OF_THE_REPO.match(a)}
        made |= {w for a in written_by(c) if (w := a.removeprefix("./").rstrip("/"))}
    servers = [" ".join(w.text for w in c.words) for c in missed if _starts_server(c) and _is_reached(c)]
    return names, made, "\n".join(servers) if servers else None


def waits_for(undone: str, command: str, output: list[str], serving: bool) -> bool:
    """Whether a failed command's error says that it lacks what the commands `undone`, which
    weren't run, would have left: it names one of them ("Run `demo init` first"), a file or folder
    that they write (`-o rules.csv`) or something in it, or what they give a name to (`demo add
    night x.png`), or nothing answers on this machine, where they start a server. `serving`: one of
    the README's runs, so another may be the mistake."""
    lines = [line[:_LINE_CHARS] for line in output[-_LAST_LINES:] if not _NOTICE.match(line)]
    text = "\n".join(lines)
    names, made, servers = _would_leave(undone)
    failed = commands_in(command)
    itself = {starts(c)[:2] for c in failed}
    for words in names:
        if words[:2] in itself or words[-1] not in text:
            continue
        name = rf"(?<![\w./-]){re.escape(' '.join(words))}(?![\w-])(?! +(?:--help|-h)\b)"
        m = re.search(rf"(?i:{_TELLS_TO}){name}|{name}[`'\"]? first\b", text, re.MULTILINE)
        if m and not _WENT_WRONG.search(text[m.end():].partition("\n")[2]):
            return True
        if words[:1] in {w[:1] for w in itself} and re.search(  # "run `reindex` first"
                rf"\brun [`'\"]{re.escape(words[1])}[`'\"] first\b", text):
            return True
    given = {a.rpartition("=")[2].removeprefix("./").rstrip("/") for c in failed for a in c.args()
             if c.name != "cd"}
    given -= {a for c in failed for a in (c.name, *c.args()[:1])
              if "/" not in a and a.replace("_", "-") in starts(c)[:1]}
    for name in {a for a in given if a in made or "/" in a and a.partition("/")[0] in made}:
        asked = re.compile(rf"(?<![\w-]){re.escape(name)}(?![\w-])")
        if any(asked.search(ln) and _UNKNOWN.search(ln) and not _NOT_A_THING.search(ln) for ln in lines):
            return True
    if serving or servers is None or runs_server([c for c in failed[:-1] if not c.piped]):
        return False
    said = error_lines(output)
    if any(map(_TRACEBACK.match, output)):
        said = said[:1]  # another error than that one may be a crash
    asked_on = {m[1] for m in _HERE_AT.finditer(f"{text}\n{command}")}
    if not asked_on or not any(_NOBODY_ANSWERS.search(line[:_LINE_CHARS]) for line in said):
        return False
    ports = {m[1] or m[2] for m in _GIVES_PORT.finditer(servers)}
    return not ports or not asked_on.isdisjoint(ports)


# `/path/to/scan.vcf`
_STANDS_FOR = re.compile(r"(?:/|\./)?path/(?:\S*/)?([\w.-]+\.\w+)")


def lacks_same_file(undone: str, command: str, output: list[str], stands_for: bool) -> bool:
    """Whether a failed command didn't find a file that the commands `undone`, which lacked one of
    the reader's, were given too: `scan.vcf`, or `stands_for`, the name in `/path/to/scan.vcf`.
    Not code or settings."""
    errors = [line[:_LINE_CHARS] for line in error_lines(output) if _ISNT_THERE.search(line[:_LINE_CHARS])]
    missed, given = ({a.rpartition("=")[2].removeprefix("./") for c in commands_in(script) for a in c.args()}
                     for script in (undone, command))
    if stands_for:
        missed = {m[1] for a in missed if (m := _STANDS_FOR.fullmatch(a))}
    return any((_DATA.match(a) or _THEIRS.match(a) or _RECORDS.fullmatch(a))
               and any(re.search(rf"(?<![\w-]){re.escape(a)}(?![\w-])", line) for line in errors)
               for a in given & missed)


# What a program keeps for itself, and its commands that make it.
_KEEPS = {
    r"index(?!\.)": {"index", "reindex"}, "config(?:uration)?": {"init", "setup", "configure", "config"},
    "(?:connection|session)s?": {"login", "connect", "init"}, "daemon": {"run", "start", "serve", "daemon"},
    "runs?": {"run", "start"}}
# "No saved connection", "Main config file not found", "demo is not set up yet"
_NOT_KEPT = [(makers, re.compile(
    rf"\bno (?:\w+ ){{0,2}}{what}\b(?!:| (?:option|key|value|setting|command)\b)"
    rf"|\b{what}(?: file)? (?:is |was )?(?:not found|missing|does(?: not|n't) exist)\b"
    + (r"|^(?:error: )?(?:[\w-]+ is )?not (?:set up|configured)\b" if "setup" in makers else ""),
    re.IGNORECASE))
    for what, makers in _KEEPS.items()]
_SAYS_RUN = re.compile(
    r"\brun\b:?\s+(?!is\b)[`'\"]?(?:\$ )?([\w-]+(?: -{0,2}[a-z][\w-]*)?)|`([\w-]+ [a-z][\w-]*)",
    re.IGNORECASE)


def not_set_up(undone: str, command: str, output: list[str]) -> bool:
    """Whether a failed command ends by saying that what its program keeps for itself isn't there
    yet (its settings, its index, a session), and one of the commands `undone` would have made it.
    Not if it says to run another command, or what is missing is named in the failed command:
    either may be the README's mistake."""
    lines = error_lines(output)
    last = (lines or [""])[-1][:_LINE_CHARS]
    makers = set[str]().union(*(some for some, says in _NOT_KEPT if says.search(last)))
    if not makers or _NOT_IT.search(last):
        return False
    missed = [w for c in commands_in(undone) if (w := starts(c)) and w[0] not in _INSTALLERS | KNOWN]
    told = {m[1] or m[2] for line in lines for m in _SAYS_RUN.finditer(line[:_LINE_CHARS])}
    if not told <= {name for w in missed for name in (w[0], " ".join(w[:2]))}:
        return False

    def makes(program: str, w: tuple[str, ...]) -> bool:
        if w[0].startswith(f"{program}-"):  # `demo-init`
            return w[0].removeprefix(f"{program}-") in makers
        return w[1:2] != () and w[1] in makers and (  # `demo init`, also for `demo-server`
            program.replace("-", "").startswith(w[0].replace("-", "")))
    given = {a.rpartition("=")[2] for c in commands_in(command) for a in c.args()}
    return any(makes(p[0], w) for c in commands_in(command) if (p := starts(c)) for w in missed) and not any(
        re.search(rf"(?<![\w-]){re.escape(a)}(?![\w-]|\.\w)", last) for a in given if len(a) > 2)


def file_not_found(command: str, error: str) -> str | None:
    """The file that a program was given and says isn't there, by whatever name it has:
    "File talk not found.", "No talk.dat detected", but not "No plugins found". Not one that
    the project should have itself, nor its "template folder basic"."""
    for _, commands in commands_by_line(split_lines(command)):
        for word in (a for c in commands for a in c.args() if len(a) > 2 and not a.startswith("-")):
            path = word.removeprefix("./").rstrip("/")
            base = path.rpartition("/")[2]
            if ("/" in path or "." not in path) and _OF_THE_REPO.match(path) or "." in base and not (
                    _DATA.match(base) or _THEIRS.match(base)):
                continue
            name = rf"['\"]?{re.escape(word)}(?![\w/-])['\"]?"
            says = (rf"(?i:(?<![a-z] )\b(?:(?:the|input) )?(?:file|folder|directory) ){name}"
                    rf"(?i: (?:was |is )?(?:not found|missing)| (?:does not|doesn't) exist)")
            if "." in word or "/" in word:
                says += rf"|\b[Nn]o {name}(?i: (?:was )?(?:found|detected))|(?i:\bnot found: ){name}"
            if re.search(says, error[:_LINE_CHARS]):
                return word
    return None


_SHOW_FILES = {"awk", "bat", "cat", "egrep", "fgrep", "grep", "head", "journalctl", "less", "more", "sed",
               "tac", "tail", "zcat", "zgrep"}


def shows_files(command: str) -> bool:
    """Whether a command ends with one that only shows what a file has, errors and all:
    `cat x.log | grep -i error`, but not `demo | tail`."""
    found = commands_in(command)
    return bool(found) and all(c.name in _SHOW_FILES for c in (
        found[-1], *takewhile(lambda c: c.piped, reversed(found[:-1]))))


# "Error: ./tests/cases/bad.md: not valid"
_OF_ITS_TESTS = re.compile(r"(?<![\w./-])(?:\./)?tests?/[\w./-]*\w\.\w+")


def without_test_files(command: str, output: list[str]) -> list[str]:
    """The output of a command that was given all of the project's folder (`find . -exec demo {} \\;`),
    without what it says of files in the tests' folder: they may be wrong on purpose."""
    if not any(a in (".", "./") for c in commands_in(command) for a in c.args()):
        return output
    return [ln for ln in output if not _OF_ITS_TESTS.search(ln[:_LINE_CHARS]) or _ISNT_THERE.search(ln)]


_NO_MAIL = re.compile(
    r"(?=.*\b(?:(?:could not|cannot|can't|failed to|unable to) connect|connection refused)\b)"
    r".*?\b(SMTP|IMAP)\b",
    re.IGNORECASE)


def lacks_mail_server(error: str, readme: str) -> bool:
    """Whether a program couldn't reach the mail server that the README has as a setting: `smtp_host`."""
    m = _NO_MAIL.match(error[:_LINE_CHARS])
    return m is not None and re.search(
        rf"(?<![A-Za-z])(?:{m[1]}|e?mail)_(?:host|server)(?![A-Za-z])", readme, re.IGNORECASE) is not None


# What makes a whole folder, whatever its parts are called: `demo init`, `npx create-demo`.
_SETS_UP = re.compile(r"(?<![\w./-])(?:init|new|create(?:-[\w-]+)?|startproject|scaffold|generate"
                      r"|cookiecutter|copier)(?![\w./-])")
# "Save this as `talk.dat`:" is for the reader to do, and "it creates a `talk.dat`" isn't.
_TOLD = re.compile(r"Save (?:this|it|the following)\b")
# The last command above gets a folder, so `cd my-app` right after it is where it should be.
_JUST_GOT = re.compile(r"\b(?:git clone|gh repo clone|degit|unzip|tar)\b[^\n]*\s*\Z")


def made_above(path: str, commands: str, prose: str) -> bool:
    """Whether the README has the reader make this file, or its folder,
    above: a command names it (or code without its ending) or sets up a project, or the text says that one
    writes it."""
    home = "/".join(path.split("/")[:2]) if path.startswith("~/") else path
    if _THEIR_FOLDER.fullmatch(path) and _JUST_GOT.search(commands):
        return True
    if re.match(r"(?i)(?!~|existing|legacy)", path) and not _DATA.match(path) and (
            "/" in path or _THEIR_FOLDER.fullmatch(path)) and _SETS_UP.search(commands):
        return True
    if _SOURCE.fullmatch(path) and re.search(
            rf"(?<![\w-]){re.escape(path.partition('.')[0])}(?![\w-])", commands):  # `demo new talk`: talk.py
        return True
    return home in commands or any(not _TOLD.match(m[0]) for m in re.finditer(
        _MAKES_IT + re.escape(home), prose, re.IGNORECASE))


def makes_environment(commands: str) -> bool:
    """Whether a README's commands make a conda environment."""
    return _MAKES_ENV.search(commands) is not None


def chooses_python(commands: str, minor: int) -> bool:
    """Whether a README's commands make a conda environment with Python
    3.`minor`: `conda create -n x python=3.9`."""
    return any(_MAKES_ENV.match(f"{c.name} {' '.join(c.args()[:2])}") is not None
               and any(re.match(rf"python==?3\.{minor}(?!\d)", arg) for arg in c.args())
               for _, line in commands_by_line(split_lines(commands)) for c in line)


def in_new_folder(commands: str) -> bool:
    """Whether the README has the reader make a folder (`mkdir x`, `demo init
    x`) and go there: then it has to say how to set up a project or a Git
    repository in it, too."""
    made = {word for line in commands.split("\n") if (m := _MAKES_FOLDER.search(line))
            for word in line[m.end():].split()}
    return not made.isdisjoint(re.findall(r"\bcd ([\w./~-]+)", commands))


_MAKES_FOLDER = re.compile(rf"\bmkdir\b|{_SETS_UP.pattern}")


# How programs say that another one isn't there: "tmux is required but not installed", "The glab CLI is
# not on PATH", "adb not found. Install it from ...". "Package is not installed" names none.
_NAME = (r"(?<![\w./-])['\"`]?(?P<%s>Claude Code|(?!(?:or|is|was|are|it|th(?:is|at|ey|ese)|which|one|tools?"
         r"|packages?|programs?|commands?|scripts?|binary|executables?|files?|folder|directory|location|plugins?"
         r"|extensions?|modules?|models?|servers?|services?|config|library|dependency|environment|project)\b)"
         r"[a-z][\w+-]*)['\"`]?(?: (?:cli|compiler|binary|executable))?")
# Commands that only macOS has: no README for Linux can ask for them.
_MACS = {"say", "afplay", "osascript", "pbcopy", "pbpaste", "sips", "launchctl"}
_LACKS_PROGRAM = re.compile("|".join((
    _NAME % "path" + r",?(?: (?:is|was))?(?: required but)?(?: (?:is|was))? not "
                     r"(?:installed,? \(?or not |found )?(?:on|in) (?:your |the )?(?:system )?\$?path\b",
    r"^\W*(?:(?:error|fatal)\W+)?" + _NAME % "required"
    + r" is required but (?:is )?not installed\b(?![^\n]*\b(?:pip|run)\b)",
    # A Python package, as likely, unless it is a product.
    r"^\W*(?:(?:error|fatal)\W+)?" + _NAME % "none" + r" is not installed\b(?![^\n]*\b(?:pip|run)\b)",
    _NAME % "get" + r" (?:(?:is|was) )?not found[.;:] (?:please )?install\b",
    r"^FileNotFoundError: \[Errno 2\] No such file or directory: '(?P<run>[\w+-]+)'$",
    # PostgreSQL's own client.
    r"^\s*Is the (?P<server>)server running on that host and accepting TCP/IP connections\?",
)), re.MULTILINE | re.IGNORECASE)


_STARTS_PROGRAM = re.compile(r"\b(?:_execute_child|child_exception_type)\b")


def lacks_program(output: list[str]) -> str | None:
    """The program that a command says it needs and can't find: a tool, or
    PostgreSQL's server. Whether the README tells about it is another matter."""
    lines = [line[:_LINE_CHARS] for line in error_lines(output) if not _NOT_IT.search(line[:_LINE_CHARS])]
    m = _LACKS_PROGRAM.search("\n".join(lines))
    # Python says the same of a file, unless it was starting a program.
    if m is None or m["run"] and not any(_STARTS_PROGRAM.search(line) for line in output):
        return None
    if m["none"] and assumed_product(m["none"].lower()) is None:
        return None
    name = "PostgreSQL" if m["server"] is not None else (
        m["path"] or m["required"] or m["none"] or m["get"] or m["run"])
    if name[0].isupper() and assumed_product(name.lower()) is None and f"{name} CLI" in m[0]:
        name += " CLI"  # "Azure CLI was not found in PATH": it isn't enough that the README speaks of Azure
    return None if name.lower() in _MACS else name


# "Failed to connect to Blender: Connection refused", "Ollama is unreachable"
_DOESNT_ANSWER = re.compile(
    r"\b(?i:cannot|can't|could not|failed to|unable to) (?:connect to|reach) ([A-Z][\w+-]+(?: [A-Z]{2,}\b)?)"
    r"(?=:| at |[.]?$)|\b([A-Z][\w+-]+) is unreachable\b", re.MULTILINE)


def doesnt_answer(output: list[str]) -> str | None:
    """The program that a command says it can't reach. It may be a server of the project's own."""
    lines = [line[:_LINE_CHARS] for line in error_lines(output) if not _NOT_IT.search(line[:_LINE_CHARS])]
    m = _DOESNT_ANSWER.search("\n".join(lines))
    return m and (m[1] or m[2])


_LAST_LINES = 15  # how far up from the end an error can start
_LINE_CHARS = 1000  # a minified bundle in a stack trace is one long line

# A variable that holds a key to someone's service. Not PASSWORD, nor the
# SECRET_KEY of a web framework: the reader makes those up, so a README that
# doesn't say to set them is missing a step.
_KEY = (r"\b(?!(?:DJANGO_|FLASK_|APP_)?SECRET_KEY\b)(?:[A-Z][A-Z0-9_]*_)?"
        r"(?:API_?KEY|API_TOKEN|ACCESS_TOKEN|AUTH_TOKEN|TOKEN|ACCESS_KEY(?:_ID)?|SECRET_KEY|CLIENT_SECRET"
        r"|CREDENTIALS|(?<=_)APP_KEY|(?<=_)CLIENT_ID)\b")
_UNSET = (r"(?i:not (?:been )?(?:set|found|provided|defined|configured|specified)|n't (?:set|found|provided)"
          r"|missing|required|must be|undefined|unset|unbound|empty|absent)")
_SET_IT = (r"(?i:please|\bset (?:the|your|an?)\b|\bsetting\b|\bprovide\b|\bno\b|missing"
           r"|\bneeds?\b|\brequires?\b|\bnot configured:|\bneither\b)")
_KEY_WORDS = r"api[ _-]?(?:keys?|tokens?)"

# What Python says when a command (or a file) isn't there.
_NO_COMMAND = r"FileNotFoundError: \[Errno 2\] [^\n]*:"

# Not 172.16.0.0/12, where Docker has its containers.
_THEIR_NETWORK = r"(?:192\.168|10\.\d{1,3})(?:\.\d{1,3}){2}\b"

# "example.com" itself is there, and so is "www.example.com". A file may be called "x.example".
_EXAMPLE_HOST = (r"(?:(?<![\w.-])(?!www\.)(?:[a-z0-9-]+\.)+example\.(?:com|org|net|edu)"
                 r"|(?:(?<=://)|(?<= host: )|(?<= hostname ))(?:[a-z0-9-]+\.)+(?:example|invalid))"
                 r"(?![\w-]|\.\w)")
_NO_SUCH_HOST = (r"(?i:\bname or service not known\b|\bNameResolutionError\b|\bcould not (?:resolve|reach)\b"
                 r"|\bunable to resolve\b|\bfailed to resolve\b|\bname lookup failed\b|\bgetaddrinfo\b)")

_DEVICE_FILE = r"/dev/(?:tty(?:USB|ACM|AMA)\d|video\d|hidraw\d|bus/usb|i2c-\d|spidev\d)"

# conda's, for `activate x`, and for `install -n x` and `run -n x`; mamba's.
_NO_SUCH_ENV = (r"^(?:EnvironmentNameNotFound: |EnvironmentLocationNotFound: "
                r"|critical libmamba Cannot activate, prefix does not exist at: )")
_MAKES_ENV = re.compile(
    r"\b(?:conda|(?:micro)?mamba) (?:env (?:create|update)|create)\b|\bconda-lock install\b")
_NO_LATER_ERROR = r"(?![\s\S]*\n\W*(?i:error|fatal)\b(?![^\n]*(?i:terminal|interactive|tty)))"

_NEEDS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (need, re.compile("|".join(patterns), re.MULTILINE)) for need, patterns in (
        (DISK, (
            # As the end of an error, not in a sentence about it. After it:
            # Python's file name, Rust's "(os error 28)", Node's ", open '/x'".
            r"(?:[:\](]|ENOSPC:) ?[Nn]o space left on device(?: \((?:os error )?28\))?"
            r"(?:: ['\"b][^\n]*|, [a-z]+(?: ['\"/][^\n]*)?)?[\s'\")\].]*$",
            r"^E: You don't have enough free space in ",  # apt
        )),
        # A program that looks for one itself: "Error: 'claude' not found in PATH".
        # The exceptions are Python's for a command, not a file (error_lines).
        *((need, (rf"['\"`](?:{names})['\"`] (?:was )?(?i:not found (?:in|on) (?:your )?path\b)",
                  rf"^{_NO_COMMAND} '(?:{names})'$"))
          for need, names in ((PRODUCT, "|".join(sorted(_PRODUCTS))), (DOCKER, "|".join(sorted(_DOCKER))))),
        (PRODUCT, (
            # Python's keyring, with no program such as GNOME Keyring to keep the secrets.
            r"\bNo recommended backend was available\. Install a recommended 3rd\s+party\s+backend\b",
            r"\bFailed to access the system keyring\b|\bkeyring_backend is fail_keyring_backend\b",)),
        (DOCKER, (
            r"(?i:\bcannot connect to the docker daemon\b|\bdocker daemon is not running\b"
            # Not "Docker is not running. Using local mode."
            r"|(?:\bdocker daemon is not reachable|^\W*(?:error: )?docker is not running)"
            r"(?: from\b[^\n,.]*)?(?:\.?\s*$|\. (?:please )?(?:start|run)\b)"
            r"|\b(?:could not|couldn't|failed to|unable to) start (?:the )?docker daemon\b)",
            # Not a tip, or a program that goes on without it.
            r"(?i:^(?!\W*(?:hint|tip)\b)(?![^\n]*\b(?:instead|locally|continuing|without)\b)[^\n]*"
            r"\bdocker (?:(?:executable |command )?(?:was |is )?not (?:found|installed)|is required)\b)",
            r"(?i:^\W*(?:error|fatal)\b[^\n]*\b(?:requires?|needs|runs on) docker\b)",
            r"\bError while fetching server API version\b",  # docker's Python package
            r"\bexec: \"docker\": executable file not found\b",  # Go's: kind, k3d
        )),
        # What a tool says, not git itself: `git status` before any `git init` is a mistake.
        (GIT_REPO, (r"(?i:^(?!fatal: )[^\n]*(?:\bnot (?:in(?:side)? )?a git repository\b"
                    r"|\bare you in a git repository directory\?))",)),
        (SYSTEMD, (r"^System has not been booted with systemd as init system\b",
                   # `systemctl --user`
                   rf"\bFailed to connect to (?:user scope )?bus: [^\n]*{_NO_LATER_ERROR}")),
        (ROOT, (
            r"^E: [^\n]*\bare you root\?$|^E: [^\n]*/var/lib/(?:apt|dpkg)/[^\n]*\(13: Permission denied\)$",
            r"(?i:\b(?:must|needs? to|has to|should) be run (?:as|with) (?:the )?(?:root|sudo)\b"
            r"|\bplease run (?:this (?:script )?)?(?:as|with) (?:root|sudo)\b"
            r"|\broot privileges (?:are )?required\b)",
            r"^dpkg: error: requested operation requires superuser privilege$",
        )),
        # The README shows two ways to clone, or unrot started inside the repo.
        (ALREADY_THERE, (
            r"^fatal: destination path '[^\n]*' already exists and is not an empty directory\.$",)),
        (PYTHON_VERSION, (  # `pipx install x --python=3.11`
            r"^\W*No executable for the provided Python version '3[.\d]*' found in PATH\b",)),
        (SECRET, (
            rf"^KeyError: ['\"]{_KEY}['\"]$",
            rf"{_KEY}[^\n]{{0,80}}{_UNSET}",
            rf"^\s*export {_KEY}=",
            # "It needs DEMO_API_KEY", "Set DEMO_API_KEY", "Variables not configured: DEMO_API_KEY"
            rf"{_SET_IT}[^\n]{{0,60}}{_KEY}"
            # Not "Set DEMO_API_KEY if the server asks for one", which is only a hint.
            rf"|\b[Ss]et [`'\"$]*{_KEY}(?!=)(?![^\n.]*\b(?:if|to override)\b)",
            rf"(?i:\b{_KEY_WORDS}\b[^\n]{{0,60}}(?:not (?:set|found|provided|configured|specified|valid)"
            r"|missing|(?:is|are) required|must be (?:set|provided)|is invalid))",
            rf"(?i:\b(?:no|missing|invalid|incorrect|needs|requires) (?:\w+ ){{0,2}}{_KEY_WORDS}\b"
            rf"(?! (?:argument|option|parameter))|\b{_KEY_WORDS} required\b)",
            r"(?i:\w*(?:api_?key|client_(?:id|secret)|access_token)\n\s+Field required)",  # pydantic settings
            rf"(?i:\bno authentication found\b|\bnot authenticated\b){_NO_LATER_ERROR}",
            r"(?i:\bmissing required (?:configuration|settings?):(?:[^\n]*,)? *"
            r"(?:password|token|api[ _]key) *(?:,|\.?$))",
            rf"(?i:\bset one of (?:these|the following)\b)[^\n]*{_KEY}",
            r"(?i:\bmissing credentials\b|\bunable to locate credentials\b"
            r"|\bcredentials (?:were |are )?not (?:found|configured|set)\b"
            r"|\bno (?:credentials (?:found|configured)|stored credentials?)\b"
            r"|\bplease configure (?:your )?(?:\w+ ){1,2}credentials\b)",
            r"(?i:\bunable to authenticate (?:to|with)\b)",
            # Not of another program, which has to be installed first.
            r"(?i:^(?![^\n]*\bnot (?:found on|installed)\b)[^\n]*"
            r"\b(?:run|use):? [`'\"][\w.-]+(?: auth)? login\b)",
            r"\bCould not resolve authentication method\b",
            r"^[\w.]*AuthenticationError:",
            r"(?i:\bnot (?:currently )?logged in\b|\byou (?:must|need to) (?:be logged|log) in\b)",
            r"(?i:^error: no [^\n]{1,40} configured\b[^\n]{0,20}\b(?:run|use)\b[^\n]{0,60}\blogin\b)",
            r"\bgh auth login\b|\bENEEDAUTH\b|\bkaggle\.json\b|(?i:\bcannot access gated repo\b)",
        )),
        (GPU, (
            r"Found no NVIDIA driver|Torch not compiled with CUDA|No CUDA GPUs are available",
            r"torch\.cuda\.is_available\(\) is False|no CUDA-capable device",
            r"couldn't communicate with the NVIDIA driver|CUDA_HOME environment variable is not set",
            r"^(?:ImportError|OSError): lib(?:cuda|nvidia-ml)\.so",
            r"\bfatal error: (?:cuda|cuda_runtime|cutlass/\S+|vector_types|nvml)\.h: No such file",
            r"(?i:\bno (?:cuda |nvidia |supported |compatible )?gpus? "
            r"(?:was |were |is |are )?(?:found|detected|available))",
            r"(?i:\b(?:requires?|needs?) (?:an? )?(?:cuda|nvidia|gpu)\b(?! (?:toolkit|version)))",
        )),
        (DISPLAY, (
            r"\bCould not load the Qt platform plugin \"xcb\"",
            r"\bno \$DISPLAY\b|\$DISPLAY is not set\b|^KeyError: 'DISPLAY'$",
            r"\bDISPLAY environment variable is missing|\bMissing X server\b",
            r"(?i:\b(?:cannot|can't|could not|couldn't|unable to|failed to) "
            r"(?:open|connect to) (?:x )?display\b)",
            r"\bNoSuchDisplayException\b|\bDisplayNameError\b|\bNo available video device\b",
            r"\bheaded browser without having a XServer\b",
            r"^ImportError: libgtk-\d[^\s:]*: cannot open shared object file",  # each desktop has it
        )),
        (PROMPT, (
            # Python's input() without anyone to answer, however a program passes it on; prompt_toolkit's.
            r"\bEOF when reading a line\W*$|^EOFError$",
            # epoll says so of an input that is no terminal, without a file's name.
            r"^PermissionError: \[Errno 1\] Operation not permitted$",
            r"\breadline: No such device or address\b"
            rf"|(?i:\bno (?:terminal|tty) (?:is )?(?:available|detected|found)\b"
            rf"(?![^\n]*(?:using|disabl|falling)))(?![\s\S]*\n[^\n]*(?i:\berror:)){_NO_LATER_ERROR}",
            r"(?:^|: )\(25, 'Inappropriate ioctl for device'\)$",
            r"\[ERR_USE_AFTER_CLOSE\]: readline was closed$",
            r"^(?:click\.exceptions\.)?Abort$",
            # The prompt has no line end: `Name: Aborted!` (click), `Do you
            # want to continue? [Y/n] Abort.` (apt, if told to ask). A lone `Aborted!` can be anything.
            r"\S.*[\])?:]\s*Abort(?:ed)?[.!]$",
            r"\S.*\]:\s*Error making certificate request$",  # openssl req
            r"(?i:\b(?:requires?|needs?) (?:an interactive|a) terminal\b"
            r"|\binteractive (?:session|terminal) (?:is )?required\b|\bcan only be used in a terminal\b"
            r"|\bfailed to initialize terminal\b|\bcould not find terminal\b|\berror: not a terminal$"
            r"|^_curses\.error: (?:(?:no)?(?:cbreak|raw)|endwin)\(\) returned ERR$"
            r"|\bstdin is not a (?:tty|terminal)\b|\bunable to run interactively\b"
            r"|\bcould not open (?:a (?:new )?)?tty\b|\bhas no terminal to prompt in\b)",
            # Go's, right below what it asks: "Enter password for your key:"
            r"(?i:\b(?:enter|password|passphrase)\b[^\n]*:\s*\n[^\n]*\binappropriate ioctl for device$)",
            # Only a remark, if another error comes after it.
            r"(?:(?i:\binput is not a (?:tty|terminal)\b"
            r"|\bnon-interactive (?:environment|terminal|shell) detected\b"
            r"|\bin (?:an? )?non-interactive (?:mode|(?:session|environment|shell|terminal)s?)\b)"
            rf"|/dev/tty: No such device or address){_NO_LATER_ERROR}",
        )),
        (PLACEHOLDER, (  # nobody can have a host by these names (RFC 2606, 6761)
            rf"{_NO_SUCH_HOST}[^\n]*{_EXAMPLE_HOST}|{_EXAMPLE_HOST}[^\n]*{_NO_SUCH_HOST}",
            # "Failed to connect to Demo at demo.example.com:80", not "to the database, see docs.example.com"
            rf"\b[Ff]ailed to connect to (?:[\w-]+ (?:at|on) )?(?:\w+://)?{_EXAMPLE_HOST}",
            # What a README, or a file that it shows, leaves for the reader to fill in.
            rf"^(?=[^\n]*(?i:{_ISNT_THERE.pattern}))[^\n]*(?:(?<![\w-])path/to|(?<![\w./-])your)/",
            r"\b0x[Yy]our[A-Z]\w*|==X\.Y\.Z")),
        (DEVICE, (
            r"(?i:\b(?:cannot|can't|could not|couldn't|unable to|failed to) (?:open|access)\b)[^\n]{0,40}"
            + _DEVICE_FILE,
            # Not a name that settings lack: "no device found in demo.toml".
            r"(?i:^(?:[^\w\n]*(?:(?:error|fatal)\b\W*|[\w.-]+: ))?[^\w\n]*no (?:[\w-]+ )?devices? "
            r"(?:was |were )?(?:found|connected|detected)\b(?! (?:in|for|with|named|matching)\b))",
            # In the reader's own network: "Error 111 connecting to 192.168.1.20:6379"
            r"(?i:\b(?:connect|connecting|connection|talking|reach) (?:to )?)"
            rf"(?:https?://)?{_THEIR_NETWORK}",
        )),
        (YOUR_PROJECT, (
            r"^\W*'?go get'? is no longer supported outside a module\b",
            r"^go: 'go install' requires a version when current directory is not in a module$",
            r"^error: `cargo add` could not determine which package to modify\b",
            r"^error: cannot add `[^`\n]+` as a dependency to itself$",
        )),
        (YOUR_ENV, (_NO_SUCH_ENV,)),
        (NO_BUILD, (  # uv's; pip says only that there is none (ShellSession.on_pypi)
            r"\b(?:has|have)\s+no\s+wheels\s+with\s+a\s+matching\s+platform\s+tag\b",
            r"^error: Distribution [^\n]+ can't be installed because it doesn't have a source distribution "
            r"or wheel for the current platform$",)),
        (RATE_LIMIT, (
            r"(?i:\bAPI rate limit exceeded\b|\breached your (?:\w+ )?pull rate limit\b"
            r"|\b429\b.{0,20}Too Many Requests"
            r"|\breturned error: 429\b|\bHTTP error 429\b)",  # git's and curl's, pip's
            r"^[\w.]*RateLimitError:",  # openai's and others' exceptions
        )),
    ))

# Not why it failed: a warning, or a program that went on without it, or says
# it needs no key. And a name the code gets wrong or an argument the README
# leaves out, which is a mistake wherever it runs. ("Warning: Input is not a
# terminal" is all that Python's prompt_toolkit says before it gives up.)
_NOT_IT = re.compile(
    r"(?i:\bwarn(?:ing)?\b(?!: Input is not a terminal)"
    r"|\w+Warning\b|\bskip|\bfall(?:ing|s)? ?back\b|\busing (?:the )?cpu\b|\boptional"
    r"|^\W*(?:info|debug|note)\b|^\W*(?:error: )?missing argument\b"
    r"|\b(?:no|without(?: an?)?) (?:\w+ ){0,2}(?:api[ _-]?key|token)s? (?:is |are )?"
    r"(?:required|needed|necessary)\b"
    r"|(?:api[ _-]?key|token)s? (?:is |are )?not (?:required|needed|necessary)\b)"
    r"|^(?:NameError|ReferenceError|AttributeError|SyntaxError|ModuleNotFoundError):")
# An `EOFError` that says no more: a file or a connection that ended, if what raised it asks no questions.
_CUT_OFF = re.compile(r'^\s+File "(?![^"\n]*\b(?:getpass|prompt_toolkit)\b)[^\n]*\n'
                      r'(?:(?!\s+File ")\s[^\n]*\n)*EOFError\s*\Z', re.MULTILINE)
# The command itself is wrong, whatever else it says: "No such command 'run'. To begin, use `demo login`".
_WRONG_USE = re.compile(
    r"^[\w. -]+: error: unrecognized arguments: |^(?:Error: |\u2502 )?(?i:no such (?:option|command)\b)"
    r"|^error: (?:unexpected argument|unrecognized subcommand) '"
    r"|^(?:Error: |\u2502 )Got unexpected extra argument", re.MULTILINE)
# Not pip's: it prints a build's traceback indented, and goes on after it.
_TRACEBACK = re.compile(r"^(?!\s).*Traceback \(most recent call last\):\s*$")
# pytest's summary, and the title of a failed test's own section. Tracebacks
# have rules like "_ _ _ _" between their frames.
_TEST_FAILED = re.compile(r"^(?:FAILED|ERROR) \S+(?:::| - |\.py$)")
_TEST_TITLE = re.compile(r"^_+ (?!_ |coverage: ).+ _+$")
# unittest's (and Django's) "ERROR: test_x (module.Class.test_x)", below a rule.
_UNITTEST_RULE = "=" * 70
_UNITTEST_TITLE = re.compile(r"^(?:ERROR|FAIL): \S+ \(")
_UNITTEST_SUMMARY = re.compile(r"^FAILED \((.*)\)$")
_UNITTEST_COUNT = re.compile(r"(?<!expected )(?:failures|errors|unexpected successes)=(\d{1,9})")


# "Proceed with install? [Y/n]"
_YES_OR_NO = re.compile(r"[\[(]y(?:es)?\s?/\s?no?[\])]\W*$", re.IGNORECASE)
_OF_HELP = re.compile(r"\s*(?:-|usage\b)", re.IGNORECASE)
_NUMBERED = re.compile(r"\W{0,4}\d{1,2}[.)]\s+\S")
# What comes after a numbered menu: "? ", "Choice (0-3): ", "Provider [1]: ", but not "[100%]" or "Done:".
_WAITS = re.compile(r"^\W{0,3}[?:>]\s*$|\(\d+-\d+\)\W*$|\[\d+\] ?[?:>]\s*$"
                    r"|\b(?:choice|choose|select|pick|enter|option)\b.*[?:>\]]\s*$", re.IGNORECASE)
_ARROWS = re.compile(r"\buse (?:the )?arrow(?:s to move\b|[- ]?keys\b)"
                     r"|\u2191\s?/?\u2193 (?:to )?navigate\b", re.IGNORECASE)
_POINTS = re.compile(r"\s*[?>\u276f\u25cb\u25c9\u25ef\u25cf]\s")  # a menu's question, or an entry
# What a menu shows below its hint: its entries. And what Node.js says on the way out.
_ENTRY = re.compile(r"\s*[\u276f\u25cb\u25c9\u25ef\u25cf>*]|\s{2,}|\(node:\d+\) |\(Use `node --")
_FORCE_CLOSED = "User force closed the prompt"  # what @inquirer/core says if there is no more input
# Node.js, of a program that still waits for an answer, right behind the last entry of its menu.
_LEFT_AT_MENU = re.compile(
    r"^\s*[\u276f\u25cb\u25c9\u25ef\u25cf] .*Warning: Detected unsettled top-level await at ")
# A question with yes or no, with an example or an empty default, "Press Enter to continue..." or a bare ">",
# and right after it that the program gave up, without another word. Whatever else the question speaks
# of, such as what it skips. Not "Syncing (c): aborted", which asks nothing.
_LEFT_AT_QUESTION = re.compile(
    r"(?:(?:\[ ?\]|\(e\.g\. [^()\n]{1,80}\)) ?:|^ *>|\bpress (?:enter|return|any key)\b[^\n]{0,40}"
    r"|[\[(]y(?:es)?/no?[\])])\s*\W{0,3}(?:\w+ ){0,3}(?:abort(?:ed)?|cancell?ed)\W*\Z"
    r"|[\[(]y(?:es)?/no?[\])] ?:?\s*\W{0,3}error\W*\Z", re.IGNORECASE | re.MULTILINE)
# What a program says that takes the end of the input for a no.
_GAVE_UP = re.compile(r"\W*(?:cancell?ed|aborted|(?:good)?bye)\W*$", re.IGNORECASE)
_MENU_LINES = 15


_QUIET = {"", ".", "cd", "chmod", "cp", "export", "ln", "mkdir", "mv", "popd", "pushd", "rm", "set", "source",
          "touch", "unset"}


def last_to_print(script: str) -> int:
    """The 0-based script line of the last command that may have printed what the output ends with."""
    found = [(first, commands) for first, commands in commands_by_line(split_lines(script)) if commands]
    return next((first for first, commands in reversed(found) if any(c.name not in _QUIET for c in commands)),
                found[-1][0] if found else 0)


# What sends a program its input: not `curl x | sh`, and not `demo | tee log`.
_FEEDS_NOTHING, _READS_ON = {"curl", "wget"}, {"tee", "cat", "head", "tail", "grep", "less"}
_REDIRECTED = re.compile(r"<(?!\()|\)\s*\|(?!\|)")  # `demo <file`, `(echo y; echo n) | demo`


def gets_input(command: str) -> bool:
    """Whether a command's program has its answers: `yes | demo`, `demo <<< y`, `demo <file`."""
    commands = [c for _, found in commands_by_line(split_lines(command)) for c in found]
    return _REDIRECTED.search(command) is not None or any(
        a.piped and a.name not in _FEEDS_NOTHING and b.name not in _READS_ON for a, b in pairwise(commands))


# "[y/N]", "? (default: no)", and those without a default: "(y/n)". Not "[Y/n]", conda's "([y]/n)" or
# poetry's "(yes/no) [yes]".
_ENTER_IS_NO = re.compile(
    r"\by(?:es)?\s?[/|]\s?N[oO]?\b|\bN[oO]?\s?[/|]\s?y(?:es)?\b"
    r"|[\[(](?:y/n|yes/no|Y/N|YES/NO|Yes/No|n/y|no/yes)[\])]"
    r"(?!\s?[\[(](?:default\W{0,2}(?:is )?)?[yY])|\?\W{0,3}default(?:s to| is|\s?[:=])\s?[nN]o?\b")


def enter_is_no(text: str) -> bool:
    """Whether this has a yes-or-no question that Enter doesn't say yes to."""
    return _ENTER_IS_NO.search(text) is not None


def open_question(output: list[str], line_end: bool) -> bool:
    """Whether the output (as screen lines) of a block that exits 0 ends with a question that
    nobody answered: the program had no input, and just left. `line_end`: whether the output
    ends with one, which a question mostly doesn't."""
    # "Proceed? [Y/n] npm notice", which npm prints as the program ends.
    output = [line.partition("npm notice")[0] for line in output]
    lines = [line for line in output if line.strip()][-_MENU_LINES:]
    if left_a_menu(output):
        return True
    if gave_up := bool(lines) and _GAVE_UP.fullmatch(lines[-1]) is not None:
        lines.pop()
    if not lines:
        return False
    if _YES_OR_NO.search(lines[-1][-200:]) and not _OF_HELP.match(lines[-1]):
        return True
    if gave_up and left_a_menu(lines):
        return True
    return ((gave_up or not line_end) and _WAITS.search(lines[-1][-200:]) is not None
            and sum(_NUMBERED.match(line) is not None for line in lines[:-1]) > 1)


_NO_INPUT = re.compile(r"\bprompt\b[^\n]*\b(?:requires?|required|needs?|needed)\b[^\n]*\bstdin is not a "
                       r"(?:tty|terminal)\b", re.IGNORECASE)


def left_a_menu(output: list[str]) -> bool:
    """Whether a program that exits 0 left at a menu for arrow keys, as Node.js programs do
    when their input ends. That took no default, as one that asks "[Y/n]" may have."""
    lines = [line for line in output if line.strip()][-_MENU_LINES:]
    if any(_FORCE_CLOSED in line for line in lines):
        return True
    hint = next((i for i in reversed(range(len(lines))) if _ARROWS.search(lines[i][:_LINE_CHARS])), None)
    return hint is not None and any(map(_POINTS.match, lines)) and all(map(_ENTRY.match, lines[hint + 1:]))


# What npm, make, Python and the shell say if what they were to run isn't there. They have done
# nothing then, so whatever stands above that was printed by the commands before.
_NOTHING_TO_RUN = re.compile(
    r"npm (?:ERR!|error) Missing script: \"(?P<npm>[^\"]+)\"$"
    r"|make: \*\*\* No rule to make target ['`](?P<make>[^'\s]+)'\.  Stop\.$"
    r"|\S*python[\d.]*: can't open file '(?P<python>[^']+)': \[Errno 2\] "
    r"|(?:bash|sh|\S+: line \d+): (?:\d+: cannot open )?(?P<sh>[^\s:]+): No such file(?: or directory)?$")
# `demo init`, `./configure`: for want of what they speak of, they may not have made it.
_MAY_MAKE_IT = re.compile(r"(?<!\w)(?:bootstrap|cmake|config(?:ure)?|meson"
                          rf"|{'|'.join(sorted(_MAKES_SOME - {'make'}))})(?!\w)")


def _to_run(c: Simple) -> tuple[str, list[str]]:
    """Who is to run something for this command (npm, make, Python or the shell), and what."""
    name, given = c.name, [a for a in c.args() if not a.startswith("-")]
    if name in ("npm", "make"):
        return name, given
    if re.fullmatch(r"(?:\S*/)?python[\d.]*", name):
        return "python", given[:1]
    return "sh", [name] if "/" in name else given[:1] if name in ("bash", "sh") else []


def own_output(lines: list[str], command: str, before: str) -> list[str]:
    """The output (as screen lines) of a failed command without what the commands `before` it
    printed (`demo doctor`: "docker not found"), if its error shows where its own begins."""
    *others, last = [*commands_in(before), *commands_in(command)] or [Simple()]
    by, names = _to_run(last)
    if any(_MAY_MAKE_IT.search(" ".join(starts(c)[:3])) for c in others):
        return lines
    if by in ("python", "sh") and any(
            name.rpartition("/")[2] in a for name in names for c in others for a in c.args()):
        return lines  # `demo fetch tools/x.sh`
    at = next((i for i, line in enumerate(lines) if (m := _NOTHING_TO_RUN.match(line)) and m[by] and any(
        m[by] == name or m[by].endswith(f"/{name.removeprefix('./')}") for name in names)), 0)
    return lines[at:]


def missing_need(lines: list[str], script: str = "") -> str | None:
    """The need a failed command's output (as screen lines) names, if any.
    `script`: the block's commands, for what an error leaves out."""
    failed_tests = [line for line in lines if _TEST_FAILED.match(line)]
    if failed_tests:
        # pytest's summary: every failure must be for the same need.
        need = _same_need([line.partition(" - ")[2] for line in failed_tests])
        if need or not any(" - " not in line or line.endswith("...") for line in failed_tests):
            return need
        # Cut to the terminal's width: each test's own section has it whole.
        tests = _sections(lines, [i for i, line in enumerate(lines) if _TEST_TITLE.match(line)])
        return _same_need([_test_error(t) for t in tests]) if len(tests) == len(failed_tests) else None
    tests = _sections(lines, [i for i, line in enumerate(lines)
                              if i and lines[i - 1] == _UNITTEST_RULE and _UNITTEST_TITLE.match(line)])
    if tests:
        # The same for unittest, if its count says that these are all of them.
        counts = [m[1] for line in lines if (m := _UNITTEST_SUMMARY.match(line))]
        whole = len(counts) == 1 and sum(map(int, _UNITTEST_COUNT.findall(counts[0]))) == len(tests)
        return _same_need(["\n".join(error_lines(t)) for t in tests]) if whole else None
    errors = "\n".join(line[:_LINE_CHARS] for line in error_lines(lines))
    if _CUT_OFF.search("\n".join(lines[-60:])) or _WRONG_USE.search(errors):
        return None
    if any(map(_LEFT_AT_MENU.search, lines[-60:])) or _LEFT_AT_QUESTION.search(
            "\n".join(line.rstrip()[-_LINE_CHARS:] for line in lines if line.strip())[-4 * _LINE_CHARS:]):
        return PROMPT
    # What it says last comes before its tips: "set DEMO_TOKEN to go faster".
    last = errors[errors.rfind("\n") + 1:]
    if _NO_INPUT.search(last) and not _NOT_IT.search(last):
        return PROMPT
    return _named(errors) or (NETWORK if _no_network(lines, script) or _build_got_no_answer(lines) else None)


# Where packages, code and the toolchains come from. These addresses are right, so if one
# isn't found or gives no proper answer, this machine's network or the server is why.
_KNOWN_HOSTS = re.compile(
    r"pypi\.org|files\.pythonhosted\.org|download\.pytorch\.org"
    r"|registry\.(?:npmjs\.org|yarnpkg\.com)|nodejs\.org"
    r"|(?:(?:api|codeload)\.)?github\.com|(?:raw|objects|release-assets)\.githubusercontent\.com|gitlab\.com"
    r"|(?:archive|security|ports)\.ubuntu\.com|(?:(?:index|static)\.)?crates\.io|static\.rust-lang\.org"
    r"|(?:proxy|sum)\.golang\.org|conda\.anaconda\.org|repo\.anaconda\.com|rubygems\.org"
    r"|astral\.sh|install\.python-poetry\.org|huggingface\.co", re.IGNORECASE)
# The host that wasn't found, as curl and git, wget, cargo, pip, apt, Node.js and Go say it.
_NOT_RESOLVED = re.compile(
    r"(?i:\bfailed to resolve '|\b(?:could not|unable to) resolve host(?:: | address |name )"
    r"|\bfailure resolving ')[\u2018\u2019'\"]?([\w.-]+)"
    r"|\bgetaddrinfo (?:EAI_AGAIN|ENOTFOUND) ([\w.-]+)|\bdial tcp: lookup ([\w.-]+)"
    r"|\bhost='([\w.-]+)'[^\n]*(?:\bfailure in name resolution|\bName or service not known)")
# uv names it only in the address, some lines above.
_NO_ADDRESS = re.compile(r"\s*(?:cause|Caused by): failed to lookup address information\b", re.IGNORECASE)
_FETCHED = re.compile(r"\b(?:fetch|request|url)\b[^/]*?https?://(?:[^@/\s]*@)?([\w.-]+)", re.IGNORECASE)
# An older pip doesn't name the host, only the page: PyPI's, if it wasn't told of another index.
_OLD_PIP = re.compile(r"'NewConnectionError\('<pip\._vendor\.[^\n]*\[Errno -3\] [^\n]*'\)': /simple/")
_OTHER_INDEX = "Looking in indexes: "
# A server that has a bad day (5xx), a connection that it, a proxy or a filter turns down, one
# that never answers, and a certificate that this machine doesn't trust.
_BAD_ANSWER = re.compile(
    r"(?i:\b5\d\d (?:Server Error|Internal Server Error|Bad Gateway|Service (?:Temporarily )?Unavailable"
    r"|Gateway Time-?out)\b|\breturned error: 5\d\d\b|\), got 5\d\d\b"
    r"|\bconnection (?:was )?(?:refused|timed out|reset by peer)\b|\bcould(?:n't| not) connect to server\b"
    r"|\b(?:operation|read) timed out\b|\b(?:i/o|TLS handshake) timeout\b"
    r"|\bcertificate verif(?:y|ication) failed\b|\bSSL certificate problem: |\binvalid peer certificate: "
    r"|\bunable to (?:verify the first|get local issuer) certificate\b|\bself[- ]signed certificate\b"
    r"|\bfailed to verify certificate: |\bcannot verify [\w.-]+'s certificate\b)"
    r"|\b(?:ECONNREFUSED|ECONNRESET|ETIMEDOUT)\b"
    # uv then says that the package isn't there. PyPI and Ubuntu have nothing that they hide.
    r"|\bAn index(?: URL)? \(https://pypi\.org/\S*\) returned a 403 "
    r"|^[EW]: Failed to fetch https?://\S+ +403 ")
_NAMES_HOST = re.compile(r"https?://(?:[^@/\s]*@)?([\w.-]+)|\bhost='([\w.-]+)'"
                         r"|(?i:\bconnect(?:ing)? to )((?:[\w-]+\.)+[a-z]+|localhost|[\d.]+)"
                         r"|\bcannot verify ([\w.-]+)'s ")
# "Connection refused. See https://...", but not "503 Service Unavailable - GET https://..."
_READ_MORE = re.compile(r"[.!?;]\s|\b(?:see|visit|check|read|more|help|docs?|documentation|guide|issues?"
                        r"|troubleshoot\w*)\b", re.IGNORECASE)
_CAUSED_BY = re.compile(r"\s*(?:cause|Caused by): ", re.IGNORECASE)
# curl and wget name no host here, so it has to be in their command.
_BAD_DOWNLOAD = re.compile(r"\s*curl: \((?:22\) .* 5\d\d$|(?:28|60)\) )|\S+ [\d:]+ ERROR 5\d\d: ")
_TRIES_AGAIN = "Retrying ("  # pip, which may still get it
# A remark, not the error; pip's tries come before its error.
_ONLY_WARNS = re.compile(r"\W*(?:npm )?warn(?:ing)?\b(?!: Retrying \()", re.IGNORECASE)
# What the same program, or the one that called it, says after it. Anything else that
# went wrong later is why the command failed.
_LATER_ERROR = re.compile(
    r"(?i:\b(?:error|fatal|missing|unknown|invalid|not found|no such)\b)|^E: |\w(?:Error|Exception)\b"
    r"|^Traceback |^Successfully installed ")
_SAME_ERROR = re.compile(
    r"^\s*ERROR: (?:Could not (?:find a version|install packages|open requirements)|No matching distribution"
    r"|Failed (?:to build|building wheel for) |Exception)|^npm (?:ERR!|error)(?!.*\bMissing script\b)"
    r"|^\s*(?:note|hint|cause|help): "
    r"|^(?:[EW]|Err): ?(?:Unable to (?:locate|fetch)|Failed to fetch|Some index files|Package "
    r"|The repository )"
    r"|^\s*(?:\u00d7 |\u2570\u2500>|\u2502|error: (?:subprocess-exited|metadata-generation|failed-wheel))"
    r"|^\W*(?:fatal: clone of |Failed to clone )|^make\b|^curl: |\bexit(?:ed)? (?:code|status|with)\b"
    r"|\bcouldn't connect to 'https://huggingface\.co'")


# After `curl ... | sh` got nothing: "uv: command not found".
_DOWNLOADS = re.compile(r"\s*(?:curl: \((?:6|7|22|28|60)\) |wget: )")
_NOT_INSTALLED = re.compile(r"\bnot found\b|\bfailed to find\b|: No such file or directory$", re.IGNORECASE)


# pip's, uv's and pipx's words for a package that doesn't build.
_BUILD_FAILED = re.compile(
    r"^\W*(?:ERROR|error): (?:Failed building wheel for |failed-wheel-build-for-install$"
    r"|metadata-generation-failed$|Failed to build )|^\W*Failed to build `"
    r"|^\W*pip subprocess to install build dependencies did not run")
# What a build script, cargo, CMake, Go, npm or git says of a server that fails or doesn't answer, mostly
# without its name. Not a 404 or a 403, nor a command that took too long ("timed out after 60 seconds").
_GOT_NO_ANSWER = re.compile(
    r"\bHTTP Error 5\d\d\b|\breturned error: 5\d\d\b|[)`], got 5\d\d\b|\bRPC failed; HTTP 5\d\d\b"
    r"|\b5\d\d (?:Server Error|Internal Server Error|Bad Gateway|Service (?:Temporarily )?Unavailable"
    r"|Gateway Time-?out)\b|^\W*npm (?:ERR!|error) code (?:E5\d\d|ECONNRESET|ETIMEDOUT)$"
    r"|\b(?:[Cc]onnection|[Oo]peration|[Rr]ead|error) timed out\b|\b(?:TimeoutError|timeout): timed out$"
    r"|\bTimeout was reached\b|\b(?:i/o|TLS handshake) timeout\b|\bNetwork is unreachable\b"
    r"|\b[Cc]onnection reset by peer\b|\bRemote end closed connection without response\b|\bIncompleteRead\("
    r"|\bEOF occurred in violation of protocol\b|\bUNEXPECTED_EOF_WHILE_READING\b")
# It sums up what went wrong above it.
_ONLY_PASSES_ON = re.compile(r"\W*fatal: (?:the remote end hung up|early EOF|(?:fetch-pack|index-pack))"
                             r"|(?:\S*\.)?CalledProcessError: |raise \w|Traceback \(most recent")


_NOT_LINKED = re.compile(r"\bundefined reference to |^collect2: ")


def _build_got_no_answer(lines: list[str]) -> bool:
    """Whether a package didn't build because something that it downloads didn't come. Nobody wrote that
    address in the README, so it may be any host's, unlike in _no_network()."""
    if not any(map(_BUILD_FAILED.match, lines)):
        return False
    for line in (line[:_LINE_CHARS].strip() for line in reversed(lines[-60:])):
        if _ONLY_WARNS.match(line) or _ONLY_PASSES_ON.match(line):
            continue
        if _GOT_NO_ANSWER.search(line):
            return True
        if _NOT_LINKED.search(line):
            return False
        if _LATER_ERROR.search(line) and not _SAME_ERROR.search(line):
            return False
    return False


def _no_network(lines: list[str], script: str = "") -> bool:
    """Whether the command failed because the address of a well-known host
    wasn't found, or because that host gave no proper answer. Another may be
    mistyped in the README, or gone."""
    cut = [line[:_LINE_CHARS] for line in lines[-40:]]
    lacks = gave_up = False
    for i in reversed(range(len(cut))):
        line = cut[i]
        if _ONLY_WARNS.match(line):
            continue
        host = None
        if m := _NOT_RESOLVED.search(line):
            host = m[1] or m[2] or m[3] or m[4]
        elif _NO_ADDRESS.match(line):
            host = _fetched_above(cut, i)
        elif _OLD_PIP.search(line) and not any(ln.startswith(_OTHER_INDEX) for ln in lines):
            host = "pypi.org"
        elif gave_up or _TRIES_AGAIN not in line:
            host = _unanswered(cut, i, script)
        if host is not None:
            return (_KNOWN_HOSTS.fullmatch(host.rstrip(".")) is not None
                    and (not lacks or _DOWNLOADS.match(line) is not None))
        if _SAME_ERROR.search(line):
            gave_up = True
        elif _LATER_ERROR.search(line):
            if not _NOT_INSTALLED.search(line):
                return False
            lacks = True
    return False


# A name that something on this machine or in its network is to answer to.
_LOCAL_HOST = re.compile(
    r"[^.]*|.*\.(?:local|localhost|localdomain|internal|lan|home|test|svc)", re.IGNORECASE)


def host_not_found(command: str, lines: list[str], undone: str) -> str | None:
    """The host in a failed command's own address that can't be resolved, as its last error
    says. Not a local one, nor one that `undone`, the commands that didn't work, has too."""
    for line in reversed(lines[-_LAST_LINES:]):
        if m := _NOT_RESOLVED.search(line[:_LINE_CHARS]):
            host = next(filter(None, m.groups())).rstrip(".")
            named = re.compile(rf"(?<![\w.-]){re.escape(host)}(?![\w-])", re.IGNORECASE)
            found = named.search(command) and not named.search(undone) and not _LOCAL_HOST.fullmatch(host)
            return host if found else None
        if _LATER_ERROR.search(line) and not _SAME_ERROR.search(line):
            return None
    return None


def own_file_missing(command: str, lines: list[str], undone: str) -> str | None:
    """The line of a failed command's error that says that a file it was given isn't there,
    unless `undone`, the commands that didn't work, has that name too."""
    given = {a.rstrip("/").rpartition("/")[2] for c in commands_in(command) for a in c.args()
             if not a.startswith("-")}
    for line in reversed(lines[-_LAST_LINES:]):
        if re.search(r"\b[Nn]o such file\b", line[:_LINE_CHARS]):
            for name in (rf"(?<![\w-]){re.escape(a)}(?![\w-])" for a in given if len(a) > 2):
                if re.search(name, line[:_LINE_CHARS]) and not re.search(name, undone):
                    return line.strip()
            return None
    return None


# An install script's last words on what an installer in it said, and the inside of a traceback.
_SUMS_UP = re.compile(r"(?i:\b(?:fail\w*|error|could(?:n't| not)|unable to)\b.{0,40}\b(?:install|installation"
                      r"|dependencies)\b|\binstall(?:ation)? (?:has )?failed\b)|^Traceback |^    ")


def other_error(lines: list[str]) -> bool:
    """Whether something else went wrong in these lines, which come after an installer's error."""
    return any(_LATER_ERROR.search(ln) and not any(
        says.search(ln) for says in (_SAME_ERROR, _ONLY_WARNS, _SUMS_UP)) for ln in lines)


def _fetched_above(lines: list[str], at: int) -> str | None:
    return next((m[1] for ln in reversed(lines[max(at - 6, 0):at]) if (m := _FETCHED.search(ln))), None)


def _unanswered(lines: list[str], at: int, script: str) -> str | None:
    """The host that gave no proper answer, if this line says so; if it names several, the
    first that isn't well known."""
    line = lines[at]
    if _BAD_DOWNLOAD.match(line):
        hosts = [m[1] for _, found in commands_by_line(split_lines(script)) for c in found
                 if c.name in ("curl", "wget") for a in c.args() if (m := _NAMES_HOST.match(a)) and m[1]]
    elif said := _BAD_ANSWER.search(line):
        hosts = [next(filter(None, m.groups())) for m in _NAMES_HOST.finditer(line)
                 if not _READ_MORE.search(line, said.end(), max(m.start(), said.end()))]
        if not hosts and _CAUSED_BY.match(line) and (host := _fetched_above(lines, at)):
            hosts = [host]
    else:
        return None
    return next((h for h in hosts if not _KNOWN_HOSTS.fullmatch(h.rstrip("."))), hosts[0] if hosts else None)


def no_answer_yet(lines: list[str]) -> bool:
    """Whether a command that was still running last said that a well-known host doesn't answer."""
    host = _unanswered(said, len(said) - 1, "") if (
        said := [ln[:_LINE_CHARS] for ln in lines if ln.strip()][-7:]) else None
    return host is not None and _KNOWN_HOSTS.fullmatch(host.rstrip(".")) is not None


def only_reads(command: str) -> bool:
    """Whether a command is the shell's own question and nothing else: `read -p "Name: " NAME`."""
    found = [c for _, line in commands_by_line(command.split("\n")) for c in line]
    return len(found) == 1 and found[0].name == "read" and not found[0].reads and "<" not in command


def _sections(lines: list[str], starts: list[int]) -> list[list[str]]:
    return [lines[i:j] for i, j in zip(starts, [*starts[1:], len(lines)], strict=False)]


def _same_need(errors: list[str]) -> str | None:
    needs = {_named(error) for error in errors}
    return needs.pop() if len(needs) == 1 else None


def _test_error(section: list[str]) -> str:
    """The exception in pytest's section of a failed test: its last `E  ` lines."""
    end = next((i + 1 for i in reversed(range(len(section))) if section[i].startswith("E  ")), 0)
    start = end
    while start > 0 and section[start - 1].startswith("E  "):
        start -= 1
    return dedent("\n".join(line[1:] for line in section[start:end]))


# "requests.exceptions.HTTPError: 401 Client Error: Unauthorized for url: ...", urllib's, curl's and others.
_REFUSED = re.compile(
    r"(?i)\b(?:401 (?:client error|unauthorized)|HTTP error 401|error code: 401|returned error: 401"
    r"|(?:HTTP(?:/[\d.]+)?|status(?:[ _]code)?)[ :=]{1,3}401)\b")
_TELLS_OF_KEYS = re.compile(
    r"(?i)\bapi[ _-]?(?:keys?|tokens?)(?![a-z])|\b(?:access|auth|bearer|personal)[ _-]tokens?\b"
    r"|_(?:key|token|secret)\b|\bcredentials\b|(?<![\w/])\.env\b")
# "No API key needed", "runs without an API key" (not "won't run without"), "an API key isn't required".
_NO_KEY = re.compile(
    r"(?i)(?<![\w-])(?:no|zero|(?:not|never|\w+n['’]t) (?:need|requir|us|ask)\w*"
    r"|(?<!not work )(?<!n['’]t work )(?<!not run )(?<!n['’]t run )without)\b(?:[^.!?;:,—\n]{0,30}|\s+)$")
_NOT_REQUIRED = re.compile(r"(?i)[^.!?;\n]{0,25}(?:\bnot|n['’]t) (?:needed|required|necessary)\b")
_HERE = re.compile(r"\blocalhost\b|\b127\.0\.0\.1\b|\b0\.0\.0\.0\b")


def refuses_key(lines: list[str], command: str, readme: str) -> bool:
    """Whether someone's service turned a failed command down for want of the
    reader's own key (401), which the README tells about. Not the README's own server."""
    tells = any(not _NO_KEY.search(readme[max(0, m.start() - 60):m.start()])
                and not _NOT_REQUIRED.match(readme, m.end()) for m in _TELLS_OF_KEYS.finditer(readme))
    return (tells and _HERE.search(command) is None
            and any(_REFUSED.search(line[:_LINE_CHARS]) and not _HERE.search(line[:_LINE_CHARS])
                    and not _NOT_IT.search(line[:_LINE_CHARS]) for line in error_lines(lines)))


_ISNT_SET = re.compile(_UNSET)
_SETTING = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
# "set DEMO_URL and DEMO_KEY (or DEMO_FILE)", "  export DEMO_URL=x DEMO_KEY=y", but "set DEMO_URL to change
# the server" is only a tip
_TELLS_TO_SET = re.compile(r"^\s*(?:error: )?(?:please )?(?:set|export) (?-i:(?=[A-Z]))(?!.* to )",
                           re.IGNORECASE)
_NO_TOKEN = re.compile(rf"\W*(?:error\W+)?(?:\w+ ){{0,3}}token(?: for [\w ]{{1,40}})? (?:is )?{_UNSET}",
                       re.IGNORECASE)
_NO_IDENTITY = re.compile(r"fatal: unable to auto-detect email address\b")


def unset_setting(undone: str, output: list[str], ran: str) -> bool:
    """Whether a failed command says that it lacks a variable ("DEMO_URL is not set", "set DEMO_URL
    and DEMO_KEY", "Demo token is required") which the commands `undone` would have set, and that
    none of those that `ran` speaks of. Or that Git lacks the address that they would have given it."""
    lines = [line[:_LINE_CHARS] for line in error_lines(output)]
    last = (lines or [""])[-1]
    if _NOT_IT.search(last):
        return False
    if _NO_IDENTITY.match(last):
        return re.search(r"\bgit config (?:--\w+ )?user\.email ", undone) is not None
    sets = {name for m in re.finditer(r"^[^#\n]*?\bexport (.*)", undone, re.MULTILINE)
            for name in re.findall(r"(?:^|\s)([A-Z]\w*)=", m[1]) if not re.search(rf"\b{name}\b", ran)}
    unset = [names[0] for line in lines if _ISNT_SET.search(line) and (names := _SETTING.findall(line))]
    if not sets.issuperset(unset):
        return False  # what it lacks is another one, whatever else it tells about
    lacks = [_SETTING.findall(re.split(r" \(| or ", line)[0]) for line in lines if _TELLS_TO_SET.match(line)]
    if _ISNT_SET.search(last):
        lacks.append(_SETTING.findall(last)[:1])
    if any(names and sets.issuperset(names) for names in lacks):
        return True
    of = {name.partition("_")[0] for name in sets if name.endswith("_TOKEN")}  # "GitHub token": GITHUB_TOKEN
    return _NO_TOKEN.match(last) is not None and not of.isdisjoint(re.findall(r"\w+", last.upper()))


def named_setting(output: list[str], readme: str, ran: str) -> str | None:
    """The variable that a failed command ends by saying it lacks ("DEMO_URL is not set"), if a table of
    the README lists it as one to set, and no command that `ran` sets it."""
    said = [line[:_LINE_CHARS] for line in error_lines(output) if re.search(r"\w", line)]
    for line in reversed(said[-4:]):  # a box or JSON goes on below it
        names = _SETTING.findall(line)
        if names and _ISNT_SET.search(line) and not _NOT_IT.search(line):
            told = [row for row in _rows(readme) if names[0] in _SETTING.findall(row)]
            return names[0] if told and not any(map(_MAY_STAY_UNSET.search, told)) and (
                re.search(rf"\b{names[0]}=", ran) is None) else None
        if _ERROR_LINE.match(line):
            return None
    return None


_MAY_STAY_UNSET = re.compile(r"\b(?:optional|default)|\|[^\w|]*(?:no|\N{CROSS MARK})[^\w|]*\|", re.IGNORECASE)


def _rows(readme: str) -> Iterator[str]:
    """The rows of its tables, with the word after one that has a value under "Default"."""
    head, at = False, None
    for line in split_lines(readme):
        cells = [c.strip(" `*_()").lower() for c in line.strip().strip("|").split("|")]
        if not (row := line.lstrip().startswith("|")) or not head:
            head, at = row, next((n for n, c in enumerate(cells) if c.startswith("default")), None)
            continue
        value = cells[at] if at is not None and at < len(cells) else ""
        yield line + (" default" if re.search(r"\w", value) and not _NO_VALUE.fullmatch(value) else "")


_NO_VALUE = re.compile(r"none|null|unset|empty|required|not set|n/a|yes", re.IGNORECASE)


_ERROR_LINE = re.compile(r"\W*(?:error|fatal)\b", re.IGNORECASE)
# Who answers at a port of this machine, unless told otherwise.
_AT_PORTS = {"5432": "PostgreSQL", "3306": "MySQL", "6379": "Redis", "27017": "MongoDB", "5672": "RabbitMQ",
             "9200": "Elasticsearch", "6333": "Qdrant", "8123": "ClickHouse", "11434": "Ollama",
             "9092": "Kafka", "7687": "Neo4j", **{str(5900 + n): "VNC" for n in range(100)}}
_ASKED_AT = re.compile(r"(?:\b(?:localhost|127\.0\.0\.1|0\.0\.0\.0)|(?<![\w:])::1)\b"
                       r"(?:[:, '\")]|port[ =])*(\d{4,5})\b"
                       r"|--port[= ](\d{4,5})\b")
_NOBODY_THERE = re.compile(rf"{_NOBODY_ANSWERS.pattern}|\bconnect call failed\b|\bECONNREFUSED\b",
                           re.IGNORECASE)


def absent_server(command: str, output: list[str], commands: str) -> str | None:
    """The well-known server that a failed command found nobody of at its port on this machine, if none
    of the README's `commands` starts one."""
    said = "\n".join(line[:_LINE_CHARS] for line in error_lines(output))
    if not _NOBODY_THERE.search(said):
        return None
    port, name = next(((p, _AT_PORTS[p]) for m in _ASKED_AT.finditer(f"{said}\n{command}")
                       if (p := m[1] or m[2]) in _AT_PORTS), ("", ""))
    if not name:
        return None
    stem = re.sub("(?:ql|db)$", "", name.lower())
    called = re.compile(rf"(?<![\w-]){stem}(?:ql|db)?(d|-?server)?(?![\w-])")
    for c in commands_in(commands):
        said = " ".join(w.text.lower() for w in c.words)
        it = called.search(said)
        if "docker" in c.name or "podman" in c.name:
            brings = "up" in c.args() or "run" in c.args() and (it is not None or port in said)
        else:  # `make services`, `demo db start`, `./start-db.sh`, `mongod`, `ollama serve`
            brings = _STARTS.search(" ".join(starts(c)[:4])) is not None or it is not None and (
                it[1] is not None or re.search(r"\b(?:run|serve)\b", said) is not None)
        if brings:
            return None
    return name


_STARTS = re.compile(r"(?:^|[ /])(?:up|start|services?|port-forward)(?![^\W_]|/)")


def error_lines(lines: list[str]) -> list[str]:
    """The lines that say why the command failed."""
    start = next((i for i in reversed(range(len(lines))) if _TRACEBACK.match(lines[i])), None)
    if start is None:
        return _thrown(lines)
    # Below the header the frames are indented; the exception is not.
    error = next((i for i in range(start + 1, len(lines)) if lines[i][:1].strip()), len(lines))
    if start and any(ln.startswith("subprocess.CalledProcessError: ") for ln in lines[error:error + 1]):
        return error_lines(lines[:start])  # a script around the command that failed, which printed why
    if not any("_execute_child" in line for line in lines[start:error]):  # subprocess: it is a command
        return [ln for ln in lines[error:error + _LAST_LINES] if not re.match(_NO_COMMAND, ln)]
    return lines[error:error + _LAST_LINES]


_NODE_DIED = re.compile(r"Node\.js v\d+(?:\.\d+)+\s*\Z")
_NODE_FRAME = re.compile(r"\s+at \S")


def _thrown(lines: list[str]) -> list[str]:
    """The last lines, and above them what a Node.js program threw, if its stack stands in between."""
    written = [n for n, line in enumerate(lines) if line.strip()]
    last = written[-_LAST_LINES:]
    died = next((n for n in reversed(last) if _NODE_DIED.match(lines[n])), 0)
    frame = next((n for n in range(died - 1, max(died - _LAST_LINES, 0), -1)
                  if _NODE_FRAME.match(lines[n])), 0)
    while frame and _NODE_FRAME.match(lines[frame - 1]):
        frame -= 1
    # A blank line stands between it and the place in the code.
    said = list(takewhile(lambda n: lines[n].strip(), range(frame - 1, max(frame - 1 - _LAST_LINES, -1), -1)))
    return [lines[n] for n in [*(n for n in reversed(said) if n < last[0]), *last]]


# The choices with a default, and no answer: "Setup [local/cloud] (local): Setup cancelled."
_NO_ANSWER = r"(?:\w+ )?(?i:cancell?ed|aborted)\b[^\n]{0,40}"
_CHOICE_OF = re.compile(rf"\[([^\[\]\n]*)\] \(([^)\n]{{1,60}})\) ?:\s*{_NO_ANSWER}\s*\Z")
# "Provider [1]:", below "1. here" and "2. there"
_NUMBER_OF = re.compile(rf"\S \[(\d{{1,2}})\] ?:\s*(?:{_NO_ANSWER})?\s*\Z")
_NUMBERS = re.compile(r"^\W{0,6}(\d{1,2})[.)\]] +\S", re.MULTILINE)
_IT_FAILED = re.compile(r"^\W*(?:error|fatal|usage)\b|^[\w.]*(?:Error|Exception)\b",
                        re.MULTILINE | re.IGNORECASE)


def _asks(text: str) -> bool:
    """Whether the output ends in a question with a default, below or beside its choices, and
    not in the state of something: "Pending jobs [2]:", "Migration (0001): aborted"."""
    if _IT_FAILED.search(text):
        return False
    if m := _CHOICE_OF.search(text):
        return len(choices := re.split(r"[/,] ?", m[1])) > 1 and m[2] in choices
    last = _NUMBER_OF.search(text)
    numbers = _NUMBERS.findall(text[:text.rfind("\n", 0, last.start()) + 1]) if last else []
    return last is not None and len(numbers) > 1 and last[1] in numbers


def _named(text: str) -> str | None:
    lines = [line[:_LINE_CHARS] for line in text.split("\n")]
    text = "\n".join(line for line in lines if not _NOT_IT.search(line))
    return next((need for need, pattern in _NEEDS if pattern.search(text)
                 or need == PROMPT and _asks(text)), None)
