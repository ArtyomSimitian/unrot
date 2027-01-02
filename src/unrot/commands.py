"""Does a code block hold shell commands? READMEs leave the language off
citations, file trees, config and program output as often as off commands,
so an untagged block counts only if every line of it does. A block tagged
as shell counts unless it can't be commands at all, or only shows a
command's syntax."""

from __future__ import annotations

import ast
import json
import re
import textwrap
import unicodedata
import warnings
from collections import Counter
from collections.abc import Collection, Iterable

from unrot.check import is_installer
from unrot.script import Scanner, from_prompts, prompt, split_lines, statements

# Commands a README's reader types. macOS and Windows installers are here
# too: they are commands, and the planner says why they don't run.
KNOWN = frozenset("""
    alias apk apt apt-get awk aws az bash brew bun bundle bunx cargo cat cd celery chmod choco chown clang
    cmake conda corepack cp curl deno df django-admin dnf docker docker-compose dotnet du echo emerge eopkg
    export ffmpeg find flask gcc gcloud gem gh git go gradle grep gunicorn gunzip hatch helm hf
    huggingface-cli irm iwr jupyter jupyter-lab just kill kubectl ln ls make mamba micromamba minikube
    mkdir mv mvn mypy mysql nix nix-env nix-shell node npm npx nvm open pacman pdm pip pip2 pip3 pipenv pipx
    pixi pkg pkill pnpm podman poetry powershell pre-commit prek printf psql pushd popd
    pwsh py.test pyenv pytest python deactivate easy_install
    python2 python3 rm rsync ruby ruff rustup rye scoop scp screen sed set sh snap source sqlite3 ssh
    streamlit systemctl tar tee tmux torchrun touch tox tree uname unset unzip uv uvicorn uvx
    vim virtualenv wandb wget which winget xbps-install xcode-select yarn yay yum zcat zsh zypper
    add-apt-repository autoreconf ldconfig setcap . if for while case
""".split())

# Known by what comes after them, as "[ OK ] x", "test 1 passed" and "hash 3f2a" are often output:
# `[ -f x ] && y`, `hash -r`.
_KNOWN_BY_THE_REST = re.compile(
    r"(?:\[ [^]\n]+ \]|\[\[ [^]\n]+ \]\]|test [^&|;\n]+)\s*(?:&&|\|\||;)|hash -r$")

# `[ -f ~/.x ] && . ~/.x` returns 1 where there is no such file. As the last command of a block that is
# its result, and looks like a failure.
_ONLY_IF = re.compile(r"(?:\[ [^]\n]+ \]|\[\[ [^]\n]+ \]\]|test [^&|;\n]+)\s*&&(?!.*\|\|)")

# What may come before the command's name.
_ASSIGN = re.compile(r"[A-Za-z_]\w*\+?=")
_WRAPPERS = {"sudo", "time", "env", "nohup", "exec", "command"}
_PYTHON = re.compile(r"python\d\.\d+$")
# A program by its path: "./run.sh", "~/x/bin/tool", ".venv/bin/pip", but not
# "src/app/" or "src/main.py", which are how file trees list things.
_PATH = re.compile(r"\.{1,2}/[^\s:]*[^\s:/]$|(?:[^\s:/]*/)*bin/[^\s:/]+$")
# The same on Windows: ".venv\\Scripts\\python", ".\\run", "C:\\x\\y.exe"; not "C:\\Users\\x".
_WINDOWS_PATH = re.compile(
    r"(?i)(?:[a-z]:|[\w.~%-]+)(?:\\[\w.%-]+)*\\(?:scripts\\[\w.-]+|[\w.-]+\.(?:exe|bat|cmd|ps1))$"
    r"|(?:[\w.~-]*/)*[\w.-]*env/(?-i:Scripts)/[\w.-]+$|\.{1,2}\\[\w.-]+$|\$env:\w+(?:=.*)?$")
_NAME = re.compile(r"[a-z][a-z0-9_.-]*[a-z0-9]$")
_VERSION = re.compile(r"[<>=~^]+v?\d|v?\d+(?:\.\d+)+\+?,?$")
_OPERATOR = re.compile(r"[<>=~^]+$")
# A second word that makes the line a config line, a diagram or a synopsis
# ("demo [options]").
_NOT_AN_ARGUMENT = re.compile(r"[=:(,\[→│├└]|<?-+>|<-+|\|(?!\|)[^|]*$")
_PROSE = frozenset("""
    an and are as at be been but by can could does for from had has have in into is it its let may might must
    not of on or should so sure that the their them then there these this those to was we were when which
    will with without would you your
""".split())


# Known, but no proof on their own, unless a shell-tagged block runs them too.
_NO_PROOF = {"deactivate", "easy_install"}
# `sudo dpkg -i ./x.deb`
_DEB = re.compile(r"(?:sudo )?dpkg (?:-i|--install) [\"']?(?:\./)?([^\s/\"']+\.deb)(?=[\s\"']|$)")
# `demo --help`, `demo init -h  # all options`
_ASKS_HELP = re.compile(r"([\w.-]+)(?: [a-z][\w-]*){0,2} (?:--help|--version|-h)(?:\s+#.*)?")


def looks_like_commands(lines: Iterable[str], names: Collection[str] = (),
                        programs: Collection[str] = ()) -> bool:
    """Whether every command in the block is one a shell user would type:
    it starts with a KNOWN command, one of `names` (see readme_commands),
    or a path to a program. One of the repo's own `programs` counts only when
    asked for help. A block whose first command follows a `$ `
    prompt needs no more proof: the other lines are its output. Not if the
    last command is only for where a test says yes (_ONLY_IF). `dpkg -i x.deb`
    counts below a line that gets x.deb: else the reader has it from elsewhere."""
    found = only_if = False
    files: set[str] = set()  # the last part of each word so far
    scan: Scanner | None = None
    for line in lines:
        deb = _DEB.match(line.strip())
        gets = deb is not None and deb[1] in files
        if ".deb" in line and not line.lstrip().startswith("#"):
            files.update(w.strip("\"'").rpartition("/")[2] for w in line.split())
        if scan is not None and scan.needs_more():
            scan.feed(line)
            continue
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        m = prompt(line)
        if m and not found and (m["cmd"] or "").strip():
            command = m["cmd"].strip()
            # "% " also starts a LaTeX comment, and "$ 100" is a price.
            return _is_command(command, names) if m["sym"] == "%" else not command[0].isdigit()
        scan = Scanner()
        scan.feed(line)
        word = _command_word(text)
        if word is None:
            continue  # only assignments, as in a .env file: no proof either way
        helps = _ASKS_HELP.fullmatch(text)
        if not gets and not _is_command(text, names) and not (helps and helps[1] in programs):
            return False
        found = found or word not in _NO_PROOF or word in names
        only_if = _ONLY_IF.match(" ".join(text.split())) is not None
    # Still open at the end: an apostrophe in prose, or Python's `for x in y:`.
    return found and not only_if and not (scan is not None and scan.needs_more())


# The prompt of an activated environment, without the shell's own or with it: "(venv) pip install x",
# "(venv) > pytest". Bash takes it for a subshell, and stops at the word after it. Not "(Windows) x", "(1) x"
# or "(dry-run) make x", which a program may print.
_IN_ENV = re.compile(r"(?P<indent>[ \t]*)"
                     r"(?:\((?!(?i:win|mac|os ?x|linux|ubuntu|cmd|powershell|fish|zsh|[cg]pu|cuda|or\b|and\b"
                     r"|dry|\w\)|\d+\)))"
                     r"(?P<env>[\w.-]+)\)[ \t]+)+"
                     r"(?:(?P<sym>[$%>])[ \t]+)?(?P<cmd>[\w./~].*)")


def without_env_name(lines: list[str], names: Collection[str] = ()) -> list[str]:
    """`source venv/bin/activate`, `(venv) pip install x`: without the `(venv)`, or with a prompt in its place
    if the block's first command has one. Only before a command that we know, as "(optional) a name" may
    be output, and only where a command starts."""
    found = {i: m for i, line in enumerate(lines) if line.lstrip().startswith("(")
             and (m := _IN_ENV.fullmatch(line)) and (m["sym"] in ("$", "%") or _is_command(m["cmd"], names))}
    if any(map(prompt, lines)):  # then a line without one may be output
        made = {*re.findall(r"activate[ ]+([\w.-]+)|([\w.-]+)/bin/activate", "\n".join(lines))}
        made = {name for names in made for name in names}
        found = {i: m for i, m in found.items() if m["sym"] or m["env"] in made
                 or re.search(r"env|^base$", m["env"], re.IGNORECASE)}
    if not found:
        return lines
    at = next(i for i, ln in enumerate(lines) if ln.strip() and not ln.lstrip().startswith("#"))
    first = prompt(lines[at])
    if at in found and found[at]["sym"] == ">":
        put = "$ "
    elif first and first["cmd"] and first["sym"] in "$%":
        put = f"{first['sym']} "
        typed = from_prompts(lines, 0)
        found = {i: m for i, m in found.items() if typed is None or i not in typed.line_map}
    else:
        put = ""
        found = {i: found[i] for i, _ in statements("\n".join(lines)) if i in found}
    return [f"{found[i]['indent']}{put}{found[i]['cmd']}" if i in found else ln for i, ln in enumerate(lines)]


# First lines no command has. A label or YAML key ("Passed Checks: 1"), a
# folder in a file tree ("tests/"), a record ("@article{x",
# 'requests{code="200"} 3'), and an image name on its own ("host/app:1.0").
# Python's text over several lines or list ('"""Hi', "[1, 2]"), and a line of
# /etc/hosts ("127.0.0.1 localhost"). JSON on one line, and a URL on its own.
# A line of a requirements.txt ("x==1.0", "x @ https://x.dev/x.whl"), a value that bash
# itself sets ('"$OSTYPE"'), and Python's imports and calls
# ("f(x)"): not `import shot.png`, which takes a screenshot. An API's "GET /users".
# A log's "(/home/me/x.py, line 3)", and a section of an RPM spec ("%prep"). "ext install
# me.demo" is typed into VS Code. A compiler's "src/x.c:60:10: error", and a drawing of letters.
_NOT_A_COMMAND = re.compile(r"""
    [A-Za-z][\w()/-]*(?:[ ][\w()/]+){0,4}:(?:\s|$) | \w[\w.-]*/$ | @\w+\{ | \w+\{\w+=
    | \w[\w.-]*(?:/[\w.-]+)+:[\w.-]+$
    | [\w.-]+(?:\[[\w,.-]+\])?(?:==\d[\w.]*$|[ ]@[ ](?:\w+\+)?\w+://)
    | \"\$\{?(?:OSTYPE|HOSTTYPE|MACHTYPE|HOSTNAME|PWD|SECONDS|S?RANDOM|FUNCNAME|BASH_VERS\w+)
        (?:\[[@*\d]\])?\}?\"$
    | [^\s:]+\.\w+:\d+(?::\d+)?:\s | (?=.{3})[_|/\\().,'`\s-]+$
    | (?:GET|POST|PUT|PATCH|DELETE)[ ]+/ | \(/\S+(?:,|\)[ ]?[\[:]) | %[a-z]+(?:\(|$)
    | ext[ ]install[ ][\w-]+\.[\w-]+$
    | import[ ]\w+$ | import[ ][\w.]+[ ]as[ ]\w+$ | from[ ][\w.]+[ ]import[ ] | \w+(?:\.\w+)*\([^\s)]
    | \"{3} | '{3} | \[{1,2}[^\s\[] | \d{1,3}(?:\.\d{1,3}){3}\s
    | Traceback[ ]\(most[ ]
    | \{\s*\"[^\"]*\"\s*: | [a-z][a-z\d+.-]*://\S+$""", re.VERBOSE)
# First lines that only the second gives away: JSON, and `uv tool list`.
_OUTPUT_START = re.compile(
    r"\s*[{\[]\s*\n\s*(?:\"[^\"\n]*\"\s*[:,\]]|[{\[]\s*$)|[\w.-]+ v\d+(?:\.\d+)+\s*\n- ")
# A first word with no letter or digit in it ("***", "├──") isn't a command
# either, except these.
_SYMBOLS = {".", ":", "!", "{", "(", "((", "[", "[["}
_NO_WORD = re.compile(r"[^\w$~\"'`/<\\]+$")


# "├── src/", "|-- src/"; a table's "├─────┼" and "└─────┘" have no name after it, nor has "|---|".
_BRANCH = re.compile(r"[\s│|]*(?:[├└](?:[─-]{1,3}|[─-]{4,9}(?![┬┼┴┤┘]))|[|`]-{1,9}) ?[^\s─|+:-]")


# "~/.config/demo/", alone on its line
_FOLDER = re.compile(r"(?:~|\.{1,2}|\$\w+|\$\{\w+\}|[\w.-]+)?(?:/[\w.@<>{}-]+)*/\s*(?:#.*)?")


def is_folder_tree(lines: Iterable[str]) -> bool:
    """Whether this is a drawing of folders: at most their root above the
    first branch, and mostly branches. Or without branches: only folders,
    and indented below them what they hold."""
    lines = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    roots = [ln for ln in lines if not ln[0].isspace()]
    if lines and lines[0] in roots and len(roots) < len(lines) and all(map(_FOLDER.fullmatch, roots)):
        return True
    first = next((i for i, ln in enumerate(lines) if _BRANCH.match(ln)), len(lines))
    root = lines[:first]
    return len(root) < len(lines) and len(root) <= 1 and not any(
        prompt(ln) or ln.split()[0] in _DRAWS_TREES for ln in root) and (
        2 * sum(_BRANCH.match(ln) is not None for ln in lines) >= len(lines))


_DRAWS_TREES = {"tree", "eza", "exa", "lsd"}


_USAGE_LINE = re.compile(r"\s*usage: (?:\S*/)?([\w.-]+)", re.IGNORECASE)
_HELP_TITLE = re.compile(r"\s*(?:sub)?(?:commands|options|arguments):\s*$", re.IGNORECASE)


def _is_help(lines: list[str]) -> bool:
    """Whether this is what `x --help` prints, from its first line on: "Does
    this and that", "Usage: x [OPTIONS]", "Options:"."""
    at, tool = next(((i, m[1]) for i, ln in enumerate(lines[:6]) if (m := _USAGE_LINE.match(ln))), (0, ""))
    return bool(tool) and any(map(_HELP_TITLE.match, lines[at:])) and not any(
        prompt(ln) or {tool, "--help", "-h"} & {*ln.split()} or _is_command(ln.strip(), ())
        for ln in lines[:at])


# "Flushed 10 records from the model.", not "Rscript run.R".
_SENTENCE = re.compile(r"[A-Z][A-Za-z]+,?(?: (?!-)\S+){3,}(?<![\W\d])[.!]$")


def _is_prose(lines: list[str]) -> bool:
    """Whether a block starts like a sentence ("Chatting with demo", "Layer times"), and that
    or a later line is one, or a drawn table."""
    first = lines[0].split()
    if re.fullmatch(r"[A-Z][A-Za-z]+", first[0]) is None or len(first) < 2 or re.search(
            r"^-|[/=]|\.\w", first[1]):
        return False
    return first[1] in _PROSE or any(
        _SENTENCE.match(ln.strip()) or "━" in ln or "═" in ln or "───" in ln for ln in lines)


# "0 3 * * * demo run", "@daily demo run"
_CRON = re.compile(r"(?:(?:[\d*][\d*/,-]*[ \t]+){3}"
                   r"(?:(?:[\d*][\d*/,-]*|[A-Za-z]{3}(?:[,-][A-Za-z]{3})*)[ \t]+){2}"
                   r"|@(?:reboot|yearly|annually|monthly|weekly|daily|midnight|hourly)[ \t]+)[\w./~$\"'(\[]")
_DOCKERFILE = re.compile(r"(?:FROM|RUN|CMD|LABEL|MAINTAINER|EXPOSE|ENV|ADD|COPY|ENTRYPOINT|VOLUME|USER"
                         r"|WORKDIR|ARG|ONBUILD|STOPSIGNAL|HEALTHCHECK|SHELL)\s")
_SQL = re.compile(
    r"(?:SELECT|WITH|EXPLAIN|USE|SHOW|SET|GRANT|REVOKE|TRUNCATE|BEGIN|COMMIT)\b|INSERT\s+INTO\s|DELETE\s+FROM\s"
    r"|UPDATE\s[^;]*\sSET\s|(?:CREATE|ALTER|DROP)\s+(?:[A-Z]+\s+){0,4}?(?:TABLE|INDEX|VIEW|DATABASE|SCHEMA"
    r"|EXTENSION|USER|ROLE|TYPE|SEQUENCE)\s"
    r"|select\s[^;]*\sfrom\s|insert\s+into\s|delete\s+from\s|create\s+table\s[^;]*\(")
_SQL_OPAQUE = re.compile(r"--(?:[ \t].*)?$|'[^'\n]*'|\"[^\"\n]*\"", re.MULTILINE)


def _is_other_code(lines: list[str]) -> bool:
    """Whether every line of a block is for a Dockerfile, from its FROM on, or for a crontab,
    or it has nothing but SQL, each statement with its `;`."""
    whole = [ln for ln in "\n".join(lines).replace("\\\n", " ").split("\n") if ln.strip()]
    first = next((ln for ln in whole if not ln.startswith("ARG ")), "")
    if first.startswith("FROM ") and all(map(_DOCKERFILE.match, whole)) or whole and all(
            _CRON.match(ln.strip()) for ln in whole):
        return True
    text = _SQL_OPAQUE.sub(lambda m: " " if m[0][0] == "-" else "Q", "\n".join(lines))
    *found, rest = text.split(";")
    return bool(found) and not rest.strip() and all(_SQL.match(part.strip()) for part in found)


def _is_for_an_interpreter(first: str) -> bool:
    """Whether a first line says that the rest is for bats, Python or the like: `#!/usr/bin/env bats`,
    `#!/usr/bin/env -S uv run --script`. Not for a shell, nor for nix-shell, which may start one."""
    if not re.match(r"\s*#!\s*/", first):
        return False
    words = [w.rpartition("/")[2] for w in first.partition("#!")[2].split()]
    if words[0] == "env":
        words = [w for w in words[1:] if not w.startswith("-") and "=" not in w]
    return bool(words) and not words[0].endswith(("sh", "shell"))


def _is_python(lines: list[str]) -> bool:
    """Whether a whole block is Python: it can be read as such, and imports something or has a function or
    a class. Shell hardly ever can; `import shot.png`, which takes a screenshot, and `make` do."""
    text = textwrap.dedent("\n".join(lines))
    if not re.search(r"^(?:from|import|def|async def|class|@\w)", text, re.MULTILINE):
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            body = ast.parse(text).body
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return False
    # Python reads `cat > a.py <<EOF` and `make` as well, as a comparison and a name.
    if any(isinstance(n, ast.Expr) and not isinstance(n.value, (ast.Call, ast.Await, ast.Constant))
           for n in body):
        return False
    return len(body) > 1 and any(isinstance(n, (ast.Import, ast.ImportFrom)) for n in body) or any(
        isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) for n in body)


def cannot_be_commands(lines: Iterable[str]) -> bool:
    """Whether a shell-tagged block is something else: its first line can't
    be a command (output, a file tree, config, a list of options), and no
    other line is one we know. Or it is a program for something else than a shell."""
    lines = list(lines)
    if _is_for_an_interpreter(next(filter(str.strip, lines), "")):
        return True
    lines = [ln for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    if _OUTPUT_START.match("\n".join(lines[:2])) or _is_help(lines) or _is_other_code(lines) or (
            _is_python(lines)):
        return True
    first = True
    for line in lines:
        text = line.strip()
        if first:
            first = False
            word, *rest = text.split(maxsplit=1)
            symbol = word not in _SYMBOLS and _NO_WORD.match(word)
            if prompt(line) or word in KNOWN or (symbol and rest and _is_command(rest[0], ())):
                return False  # also "% pip install x", "❯ pip install x"
            if not (symbol or word.startswith("-") or _NOT_A_COMMAND.match(text) or _is_prose(lines)):
                # A label in another language says nothing of the lines below it.
                if not all(_is_never_typed(ln.strip(), ()) for ln in (lines if _is_label(text) else [text])):
                    return False
        elif prompt(line) or _is_command(text, ()):
            return False
    return not first


# What a program prints below its command: "[INFO] ...", "Traceback (most ...", "Options:",
# "Query: x", a rule of dashes, or a sentence ("Running demo!"), which has no option or path
# where a program has them (`Rscript run.R`).
_PRINTED = re.compile(r"""
    \[?(?:INFO|WARN|WARNING|ERROR|DEBUG)\b[\]:]? \s | Traceback[ ]\(most
    | [^\s:]+\.\w+:\d+(?::\d+)?:\s
    | [A-Za-z][\w-]*:(?:\s|$) | [A-Z][\w() /-]{0,40}:(?:\s\s|$)
    | [a-z]+[ ][a-z]+:$
    | [-=+|*_ ]{4,}$""", re.VERBOSE)
# Below a command also "* Serving x" and "+ x", and below such a line "debug = true".
_ITEM = re.compile(r"[-*+][ \t]+(\S.*)")
_SETTING = re.compile(r"[A-Za-z_][\w.-]* = \S")
# What no shell takes for a command, wherever it is: a tag or the section of a settings file ("[run] x",
# "[models]"), and Python's imports and calls. Not "[uv] pip install x", nor `import shot.png`.
_TAG = re.compile(r"\[{1,2}\w[^\s\[\]]*\]{1,2}(?:\s+(.*))?$")
_IMPORTS = re.compile(r"import[ ][A-Za-z_]\w*(?:[ ]as[ ]\w+)?(?:,[ ].*)?$|from[ ][\w.]+[ ]import[ ]"
                      r"|[A-Za-z_]\w*(?:\.\w+)*\([^\s)]")
_LETTERS = re.compile(r"[^\W\d_]+")
_LOOKS_LATIN = re.compile(r"[\u0370-\u03ff\u0400-\u04ff]")  # Greek and Cyrillic


def _is_never_typed(text: str, names: Collection[str]) -> bool:
    """Whether a line can't be a command in any shell, even at the top of a block: a tag, Python, or a first
    word in other letters than those of English (`安装依赖：`), which no program's name has."""
    if m := _TAG.match(text):
        return not _is_command(m[1] or "", names)
    word, *rest = re.split(r"[\s：]+", text, maxsplit=1)
    if rest and _is_command(rest[0], names) or re.search(r"[a-zA-Z]", word) and _LOOKS_LATIN.search(word):
        return False  # `安装: pip install x`, and a `pip` with a Cyrillic letter, which is a mistake
    return _IMPORTS.match(text) is not None or not re.search(r"[/\\$=\"'`<>|;&]", word) and any(
        not w.isascii() for w in _LETTERS.findall(word))


def _is_label(text: str) -> bool:
    """Whether a line that no shell knows is a title for what is below it: `安装依赖：`, not `[run] x`."""
    return not _IMPORTS.match(text) and text[0] != "[" and (
        text.endswith((":", "：")) or len(text.split()) == 1)


_BEFORE_COMMAND = re.compile(r"(?!(?i:usage|example)s?:)(?:[A-Z][\w-]*:|[^\w\s$~\"'`/.({!\[\\-]+)\s+")
_CAPITAL = re.compile(r"[A-Z][a-z]+[ ](?!-|\S*[/=]|\S*\.\w)[^\s|&;<>]+(?:\s|$)")
_TELLS = re.compile(r"[A-Z][a-z]+(?:ing|ed|ly)\s")  # "Running it", "Verified OK"
# A line of a table, a number, or `...`, where a shell has a command's name, `./x`, `$x` or `(`.
_NO_NAME = re.compile(r"\.{3}|\[+[^\s\[]|[^\W_a-zA-Z]|[^\w\s$~\"'`/.({!\[\\]")
# "xmake all" below "Then:", not "file  The file" below "Options:", nor its "a.b: 1".
_MAY_RUN = re.compile(r"[a-z][\w.-]*(?: [^\s:]+)+$")
_HAS_ROWS = re.compile(r"(?:[A-Za-z]+ )?(?i:options|arguments|flags):$|[-=+|*_ ]{4,}$")
_PROMPT_SIGNS = frozenset("➜❯▶►")


_RULE = re.compile(r"[|\s]*[-=:]{3,}(?:[|+\s]+[-=:]{3,})+[|\s]*$")


def _heads_table(text: str, after: str) -> bool:
    """`Name | Result` above `-----+-------`: the titles of a table's columns."""
    return "|" in text and _RULE.match(after) is not None and (
        text.strip("| ").count("|") == len(re.findall(r"[|+]", after.strip("|+ "))))


def is_table(lines: Iterable[str], commands: Collection[str] = ()) -> bool:
    """Whether a block is nothing but rows of a table, three or more of them, each with the
    same three or more columns, wide gaps between them, and another first word: no command."""
    rows = [re.split(r"\t+| {2,}", ln.strip()) for ln in lines
            if ln.strip() and not ln.lstrip().startswith("#")]
    names = {row[0].split()[0] for row in rows}
    return len(rows) > 2 and len(rows[0]) > 2 and len({len(row) for row in rows}) == 1 and (
        len(names) == len(rows) and not any(_is_command(name, commands) or prompt(name) for name in names)
        and not any(cell.startswith(("-", "#")) for row in rows for cell in row))


def _is_symbol(char: str) -> bool:
    """`┏`, `✓`, `🎯`"""
    return unicodedata.category(char) == "So" and char not in _PROMPT_SIGNS


# 42, 3.5, 90%, ['a', 'b']
_VALUE = re.compile(r"[-+]?\d+(?:\.\d+)*%?|\['[^']*'(?:, '[^']*')*\]")


def _is_value(text: str) -> bool:
    """Whether a line is nothing but a number or a list, which no shell has a command for."""
    if text[0] in "[{" and text[-1] in "]}":
        try:
            json.loads(text)
            return True
        except (ValueError, RecursionError):
            pass
    return _VALUE.fullmatch(text) is not None


_MOST_LINES = 500  # of one value


def _value_over_lines(lines: list[str], start: int) -> int:
    """How many lines from `start` on are one JSON list or object, as `jq` prints it, from its `[` to the
    `]` that is as far in; 0 if none."""
    first = lines[start].rstrip()
    if first.strip() not in ("[", "{"):
        return 0
    end = first.replace("[", "]").replace("{", "}")
    for i in range(start + 1, min(start + _MOST_LINES, len(lines))):
        if lines[i].rstrip() == end:
            return i + 1 - start if _is_value("".join(lines[start:i + 1]).strip()) else 0
    return 0


def _is_printed(text: str, names: Collection[str], below: bool, after: str) -> bool:
    """Whether a line is surely no command. `below`: right below another such line; `after`:
    the line below it."""
    word, *rest = text.split()
    if word in KNOWN or word in _WRAPPERS or word.lower() in names:
        return False
    if not below and (m := _BEFORE_COMMAND.match(text)) and _is_command(text[m.end():], names):
        return False  # "Then: demo init": the reader is to run that
    if (m := _ITEM.match(text)) and not _is_command(m[1], names) or below and _SETTING.match(text):
        return True
    if _is_symbol(word[0]) or _PRINTED.match(text) or _is_value(text) or _heads_table(text, after) or (
            below and word[0] not in _PROMPT_SIGNS and _NO_NAME.match(text)):
        return True
    prose = [w.rstrip(".,:").lower() in _PROSE for w in (word, *rest)]
    if word[0].isupper():
        # "Local files created.", but not "Pip install ." or "Task default".
        text = text.rstrip(" " + "".join(filter(_is_symbol, text)))
        said = text.rstrip(".!:…")
        ends = said != text and said.rstrip("\"'`)")[-1:].isalnum() or (
            any(map(_is_symbol, after[:1])))  # the title of a table
        typed = word[0].lower() + text[1:]
        return (_CAPITAL.match(text) is not None or below) and (
            ends or any(prose) or _TELLS.match(text) is not None) and not is_installer(typed) and (
            ends or word.lower() not in KNOWN or not _is_command(typed, ()))
    return below and (prose[0] or sum(prose) > 1)


# "demo> list" and "demo:/home> cd x", but not "demo> out.txt", which writes a file.
_ITS_PROMPT = re.compile(r"(?P<name>[A-Za-z][\w.-]*)(?:[:@/(\[][^>\n]{0,80})?> (?![\w./-]*\.\w+\s*$)\S")


def typed_lines(lines: list[str]) -> range:
    """The lines of a shell-tagged block that are typed in a program which a command above them starts, as
    its prompt shows: below `demo shell`, from "demo> list" to the end, as those without it may be, too."""
    names: set[str] = set()
    for i, line in enumerate(lines):
        if (m := _ITS_PROMPT.match(line.strip())) and m["name"] in names:
            return range(i, len(lines))
        names.add(next(iter(line.split()), ""))
    return range(0)


def printed_lines(lines: list[str], names: Collection[str] = ()) -> set[int]:
    """The lines of a shell-tagged block without prompts that no shell knows (Python, settings), or that
    are what a command above them prints: from one that no command looks like, up to what may be a
    command, a comment or a blank line, or past that if what follows is indented more than the
    commands, as the lines below a label ("Options:") are. Or lines for a crontab."""
    found: set[int] = set()
    scan: Scanner | None = None
    indent: int | None = None
    printing = rows = False
    for i, line in enumerate(lines):
        if i in found:
            continue
        if scan is not None and scan.needs_more():
            scan.feed(line)
            continue
        text, by = line.strip(), len(line) - len(line.lstrip())
        if not text:
            after = next((ln for ln in lines[i:i + 3] if ln.strip()), "")
            printing = printing and indent is not None and len(after) - len(after.lstrip()) > indent
            continue
        if _CRON.match(text) and not text.endswith("\\"):
            found.add(i)
            continue
        if indent is not None and (value := _value_over_lines(lines, i)):
            found.update(range(i, i + value))
            printing = True
            continue
        if text.startswith("#") or _is_command(text, names):
            printing = False
        elif _is_never_typed(text, names):
            printing = not _is_label(text)
            found.add(i)
            continue
        elif (indent is not None or printing) and (
                printing and by > (indent or 0) and (rows or not _MAY_RUN.match(text)) or _is_printed(
                    text, names, printing, "".join(lines[i + 1:i + 2]).strip())):
            rows = printing and rows or _HAS_ROWS.match(text) is not None
            printing = True
            found.add(i)
            continue
        printing = False
        if text.startswith("#"):
            continue
        indent = by if indent is None else indent
        scan = Scanner()
        scan.feed(line)
    return found


_SAYS_OUTPUT = re.compile(r"(?i)\boutput\b")
_ONLY_OUTPUT = re.compile(r"\W*outputs?\W*", re.IGNORECASE)
# "Run `x diff`, which should look similar to:"
_LOOKS_LIKE = re.compile(r"(?i)\b(?:outputs?|looks?|prints?|shows?|displays?)\b[^.\n]{0,40}"
                         r"\b(?:similar to|like)(?: this| the following)?\s*:\s*$")


# `Rscript plot.R`, `java -jar x.jar`, `scripts/run.sh`
_SCRIPT = re.compile(r"(?:[\w.-]+/)+[\w.-]+\.(?:sh|bash|py|pl|rb|R|js|ts)")
_PLAIN_NAME = re.compile(r"[A-Za-z][\w.-]*")
_A_FILE = re.compile(r"[\w./-]*\w\.[A-Za-z]\w*")


def _is_call(text: str) -> bool:
    """Whether a line calls a script, or something with an option or on a file."""
    word, *args = text.split() or [""]
    return _SCRIPT.fullmatch(word) is not None or _PLAIN_NAME.fullmatch(word) is not None and args != [] and (
        _A_FILE.fullmatch(args[0]) is not None or any(re.match("--?[A-Za-z]", a) for a in args))


def is_shown_output(lines: Iterable[str], lead_in: str, commands: Collection[str] = ()) -> bool:
    """Whether a shell-tagged block is what a command prints: the text above
    it speaks of output, and its first line starts like a sentence ("Starting
    up server, ..."), not like a program ("Rscript run.R"). Or that text is
    nothing but "Output:", or ends in "should look like:" above lines that
    can't be commands ("├─ x", "[-] x"), and no line is a command that we
    know, one of `commands`, or looks like a call of a program."""
    lines = list(lines)
    if (_ONLY_OUTPUT.fullmatch(lead_in) or _LOOKS_LIKE.search(lead_in) and any(
            _NO_NAME.match(ln.strip()) for ln in lines if not ln.lstrip().startswith("#"))) and not any(
            prompt(ln) or _is_command(ln.strip(), commands) or _is_call(ln) for ln in lines):
        return True
    words = next((ln.split() for ln in lines if ln.strip()), [])
    return bool(_SAYS_OUTPUT.search(lead_in)) and len(words) > 2 - bool(_ONLY_OUTPUT.fullmatch(lead_in)) and (
        re.fullmatch(r"[A-Z][a-z]+", words[0]) is not None
        and re.search(r"^-|[/=]|\.\w", words[1]) is None)


# `tool [options] FILE`, `tool [+I x ...]`, `<command> | tool`, `--size <s | m | l>`: how to
# call something, not a command to type. `[--flag]` alone isn't enough: the
# rest may well be the command. Nor do `tr [a-z] [A-Z]` and `sort <in.txt | uniq> out.txt`.
_USAGE = re.compile(r"""
    (?<=[^\s])[ \t]+\[(?![A-Za-z]-[A-Za-z][^\s\]]*\] | (?:INFO|WARN|ERROR|DEBUG|OK)\])
        (?:\.\.\.[ ]?)?[A-Za-z][^\]\[\n,=]*\](?=[\s:]|\|[\[<]|$)
    | [ \t]\[[a-z][\w ]*[ ]?\.\.\.\](?=\s|$) | [ \t]\[\+[A-Za-z][^\[\]\n]*[ ]\.\.\.\](?=\s|$)
    | <(?![\w./-]*\.\w+[ ]*\|)\w[^<>\n&;()|]*\|[^<>\n&;()]*\w>(?=\s|$) | ^[ \t]*<\w[\w -]*>(?=\s)
""", re.VERBOSE | re.MULTILINE)
# `--in [image folder]|[image path]` is a choice, `ls [abc]|wc` isn't.
# `--target greatest|newest|minor`, unless a part is a command to pipe into.
_CHOICE = re.compile(r"\s--[\w-]+[ =]([a-z][\w-]*(?:\|[a-z][\w-]*){2,})(?=\s|$)")
_FILTERS = KNOWN | {"cut", "head", "jq", "less", "more", "sort", "tail", "tr", "uniq", "wc", "xargs"}
_BLANK = re.compile(r"[\[<][\w.|+-]")
_QUOTED = re.compile(r"\"[^\"]*\"|'[^']*'")
_SAYS = re.compile(r"(?:^|(?<=[;&|]))([ \t]*(?:echo|printf))[ \t][^\n;&|]*", re.MULTILINE)
_COMMENT = re.compile(r"(?:^|(?<=\s))#.*", re.MULTILINE)
# `demo format <path> [<path> ...]`
_REPEATS = re.compile(r"[ \t]\[<[\w .-]{1,40}>[ ]?(?:\.\.\.)?\](?=\s|$)")
# `demo your_script.py [script arguments...]`
_MORE = re.compile(r"\s\[[^\[\]\n]*\.\.\.\]\s*$")
# `demo scan [--plain | --json]`
_EITHER = re.compile(r"\s\[--?[\w-]+(?:[ =][^\[\]|\n]{1,40})?[ ]?\|[ ]?-[^\[\]\n]*\](?=\s|$)")
# "path/to/your/config.yml [options]": a command to fill in and run.
_FILL_IN = re.compile(r"path/to/|(?<![a-z])your(?![a-z])", re.IGNORECASE)


def usage_syntax(script: str) -> bool:
    """Whether a script only shows a command's syntax, from its first
    command on."""
    if "<<" in script:
        return False
    text = _QUOTED.sub("Q", _COMMENT.sub("", script)).replace("\\\n", " ").strip()
    text = _SAYS.sub(r"\1", text)  # what it prints is free text
    first = text.split("\n", 1)[0]
    if any(_FILTERS.isdisjoint(m[1].split("|")) for m in _CHOICE.finditer(first)):
        return True
    if _REPEATS.search(first) or _EITHER.search(first):
        return True
    return bool(_BLANK.search(first) and _USAGE.search(text)
                and (not _FILL_IN.search(text) or _MORE.search(first)))


_GAP = re.compile(r"(?<=\S) {2,}(?=\S)")
_FIRST_WORD = re.compile(r"\(?[A-Za-z][\w'’-]*[,;:.]?\s+\S")
# An option, a variable, a pipe or a list: arguments, not a sentence.
_ARGUMENTS = re.compile(r"(?:^|\s)-|[$`]|\s[|&<>]")
_FOR_THE_READER = re.compile(r"\s(?:\[[^\[\]]+\]|<[^<>]+>|[A-Z][A-Z_]+)(?=\s|$)")


def is_menu(lines: Iterable[str]) -> bool:
    """Whether a block lists what a program can do, each command with a description in a column
    of its own and no `#` before it: "demo add NAME   Add one to the list". Every line has to be
    such a row, or go on with the one above it."""
    lines = [ln.expandtabs() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    if any("<<" in ln or ln.endswith("\\") or prompt(ln) for ln in lines):
        return False
    lines = [_COMMENT.sub("", ln).rstrip() for ln in lines]
    starts = Counter(m.end() for ln in lines for m in _GAP.finditer(ln))
    # The last one that most rows share: arguments may have a column too.
    column = max((at for at, n in starts.items() if n > 1 and 2 * n >= len(lines)), default=0)
    if not column:
        return False
    rows: list[tuple[str, str]] = []
    for line in lines:
        if rows and not line[:column].strip():
            continue  # the rest of the description above
        at = next((m for m in _GAP.finditer(line) if m.end() >= column), None)
        if at is None:
            return False
        rows.append((line[:at.start()].strip(), line[at.end():]))
    programs = {command.split()[0] for command, _ in rows}
    # A program that everyone has is there to be used: "make install   Install all of it".
    if len(programs) != 1 or programs & KNOWN or any("/" in p for p in programs) \
            or len({command for command, _ in rows}) < len(rows) \
            or any(is_installer(command) for command, _ in rows):
        return False
    texts = [(command, said) for command, about in rows
             if _FIRST_WORD.match(said := _QUOTED.sub("Q", about)) and not _ARGUMENTS.search(said)]
    # Words like "the", which few arguments are, or a name to fill in before "Add one".
    sure = sum(not _PROSE.isdisjoint(said.lower().split())
               or (said[0].isupper() and _FOR_THE_READER.search(command) is not None)
               for command, said in texts)
    return sure > 1 and 2 * len(texts) >= len(rows)


_SUDO_VALUES = {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T"}


def _split(command: str) -> list[str]:
    """The words after assignments and wrappers; [] if there are none."""
    words = command.split()
    i = 0
    while i < len(words) and (_ASSIGN.match(words[i]) or words[i] in _WRAPPERS):
        if m := _ASSIGN.match(words[i]):
            i = _value_end(words, i, m.end())
        else:
            wrapper = words[i]
            i += 1
            while i < len(words) and words[i].startswith("-"):
                i += 2 if wrapper == "sudo" and words[i] in _SUDO_VALUES else 1  # sudo -H, sudo -u me
    return words[i:]


def _value_end(words: list[str], i: int, start: int) -> int:
    """The index after the assignment at words[i], whose value begins at
    `start` in that word: X="a b" and X=$(curl a) go on over more words."""
    value = words[i][start:]
    end = {'"': '"', "'": "'"}.get(value[:1]) or (")" if value.startswith("$(") else "")
    if not end or (len(value) > 1 and value.endswith(end)):
        return i + 1
    return next((n + 1 for n in range(i + 1, len(words)) if words[n].endswith(end)), len(words))


def _command_word(command: str) -> str | None:
    words = _split(command)
    return words[0].rstrip(";") if words else None


def _is_command(command: str, names: Collection[str]) -> bool:
    words = _split(command)
    if not words:
        return False
    if words[0] != "echo" and "→" in _QUOTED.sub("", command).split(" #")[0].split():
        return False  # "demo init → demo plan → demo run", the order of things
    if _KNOWN_BY_THE_REST.match(" ".join(words)):
        return True
    word, args = words[0].rstrip(";"), words[1:4]
    comment = next((i for i, a in enumerate(args) if a.startswith("#")), len(args))
    args = args[:comment]
    if not (word in KNOWN or word in names or _PYTHON.match(word) or _PATH.match(word)
            or _WINDOWS_PATH.match(word)
            # my-tool-server, of the package my-tool; a longer word is no name.
            or any(word[:m.start()] in names for m in re.finditer("[-_]", word[:200]) if m.start() > 3)):
        return False
    if word == "echo" or not args:
        return True
    if args[0] == "version" and len(args) > 1 and _VERSION.match(args[1]):
        return False  # "git version 2.43.0"
    version = args[1] if _OPERATOR.match(args[0]) and len(args) > 1 else args[0]
    if word != "sleep" and _VERSION.match(version):
        return False  # "python >= 3.10", "demo 1.0"
    if word in ("if", "for", "while", "case"):
        return True  # `for f in ...`; the scanner checks that it is closed
    return not _NOT_AN_ARGUMENT.match(args[0]) and not any(a.rstrip(".,") in _PROSE for a in args)


# `pip install x`, `uv tool install x`, `brew install x`, ... in code or prose.
_INSTALL = re.compile(
    r"\b(?:pip[\d.]*|pipx|uv(?:[ \t]+tool)?|conda|mamba|poetry|pdm|brew|npm|yarn|pnpm|cargo|apt|apt-get)"
    r"[ \t]+(?:install|add|i)[ \t]+([^\n`;&|#<]+)"
)


# "Run `demo --help` to get all the options", "It's also possible to use `demo start`".
_SAID = re.compile(r"(?<!`)`([a-z][\w.-]{3,40}) (?:--?)?[a-z][\w-]*(?: [^`\n]{0,80})?`(?!`)")


def _short_names(package: str, said: set[str]) -> set[str]:
    """`demo` of x-demo or demo-cli, if a sentence calls it."""
    parts = re.split("[-_]", package, maxsplit=6)
    return said & {sep.join(p) for sep in "-_" for i in range(1, len(parts))
                   for p in (parts[:i], parts[i:])}


def readme_commands(scripts: Iterable[str], markdown: str) -> frozenset[str]:
    """Names that are commands in this README: what its shell-tagged blocks
    (`scripts`) run, and the packages it installs, as a package's command
    usually has its name, or a part of it that a sentence calls with arguments."""
    names: set[str] = set()
    said = set(_SAID.findall(markdown))
    for script in scripts:
        scan: Scanner | None = None
        for line in split_lines(script):
            if scan is not None and scan.needs_more():
                scan.feed(line)
                continue
            scan = Scanner()
            scan.feed(line)
            word = _command_word(line.strip())
            if word:
                names.add(word)
    for m in _INSTALL.finditer(markdown):
        for word in m[1].split()[:8]:
            if word in _PROSE:
                break  # "pip install x and then ..."
            if not word.startswith("-"):
                names.add(_package(word))
                names |= _short_names(_package(word), said)
    # Package my-tool has the command my-tool or my_tool.
    names |= {n.replace(a, b) for n in names for a, b in ("-_", "_-")}
    return frozenset(n for n in names if _NAME.match(n) and n not in _PROSE)


_DIRECT = re.compile(r"([A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?@(?:git\+|https?://|file:)")  # name@URL


def _package(word: str) -> str:
    """'"demo[all]>=1.0"' and git+https://host/owner/demo.git@main -> demo."""
    word = word.strip("\"'")
    if m := _DIRECT.match(word):
        return m[1].lower()
    if "://" in word:
        word = word.split("://", 1)[1].split("@")[0].split("#")[0].rstrip("/").rsplit("/", 1)[-1]
        word = word.removesuffix(".git")
    return re.split(r"[\[<>=~!@,]", word, maxsplit=1)[0].lower()
