"""What a pass of a README that only installs things says (usage.py)."""

import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tests.timing import cpu_limit
from unrot import report
from unrot.parser import inline_code, parse
from unrot.planner import prepare_all
from unrot.runner import BlockResult, SessionError, ShellSession, _ShellGone
from unrot.usage import (Extras, Import, Lacking, OldRelease, Release, Start, Wanted, cant_start,
                         commands_command, extras_command, import_command, lacking_note, only_installs,
                         picks_version, programs_not_run, read_commands, read_extras, read_import,
                         read_lacking, read_packages, read_release, read_starts, release_command,
                         start_command, wanted_command, wanted_imports)

MD = "```sh\npip install x\n```\n"


@pytest.mark.parametrize(("script", "only"), [
    ("pip install x\n", True),
    ("sudo apt-get install -y ffmpeg\npython -m pip install -U x  # latest\n", True),
    ("git clone https://github.com/o/x\ncd x\npython3 -m venv v\n. v/bin/activate\npip install .\n", True),
    ("uv venv && uv pip install x\n", True),
    ("pip install x\nx --version\n", True),
    ("pip install x\nx run\n", False),
    ("pip install x\npython -c 'import x'\n", False),
    ("npm install && npm start\n", False),
    ("pipenv install x\n", True),
    ("pip install x\nsudo make install\n", True),
    ("python setup.py install\n", True),
    ("pip install x\nmake\n", False),
    ("git clone https://github.com/o/x\n", False),  # installs nothing
    ("echo hello\n", False),
])
def test_only_installs(script: str, only: bool) -> None:
    assert only_installs([script]) is only


def test_read_import() -> None:
    assert read_import("noise\n\nunrot-import\tx\n") == Import("x", None)
    assert read_import("unrot-import\tx\tImportError: no y\n") == Import("x", "ImportError: no y")
    assert read_import("Traceback\n") is None


def test_the_note(capsys: pytest.CaptureFixture[str]) -> None:
    steps = prepare_all(parse(MD), MD)
    r = report.build("README.md", steps, {0: BlockResult(0, "", None, 0.1)}, markdown=MD)
    assert (r.verdict, r.only_installs) == ("pass", True)
    data = report.to_json(r)
    assert data["only_installs"] is True and data["import"] is None
    assert data["notes"] == ["only the install was tested: no command here does more with it than "
                             "`--version` or `--help`"]
    r.imported = Import("x", "ImportError: no \x1b[31my")
    report.print_table(r)
    out = capsys.readouterr().out
    assert "README: pass\nNote: only the install was tested" in out
    assert "`import x` fails: ImportError: no y" in out
    assert report.to_json(r)["import"]["module"] == "x"
    failed = report.build("README.md", steps, {0: BlockResult(1, "", 1, 0.1)}, markdown=MD)
    assert failed.only_installs is False and not report.to_json(failed)["notes"]


_FAKE = """mkdir -p pkg/{good_one,src/bad_one} && cd pkg
cat > good_one/__init__.py <<X
import threading, time
print("noise")
threading.Thread(target=time.sleep, args=(600,)).start()
X
echo 'raise ValueError("old\\nstory")' > src/bad_one/__init__.py
for n in good_one bad_one; do
  d=$([ $n = good_one ] && echo . || echo src)
  mkdir -p $n-dist && cp -r $d/$n $n-dist/
  printf '[project]\\nname = "%s"\\nversion = "1"\\n' $n > $n-dist/pyproject.toml
done
"""


@pytest.mark.docker
@pytest.mark.network
def test_import_in_the_shell_as_the_readme_left_it(base_image: str) -> None:
    for install, names, want in (
        ("python -m venv v && . v/bin/activate && pip install ./good_one-dist", {"good-one"},
         Import("good_one", None)),
        ("pip install -e ./bad_one-dist", {"bad-one", "nothing"}, Import("bad_one", "ValueError: old")),
        ("pip install ./good_one-dist", {"nothing"}, None),
    ):
        with ShellSession(base_image) as shell:
            r = shell.run(_FAKE + install + "\n", timeout=120)
            assert r.ok, r.output
            assert shell.try_import(names) == want


def test_the_repos_own_folder_is_not_the_package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A module that the wheel lacks is still there in the repo, where the README's shell is.
    repo, site = tmp_path / "repo", tmp_path / "site"
    for folder in (repo / "demo", site / "demo", site / "demo-1.dist-info"):
        folder.mkdir(parents=True)
    for top in (repo, site):
        (top / "demo" / "__init__.py").write_text("import demo.core\n")
    (repo / "demo" / "core.py").write_text("")
    (site / "demo-1.dist-info" / "METADATA").write_text("Metadata-Version: 2.1\nName: demo\nVersion: 1\n")
    (site / "demo-1.dist-info" / "RECORD").write_text("demo/__init__.py,,\n")
    monkeypatch.setenv("PYTHONPATH", str(site))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)

    def tried() -> Import | None:
        return read_import(subprocess.run(["bash", "-c", import_command({"demo"})], cwd=repo, text=True,
                                          capture_output=True, check=True).stdout)
    assert tried() == Import("demo", "ModuleNotFoundError: No module named 'demo.core'")
    (site / "demo" / "core.py").write_text("")
    assert tried() == Import("demo", None)


@pytest.mark.parametrize("gone", [_ShellGone, SessionError])
def test_a_shell_that_is_gone_by_then(gone: type[Exception], monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(*_: object, **__: object) -> None:
        raise gone
    monkeypatch.setattr(ShellSession, "_control", fails)
    shell = ShellSession.__new__(ShellSession)
    shell._dead = False
    assert shell.lacking_imports({"demo"}, [Wanted(1, "demo", "a")], 5) == [] and shell._dead
    shell._dead = False
    assert shell.try_import({"demo"}) is None and shell._dead
    shell._dead = False
    assert shell.try_start({"demo"}, ["demo"], 5) == [] and shell._dead
    shell._dead = False
    assert shell.old_release("demo") is None and shell._dead


def test_which_release_the_readmes_python_has(tmp_path: Path) -> None:
    info = tmp_path / "demo_x-1.0.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: Demo_X\nVersion: 1.0\n")

    def got(name: str) -> Release | None:
        env = {**os.environ, "PYTHONPATH": str(tmp_path)}
        return read_release(subprocess.run(["bash", "-c", release_command(name)], env=env, check=False,
                                           capture_output=True, text=True).stdout)

    assert got("demo-x") is None  # who knows how it got there
    (info / "INSTALLER").write_text("pip\n")
    release = got("demo-x")
    assert release is not None and (release.package, release.version) == ("Demo_X", "1.0")
    assert got("no-such") is None
    (info / "direct_url.json").write_text('{"url": "file:///x", "dir_info": {}}')
    assert got("demo-x") is None  # the reader's own copy


def test_no_question_waits_for_a_python_that_hangs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The README goes on in the same shell, which has to be free by then.
    (tmp_path / "python").write_text("#!/bin/sh\nsleep 60\n")
    (tmp_path / "python").chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    for asks in commands_command({"demo"}), extras_command("demo", "/x", "/y"):
        assert " timeout -k 1 " in asks
        brief = re.sub(r"(?<=timeout -k 1 )\d+", "0.2", asks)
        done = subprocess.run(["bash", "-c", f"{brief}\necho on"], cwd=tmp_path, check=True, timeout=20,
                              capture_output=True, text=True)
        assert done.stdout == "on\n"


def test_which_extras_an_installed_package_has(tmp_path: Path) -> None:
    repo, original = tmp_path / "demo", tmp_path / "original"
    venv = repo / "app/.venv"
    info = venv / "lib/demo_x-1.0.dist-info"
    for folder in (venv / "bin", info, original / "app"):
        folder.mkdir(parents=True)
    (original / "app/pyproject.toml").touch()
    (venv / "bin/python").write_text(f'#!/bin/sh\nPYTHONPATH="{venv}/lib" exec "{sys.executable}" "$@"\n')
    (venv / "bin/python").chmod(0o755)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: Demo_X\nVersion: 1.0\n"
                                   "Provides-Extra: Dev_Tools\n"
                                   "Requires-Dist: x-gui>=1\nRequires-Dist: web; extra == 'Dev_Tools'\n")

    def got(name: str) -> Extras | None:
        asks = extras_command(name, str(repo), str(original))
        return read_extras(subprocess.run(["bash", "-c", asks], cwd=repo / "app", check=False,
                                          capture_output=True, text=True).stdout)

    found = got("demo-x")
    assert found == Extras("1.0", {"Dev_Tools"}, {"x-gui>=1"}) and got("no-such") is None
    assert [found.lacks(extra) for extra in ("dev.tools", "gui", "web")] == [False, False, True]
    for place, ours in ("app", True), ("made", False), ("../demo-2", False):
        (info / "direct_url.json").write_text(json.dumps({"url": f"file://{repo}/{place}", "dir_info": {}}))
        assert got("demo-x") == replace(found, placed=True, in_repo=ours), place


def test_a_python_that_hangs_leaves_no_shell(monkeypatch: pytest.MonkeyPatch) -> None:
    shell = ShellSession.__new__(ShellSession)
    shell._dead = False
    monkeypatch.setattr(ShellSession, "_control", lambda *_, **__: (None, b"", False, False))
    assert shell.old_release("demo") is None and shell._dead


@pytest.mark.parametrize(("newest", "requires", "releases", "newer"), [
    ("2.0", ">=3.13", "1.0 2.0", True), ("2.0", ">=3.9,!=3.12.*", "1.0 2.0", True),
    ("1.0", ">=3.13", "1.0", False),  # the repo's own version isn't out yet
    ("0.9", ">=3.13", "0.9 1.0", False),  # with `pip install --pre`
    ("2.0", ">=3.9", "1.0 2.0", False), ("2.0", None, "1.0 2.0", False),
    ("2.0", "!=3.12", "1.0 2.0", False), ("2.0", "!=3.12.0", "1.0 2.0", False),  # neither is 3.12.3
    ("2.0", ">=3.13", "2.0", False),  # from another index: maybe another project
    ("2.0", ">=3.13" + ",>=3.13" * 40, "1.0 2.0", False), ("2.0", "some words", "1.0 2.0", False),
])
def test_an_older_release_than_the_newest(newest: str, requires: str | None, releases: str, newer: bool,
                                          monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    told = {"info": {"version": newest, "requires_python": requires},
            "releases": dict.fromkeys(releases.split(), [])}
    (tmp_path / "answer").write_text(json.dumps(told))
    # pip's own copy of `packaging` is only in the container for sure.
    fake = ("import sys, urllib.request, packaging, packaging.specifiers, packaging.version\n"
            "sys.modules.update({'pip': packaging, 'pip._vendor': packaging,\n"
            "    'pip._vendor.packaging': packaging,\n"
            "    'pip._vendor.packaging.version': packaging.version,\n"
            "    'pip._vendor.packaging.specifiers': packaging.specifiers})\n"
            f"urllib.request.urlopen = lambda *_, **__: open({str(tmp_path / 'answer')!r})\n")

    def ask(self: ShellSession, *args: str, **_: object) -> str:
        script, *rest = args[args.index("sh", 3) + 1:]
        return subprocess.run([sys.executable, "-c", fake + script, *rest], capture_output=True, text=True,
                              check=False).stdout

    monkeypatch.setattr(ShellSession, "_docker", ask)
    monkeypatch.setattr(ShellSession, "_control",
                        lambda *_, **__: ("0", b"\nunrot-release\tDemo\t1.0\t3.12.3\n", False, False))
    shell = ShellSession("none")
    shell.container_id = "none"
    want = OldRelease(Release("Demo", "1.0", "3.12.3"), newest, requires or "") if newer else None
    assert shell.old_release("demo") == want
    monkeypatch.setattr(ShellSession, "_docker", lambda *_, **__: "")  # no network
    assert shell.old_release("demo") is None


def test_a_readme_that_picks_a_version_wants_it() -> None:
    for script in ("pip install demo-x==1.0", 'pip install "Demo_X[all]~=1.0"', "pip install 'demo-x <2'",
                   "uv pip install demo-x@1.0", "pip install 'demo-x[a, b]==1.0'",
                   "pip install 'demo-x (<2)'", "pip install 'demo-x>=1,<2'",
                   "pip install 'demo-x>=1, !=2.0'", "uv add 'demo-x===1.0'",
                   "pip install -r requirements.txt", "pip install demo-x -c constraints.txt",
                   "python -m pip install -qr x.txt", "pip install --constraint=x.txt demo-x",
                   "cd x && sudo pip3 install 'demo.x<2'", "pip install other \\\n  demo-x==1.0"):
        assert picks_version("demo-x", script), script
    for script in ("pip install demo-x", "pip install 'demo-x>=1.0'", "pip install my-demo-x==1.0",
                   "pip install demo-x-cli==1.0", "pip install demo-x other==1.0",
                   "pip install demo-x.y==1.0", "pip install demo-x\npython -c 'import demo_x'\ncp -r a b",
                   "pip install --pre demo-x",
                   "pip install 'demo-x; python_version < \"3.13\"'"):
        assert not picks_version("demo-x", script), script
    with cpu_limit(5):
        picks_version("demo-x", "pip install '" + "demo-x[" * 20_000 + "'")


def test_packages_and_their_commands() -> None:
    def says(command: str) -> str:
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=True).stdout
    out = says(commands_command(["pytest", "no-such"]))
    assert read_packages(out) in ((), ("pytest",)) and "no-such" not in read_commands(out)


@pytest.mark.parametrize(("readme", "want"), [
    ("```python\nimport os\nfrom demo import a, b as c\nfrom demo.x import *\n```\n",
     [(2, "os", ""), (3, "demo", "a"), (3, "demo", "b"), (4, "demo.x", "")]),
    ("```\nimport demo\n\ndemo.run()\n```\n", [(2, "demo", "")]),
    ("```\nimport demo\ndemo run --fast\n```\n", []),  # no tag, and not all of it is Python
    ("```bash\nfrom demo import a\nprint(a())\n```\n", [(2, "demo", "a")]),  # tagged as shell by mistake
    ("```js\nimport demo\n```\n", []),
    ("```pycon\n>>> from demo import a\n>>> for x in a:\n...     x\n1\n```\n", [(2, "demo", "a")]),
    ("```python\n!pip install demo\nimport demo\n```\n", [(3, "demo", "")]),
    ("```python\nimport demo\ndemo.run(a b)\nimport other\n```\n", [(2, "demo", "")]),  # a sketch
    ("```python\ntry:\n    from demo import a\nexcept ImportError:\n    a = 1\nfrom .b import c\n```\n", []),
    ("```python\nfrom demo import a\n```\n\n```python\nfrom demo import a\n```\n", [(2, "demo", "a")]),
    ("```python\nfrom demo import A\nclass A:\n    x = 1\n```\n", []),  # the README has the code
    ("```python\ndef a(x: int) -> int:\n    ...\nfrom demo import a\n```\n", [(4, "demo", "a")]),
    ("Save this as `demo/x.py`.\n```python\nfrom demo.x import a\n```\n", []),
    ("## Migrating from 1.x\n```python\nfrom demo import a\n```\n", []),
    ("The deprecated way:\n```python\nfrom demo import a\n```\n", []),
    ("```python\n# Before\nfrom demo import a\n```\n", []),
    ("## What doesn't work\n```python\nfrom demo import a\n```\n", []),
    ("```python\nfrom demo import a  # fine\n# ❌ from demo import b\n```\n", []),
    ("```python\nfrom demo import NewTool, my_tool, a\n```\n", [(2, "demo", "a")]),
    ("## Roadmap\n```python\nfrom demo import a\n```\n", []),
    ("## Version 0.x\n```python\nfrom demo import a\n```\n", []),
    ("## Next release\n```python\nfrom demo import a\n```\n", []),
    ("### demo < 2.0\n```python\nfrom demo import a\n```\n", []),
    ("This used to work:\n```python\nfrom demo import a\n```\n", []),
    ("It can be used to work:\n```python\nfrom demo import a\n```\n", [(3, "demo", "a")]),
    ("Not implemented yet:\n```python\nfrom demo import a\n```\n", []),
    ("```python\nfrom demo import (\n    a,  # not in a release yet\n)\nfrom demo import b  # fine\n```\n",
     [(5, "demo", "b")]),
    ("`pip install demo[web]`\n```python\nfrom demo.web import a\nfrom demo.y import b\n```\n",
     [(4, "demo.y", "b")]),
    ("`pip install demo-web`\n```python\nfrom demo.web import a\nfrom demo import web\n```\n", []),
])
def test_what_the_examples_import(readme: str, want: list[tuple[int, str, str]]) -> None:
    assert wanted_imports(parse(readme), readme) == [Wanted(*w) for w in want]


def test_examples_built_to_be_slow() -> None:
    version = f"1{'.1' * 20_000}\n\n```python\nimport demo\n```\n"
    with cpu_limit(3):
        assert len(wanted_imports(parse(version), version)) == 1
    blank = "```python\nimport demo" + "\n" * 49_000 + "x = 1\n```\n\n"
    names = "```python\nfrom demo import " + ", ".join(f"n{i}" for i in range(6000)) + "\n```\n"
    for md, found in ((blank * 4, 1), (names + "text " * 20_000, 200)):
        blocks = parse(md)
        with cpu_limit(3):
            assert len(wanted_imports(blocks, md)) == found


def test_what_the_installed_package_lacks(tmp_path: Path) -> None:
    files = {
        "demo/__init__.py": "import sys\nfrom demo.x import *\nprint('noise')\n"
                            "try:\n    from no_such import gpu\nexcept ImportError:\n    pass\n"
                            "if sys.version_info < (3,):\n    old = 1\n",
        "demo/x.py": "a = 1\n",
        "demo/needs.py": "import no_such\n",
        "demo/crash.py": "raise SystemExit('no key')\n",
        "demo/lazy.py": "def __getattr__(name):\n"
                        "    if name in {'late': 1}: raise ImportError('pip install y')\n"
                        "    raise AttributeError(name)\n",
        "demo/star.py": "from .gpu import *\nfrom .x import *\n",
        "demo/gpu.py": "from .gpu2 import *\n_hidden = 1\n",
        "demo/gpu2.py": "try:\n    import no_such\n    class Model: pass\nexcept ImportError: pass\n",
        "demo/built_in.py": "from math import *\n",
        "demo/made.py": "from .helper import make\n__getattr__ = make()\n",
        "demo/helper.py": "def make():\n    def get(name): raise AttributeError(name)\n    return get\n",
        "demo/loop.py": "for n in ('A', 'B'):\n    try: globals()[n] = __import__('no_such')\n"
                        "    except ImportError: pass\n",
        "demo/cache.py": "def __getattr__(name):\n    if name != 'late': raise AttributeError(name)\n"
                         "    globals()[name] = 1\n    return 1\n",
        "own/__init__.py": "import own.fill\n",
        "own/fill.py": "import sys\nfor n in (): setattr(sys.modules['own'], n, 1)\n",
        "own2/__init__.py": "import sys\nme = sys.modules[__name__]\nfor n in (): setattr(me, n, 1)\n",
        "own3/__init__.py": "import sys\nold = sys.modules['sys']\nsetattr(type('X', (), {}), 'a', 1)\n",
        "demo/plugins/__init__.py": "__path__ = __import__('pkgutil').extend_path(__path__, __name__)\n",
        "space/part.py": "", "other/__init__.py": "",
        "demo_x-1.2.dist-info/METADATA": "Metadata-Version: 2.1\nName: Demo-X\nVersion: 1.2\n",
        "demo_x-1.2.dist-info/RECORD": "demo/__init__.py,,\nspace/part.py,,\nown/__init__.py,,\n"
                                       "own2/__init__.py,,\nown3/__init__.py,,\n",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True, parents=True)
        (tmp_path / name).write_text(text)
    (tmp_path / "python").symlink_to(sys.executable)

    def lacks(*names: str) -> list[Lacking]:
        wanted = [Wanted(i, *name.split(":")) for i, name in enumerate(["demo.crash", *names])]
        out = subprocess.run(
            ["bash", "-c", wanted_command({"demo-x", "nothing"}, wanted)], capture_output=True, text=True,
            check=True, env={"PATH": f"{tmp_path}:/usr/bin:/bin", "PYTHONPATH": str(tmp_path)})
        return read_lacking(out.stdout, wanted)

    assert [(x.wanted.module, x.wanted.name) for x in lacks(
        "demo", "demo:a", "demo:b", "demo.y:c", "demo.y.z", "demo.x.y", "demo_x", "demo:x")] == [
        ("demo", "b"), ("demo.y", "c"), ("demo.y.z", ""), ("demo.x.y", ""), ("demo_x", "")]
    # What needs another package or Python, a folder that others add to, and other projects' packages.
    assert not lacks("demo:gpu", "demo:old", "demo.needs:a", "demo.lazy:late", "space:other", "other:a",
                     "gone")
    # What a star import, a `__getattr__` or a package in parts may have.
    assert not lacks("demo.star:Model", "demo.built_in:b", "demo.made:b", "demo.plugins.web:App",
                     "demo.plugins:web")
    assert len(lacks("demo.star:b", "demo.star:_hidden")) == 2
    # Names that code makes, but not if it only keeps what `__getattr__` gives.
    assert not lacks("demo.loop:A", "own:a", "own2:a") and len(lacks("demo.cache:b", "own3:a")) == 2
    [one] = lacks("demo:b")
    assert (one.package, one.version, one.source) == ("Demo-X", "1.2", "")  # `setup.py install`, say
    folder = '{"url": "file:///x", "dir_info": {}}'
    for installer, url, source in (
            ("pip", "", "a release"), ("uv", "", "a release"), ("other", "", ""), ("pip", folder, "a folder"),
            ("conda", folder, "conda"), ("pip", '{"url": "file:///x.whl", "archive_info": {}}', ""),
            ("pip", '{"url": "https://x.io/x.zip", "archive_info": {}}', "a download"), ("pip", "[]", ""),
            ("uv", '{"url": "https://x.io/x", "vcs_info": {"vcs": "git"}}', "Git")):
        (tmp_path / "demo_x-1.2.dist-info/INSTALLER").write_text(f"{installer}\n")
        (tmp_path / "demo_x-1.2.dist-info/direct_url.json").write_text(url)
        assert lacks("demo:b")[0].source == source, (installer, url)


def test_the_note_about_what_is_lacking() -> None:
    def note(*wanted: Wanted) -> str:
        return lacking_note([Lacking(w, "demo", "1.2", "a release") for w in wanted])
    assert note(Wanted(14, "demo", "a")) == ("the Python example at line 14 imports `a` from demo, which the "
                                             "installed demo 1.2 (from a release) doesn't have")
    more = Wanted(2, "demo.x"), Wanted(3, "demo", "b"), Wanted(3, "demo", "c")
    assert note(Wanted(1, "demo", "a"), *more) == (
        "the Python examples import `a` from demo (line 1), `demo.x` (line 2), `b` from demo (line 3) "
        "and 1 more, which the installed demo 1.2 (from a release) doesn't have")
    assert "demo 1.2 doesn't have" in lacking_note([Lacking(Wanted(1, "demo", "a"), "demo", "1.2", "")])


JSON_ARGS = '```json\n{"mcpServers": {"x": {"command": "uvx", "args": ["demo-srv"]}}}\n```\n'


@pytest.mark.parametrize(("readme", "ran", "found"), [
    ("```sh\ndemo-srv --token your-token\n```\n", ["pip install demo-srv"], True),
    ("```sh\n$ KEY=x uvx --python 3.12 demo-srv\n```\n", [], True),
    ("```sh\ndemo-srv x.csv\n```\n", ["demo-srv --help"], False),
    ("```sh\ndemo-srv x.csv\n```\n", ["uv run demo-srv"], False),
    ("```sh\ndemo-srvx x.csv\n```\n", [], False),
    (JSON_ARGS, [], True),
    ('```json\n{"mcpServers": {"demo-srv": {"command": "x"}}}\n```\n', [], False),
    ('```python\nx = "demo-srv"\n```\n', [], False),
    ("`demo-srv` is a library.\n", [], False),  # the package has that name, too
    ("Then run the `demo-srv` command.\n", [], True),
    ("Start it: `demo-srv --port 80`.\n", [], True),
    ("Install it with `pip install demo-srv`.\n", [], False),
])
def test_which_programs_the_readme_names_and_nothing_ran(readme: str, ran: list[str], found: bool) -> None:
    assert programs_not_run(["demo-srv"], ran, parse(readme), inline_code(readme), {"demo-srv"}) == (
        ["demo-srv"] * found)
    assert programs_not_run(["demo-other"], ran, parse(readme), inline_code(readme), {"demo-srv"}) == []


def test_a_program_with_a_name_of_its_own_needs_no_more_than_that() -> None:
    readme = "`demo-serve` works if it is on your PATH.\n"
    assert programs_not_run(["demo-serve"], [], [], inline_code(readme), {"demo"}) == ["demo-serve"]


@pytest.mark.parametrize(("error", "readme", "never"), [
    ("ModuleNotFoundError: No module named 'x_y'", "", True),
    ("ModuleNotFoundError: No module named 'x.y.z'", "It is an x server, with extras.", True),
    ("ImportError: cannot import name 'a' from 'x' (/x.py)", "", True),
    ("AttributeError: 'Server' object has no attribute 'list_tools'", "", True),
    ("AttributeError: module 'x' has no attribute 'main'", "", True),
    # The README may say how to get it.
    ("ModuleNotFoundError: No module named 'x_y'", "Also needs X-Y.", False),
    ("ModuleNotFoundError: No module named 'x_y'", "pip install 'demo[server]'", False),
    ("ModuleNotFoundError: No module named 'x_y'", "The server is an extra.", False),
    # It may be the machine, or a setting.
    ("ModuleNotFoundError: No module named 'winreg'", "", False),
    ("ModuleNotFoundError: No module named '_tkinter'", "", False),
    ("ModuleNotFoundError: No module named 'distutils'", "", False),
    ("ModuleNotFoundError: No module named 'pkg_resources'", "", False),
    ("ModuleNotFoundError: No module named 'win32api'", "", False),
    ("ModuleNotFoundError: No module named 'AppKit'", "", False),
    ("AttributeError: module 'ctypes' has no attribute 'windll'", "", False),
    ("ImportError: cannot import name 'Mapping' from 'collections' (/x.py)", "", False),
    ("ModuleNotFoundError: No module named 'demo_settings'", "", False),
    ("AttributeError: 'NoneType' object has no attribute 'split'", "", False),
    # It may go by another name there.
    ("ModuleNotFoundError: No module named 'yaml'", "Needs PyYAML.", False),
    ("ModuleNotFoundError: No module named 'torch'", "Install PyTorch first.", False),
    ("ModuleNotFoundError: No module named 'dbus'", "sudo apt install python3-dbus", False),
    ("ModuleNotFoundError: No module named 'cv2'", "Uses OpenCV.", False),
    ("ModuleNotFoundError: No module named 'PIL'", "Uses Pillow.", False),
    ("ModuleNotFoundError: No module named 'bs4'", "Uses Beautiful Soup.", False),
    ("ModuleNotFoundError: No module named 'sklearn'", "Uses scikit-learn.", False),
    ("ModuleNotFoundError: No module named 'gi'", "Uses PyGObject.", False),
    ("ModuleNotFoundError: No module named 'cv2'", "Uses Pillow.", True),
    ("ImportError: libGL.so.1: cannot open shared object file: No such file or directory", "", False),
])
def test_what_keeps_everyone_from_starting_a_program(error: str, readme: str, never: bool) -> None:
    assert cant_start(Start("demo", "demo.cli", error), readme, {"demo"}) is never


def test_an_object_of_pythons_own_that_lacks_something() -> None:
    error = "AttributeError: type object 'Thread' has no attribute 'x'"
    assert not cant_start(Start("demo", "demo.cli", error, "threading"), "", {"demo"})
    assert cant_start(Start("demo", "demo.cli", error, "lib", "lib"), "", {"demo"})


def test_loading_a_program_as_its_command_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = tmp_path / "demo-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: demo\nVersion: 1\n")
    (info / "entry_points.txt").write_text(
        "[console_scripts]\n"
        "fine = demo_a:main\nkey = demo_b:main\nlost = demo_c.cli:main\nnone = demo_a:gone\n"
        "name = demo_d:main\npart = demo_e:main\nattr = demo_f:main\nspace = demo_g:main\n")
    (tmp_path / "Lib_X-2.dist-info").mkdir()
    (tmp_path / "Lib_X-2.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: Lib_X\nVersion: 2\n")
    (tmp_path / "Lib_X-2.dist-info" / "top_level.txt").write_text("libx\n")
    (tmp_path / "libx").mkdir()
    (tmp_path / "libx" / "__init__.py").write_text("class Server: pass\n")
    (tmp_path / "shared").mkdir()
    (tmp_path / "demo_d.py").write_text("from libx import gone\n")
    (tmp_path / "demo_e.py").write_text("import libx.gone\n")
    (tmp_path / "demo_f.py").write_text("from libx import Server\nServer().run\n")
    (tmp_path / "demo_g.py").write_text("import shared.gone\n")
    (tmp_path / "demo_a.py").write_text("def main(): raise SystemExit('it ran')\n")
    (tmp_path / "demo_b.py").write_text("import os\nos.environ['NO_SUCH_KEY']\n")
    (tmp_path / "demo_c").mkdir()
    (tmp_path / "demo_c" / "cli.py").write_text("print('hi')\nimport no_such_module\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)

    def loaded(*programs: str) -> list[Start]:
        command = start_command({"demo", "other"}, programs)
        return read_starts(subprocess.run(["bash", "-c", command], text=True, capture_output=True,
                                          check=True).stdout)
    assert loaded("fine", "key", "unknown") == []
    lost = Start("lost", "demo_c.cli", "ModuleNotFoundError: No module named 'no_such_module'")
    none = Start("none", "demo_a", "AttributeError: module 'demo_a' has no attribute 'gone'", "demo_a")
    assert loaded("lost", "fine", "none") == [lost, none]
    # Whose part or name is missing. A folder that packages share says nothing about one of them.
    assert [(s.program, s.lacking, s.package) for s in loaded("name", "part", "attr", "space")] == [
        ("name", "libx", "Lib_X"), ("part", "libx", "Lib_X"), ("attr", "libx", "Lib_X"),
        ("space", "shared", "")]
    said = "unrot-start\tx\ty\t\t\tModuleNotFoundError: No module named 'z'. See https://x.dev for more\n"
    assert read_starts(said) == [Start("x", "y", "ModuleNotFoundError: No module named 'z'")]
