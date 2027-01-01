"""Which subcommands and options of these lines an installed program's own parser doesn't know.

This file is a program of its own: refused.ask_command() gives its text to the Python of the installed
program, so it needs only the standard library, of Python 3.9 or newer. The program starts as its script
does, up to where it hands the words of a line to argparse, click or Typer. Only the parser is asked then,
and no value is looked at, as a file that isn't there is the reader's. A program that looks at its words
before that itself may do what they say, but is stopped where it goes online, starts another or writes a file.
"""

from __future__ import annotations

import argparse
import ast
import contextlib
import importlib
import importlib.util
import inspect
import json
import os
import runpy
import signal
import sys
import textwrap
from collections.abc import Callable, Iterable, Iterator
from importlib import metadata
from pathlib import Path
from typing import Any, NoReturn

_SECONDS = 10  # for each line
# Who talks to others, starts programs or changes a file before that isn't asked.
_STOPS_AT = {"socket.connect", "socket.bind", "socket.getaddrinfo", "subprocess.Popen", "os.system",
             "os.exec", "os.posix_spawn", "os.fork", "os.forkpty", "pty.spawn", "os.remove", "os.rmdir",
             "os.rename", "shutil.rmtree"}
_WRITES = os.O_WRONLY | os.O_RDWR | os.O_CREAT
# Their groups find a command in the usual way. One of the program's own may read them from the reader's
# settings, or take the word for something else.
_CLICKS = ("click", "typer", "rich_click", "cloup")
_PARSERS = {"argparse", "ArgumentParser", "Typer", *_CLICKS}
# These read a line in a way of their own, and would run what it says.
_OTHERS = {"asyncclick", "cyclopts", "docopt", "fire", "jsonargparse"}
_USUAL = ("get_command", "resolve_command", "parse_args", "make_parser", "make_context", "invoke")
_ADDS_ONE = {"add_parser", "command", "group", "add_command", "add_typer"}
_package = [""]  # of the program
_EXITS = {"exit", "_exit", "SystemExit", "error"}  # `error`: that of argparse
_catches: list[bool] = []  # filled if the program gets to know what its parser refuses
_line = [0, 1]  # the number of the line that a process asks about, and where to tell


def _stop(*said: str) -> NoReturn:
    """There is nothing more to ask, and the program goes no further: it might catch any exception."""
    if said:
        told = "\t".join(("unrot-refused", str(_line[0]), *said))
        os.write(_line[1], f"\n{told}\n".encode("utf-8", "replace"))
    os._exit(0)


def _refuse(kind: str, word: str, has: Iterable[object] = ()) -> NoReturn:
    if kind == "command" and _catches:  # `demo hello` may then be short for `demo run hello`
        _stop()
    names = [*map(str, has)]
    _stop(kind, word, ", ".join(names[:8]) + f" and {len(names) - 8} more" * (len(names) > 8))


def _refuse_command(word: str, has: Iterable[object], everywhere: Iterable[object]) -> NoReturn:
    """Unless the program's source adds one of that name, and none is there now: it may need another package,
    system or setting, such as `if sys.platform == "darwin":`."""
    at: Any = sys.modules.get(_package[0])
    files = [f for folder in getattr(at, "__path__", ()) for f in Path(folder).rglob("*.py")]
    if _plain(word) not in map(_plain, everywhere):
        for file in files or [Path(getattr(at, "__file__", None) or os.devnull)]:
            with contextlib.suppress(Exception):
                text = file.read_text("utf-8", "replace")
                if _plain(word) in _plain(text) and _adds(ast.parse(text), _plain(word)):
                    _stop()
    _refuse("command", word, has)


def _plain(name: object) -> str:
    return str(name).replace("_", "-")


def _adds(tree: ast.AST, word: str) -> bool:
    """Whether it has `@app.command() def up():`, `x.add_parser("up")` or the like."""
    for node in ast.walk(tree):
        given: list[object] = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.decorator_list:
            given = [node.name]
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", "") in _ADDS_ONE:
            values = [*node.args, *(k.value for k in node.keywords if k.arg == "name")]
            given = [getattr(v, key, "") for v in values for key in ("value", "attr", "id")]
        if word in map(_plain, given):
            return True
    return False


def _stop_at(event: str, args: tuple[Any, ...]) -> None:
    if event in _STOPS_AT or event == "open" and args[0] != os.devnull and (args[2] or 0) & _WRITES:
        _stop()


def _ask_click(command: Any, name: str, words: list[str], parent: Any = None) -> NoReturn:
    if any(method in vars(c) for c in type(command).__mro__ if c.__module__.split(".")[0] not in _CLICKS
           for method in _USUAL):
        _stop()
    context = command.context_class(command, info_name=name, parent=parent, **command.context_settings)
    if context.ignore_unknown_options:
        _stop()
    try:
        rest = command.make_parser(context).parse_args([*words])[1]
    except Exception as e:
        if type(e).__name__ == "NoSuchOption":
            _refuse("option", str(getattr(e, "option_name", "")))
        _stop()
    if not hasattr(command, "get_command") or not rest or getattr(command, "chain", False):
        _stop()
    try:  # it may have other names for one, or make no difference between `_` and `-`
        it, left = command.resolve_command(context, [*rest])[1:]
    except Exception:
        if command.get_command(context, rest[0]) is None:
            _refuse_command(rest[0], command.list_commands(context), _in_click(context.find_root().command))
        _stop()
    _ask_click(it, rest[0], left, context)


def _in_click(command: Any) -> Iterator[str]:
    for name, one in getattr(command, "commands", {}).items():
        yield name
        yield from _in_click(one)


def _with_its_commands(parser: argparse.ArgumentParser) -> Iterator[argparse.ArgumentParser]:
    yield parser
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for one in {id(p): p for p in action.choices.values()}.values():
                yield from _with_its_commands(one)


def _watch(words: list[str]) -> None:
    """Have the parsers tell what they don't know, instead of what they do."""
    known = argparse.ArgumentParser.parse_known_args
    asked: list[Any] = []

    def ask(self: Any, given: Any, namespace: Any, strict: bool) -> Any:
        given = [*(sys.argv[1:] if given is None else given)]
        if asked:  # a parser of a subcommand
            return known(self, given, namespace)
        if not given or given != words[-len(given):]:
            _stop()  # the program has put something else in their place
        asked.append(self)
        if not getattr(self, "exit_on_error", True) or _EXITS.isdisjoint(type(self).error.__code__.co_names):
            _catches.append(True)
        for one in _with_its_commands(self):
            for group in one._mutually_exclusive_groups:
                group.required = False  # else that is all it says
            for action in one._actions:
                action.required, action.type = False, None
        try:
            rest = known(self, given, None)[1]
        except BaseException:  # a missing value, say
            _stop()
        for word in rest if strict else ():
            if word.startswith("-") and len(word) > 1:
                _refuse("option", word.split("=")[0])
        _stop()

    def check(self: Any, action: Any, value: Any) -> None:
        if isinstance(action, argparse._SubParsersAction) and value not in action.choices:
            _refuse_command(str(value), action.choices, [
                name for one in _with_its_commands(asked[0]) for its in one._actions
                if isinstance(its, argparse._SubParsersAction) for name in its.choices])

    def main(self: Any, args: Any = None, prog_name: Any = None, *_: object, standalone_mode: bool = True,
             **__: object) -> NoReturn:
        given = [*(sys.argv[1:] if args is None else args)]
        if not given or given != words[-len(given):]:
            _stop()
        if not standalone_mode:
            _catches.append(True)
        _ask_click(self, prog_name or "x", given)

    its: Any = argparse.ArgumentParser
    its.parse_args = lambda self, args=None, namespace=None: ask(self, args, namespace, True)[0]
    its.parse_known_args = lambda self, args=None, namespace=None: ask(self, args, namespace, False)
    its._check_value = check
    # Each of them may have a `main` of its own, and newer versions of Typer bring a click of their own. No
    # command runs without a context, so one that a `main` of the program's own starts stops there.
    for library in _CLICKS:
        with contextlib.suppress(Exception):  # the program may load it only now
            importlib.import_module(library)
    for name, module in [*sys.modules.items()]:  # None for one that a program doesn't want imported
        for one in [*getattr(module, "__dict__", {}).values()] if name.split(".")[0] in _CLICKS else ():
            for method, ours in (("main", main), ("make_context", lambda *_, **__: _stop())):
                if isinstance(one, type) and method in vars(one):
                    setattr(one, method, ours)


def _has_parser(module: str, function: Any) -> bool:
    """Whether one of the modules that came with a program has a parser: what has none may do anything."""
    try:  # many a `main` starts with `from .cli import app`
        body = ast.parse(textwrap.dedent(inspect.getsource(function))).body[0]
        imports: list[ast.stmt] = [n for n in getattr(body, "body", [])
                                   if isinstance(n, (ast.Import, ast.ImportFrom))]
        exec(compile(ast.Module(imports, []), "main", "exec"), {**inspect.unwrap(function).__globals__})
    except Exception:
        pass
    top = module.split(".")[0]
    return not _OTHERS & {*sys.modules} and any(
        name.split(".")[0] == top and _PARSERS & {*getattr(it, "__dict__", ())}
        for name, it in [*sys.modules.items()])


def _try(program: Callable[[], object], number: int, words: list[str], out: int) -> None:
    signal.alarm(_SECONDS)
    sys.argv[1:] = words
    _line[:] = number, out
    _watch(words)
    sys.dont_write_bytecode = True
    sys.addaudithook(_stop_at)
    program()


def _imports(module: str, code: str) -> bool:
    """Do what a module imports before it runs anything, and tell whether its package has a parser then."""
    its = {"__name__": "x", "__package__": module.rpartition(".")[0]}
    with contextlib.suppress(Exception):
        imports: list[ast.stmt] = [n for n in ast.parse(code).body
                                   if isinstance(n, (ast.Import, ast.ImportFrom))]
        exec(compile(ast.Module(imports, []), "main", "exec"), its)
    return not _OTHERS & {*sys.modules} and (bool(_PARSERS & {*its}) or any(
        name.split(".")[0] == module.split(".")[0] and _PARSERS & {*getattr(it, "__dict__", ())}
        for name, it in [*sys.modules.items()]))


def _by_module(module: str, folder: str, lines: list[tuple[int, list[str]]], out: int) -> Any:
    """What `python -m` runs, if its package is installed and that has a parser. If the package has no such
    module, it is told for each of the lines. Not if the reader's folder has it."""
    top, path = module.partition(".")[0], Path(folder, *module.split("."))
    package = importlib.util.find_spec(top)
    there = [*(package.submodule_search_locations or ())] if package else []
    if not there or any(p.exists() for p in (path, path.with_suffix(".py"), Path(folder, "src", top))):
        return None
    try:
        spec = importlib.util.find_spec(module)
        if spec and spec.submodule_search_locations is not None:
            spec = importlib.util.find_spec(module := f"{module}.__main__")
    except ModuleNotFoundError as e:
        if not f"{module}.".startswith(f"{e.name}."):
            return None  # the package needs something else
        spec = None
    if spec is None:
        if all("-packages" in Path(p).parts[-2] for p in there if len(Path(p).parts) > 1):
            for number, _ in lines:
                os.write(out, f"\nunrot-refused\t{number}\tmodule\t{module.removesuffix('.__main__')}\t\n"
                         .encode("utf-8", "replace"))
        return None
    _package[0] = top
    code = getattr(spec.loader, "get_source", lambda _: "")(module) or ""
    return (lambda: runpy.run_module(module, run_name="__main__", alter_sys=True)) if _imports(
        module, code) else None


def main(folder: str, name: str, lines: list[tuple[int, list[str]]], out: int) -> None:
    sys.path[:] = [path for path in sys.path if path]
    os.chdir(folder)  # with the reader's settings, if there are any
    if name.startswith("python -m "):
        sys.argv = [name]
        if (module := _by_module(name.rpartition(" ")[2], folder, lines, out)) is not None:
            _each(module, lines, out)
        return
    entry: Any = next((e for d in metadata.distributions() for e in d.entry_points
                       if e.group == "console_scripts" and e.name == name), None)
    sys.argv = [name]
    _package[0] = entry.value.partition(":")[0].partition(".")[0].strip() if entry else ""
    if entry is None or not _has_parser(entry.value.split(":")[0].strip(), program := entry.load()):
        return
    _each(program, lines, out)


def _each(program: Callable[[], object], lines: list[tuple[int, list[str]]], out: int) -> None:
    for number, words in lines:
        if child := os.fork():
            os.waitpid(child, 0)
        else:
            try:
                _try(program, number, words, out)
            finally:
                os._exit(0)


if __name__ == "__main__":
    ours = os.dup(1)
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)  # what the program prints
    try:
        main(sys.argv[1], sys.argv[2], json.loads(sys.argv[3]), ours)
    finally:
        os._exit(0)
