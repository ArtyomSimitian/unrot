"""What a README's Python examples import, call or look up that the project's installed package doesn't have.

unrot doesn't run these examples, but the package's source tells (docs/design.md, section 4). This file is
a program of its own: usage.examples_command() gives its text to the README's Python in the container, so it
needs only the standard library, of Python 3.9 or newer. It parses the examples and the package, and
imports and runs neither. What the source doesn't tell for sure is None here, and nothing is said about it.
"""

from __future__ import annotations

import ast
import builtins
import contextlib
import functools
import importlib.util
import json
import os
import re
import signal
import site
import sys
import warnings
from collections.abc import Callable, Collection, Iterable
from importlib import metadata
from importlib.machinery import PathFinder
from typing import TYPE_CHECKING, Any, NamedTuple

MARK = "unrot-example"
_MAX_SIZE, _MAX_FILES, _MAX_SAID = 1_000_000, 3000, 200  # bytes of a file, files of a package, findings
_MAX_TIME = 20  # seconds: what is found by then is told
_UNREADABLE = (SyntaxError, ValueError, RecursionError, MemoryError)
DEFINES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_PLAIN = {"object", "ABC", "abc.ABC", "Generic", "typing.Generic"}
# With these, a module can have names, and an object attributes, that the source doesn't show.
_OPEN = re.compile(r"\b(?:globals|vars|locals|exec|eval)\(|\b(?:sys\.modules|__path__|extend_path"
                   r"|declare_namespace|initpkg)\b|__dict__\.update")
_OPEN_CLASS = re.compile(r"\b(?:setattr|vars|locals|exec)\(|__dict__|__[gs]etattr|__slots__"
                         r"|\bextra\b.{1,9}allow|\bmodel_config = \w+$|\bclass Config\(")
_OPEN_PACKAGE = re.compile(r"\bsetattr\(\s*(?:sys\.modules|cls\b|[A-Z])|\bsys\.modules\[[^]\n]*\]\s*="
                           r"|\bsys\.meta_path\b")
# From outside: `client.x = 1`, `a.x, a.y = 1, 2`, `def x(self)` that is in no class, and "x.py", which the
# package may write itself.
_SETS = re.compile(r"(?<!\bself)\.(\w+)(?=\s*(?:[,:][^=\n]{0,200})?=(?!=))|^(?:async )?def (\w+)\(\s*self\b"
                   r"|\b(\w+\.py)[\"']", re.MULTILINE)
_BASES = re.compile(r"^[ \t]*class \w+(?:\[[^\n]{0,200}?\])?\(([^:]{0,500})", re.MULTILINE)
_RENAMED = re.compile(r"\b(\w+) as (\w+)|^[ \t]*(\w+) = (?:\w+\.)*(\w+)$", re.MULTILINE)
# What objects of a class get from one of these, which many packages build on. Not what isn't a word.
_BUILT_ON = {
    ("pydantic", "BaseModel"): {
        "__init__", "__iter__", "__eq__", "__repr__", "__class_getitem__", "construct", "copy", "dict",
        "fields", "from_orm", "json", "parse_file", "parse_obj", "parse_raw", "schema", "schema_json",
        "update_forward_refs", "validate"},
    ("msgspec", "Struct"): {"__init__", "__iter__", "__eq__", "__repr__", "__class_getitem__"},
}
# What an object needs, to be used in these ways. Not `handle(x)`: that may be a function of the reader's.
_USES = {"used with `[...]`": ["__getitem__"],
         "used in `for`": ["__iter__", "__getitem__"], "used in `async for`": ["__aiter__"],
         "used in `with`": ["__enter__"], "used in `async with`": ["__aenter__"]}
_OTHER_CLASS = re.compile(r"(?:Enum|Flag)\b|=(?!(?:abc\.)?ABCMeta\b)")
_INIT = ast.parse("def __init__(self): pass").body[0]
_DATACLASS = re.compile(
    r"(dataclasses\.)?dataclass(?:\((?:(?:frozen|eq|order|repr|slots)=\w+(?:, )?)*\))?")
# Decorators that leave alone how a function is called, by their module.
_SAME_CALL = {"abc": {"abstractmethod"}, "typing": {"final", "override"},
              "typing_extensions": {"final", "override"},
              "functools": {"cache", "lru_cache"}, "contextlib": {"contextmanager", "asynccontextmanager"}}
_PROPERTY = {"property", "cached_property", "functools.cached_property"}
_CATCHES = re.compile(r"\b(?:Import|ModuleNotFound|Attribute|Type|Name)Error\b")


class Module:
    """A module's source. Without a `tree` it can't be read: it is compiled, say, or a folder."""

    def __init__(self, name: str, file: str | None, folders: Iterable[str] | None) -> None:
        self.name, self.folders = name, [f for f in folders or () if not os.path.islink(f)]
        self.package = name if folders else name.rpartition(".")[0]
        self.text = ""
        self.tree: ast.Module | None = None
        self.names: dict[str, list[Any]] = {}
        # A stub beside it may tell otherwise.
        if file and file.endswith(".py") and not os.path.exists(file + "i"):
            with contextlib.suppress(OSError, ImportError, *_UNREADABLE):
                self.text = read(file)
                tree = ast.parse(self.text)
                self.names = bindings(tree.body, self.package)
                for name in [name for n in ast.walk(tree) if isinstance(n, ast.Global) for name in n.names]:
                    self.names.setdefault(name, []).append(None)
                self.tree = tree
        # A folder without an `__init__.py`. With modules of its own in it, it isn't one that packages share.
        self.plain = file is None and any(
            f.endswith(".py") for folder in self.folders for f in os.listdir(folder))


class Thing(NamedTuple):
    """What an expression gives: a "module", a "class", an "object" of a class, a "function", or a "promise"
    of what `await` gives."""
    kind: str
    module: Module
    node: Any = None
    of: Thing | None = None
    """Of an object's method: the class that has it. Of a promise: what comes."""


MISSING = Thing("missing", Module("", None, None))
if TYPE_CHECKING:
    Look = Callable[[str], Thing | None]
    Say = Callable[[ast.AST, str], None]
    Env = dict[str, Thing | None]


def read(file: str) -> str:
    """The source. A link may lead anywhere, and a file that isn't a regular one may have no end."""
    if os.path.islink(file) or os.path.islink(os.path.dirname(file)) or not os.path.isfile(file):
        raise ValueError
    with open(file, "rb") as f:
        source = f.read(_MAX_SIZE + 1)
    if len(source) > _MAX_SIZE:
        raise ValueError
    return importlib.util.decode_source(source)


def stored(node: ast.AST) -> set[str]:
    """The names that are bound anywhere in it."""
    names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)}
    names |= {n.arg for n in ast.walk(node) if isinstance(n, ast.arg)}
    others = [getattr(n, k, None) for n in ast.walk(node) for k in ("name", "asname", "rest")]
    return names | {name.partition(".")[0] for name in others if isinstance(name, str)}


def bindings(body: Iterable[Any], package: str) -> dict[str, list[Any]]:
    """What is bound to each name: a class, a function, a value, `x: X = 1`, `(module, name)` for an
    import, or None for what isn't clear, as in an `if` or a `try`."""
    names: dict[str, list[Any]] = {}
    for n in body:
        target = n.targets[0] if isinstance(n, ast.Assign) and len(n.targets) == 1 else None
        if isinstance(n, DEFINES):
            if not any(ast.unparse(d).endswith("overload") for d in n.decorator_list):
                names.setdefault(n.name, []).append(n)
        elif isinstance(n, ast.ImportFrom):
            module = importlib.util.resolve_name("." * n.level + (n.module or ""), package)
            for a in n.names:
                names.setdefault(a.asname or a.name, []).append((module, a.name))
        elif isinstance(n, ast.Import):
            for a in n.names:
                top = a.name.partition(".")[0]
                names.setdefault(a.asname or top, []).append((a.name if a.asname else top, ""))
        elif isinstance(n, ast.If) and not n.orelse and ast.unparse(n.test).endswith("TYPE_CHECKING"):
            for name, bound in bindings(n.body, package).items():
                names.setdefault(name, []).extend(bound)
        else:
            for name in stored(n):
                names.setdefault(name, []).append(
                    n.value if isinstance(target, ast.Name) else n if isinstance(n, ast.AnnAssign) else None)
    return names


@functools.cache
def members(cls: Thing) -> dict[str, list[Any]]:
    """What the body of a class binds, and what its methods set on `self`."""
    names = bindings(cls.node.body, cls.module.package)
    whole = {target: n.value if isinstance(n, ast.Assign) else n for n in ast.walk(cls.node)
             if isinstance(n, (ast.Assign, ast.AnnAssign))
             for target in (n.targets if isinstance(n, ast.Assign) else [n.target])}
    for n in ast.walk(cls.node):
        if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store):
            names.setdefault(n.attr, []).append(whole.get(n))
    return names


def given(text: str) -> set[str]:
    """The names that code gives to modules and classes from outside, and with a "(" those that classes
    inherit from, also under another name (`from .core import Base as B`)."""
    if _OPEN_PACKAGE.search(text):
        raise ValueError
    bases = {name for names in _BASES.findall(text) for name in re.findall(r"\w+", names)}
    bases |= {first or value for first, new, name, value in _RENAMED.findall(text) if (new or name) in bases}
    names = {f"({name}" for name in bases}
    for m in _SETS.finditer(text):
        before = text[max(0, m.start() - 300):m.start()].rpartition("\n")[2]
        if not m[1] or len(re.findall(r"\w\(", before)) <= before.count(")"):  # not `f(client.x, y=1)`
            names |= {name for name in m.groups() if name}
    return names


class Package:
    """The project's installed package: `tops` are its modules at the top, each with "demo 1.2"."""

    def __init__(self, tops: dict[str, str], code: str) -> None:
        self.tops, self.code = tops, code  # of the examples, which may set something on it, too
        self.modules: dict[str, Module | None] = {}
        self.known: dict[tuple[str, str], Thing | None] = {}
        self.known_given: dict[str, set[str] | None] = {}

    def label(self, module: Module) -> str:
        return self.tops[module.name.partition(".")[0]]

    def module(self, name: str) -> Module | None:
        if name not in self.modules:
            above, _, last = name.rpartition(".")
            parent = self.module(above) if above else None
            found = (PathFinder.find_spec(last, parent.folders) if parent
                     else importlib.util.find_spec(name) if name in self.tops else None)
            # Not found, but there: for another Python, say, or only a stub.
            there = found or parent and any(
                f.startswith(f"{last}.") for folder in parent.folders for f in os.listdir(folder))
            file, folders = (found.origin, found.submodule_search_locations) if found else (None, None)
            self.modules[name] = Module(name, file, folders) if there else None
        return self.modules[name]

    def may_get(self, module: Module, name: str) -> bool:
        """Whether code anywhere in the package may give this name to a module or a class, or if that isn't
        clear, for too many files or compiled ones."""
        top = module.name.partition(".")[0]
        if top not in self.known_given:
            root = self.module(top)
            files = [os.path.join(at, f) for folder in (root.folders if root else ())
                     for at, _, names in os.walk(folder) for f in names]
            self.known_given[top] = None
            if len(files) <= _MAX_FILES and not any(f.endswith((".so", ".pyd")) for f in files):
                with contextlib.suppress(OSError, *_UNREADABLE):
                    names = given(self.code) | given(root.text if root else "")
                    for file in files:
                        names |= given(read(file)) if file.endswith(".py") else set()
                    self.known_given[top] = names
        known = self.known_given[top]
        return known is None or name in known

    def find(self, module: Module, name: str,
             seen: set[str] | None = None) -> list[tuple[Module, Any]] | None:
        """Where a module gets a name from. [] if it doesn't have it, None if that isn't clear."""
        seen = seen or set()
        seen.add(module.name)
        inner = self.module(f"{module.name}.{name}")
        if name in module.names:
            # Both, unless it is `from .run import run`: which one it is depends on the order.
            both = [(module, None)] if inner and (inner.name, name) not in module.names[name] else []
            return [(module, b) for b in module.names[name]] + both
        for star in module.names.get("*", ()):
            at = self.module(star[0]) if star else None
            if at and at.name in seen:
                continue
            found = self.find(at, name, seen) if at else None
            if found != []:
                return found
        if inner:
            # `from demo import run` asks `__getattr__` first.
            return None if "__getattr__" in module.names else [(module, (inner.name, ""))]
        closed = module.plain or module.tree and not (
            "__getattr__" in module.names or name.startswith("__") or _OPEN.search(module.text))
        file = module.name.rpartition(".")[2] + ".py"
        return [] if closed and not self.may_get(module, name) and not self.may_get(module, file) else None

    def lacks(self, module: str) -> bool:
        """Whether the package has no such module, for sure."""
        above, _, last = module.rpartition(".")
        if self.module(module) or not above:
            return self.module(module) is None and module in self.tops
        parent = self.module(above)
        return self.find(parent, last) == [] if parent else self.lacks(above)

    def member(self, module: Module, name: str) -> Thing | None:
        """What a module has under this name, or MISSING."""
        key = module.name, name
        if key not in self.known:
            self.known[key] = None  # until it is known: imports can go in circles
            found = self.find(module, name)
            self.known[key] = MISSING if found == [] else (
                self.thing(*found[0]) if found and len(found) == 1 else None)
        return self.known[key]

    def thing(self, module: Module, binding: Any) -> Thing | None:
        got: Thing | None = None
        if isinstance(binding, tuple):
            if at := self.module(binding[0]):
                got = self.member(at, binding[1]) if binding[1] else Thing("module", at)
        elif isinstance(binding, DEFINES):
            got = Thing("class" if isinstance(binding, ast.ClassDef) else "function", module, binding)
        elif isinstance(binding, ast.AnnAssign):
            got = self.told(binding.annotation, module)
        elif binding:
            got = self.value(binding, lambda name: self.member(module, name))
        return None if got is MISSING else got

    def told(self, annotation: Any, module: Module) -> Thing | None:
        """The object that an annotation tells of, if it can't be one of a class that inherits from that."""
        if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
            with contextlib.suppress(*_UNREADABLE):
                annotation = ast.parse(annotation.value, mode="eval").body
        if isinstance(annotation, ast.BinOp) and ast.unparse(annotation.right) == "None":
            annotation = annotation.left
        elif isinstance(annotation, ast.Subscript) and ast.unparse(annotation.value).endswith("Optional"):
            annotation = annotation.slice
        cls = self.thing(module, annotation) if isinstance(annotation, (ast.Name, ast.Attribute)) else None
        if cls is None or cls.kind != "class" or self.may_get(cls.module, f"({cls.node.name}"):
            return None
        return cls._replace(kind="object")

    def family(self, cls: Thing) -> tuple[list[Thing], Collection[str] | None]:
        """A class and those that it inherits from, and the names that it has from Python's own classes or
        known ones of another package, or None if there may be more. No classes if a decorator, a
        metaclass or a `__new__` may change what a call gives."""
        family: list[Thing] = []
        more: set[str] | None = set()
        left = [cls]
        while left:
            cls = left.pop(0)
            if cls in family:
                continue
            if cls.kind not in ("class", "object"):
                return [], None
            family.append(cls)
            header = ", ".join(map(ast.unparse, [*cls.node.bases, *cls.node.keywords]))
            other = [d for d in cls.node.decorator_list if not self.plain(d, cls.module)]
            if other or _OTHER_CLASS.search(header) or "__new__" in members(cls):
                return [], None
            bases = [b.value if isinstance(b, ast.Subscript) else b for b in cls.node.bases]
            above: list[Thing] = []
            for b in bases if more is not None else ():
                base = self.thing(cls.module, b)
                if base and base.kind == "class" and base != cls:
                    above.append(base)
                elif ast.unparse(b) not in _PLAIN:
                    names = self.outside(cls.module, b)
                    more = None if more is None or names is None else more | {*names}
            left = above + left
        return family, more

    def outside(self, module: Module, base: ast.expr) -> Iterable[str] | None:
        """The names that a class of Python's own has, or a known one of another package."""
        name, bound = ast.unparse(base), module.names.get(ast.unparse(base).partition(".")[0], [])
        if not bound:
            own = getattr(builtins, name, None)
            return dir(own) if isinstance(own, type) and "*" not in module.names else None
        if len(bound) == 1 and isinstance(bound[0], tuple):
            return _BUILT_ON.get((bound[0][0], bound[0][1] or name.rpartition(".")[2]))
        return None

    @staticmethod
    def same_call(decorator: str, module: Module) -> bool:
        """Whether this decorator, by its name in the module, leaves alone how a function is called."""
        top, _, name = decorator.rpartition(".")
        bound = module.names.get(top or name, [])
        its = bound[0] if len(bound) == 1 and isinstance(bound[0], tuple) else ("", "")
        return (its[1] or name) in _SAME_CALL.get(its[0], ())

    def plain(self, decorator: ast.expr, module: Module) -> bool:
        """Whether it is Python's own `@dataclass`: Pydantic, attrs and Flax have others."""
        m = _DATACLASS.fullmatch(ast.unparse(decorator))
        return m is not None and module.names.get("dataclasses" if m[1] else "dataclass") == [
            ("dataclasses", "" if m[1] else "dataclass")]

    def attribute(self, of: Thing, name: str) -> Thing | None:
        """What it has under this name, or MISSING."""
        if of.kind == "module":
            return self.member(of.module, name)
        family, more = self.family(of)
        having = [cls for cls in family if name in members(cls)]
        if name == "__init__" and (made := [i for i, cls in enumerate(family) if cls.node.decorator_list
                                            or cls in having]) and family[made[0]] not in having:
            return None if more is None or more else self.made(family[made[0]:])
        if having:
            cls, found = having[0], members(having[0])[name]
            if cls != family[0] and (len(having) > 1 or more is None) and any(
                    len(c.node.bases) > 1 for c in family):
                return None  # which one it is depends on their order, or on a class that isn't known
            # `Client.run()` may be short for that of an object.
            it = [self.held(of, cls, name, b) if of.kind == "object" else self.of_class(of, cls, b)
                  for b in found]
            return it[0] if all(i == it[0] for i in it) else None
        if name == "__init__" and more is not None and not more:
            return Thing("function", of.module, _INIT, of)
        if more is None or name in more or name.startswith(("__", "model_")) or any(
                self.may_get(cls.module, name) for cls in family):
            return None
        return None if self.is_open(family) else MISSING

    @staticmethod
    def is_open(family: list[Thing]) -> bool:
        """Whether the code of these classes may give their objects more."""
        code = [c.module.text.split("\n")[c.node.lineno - 1:c.node.end_lineno] for c in family]
        return any(_OPEN_CLASS.search(line) for lines in code for line in lines)

    def made(self, family: list[Thing]) -> Thing | None:
        """The `__init__` that the first of these classes gets from `@dataclass`, if its fields are plain."""
        fields: dict[str, str] = {}
        for cls in reversed(family):
            for n in cls.node.body if cls.node.decorator_list else ():
                if isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name):
                    kind, value = ast.unparse(n.annotation), ast.unparse(n.value) if n.value else ""
                    if re.search(r"InitVar|KW_ONLY", kind) or re.search(r"\b(?:init|kw_only)=", value):
                        return None
                    if "ClassVar" not in kind:
                        needed = not value or "field(" in value and "default" not in value
                        fields[n.target.id] = n.target.id + "=0" * (not needed)
        with contextlib.suppress(*_UNREADABLE):
            init = ast.parse(f"def __init__({', '.join(['self', *fields.values()])}): pass").body[0]
            return Thing("function", family[0].module, init, family[0])
        return None

    def of_class(self, of: Thing, cls: Thing, binding: Any) -> Thing | None:
        """What `Client.run` is, if that isn't short for the `run` of an object."""
        if not isinstance(binding, DEFINES[:2]) or not {"classmethod", "staticmethod"} & set(
                map(ast.unparse, binding.decorator_list)):
            return None
        return Thing("function", cls.module, binding, of)

    def held(self, of: Thing, cls: Thing, name: str, binding: Any) -> Thing | None:
        """What an object has under this name, from what its class binds to it."""
        if isinstance(binding, DEFINES[:2]):
            if _PROPERTY.isdisjoint(map(ast.unparse, binding.decorator_list)):
                return Thing("function", cls.module, binding, of)
            return self.told(binding.returns, cls.module)
        # What the class itself holds may give an object something else, as a field of an ORM does.
        if isinstance(binding, ast.ClassDef) or self.may_get(cls.module, name) or any(
                isinstance(n, ast.Assign) and n.value is binding for n in cls.node.body):
            return None
        if isinstance(binding, ast.Call):  # `self.jobs = Jobs(self)`
            local = stored(cls.node)
            got = self.value(binding, lambda name: None if name in local else self.member(cls.module, name))
            return None if got is MISSING else got
        return self.thing(cls.module, binding) if isinstance(binding, ast.AnnAssign) else None

    def result(self, of: Thing) -> Thing | None:
        """What a call of it gives."""
        if of.kind != "function" or not {"classmethod", "staticmethod"}.issuperset(
                map(ast.unparse, of.node.decorator_list)):
            return of._replace(kind="object") if of.kind == "class" else None
        if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in ast.walk(of.node)):
            return None  # a generator
        got = self.told(of.node.returns, of.module)
        if of.of and of.node.returns and ast.unparse(of.node.returns).endswith("Self"):
            got = of.of._replace(kind="object")
        return Thing("promise", of.module, of.node, got) if isinstance(of.node, ast.AsyncFunctionDef) else got

    def misfit(self, call: ast.Call, it: Thing) -> str | None:
        """Why a call of it can't work, for its arguments."""
        does = self.attribute(it._replace(kind="object"), "__init__") if it.kind == "class" else it
        if does is None or does.kind != "function":
            return None
        by = {ast.unparse(d.func if isinstance(d, ast.Call) else d) for d in does.node.decorator_list}
        if not all(name in ("classmethod", "staticmethod") or self.same_call(name, does.module)
                   for name in by):
            return None
        args, bound = does.node.args, does.of is not None and "staticmethod" not in by  # `self` is filled
        names = [a.arg for a in args.posonlyargs + args.args]
        needed = names[bound:len(names) - len(args.defaults)][len(call.args):]
        names, given = names[bound:], [k.arg for k in call.keywords]
        extra = [f"`{k}`" for k in given if k and k not in names + [a.arg for a in args.kwonlyargs]]
        if extra and not args.kwarg:
            return f"takes no {', '.join(extra)}"
        if None in given or any(isinstance(n, ast.Starred) for n in call.args):
            return None
        if len(call.args) > len(names) and not args.vararg:
            return f"takes {len(names)} positional argument{'s' * (len(names) != 1)}, not {len(call.args)}"
        needed += [a.arg for a, default in zip(  # noqa: B905
            args.kwonlyargs, args.kw_defaults) if default is None]
        lacks = [f"`{n}`" for n in needed if n not in given]
        return f"needs {', '.join(lacks)}" if lacks else None

    def lacks_method(self, of: Thing, *names: str) -> bool:
        """Whether an object has none of these special methods, for sure."""
        family, more = self.family(of)
        return more is not None and {*names}.isdisjoint(more) and not self.is_open(family) and not any(
            name in members(cls) or self.may_get(cls.module, name) for cls in family for name in names)

    def misused(self, node: ast.AST, of: Thing | None, use: str) -> str | None:
        """Why this expression can't be used in one of the ways of _USES, or be "called" if it is a module."""
        if of is None or of is MISSING or of.kind == "promise" and use == "called":
            return None
        label, name = self.label(of.module), ast.unparse(node)
        if of.kind == "promise":
            return f"`{of.node.name}()` of {label} needs an `await`"
        if of.kind == "module" and use == "called":
            its = of.module.tree and "__class__" not in of.module.text
            may = self.may_get(of.module, of.module.name.rpartition(".")[2])
            return f"`{name}` is a module of {label}, which can't be called" if its and not may else None
        if of.kind == "object" and use in _USES and self.lacks_method(of, *_USES[use]):
            what = f"`{name}` is a `{of.node.name}`" if len(name) < 60 else f"a `{of.node.name}`"
            return f"{what} of {label}, which can't be {use}"
        return None

    def value(self, node: Any, look: Look, say: Say = lambda node, what: None) -> Thing | None:
        """What an expression gives, with what `look` says of its names. `say` gets what can't work in it."""
        if isinstance(node, ast.Name):
            return look(node.id)
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return None  # they have names of their own
        given = {child: self.value(child, look, say) for child in ast.iter_child_nodes(node)}
        if isinstance(node, ast.Attribute) and (of := given[node.value]):
            if of.kind == "promise":
                if node.attr not in ("send", "throw", "close") and not node.attr.startswith("cr_"):
                    say(node, self.misused(node.value, of, "") or "")
                return None
            got = self.attribute(of, node.attr)
            if got is MISSING and isinstance(node.ctx, ast.Load):
                at = of.module.name if of.kind == "module" else of.node.name
                say(node, f"{self.label(of.module)} has no `{at}.{node.attr}`")
            return got
        if isinstance(node, ast.Call) and (of := given[node.func]):
            if of.kind in ("function", "class") and (why := self.misfit(node, of)):
                name = f"{of.of.node.name}.{of.node.name}" if of.of else of.node.name
                say(node, f"`{name}()` of {self.label(of.module)} {why}")
            elif why := self.misused(node.func, of, "called"):
                say(node, why)
            return self.result(of)
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load) and (
                why := self.misused(node.value, given[node.value], "used with `[...]`")):
            say(node, why)
        if isinstance(node, ast.Await) and (of := given[node.value]) and of.kind == "promise":
            return of.of
        if isinstance(node, ast.withitem) and (of := given[node.context_expr]) and of.kind == "object":
            enter = self.attribute(of, "__enter__") or self.attribute(of, "__aenter__")
            gives = [n for n in ast.walk(enter.node) if isinstance(n, ast.Return)] if enter else []
            return of if [*map(ast.unparse, gives)] == ["return self"] else None
        return None


class Examples:
    """The README's examples, read from top to bottom like the cells of a notebook."""

    def __init__(self, package: Package, examples: Iterable[dict[str, Any]]) -> None:
        self.package = package
        self.said: dict[str, tuple[int, int, str, str]] = {}
        """What can't work: its README lines, and the module and the name if it is an import."""
        self.quiet = True
        self.meant: dict[str, set[Thing | None]] = {}
        """All that a name stands for somewhere in the examples."""
        self.trees: list[tuple[ast.Module, bool]] = []
        for example in examples:
            with contextlib.suppress(*_UNREADABLE):
                tree, lines = ast.parse(example["code"]), example["code"].split("\n")
                for n in ast.walk(tree):
                    if isinstance(n, ast.Call) and re.search(  # `( # the key)`, or such a line at the end
                            r"\.\.\.|…|\(\s*#|\n[ \t]*#.*\n[ \t]*\)",
                            "\n".join(lines[n.lineno - 1:n.end_lineno])):
                        n.keywords.append(ast.keyword(None, ast.Constant(None)))  # shortened: `**more`, say
                self.trees.append((ast.increment_lineno(tree, example["line"] - 1), example["skip"]))
        self.shown = {n.name for tree, _ in self.trees for n in tree.body if isinstance(n, DEFINES)}

    def check(self) -> None:
        self.read()  # what the names stand for
        self.quiet = False
        self.read()

    def read(self) -> None:
        env: Env = {}
        bound: set[str] = {*dir(builtins)}
        for tree, skip in self.trees:
            bound |= stored(tree)
            if not skip and "*" not in bound:
                self.not_imported(tree, bound)
            env = {name: it for name, it in env.items() if len(self.meant.get(name, ())) == 1}
            if skip:
                self.assign(tree, None, env)
                continue
            with contextlib.suppress(RecursionError):
                self.statements(tree.body, env)

    def not_imported(self, tree: ast.Module, bound: Collection[str]) -> None:
        """Classes and functions of the package that an example uses and nothing up to there imports, though
        it imports others. With a name that nobody knows, or `...`, it is a piece of something."""
        if any(isinstance(n, ast.Constant) and n.value is ... for n in ast.walk(tree)):
            return
        names = [n.module or "" for n in tree.body if isinstance(n, ast.ImportFrom) and not n.level]
        names += [a.name for n in tree.body if isinstance(n, ast.Import) for a in n.names]
        tops = {name.partition(".")[0] for name in names} & self.package.tops.keys()
        modules = [at for name in dict.fromkeys([*names, *tops]) if name.partition(".")[0] in tops
                   and (at := self.package.module(name))]
        used = {id(n.func if isinstance(n, ast.Call) else n.value) for n in ast.walk(tree)
                if isinstance(n, (ast.Call, ast.Attribute))}
        found: dict[str, tuple[ast.Name, Module]] = {}
        for n in ast.walk(tree):
            if isinstance(n, ast.Name) and n.id not in bound and n.id not in found:
                its = [at for at in modules if (it := self.package.member(at, n.id))
                       and it.kind in ("class", "function")]
                if not its or id(n) not in used:
                    return
                found[n.id] = n, its[0]
        for name, (n, at) in found.items():
            self.say(n, f"`{name}` of {self.package.label(at)} isn't imported", at.name, name)

    def say(self, node: Any, what: str, module: str = "", name: str = "") -> None:
        if what and not self.quiet and len(self.said) < _MAX_SAID:
            node = getattr(node, "context_expr", node)  # an item of `with` has no line
            self.said.setdefault(what, (node.lineno, node.end_lineno, module, name))

    def assign(self, target: ast.AST, it: Thing | None, env: Env) -> None:
        for name in stored(target):
            env[name] = it if isinstance(target, ast.Name) else None
            self.meant.setdefault(name, set()).add(env[name])

    def statements(self, body: Iterable[Any], env: Env) -> None:
        for n in body:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                self.imports(n, env)
                continue
            inner = dict(env) if isinstance(n, DEFINES) else env
            if not isinstance(n, ast.Assign):
                # An `if`, a loop or a `try` may not run, or run again: what it binds isn't clear.
                inner.update(dict.fromkeys(stored(n)))
            values = [self.package.value(child, inner.get, self.say) for child in ast.iter_child_nodes(n)
                      if not isinstance(child, (ast.stmt, ast.excepthandler))]
            for target in n.targets if isinstance(n, ast.Assign) else ():
                self.assign(target, values[-1], env)
            wait = "async " * isinstance(n, (ast.AsyncFor, ast.AsyncWith))
            if isinstance(n, (ast.For, ast.AsyncFor)):
                if why := self.package.misused(n.iter, values[1], f"used in `{wait}for`"):
                    self.say(n.iter, why)
                self.assign(n.target, None, inner)
            for item, it in zip(getattr(n, "items", ()), values):  # noqa: B905
                its = self.package.value(item.context_expr, inner.get)
                if why := self.package.misused(item.context_expr, its, f"used in `{wait}with`"):
                    self.say(item, why)
                if item.optional_vars:
                    self.assign(item.optional_vars, it, inner)
            quiet, caught = self.quiet, [h.type for h in getattr(n, "handlers", ())]
            self.quiet = quiet or any(c is None or _CATCHES.search(ast.unparse(c)) for c in caught)
            self.statements(getattr(n, "body", ()), inner)
            self.quiet = quiet
            for part in ("handlers", "orelse", "finalbody"):
                self.statements(getattr(n, part, ()), inner)
            if isinstance(n, DEFINES):
                self.assign(ast.Name(n.name, ast.Store()), None, env)
            elif not isinstance(n, ast.Assign):
                env.update(dict.fromkeys(stored(n)))

    def imports(self, n: Any, env: Env) -> None:
        for a in n.names:
            module, name = (a.name, "") if isinstance(n, ast.Import) else (n.module or "", a.name)
            top = module.partition(".")[0]
            at = None if getattr(n, "level", 0) else self.package.module(module if name or a.asname else top)
            it = Thing("module", at) if at else None
            if not getattr(n, "level", 0) and self.package.lacks(module):
                self.say(n, f"{self.package.tops[top]} has no `{module}`", module)
            elif at and name:
                it = self.package.member(at, name) if name != "*" else None
                if it is MISSING and name not in self.shown:
                    self.say(n, f"{self.package.label(at)} has no `{module}.{name}`", module, name)
            self.assign(ast.Name(a.asname or name or top, ast.Store()), it, env)


def installed(names: Iterable[str]) -> dict[str, str]:
    """The modules at the top of these packages, if they are installed, each with "demo 1.2"."""
    tops: dict[str, str] = {}
    for name in names:
        try:
            found = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        parts = {f.parts[0].partition(".")[0] for f in found.files or () if f.suffix in (".py", ".so")}
        parts |= {*(found.read_text("top_level.txt") or "").split()}
        # An editable install names only the folder that has them.
        for f in [f for f in found.files or () if f.suffix == ".pth"]:
            at = ""
            with contextlib.suppress(OSError, ValueError):
                at = f.read_text().strip()
            if at and os.path.isdir(at):
                parts |= {d for d in os.listdir(at) if os.path.isfile(os.path.join(at, d, "__init__.py"))}
        parts = {p for p in parts if p.isidentifier() and p[0] != "_"}
        plain = re.sub(r"[-_.]+", "_", name).lower()
        # `import demo_x`, though it is `demo`; or files that nothing lists.
        if bool(parts) != bool(importlib.util.find_spec(plain)):
            parts.add(plain)
        # What a reader may have, too, or what isn't meant to be installed.
        for part in parts - {"app", "config", "core", "docs", "examples", "main", "scripts", "src", "test",
                             "tests", "utils"}:
            tops.setdefault(part, f"{found.metadata['Name']} {found.version}")
    return tops


def main() -> None:
    warnings.simplefilter("ignore")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    sys.path.append(site.getusersitepackages())  # -I leaves it out
    asked = json.load(sys.stdin)
    code = "\n".join(example["code"] for example in asked["examples"])
    tops = installed(asked["names"])
    if not tops:
        sys.exit(1)  # another Python may have it
    examples = Examples(Package(tops, code), asked["examples"])
    signal.signal(signal.SIGALRM, signal.default_int_handler)
    signal.alarm(_MAX_TIME)
    with contextlib.suppress(KeyboardInterrupt):
        examples.check()
    signal.alarm(0)
    for what, where in examples.said.items():
        print("", "\t".join(map(str, (MARK, *where, what))), sep="\n")


if __name__ == "__main__":
    main()
