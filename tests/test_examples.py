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
    "demo/space/part.py": "",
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
                         capture_output=True, check=True, env={"PATH": f"{folder / 'bin'}:/usr/bin:/bin"})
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
    ("import demo.plugins.x\nfrom demo.space import a", []),  # others can add to these
    # Attributes.
    ("import demo\ndemo.run\ndemo.core.no\ndemo.a = 1\ndemo.b", ["demo.core.no", "demo.b"]),
    ("from demo import Client\nc = Client('x')\nc.url, c.get, c.kind, c.state.x, c.stop", ["Client.stop"]),
    ("from demo import Renamed\nRenamed('x').jobs.x\nRenamed('x').no", ["Client.no"]),
    ("from demo import Open, Child, Two, Changed, Once\n"
     "Open('x').a, Child().a, Two('x').a, Changed().a, Once().a", []),
    ("from demo import Patched as P\nP().added, P().later, P().one, P().two, P().three, P().four, P().five",
     []),
    ("from demo import Patched\nPatched().no, Patched().__doc__", ["Patched.no"]),
    ("from demo.open import Local, Vars\nLocal().a, Vars(a=1).a", []),
    ("from demo import Patched\nPatched.no = 1\nPatched().no", []),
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
    ("Client('x').get(1, 2)", "`Base.get()` of Demo-X 1.2 takes 1 positional argument, not 2"),
    ("Client('x').ask('x', model=1), Client('x').parse('x')", ""),  # no `self` to fill, or one filled in
    ("Client.send(1)", ""),  # short for that of an object
    ("Jobs(1)", "`Jobs()` of Demo-X 1.2 takes 0 positional arguments, not 1"),
    ("Child(1), Two(), Changed(1), Once(1)", ""),
    ("Only(), Kind((1, 2))", ""),
    ("[ask(top=x) for ask in y], (lambda ask: ask())", ""),
])
def test_calls_that_dont_fit(call: str, want: str, tmp_path: Path) -> None:
    assert _misfits(tmp_path, f"from demo.core import *\nfrom demo.core import {_NAMES}\n{call}") == (
        [want] if want else [])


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
