"""What the README's Python examples use that the installed package doesn't have (examples.py)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.timing import cpu_limit
from unrot.parser import parse
from unrot.usage import examples_command, python_examples

_DEMO = {
    "demo/__init__.py": """
from demo.core import *
from . import lazy, loop, typed
from .core import Client as Renamed, run
try:
    from no_such import gpu
except ImportError:
    pass
print("this never runs")
raise SystemExit
""",
    "demo/core.py": """
from abc import ABC, abstractmethod
from enum import Enum
from no_such import Foreign, change

def run(path, /, *more, fast=False): pass
def ask(text, *, model, key=None): pass
def loose(a, **rest): pass
@change
def changed(a): pass

class Base(ABC):
    kind = "x"
    ask = ask
    def __init__(self, url, port=80):
        self.url = url
        self.jobs = Jobs()
    def get(self, key): pass
    @staticmethod
    def parse(text): pass
    @property
    def state(self): pass

class Jobs:
    def stop(self, job): pass
class Task: pass

class Client(Base):
    def send(self, data): pass

class Open(Client):
    def __getattr__(self, name): return 1
class Child(Foreign):
    pass
class Two(Base, Jobs):
    pass
@change
class Changed:
    pass
class Once:
    def __new__(cls): return super().__new__(cls)
class Patched:
    pass
class Single(type):
    def __call__(cls, *args): return cls.made
class Only(metaclass=Single):
    def __init__(self, url): pass
class Kind(Enum):
    A = 1, 2
    def __init__(self, x, y): pass
""",
    "demo/patches.py": """
from demo.core import Patched
Patched.added = 1
Patched.one = Patched.two = 1
Patched.three, Patched.four = 1, 2
print(Patched.six, end="")
def later(self): pass
def add(cls): cls.five = 1
""",
    "demo/lazy.py": "def __getattr__(name): raise AttributeError(name)\n",
    "demo/loop.py": "for n in ('A', 'B'): globals()[n] = 1\n",
    "demo/open.py": """
class Local:
    for n in ("a", "b"): locals()[n] = 1
class Vars:
    def __init__(self, **options): vars(self).update(options)
""",
    "demo/typed.py": "a = 1\n", "demo/typed.pyi": "a: int\nb: int\n",
    "demo/space/part.py": "", "demo/shared/plug/__init__.py": "",
    "demo/told.py": """
from __future__ import annotations
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, ClassVar, Optional
if TYPE_CHECKING:
    from .core import Task

class Hub:
    def __init__(self, jobs):
        self.jobs: Task = jobs
        self.own = Conf("x")
        self.any = jobs
    def __enter__(self): return self
    async def __aenter__(self): return self.any
    @property
    def busy(self) -> Optional[Task]: pass
    def base(self) -> "Base": pass
def make() -> Task | None: pass
async def later() -> Hub: pass

class Base: pass
class Sub(Base):
    more = 1
@dataclass(frozen=True)
class Conf:
    url: str
    port: int = 80
    tags: list = field(default_factory=list)
    kind: ClassVar[str] = "x"
@dataclass
class More(Conf):
    name: str = ""
@dataclass
class Hidden:
    x: int = field(init=False)
""",
    "demo/unsure.py": """
from pydantic import dataclasses
from pydantic.dataclasses import dataclass
from .core import Task

class Store: pass
class Box: pass
class Shelf: pass
class Plain: pass
Box2 = Box
class Mine(Box2): pass
class Kid(mix(int), Shelf): pass
class Hub:
    field = Task()
    def __init__(self):
        self.own = Task()
        self.set = Task()
def store() -> Store: pass
def box() -> Box: pass
def shelf() -> Shelf: pass
def plain() -> Plain: pass
def change(hub): hub.set = 1
@dataclass
class Conf:
    url: str
@dataclasses.dataclass
class More:
    url: str
""",
    "demo/uses.py": """
from abc import abstractmethod
from typing import Self, overload
from msgspec import Struct
from pydantic import BaseModel
from no_such import wrap

class Result: pass
class Row(dict): pass
class Rows:
    def __iter__(self): pass
class Model(BaseModel):
    name: str
class Extra(BaseModel):
    model_config = {"extra": "allow"}
OPEN = {
    "extra": "allow"}
class Loose(BaseModel):
    model_config = OPEN
class Looser(BaseModel):
    class Config(Loose): pass
class Made:
    exec("def a(self): pass")
class Item(Struct): pass
class Other: pass
class Many(Rows, Other):
    def __init__(self, x): pass
class Both(Many, Other):
    def __init__(self): Many.__init__(self, 1)
class Goes:
    def go(self): pass
class Mixed(wrap, Goes): pass
class Session:
    def __enter__(self): return self
    @classmethod
    def open(cls, path) -> Self: pass
    @staticmethod
    def near(x) -> Result: pass
    @abstractmethod
    def go(self, x): pass
    @overload
    def get(self, x: int) -> int: ...
    @overload
    def get(self, x: str) -> str: ...
    def get(self, x) -> Result: pass
    @wrap
    def other(self, x): pass
def result() -> Result: pass
def rows() -> Result: yield 1
async def soon() -> Result: pass
""",
    "demo/renamed.py": "from .unsure import Store as _Store\nclass Kept(_Store): pass\n",
    "demo/star.py": "from .lazy import *\n",
    "demo/twin.py": "from .twins import *\n", "demo/twins/__init__.py": "from .twins import *\n",
    "demo/twins/twins.py": "class twins:\n    def go(self): pass\n",
    "demo/plugins/__init__.py": "__path__ = __import__('pkgutil').extend_path(__path__, __name__)\n",
    "other/__init__.py": "",
    "demo_x-1.2.dist-info/METADATA": "Metadata-Version: 2.1\nName: Demo-X\nVersion: 1.2\n",
    "demo_x-1.2.dist-info/RECORD": "demo/__init__.py,,\ndemo/core.py,,\n",
}


def _misfits(folder: Path, code: str, **files: str) -> list[str]:
    """What the examples, split at `---`, have that doesn't fit, in the way of the README's shell."""
    site = folder / "lib" / f"python3.{sys.version_info[1]}" / "site-packages"
    for name, text in {**_DEMO, **files}.items():
        (site / name).parent.mkdir(exist_ok=True, parents=True)
        (site / name).write_text(text)
    (folder / "pyvenv.cfg").write_text(f"home = {Path(sys.base_prefix) / 'bin'}\n")
    (folder / "bin").mkdir(exist_ok=True)
    if not (folder / "bin/python").exists():
        (folder / "bin/python").symlink_to(Path(sys.executable).resolve())
    readme = "\n".join(f"```python\n{part.strip()}\n```\n" for part in code.split("---"))
    examples = python_examples(parse(readme))
    out = subprocess.run(["bash", "-c", examples_command({"demo-x", "nothing"}, examples, 20)], text=True,
                         capture_output=True, check=False, cwd=folder,
                         env={"PATH": f"{folder / 'bin'}:/usr/bin:/bin"})
    return [line.rpartition("\t")[2] for line in out.stdout.split("\n") if line]


@pytest.mark.parametrize(("code", "want"), [
    # Imports.
    ("from demo import run, ask, gpu, core, space\nimport demo.space.part, os, other.x", []),
    ("from demo import a", ["demo.a"]),
    ("from demo.y import b\nimport demo.core.z", ["demo.y", "demo.core.z"]),
    ("import demo_x", ["demo_x"]),
    ("def f():\n    from demo import a", ["demo.a"]),
    ("try:\n    from demo import a\nexcept ImportError:\n    from demo.core import a", ["demo.core.a"]),
    ("from .demo import a\nfrom demo import *", []),
    ("class A: pass\n---\nfrom demo import A", []),  # the README has the code
    ("from demo.lazy import a\nfrom demo.loop import a", []),
    ("from demo.typed import b\nfrom demo.star import a", []),
    ("import demo.plugins.x\nfrom demo.shared import a", []),  # others can add to these
    ("from demo.space import a, part", ["demo.space.a"]),  # but not to one with modules of its own
    # Attributes.
    ("import demo\ndemo.run\ndemo.core.no\ndemo.a = 1\ndemo.b", ["demo.core.no", "demo.b"]),
    ("from demo import Client\nc = Client('x')\nc.url, c.get, c.kind, c.state.x, c.stop", ["Client.stop"]),
    ("from demo import Renamed\nRenamed('x').jobs.x\nRenamed('x').no", ["Jobs.x", "Client.no"]),
    ("from demo import Open, Child, Two, Changed, Once\n"
     "Open('x').a, Child().a, Two('x').url, Changed().a, Once().a", []),
    ("from demo import Two\nTwo('x').a", ["Two.a"]),
    ("from demo import Patched as P\nP().added, P().later, P().one, P().two, P().three, P().four, P().five",
     []),
    ("from demo import Patched\nPatched().no, Patched().six, Patched().__doc__",
     ["Patched.no", "Patched.six"]),
    ("from demo.open import Local, Vars\nLocal().a, Vars(a=1).a", []),
    ("from demo import Patched\nPatched.no = 1\nPatched().no", []),
    # What annotations tell.
    ("from demo.told import Hub, make\nh = Hub(1)\nh.jobs.a, h.own.b, h.any.c, h.busy.d, make().e",
     ["Task.a", "Conf.b", "Task.d", "Task.e"]),
    ("from demo.told import Hub\nHub(1).base().more", []),  # it may be a Sub
    ("from demo.told import later\n(await later()).b", ["Hub.b"]),
    ("from demo.told import Hub\nwith Hub(1) as h:\n    h.a", ["Hub.a"]),
    ("from demo.told import Hub\nh = Hub(1)\nfor h in x: pass\n---\nh.a", []),
    ("from demo.told import Hub\nh = Hub(1)\nh.jobs = 1\nh.jobs.a", []),
    ("from demo.unsure import store, box, shelf, plain\nstore().a, box().a, shelf().a, plain().a",
     ["Plain.a"]),  # the others have heirs
    ("from demo.unsure import Hub\nh = Hub()\nh.field.a, h.set.a, h.own.a", ["Task.a"]),
    ("from demo.unsure import Conf, More\nConf(base_url=''), More(base_url=''), Conf('').replace", []),
    ("from demo.twin import twins\ntwins().go()", []),  # a class, and a module of the same name
])
def test_what_the_package_doesnt_have(code: str, want: list[str], tmp_path: Path) -> None:
    assert _misfits(tmp_path, code) == [f"Demo-X 1.2 has no `{name}`" for name in want]


@pytest.mark.parametrize(("call", "want"), [
    ("run('x', 1, 2, fast=True)", ""),
    ("run()", "`run()` of Demo-X 1.2 needs `path`"),
    ("ask('x', model=1, temperature=2, top=3)", "`ask()` of Demo-X 1.2 takes no `temperature`, `top`"),
    ("ask('x')", "`ask()` of Demo-X 1.2 needs `model`"),
    ("ask('x', 'y', model=1)", "`ask()` of Demo-X 1.2 takes 1 positional argument, not 2"),
    ("ask(..., model=1), ask(*x), ask(**x), ask('x', ...)", ""),
    ("ask('x', top=1, ...)", ""),  # no Python
    ("ask(\n    # your arguments\n)", ""),
    ("ask(  # ...\n    top=1)", "`ask()` of Demo-X 1.2 takes no `top`"),
    ("loose(1, b=2), changed(b=1)", ""),
    ("Client('x', 1).send(1)", ""),
    ("Client()", "`Client()` of Demo-X 1.2 needs `url`"),
    ("Client('x').send()", "`Client.send()` of Demo-X 1.2 needs `data`"),
    ("Client('x').get(1, 2)", "`Client.get()` of Demo-X 1.2 takes 1 positional argument, not 2"),
    ("Client('x').ask('x', model=1), Client('x').parse('x')", ""),  # no `self` to fill, or one filled in
    ("Client.send(1)", ""),  # short for that of an object
    ("Jobs(1)", "`Jobs()` of Demo-X 1.2 takes 0 positional arguments, not 1"),
    ("Child(1), Two('x'), Changed(1), Once(1)", ""), ("Two()", "`Two()` of Demo-X 1.2 needs `url`"),
    ("Only(), Kind((1, 2))", ""),
    ("[ask(top=x) for ask in y], (lambda ask: ask())", ""),
])
def test_calls_that_dont_fit(call: str, want: str, tmp_path: Path) -> None:
    assert _misfits(tmp_path, f"from demo.core import *\nfrom demo.core import {_NAMES}\n{call}") == (
        [want] if want else [])


@pytest.mark.parametrize(("call", "want"), [
    ("Conf('x', port=1, tags=[])", ""), ("Conf()", "`Conf()` of Demo-X 1.2 needs `url`"),
    ("Conf('x', kind='y')", "`Conf()` of Demo-X 1.2 takes no `kind`"),
    ("More('x', 1, [], 'y')", ""), ("More('x', nam='y')", "`More()` of Demo-X 1.2 takes no `nam`"),
    ("Hidden(1)", ""),
])
def test_calls_of_dataclasses(call: str, want: str, tmp_path: Path) -> None:
    code = f"from demo.told import Conf, More, Hidden\n{call}"
    assert _misfits(tmp_path, code) == ([want] if want else [])


_USES = "from demo.uses import Result, Row, Rows, Model, Extra, Item, Many, Both, Session, result, rows, soon"
_USES += ", Loose, Looser, Made, Mixed"


@pytest.mark.parametrize(("code", "want"), [
    ("result()[0]", "`result()` is a `Result` of Demo-X 1.2, which can't be used with `[...]`"),
    ("r = Result()\nfor x in r: pass", "`r` is a `Result` of Demo-X 1.2, which can't be used in `for`"),
    ("r = Result()\nr(1)", ""),  # `handle(x)` may be a function of the reader's
    ("with Rows() as r: pass", "`Rows()` is a `Rows` of Demo-X 1.2, which can't be used in `with`"),
    ("async with Session() as s: pass",
     "`Session()` is a `Session` of Demo-X 1.2, which can't be used in `async with`"),
    ("from demo import core\ncore(1)", "`core` is a module of Demo-X 1.2, which can't be called"),
    ("soon().a", "`soon()` of Demo-X 1.2 needs an `await`"),
    ("for x in soon(): pass", "`soon()` of Demo-X 1.2 needs an `await`"),
    # Python's own classes and known ones of others have some of these.
    ("Row()['x'], Row().items(), Many(1), Both()\nfor x in Row(): pass\nfor x in Many(1): pass", ""),
    ("Model(name='x').model_dump()\nfor x in Model(name='x'): pass", ""), ("Extra(a=1).a", ""),
    ("Item().x", "Demo-X 1.2 has no `Item.x`"),
    ("Loose().a, Looser().a, Made().a, Mixed().go(1)", ""),
    ("Row().a", "Demo-X 1.2 has no `Row.a`"), ("Model(name='x').nam", "Demo-X 1.2 has no `Model.nam`"),
    # What a method gives, called on a class or an object, and with decorators that leave it alone.
    ("Session.open('x').a", "Demo-X 1.2 has no `Session.a`"),
    ("Session.near(1).a", "Demo-X 1.2 has no `Result.a`"),
    ("Both(1)", "`Both()` of Demo-X 1.2 takes 0 positional arguments, not 1"),
    ("Session.open()", "`Session.open()` of Demo-X 1.2 needs `path`"),
    ("Session().go()", "`Session.go()` of Demo-X 1.2 needs `x`"),
    ("Session().get()", "`Session.get()` of Demo-X 1.2 needs `x`"),
    ("Session().get(1).a", "Demo-X 1.2 has no `Result.a`"),
    ("Session().other(), Session.get(1).a, rows().close()\nfor x in rows(): pass", ""),
])
def test_what_cant_be_used_like_that(code: str, want: str, tmp_path: Path) -> None:
    assert _misfits(tmp_path, f"{_USES}\n{code}") == ([want] if want else [])


@pytest.mark.parametrize(("code", "found"), [
    ("from demo import run\nClient('x')", True), ("import demo\nClient('x')", True),
    ("from demo import run\nClient.kind", True),
    ("from demo import run\nprint(Client)", False),  # maybe a class of the reader's
    ("from demo.core import *\nClient('x')", False), ("import os\nClient('x')", False),
    ("from demo import run\nClient('x')\nrun(...)", False), ("from demo import run\nClient(other)", False),
    ("from demo import run\n---\nfrom demo import Client\n---\nfrom demo import run\nClient('x')", False),
])
def test_a_name_of_the_package_that_isnt_imported(code: str, found: bool, tmp_path: Path) -> None:
    want = ["`Client` of Demo-X 1.2 isn't imported"] if found else []
    assert _misfits(tmp_path, code) == want


def test_an_editable_install(tmp_path: Path) -> None:
    (tmp_path / "repo/plain").mkdir(parents=True)
    (tmp_path / "repo/plain/__init__.py").write_text("a = 1\n")
    pth = {"_demo.pth": f"{tmp_path / 'repo'}\n", "demo_x-1.2.dist-info/RECORD": "_demo.pth,,\n"}
    assert _misfits(tmp_path, "from plain import a, b", **pth) == ["Demo-X 1.2 has no `plain.b`"]


@pytest.mark.parametrize("left", [False, True])
def test_the_package_in_the_folders_own_environment(left: bool, tmp_path: Path) -> None:
    folder = tmp_path / "my-project"
    assert _misfits(folder / ".venv", "from demo import a") == ["Demo-X 1.2 has no `demo.a`"]
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/python").symlink_to(Path(sys.executable).resolve())
    command = examples_command({"demo-x"}, python_examples(parse("```python\nfrom demo import a\n```\n")), 20)
    out = subprocess.run(["bash", "-c", command], text=True, capture_output=True, check=False,
                         cwd="/" if left else folder,  # unrot leaves the folder that it makes for `uv add`
                         env={"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin",
                              "HOME": str(tmp_path if left else "/")})
    assert out.stdout.endswith("Demo-X 1.2 has no `demo.a`\n")


_NAMES = "run, ask, loose, changed, Client, Child, Two, Changed, Once, Jobs, Only, Kind"


@pytest.mark.parametrize(("code", "found"), [
    ("ask()", 1),
    ("---\nask()", 1),  # like the cells of a notebook
    ("ask = print\nask()", 0),
    ("---\nask = print\n---\nask()", 0),
    ("---\nask()\n---\nask = print", 0),  # which one is meant?
    ("---\nask()\n---\nfrom demo import ask", 1),
    ("def f(ask): ask()\nask()", 1),
    ("for ask in x: ask()\nask()", 0),
    ("if x:\n    ask = print\nask()", 0),
    ("if x:\n    ask()", 1),
    ("if x:\n    c = Client('x')\n    c.stop\nc.stop", 1),
    ("c = Client('x')\nwhile c.stop:\n    c = c.next()", 0),
    ("try:\n    ask()\nexcept TypeError as e:\n    pass", 0),
    ("try:\n    ask()\nexcept ValueError:\n    ask(1, 2)", 2),
    ("# The old way\nask()", 0),
    ("ask()\nask()", 1),
    ("- ask()\n+ ask('a', 'b')", 0),  # a diff
    ("ask(\n    # the text\n    # and the model\n)", 0), ("ask(\n    'a',\n    # the model\n)", 0),
])
def test_what_a_name_stands_for(code: str, found: int, tmp_path: Path) -> None:
    assert len(_misfits(tmp_path, f"from demo import ask, Client\n{code}")) == found


def test_packages_that_dont_tell_all(tmp_path: Path) -> None:
    code = "from demo import a, ask\nimport demo.y\nask()"
    assert len(_misfits(tmp_path, code)) == 3
    call = ["`ask()` of Demo-X 1.2 needs `text`, `model`"]
    for number, (name, text) in enumerate({
            "demo/fast.abi3.so": "", "demo/big.py": "x" * 1_000_001,
            "demo/sets.py": "import sys\nfor n in x: setattr(sys.modules['demo'], n, 1)\n",
            "demo/adds.py": "def add(cls):\n    for n in x: setattr(cls, n, 1)\n",
            "demo/own.py": "import sys\nsys.modules['demo.y'] = 1\n"}.items()):
        assert _misfits(tmp_path / str(number), code, **{name: text}) == call, name
    # A module that the package writes itself; one that isn't valid; and none that is installed.
    writes = {"demo/typed.pyi": "", "demo/made.py": "", "demo/write.py": "open('made.py', 'w')\n"}
    assert _misfits(tmp_path / "x", "from demo.made import a", **writes) == []
    assert _misfits(tmp_path / "x", code, **{"demo/__init__.py": "a b"}) == []
    assert _misfits(tmp_path / "x", code, **{"demo_x-1.2.dist-info/METADATA": "Name: x\nVersion: 1\n",
                                             "demo_x-1.2.dist-info/RECORD": ""}) == []


def test_a_package_built_to_be_slow_or_to_go_in_circles(tmp_path: Path) -> None:
    files = {"demo/__init__.py": "from .b import *\nfrom .b import x\nclass A(A): pass\ny = y.z\n",
             "demo/b.py": "from . import *\nfrom . import x, C\nclass B(C): pass\nC = B\n",
             "demo/deep.py": "x = " + "(" * 5000, "demo/data.py": f"x = '{'ab' * 400_000}'\n",
             "demo/long.py": "a = b.c.d = 1\n" * 60_000}
    code = "import demo\nfrom demo import x, A\nfrom demo.b import B\nA().a, B().b, demo.y, x.a"
    deep = "x" + "[0]" * 3000 + "\n---\nfrom demo.core import q"
    with cpu_limit(10):
        assert _misfits(tmp_path, f"{code}\nimport demo.long, demo.deep", **files) == []
        assert _misfits(tmp_path, deep) == ["Demo-X 1.2 has no `demo.core.q`"]
        layers = {f"demo/s{n}{x}.py": f"from .s{n + 1}a import *\nfrom .s{n + 1}b import *\n" * (n < 24)
                  for n in range(25) for x in "ab"}
        assert _misfits(tmp_path, "from demo.s0a import q", **layers) == ["Demo-X 1.2 has no `demo.s0a.q`"]


def test_a_package_that_takes_too_long(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = {f"demo/x{n}.py": "'" + ".a," * 300_000 + "'\n" for n in range(12)}
    command = examples_command
    monkeypatch.setattr("tests.test_examples.examples_command", lambda *args: (
        command(*args).replace("_MAX_TIME = 20", "_MAX_TIME = 1")))
    assert _misfits(tmp_path, "from demo.core import q", **files) == []


def test_files_that_arent_the_packages_own_or_have_no_end(tmp_path: Path) -> None:
    code = "import demo.x, demo.y.z\ndemo.x.a, demo.y.z.a"
    assert len(_misfits(tmp_path / "1", code, **{"demo/x.py": "", "demo/y/z.py": ""})) == 2
    assert _misfits(tmp_path / "2", "import demo") == []
    [real, demo] = sorted(tmp_path.glob("*/lib/*/site-packages/demo"))
    (demo / "x.py").symlink_to("/dev/zero")
    (demo / "y").symlink_to(real / "y")
    assert _misfits(tmp_path / "2", code) == []
    (demo / "x.py").unlink()
    os.mkfifo(demo / "x.py")
    assert _misfits(tmp_path / "2", code) == []
