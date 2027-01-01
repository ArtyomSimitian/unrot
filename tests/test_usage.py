"""What a pass of a README that only installs things says (usage.py)."""

import json
import os
import re
import subprocess
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest

from tests.timing import cpu_limit
from unrot import report
from unrot.apps import AppStart
from unrot.parser import inline_code, parse
from unrot.planner import prepare_all
from unrot.runner import BlockResult, SessionError, ShellSession, _ShellGone
from unrot.usage import (Example, Extras, Import, OldRelease, Release, Start, cant_start,
                         commands_command, example_imports, examples_notes, extras_command, import_command,
                         invalid_examples, only_installs, picks_version, programs_not_run, python_examples,
                         read_commands, read_extras, read_import, read_packages, read_release, read_starts,
                         release_command, runs_apart, start_command, undefined_names,
                         what_it_needs)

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
            # The examples are only read, also an editable install, and a file that never ends ends that.
            example = Example(1, "from bad_one import a", False, "")
            bad = "bad_one 1 has no `bad_one.a`" if "bad-one" in names else ""
            assert bad in (told := shell.check_examples(names, [example], 20)) and bool(told) == bool(bad)
            if bad:
                assert shell.run("mkfifo bad_one-dist/bad_one/slow.py\n", timeout=20).ok
                assert not shell.check_examples(names, [example], 2) and shell.run("true\n", timeout=20).ok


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
    # A Django app wants the settings of the reader's project. Another error counts.
    (site / "django").mkdir()
    (site / "django" / "conf.py").write_text("class settings: configured = False\n")
    (site / "demo" / "core.py").write_text("import django.conf\nraise ValueError('no settings')\n")
    assert tried() is None
    (site / "demo" / "core.py").write_text("import django.conf\nimport gone\n")
    assert tried() == Import("demo", "ModuleNotFoundError: No module named 'gone'")
    (site / "demo" / "core.py").write_text("raise ValueError('x')\n")
    assert tried() == Import("demo", "ValueError: x")


@pytest.mark.parametrize("gone", [_ShellGone, SessionError])
def test_a_shell_that_is_gone_by_then(gone: type[Exception], monkeypatch: pytest.MonkeyPatch) -> None:
    def fails(*_: object, **__: object) -> None:
        raise gone
    monkeypatch.setattr(ShellSession, "_control", fails)
    shell = ShellSession.__new__(ShellSession)
    shell._dead = False
    assert shell.check_examples({"demo"}, [Example(1, "import demo", False, "")], 5) == "" and shell._dead
    shell._dead = False
    assert shell.try_import({"demo"}) is None and shell._dead
    shell._dead = False
    assert shell.try_start({"demo"}, ["demo"], [], 5) == [] and shell._dead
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


def test_the_name_of_a_folder_runs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "my home"
    monkeypatch.setenv("HOME", str(home))
    for name in "demo-x", 'demo"$(touch ran)', "demo'$(touch ran)", "demo`touch ran`", "demo; touch ran #":
        for at in "pipx/venvs", "uv/tools":
            python = home / ".local/share" / at / name / "bin/python"
            python.parent.mkdir(parents=True)
            python.write_text(f"#!/bin/sh\necho {at} >>'{tmp_path}/asked'\nexit 1\n")
            python.chmod(0o755)
        for asks in commands_command({name}), extras_command(name, "/x", "/y"):
            subprocess.run(["bash", "-c", asks], cwd=tmp_path, check=False, timeout=60)
            assert (tmp_path / "asked").read_text().split() == ["pipx/venvs", "uv/tools"], asks
            (tmp_path / "asked").unlink()
        assert not (tmp_path / "ran").exists(), name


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


def test_a_program_of_an_old_release_says_nothing_of_the_newest(monkeypatch: pytest.MonkeyPatch) -> None:
    session = ShellSession("none")
    out = b"\nunrot-own\tdemo\t1.0\n\nunrot-own\tdemo-core\t3.0\n\nunrot-none\tdemo\tdemo-srv\n"
    monkeypatch.setattr(session, "_control", lambda *_, **__: ("0", out, False, False))
    asked: list[str] = []

    def pypi(script: str, name: str, told: str) -> str:
        asked.append(name)
        return told

    for told, found in ("version 1.0\n", 1), ("version 2.0\n", 0), ("", 0):
        monkeypatch.setattr(session, "_ask_pypi", partial(pypi, told=told))
        assert len(session.try_start({"demo"}, [], [], 5, "demo[x]", AppStart(1, "demo[x]", "demo"))) == found
    assert asked == ["demo"] * 3
    # What the README itself installed is another question.
    assert len(session.try_start({"demo"}, ["demo"], [], 5)) == 1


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
    ("```python\nimport os\nfrom demo import a\n```\n", [(2, "import os\nfrom demo import a\n")]),
    ("```\nimport demo\n\ndemo.run()\n```\n", [(2, "import demo\n\ndemo.run()\n")]),
    ("```\nimport demo\ndemo run --fast\n```\n", []),  # no tag, and not all of it is Python
    ("```bash\nfrom demo import a\n```\n", [(2, "from demo import a\n")]),  # tagged as shell by mistake
    ("```js\nimport demo\n```\n", []),
    ("```pycon\n>>> from demo import a\n>>> for x in a:\n...     x\n1\n```\n",
     [(2, "from demo import a\nfor x in a:\n    x\n\n")]),
    ("```python\n!pip install demo\nimport demo\n```\n", [(2, "\nimport demo\n")]),
    ("```python\nimport demo\ndemo.run(a b)\nimport other\n```\n", [(2, "import demo")]),  # a sketch
    ("```python\nimport demo\nclass A:\n    def f(self):\n        a b\n```\n", [(2, "import demo")]),
])
def test_the_python_examples(readme: str, want: list[tuple[int, str]]) -> None:
    assert [(x.line, x.code.rstrip("\n")) for x in python_examples(parse(readme))] == [
        (line, code.rstrip("\n")) for line, code in want]


@pytest.mark.parametrize(("above", "comment", "skip"), [
    ("## Usage", "fine", False),
    ("## Migrating from 1.x", "", True),
    ("The deprecated way:", "", True),
    ("Usage:", "Before", True),
    ("## What doesn't work", "", True),
    ("Usage:", "❌ from demo import b", True),
    ("## Roadmap", "", True),
    ("## Version 0.x", "", True),
    ("## Next release", "", True),
    ("### demo < 2.0", "", True),
    ("This used to work:", "", True),
    ("It can be used to work:", "", False),
    ("Not implemented yet:", "", True),
    ("Usage:", "TypeError", True),
    ("Usage:", "\nwith pytest.raises(E):\n    pass", True),
    ('<!-- unrot: skip "not out yet" -->', "", True),
    ("<!-- unrot: Run -->", "", False),
])
def test_an_example_that_isnt_for_the_package_as_it_is(above: str, comment: str, skip: bool) -> None:
    [example] = python_examples(parse(f"{above}\n\n```python\nimport demo\n# {comment}\n```\n"))
    assert example.skip == skip


def test_an_indented_block_without_an_import_may_be_output() -> None:
    fenced, indented, output = python_examples(parse(
        "```python\nimport demo\n```\n\nSo:\n\n    import demo\n    x()\n\nshows\n\n    X(name='x')\n"))
    assert (fenced.skip, indented.skip, output.skip) == (False, False, True)


def test_examples_built_to_be_slow() -> None:
    version = f"1{'.1' * 20_000}\n\n```python\nimport demo\n```\n"
    with cpu_limit(3):
        [example] = python_examples(parse(version))
        assert examples_notes("unrot-example\t4\t4\t\t\tdemo 1 has no `demo.a`\n", [example], version)
    blank = "```python\nimport demo" + "\n" * 49_000 + "x = 1\n```\n\n"
    names = "```python\n" + "".join(f"from demo import n{i}\n" for i in range(1500)) + "```\n"
    hashes = "```python\nimport demo\n" + "#" * 49_000 + "\n```\n"
    for md, found in ((blank * 4, 4), (names + "text " * 20_000, 1), (hashes, 1)):
        blocks = parse(md)
        with cpu_limit(3):
            assert len(python_examples(blocks)) == found


def test_the_notes_about_examples() -> None:
    def notes(*found: str, readme: str = "", about: str = "") -> list[str]:
        out = "noise\n" + "".join(f"\nunrot-example\t{line}\n" for line in found)
        return examples_notes(out, [Example(2, "", False, about), Example(9, "", False, "")], readme)
    kwarg = "12\t14\t\t\t`run()` of demo 1.2 takes no `x`"
    assert notes() == [] and notes(kwarg) == ["line 12: `run()` of demo 1.2 takes no `x`"]
    lacks = [f"{n}\t{n}\tdemo.y\t{x}\tdemo 1.2 has no `demo.y.{x}`" for n, x in enumerate("abcde", 3)]
    assert len(notes(*lacks[:3])) == 3
    assert notes(*lacks) == ["line 3: demo 1.2 has no `demo.y.a`", "line 4: demo 1.2 has no `demo.y.b`",
                             "line 5: demo 1.2 has no `demo.y.c` (and 2 more like these)"]
    # A comment there; a file, a package or an extra that brings it; what the reader writes.
    assert not notes(lacks[0], readme="\n\nfrom demo.y import (  # not in a release yet\n")
    assert notes(lacks[0], readme="\n\nfrom demo.y import a  # fine\n")
    for readme in ("Save this as `demo/y.py`.", "`pip install demo[web, y]`", "`pip install demo-y`"):
        assert not notes(lacks[0], readme=readme), readme
    for name in ("MyTool", "your_tool.x", "some_function", "FunctionName"):
        assert not notes(f"3\t3\t\t\tdemo 1.2 has no `demo.{name}`"), name
    assert notes("3\t3\t\t\tdemo 1.2 has no `MyClient.my`")
    for name, there in (("robots.myrobot", False), ("mysql", True)):
        assert bool(notes(f"3\t3\t\t\tdemo 1.2 has no `demo.{name}`")) is there
    # An import above it, also one in a block that isn't Python.
    trim = "3\t3\t\tTrim\t`Trim` of demo 1.2 isn't imported"
    assert notes(trim, readme="Use it:\n") and not notes(trim, readme="First `from demo import Trim`.\n")
    assert notes(trim, readme="\n\n\nfrom demo import Trim\n")
    # Of a later version than the one here.
    assert not notes(lacks[0], about="New in 1.10") and not notes(lacks[0], about="Since v1.3.1")
    assert notes(lacks[0], about="New in 1.1, for Python 3.12") and notes(kwarg, about="New in 1.3")
    with cpu_limit(3):
        assert len(notes(*lacks * 40, about="v1.1 " * 5000, readme="demo-" * 50_000)) == 3


@pytest.mark.parametrize(("code", "slip"), [
    ("import demo\nprint(len(x)))", "2: unmatched ')'"),
    ("import demo\ndef f():\n    yield demo.run(1))", "3: unmatched ')'"),
    ("import demo\nx = demo.run(a([b])\ny = x.z", "2: '(' was never closed"),
    ("demo.open(a.xml')", "1: unterminated string literal"),
    ('demo.run(\\"a\\")', "1: unexpected character after line continuation character"),
    ("x = demo.a()\n\n    x.run(1)", "3: unexpected indent"),
    ("x = demo\n    .a()\n    .b()", "2: unexpected indent"),
    ("if x:\n    a()\n  else:\n    b()", "3: unindent does not match any outer indentation level"),
    ("for x in demo.all()\n    x.run()", "1: expected ':'"),
    ('demo.run(\n    a="x"  # one\n    b="y",\n)', "2: a comma may be missing"),
    ("x, y = demo.run(\n    1\n    2)", ""), ("x, y = demo.run(1\n    a=2)", "1: a comma may be missing"),
    ("from demo import a b", "1: invalid syntax"), ("import my-demo", "1: invalid syntax"),
    ("%load_ext x\nimport demo\ndemo.run(\u00a01)", "3: invalid non-printable character U+00A0"),
    ("await demo.run()\nasync with demo.x() as y:\n    pass", ""),
    ("    import demo\n    demo.run()", ""),
    # A small repair, or some of one kind, makes the whole block valid.
    ('x = {"a": 1,\n     "b": ,\n     "c": }', "2: expression expected after dictionary key and ':'"),
    ("demo.day([2024-06-25])", "1: leading zeros in decimal integer literals are not permitted;"
     " use an 0o prefix for octal integers"),
    ('demo.run(\n    [1, 2]\n    "x",\n)', "2: a comma may be missing"),
    ("@demo.on\nasync def f(x)\n    x.run()", "2: expected ':'"),
    ('x = {"a": ,\n     b c}', ""), ("Demo.run(x: int)) -> str", ""),
    # A sketch, blanks, signatures and output.
    ("import demo\ndemo.run(\n    ...\n    a=1,\n)", ""),
    ("demo.run(a=1, ...)", ""), ("demo.run(<your key>, a b)", ""), ("demo.run({{ x }} y)", ""),
    ("class A:\n    # yours\n\nx = 1", ""), ("def run(self):", ""),
    ("def run(self, x=1,\n        y=2)", ""), ("run(x: int) -> int", ""),
    ("print(x)\n\n    Client: x (by y)", ""), ("print(x)\n    Client(x=1)", ""),
    ("import { a } from 'demo';", ""), ("import demo from 'demo'", ""), ("pip install demo", ""),
    ("demo.run(a=1, b)", ""), ("demo.run(a=1, args*)", ""),
    ("demo.run(path to file)", ""), ("Demo(api_key=YOUR KEY)", ""), ("print(x)\nUser(id=1 name='x')", ""),
    ("x = [0.1 0.2]", ""), ("demo.run(\n    a=(\n      1)\n    b=2,\n    ...\n    c=3)", ""),
    ("    demo.run(1)\nexcept E:\n    pass", ""), ("# in your class\n    demo.run(1)", ""),
    ("-demo.old()\n+demo.new()\n demo.close()", ""), ("demo.run(x: <enum 'Mode)", ""),
    ("In [1]: x = demo.run()\n        print(x)", ""),
    ("demo.read(a, b)      demo.write(b, a)\ndemo.close(a)", ""),  # a list of calls
    ("import your-package", ""), ("from demo import your model", ""), ("from demo import a, b, etc.", ""),
    ("from demo import a (optional)", ""), ("import com.demo.*", ""), ("import github.com/x/y", ""),
    # For a prompt, an old or a newer Python, or how not to do it.
    (">>> demo.run(1))", ""), ('print "x"', ""), ('import demo\ndemo.run(a t"{b}")', ""),
    ('print(f"{"\\n".join(x)}")', ""), ('print(f"{x.replace(")", "")}")', ""), ('print(f"{x["#a"]}")', ""),
    ('print(f"{\n    x\n}")', ""), ("# Wrong:\ndemo.run(1))", ""), ("# ✗ No\ndemo.run(1))", ""),
    ("x = '\0'\ndemo.run(1))", "2: unmatched ')'"),
])
def test_examples_that_arent_valid_python(code: str, slip: str) -> None:
    line, _, why = slip.partition(": ")
    assert invalid_examples(parse(f"```python\n{code}\n```\n")) == (
        [f"line {int(line) + 1} isn't valid Python: {why}"] if slip else [])


def test_only_blocks_of_python_that_arent_valid_and_once() -> None:
    def notes(readme: str) -> list[str]:
        return invalid_examples(parse(readme))
    block = "```python\nrun(1))\n```\n\n"
    assert notes(block * 3) == ["line 2 isn't valid Python: unmatched ')' (and 2 more like this)"]
    assert not notes("```\nrun(1))\n```\n") and not notes("```sh\nrun(1))\n```\n")
    for above in ("This doesn't work", "This raises a syntax error", "Input with errors", "This is a mistake",
                  "Not supported", "It finds the missing bracket", "## E999", "Before",
                  "Before formatting", "This fails"):
        assert not notes(f"{above}:\n\n{block}"), above
    assert notes(f"## Handling errors\n\nRun this before you start:\n\n{block}")
    hostile = ("(" * 40_000, "x = " + "[" * 40_000, "-" * 40_000 + "x", "import x " + "a" * 40_000,
               "a, " * 15_000 + "= (", "<" * 40_000 + "\nx(1))", "x." * 20_000 + "(1))", "'" * 39_999)
    blocks = parse("".join(f"```python\n{code}\n```\n" for code in hostile * 2) + "x(1))" * 200_000)
    with cpu_limit(5):
        assert len(notes_ := invalid_examples(blocks)) <= 1 and len("".join(notes_)) < 200


@pytest.mark.parametrize(("code", "want"), [
    ("import demo\ndemo.run({'a': true, 'b': null})",
     "3 uses `true`, which Python spells `True` (and 1 more like this)"),
    ("import demo\ndemo.run(np.zeros(3))", "3 uses `np`, but no example above it imports it"),
    ("import demo\n[os.a(y) for y in os.b()]", "3 uses `os`, but no example above it imports it"),
    ("import demo\nos.a\n---\nimport os\nos.a", "3 uses `os`, but no example above it imports it"),
    ("import os\n---\nimport demo\nos.a", ""),
    ("import demo\ndef f():\n    import os\nos.a", ""),
    ("from demo import *\nos.a", ""), ("%pylab\nimport demo\nnp.a", ""),
    ("x = = 1\nfrom demo import (\n    json,\n    time)\n---\nimport demo\njson.a, time.a", ""),
    ("from __future__ import annotations\nimport demo\ndef f(x: np.ndarray): pass", ""),
    ("import demo\ntime = demo.x()\n---\nimport demo\ntime.a", ""),
    ("import demo\nfor os in x: os.a", ""),
    # A piece of something, or a variable of the reader's.
    ("import demo\n---\nos.a", ""), ("import demo\nrun(os.a)", ""), ("import demo\nos.a(...)", ""),
    ("import demo\ndemo.run(json)", ""),
    ("import demo\n# The old way\nos.a", ""), ("# This fails\nimport demo\nos.a", ""),
    ("import demo\n# with the usual imports\nos.a", ""),
    # A slip for a name that is there.
    ("import demo_reader\ndemo_raeder.run()",
     "3 uses `demo_raeder`, but nothing above it has that name: is it `demo_reader`?"),
    ("import demo\nuser_info = demo.x()\nprint(user_details)",
     "4 uses `user_details`, but nothing above it has that name: is it `user_info`?"),
    ("import demo\nuser_info = demo.x()\nprint(user_info, user_details)", ""),  # it is used
    ("import demo\nuser_info = demo.x()\nprint(user_details, other)", ""),  # a piece of something
    ("import demo\nuser_info = demo.x()\n---\nimport demo\nprint(user_details)", ""),
    ("from demo import Client\nclient.run()", ""), ("import demo\ndemi.run()", ""),
    ("from demo import client_a\nmy_client_a.run()", ""),
    ("import demo\nuser_info = demo.x()\ndef f(): print(user_details)", ""),
    # What the reader fills in, or what another block gives.
    ("import demo\nuser_data = demo.x()\ndemo.y(user_id)", ""),
    ("import demo\napi_url = 'x'\ndemo.y(api_key)", ""),
    ("user_details = $(cat x)\n---\nimport demo\nuser_info = demo.x()\nprint(user_details)", ""),
    ("import demo\nprint(__file__, true)", "3 uses `true`, which Python spells `True`"),
])
def test_names_that_nothing_gives(code: str, want: str) -> None:
    readme = "\n".join(f"```python\n{part.strip()}\n```" for part in code.split("---"))
    assert undefined_names(python_examples(parse(readme)), readme) == ([f"line {want}"] if want else [])


def test_names_in_a_block_that_no_example_shows() -> None:
    use = "```python\nimport demo\nos.a\n```\n"
    for above in ("Run `import os` first.\n\n", "```\nimport os\n$ x y\n```\n",
                  "```\nfrom demo import (\n    os,\n    io)\n$ x\n```\n",
                  "Start with `from demo import *`.\n\n",
                  "```sh\npython -c 'from demo import *'\n```\n", "Add this to `settings.py`:\n\n",
                  "Add to the top of your script:\n\n", "Add these lines to `manage.py`:\n\n",
                  "```python\n%run setup.py\n```\n", "```python\nexec(open('x').read())\n```\n",
                  "You get a NameError:\n\n"):
        assert not undefined_names(python_examples(parse(above + use)), above + use), above
    readme = ("```python\nimport demo\n" + "os.a\n" * 9000 + "```\n") * 11 + "import " * 100_000
    examples = python_examples(parse(readme))
    with cpu_limit(5):
        [note] = undefined_names(examples, readme)
        assert not undefined_names([Example(1, "x = 1" + " + 1" * 9000, False, "")], "")
        many = Example(1, "import demo\n" + "\n".join(f"name{i}()" for i in range(4000)), False, "")
        assert not undefined_names([many], many.code)
    assert note.endswith("(and 10 more like this)")
    readme = "`import * as x`\n\n" + use
    assert undefined_names(python_examples(parse(readme)), readme)


@pytest.mark.parametrize(("lang", "code", "found"), [
    ("sh", "uvx demo", {"demo": (2, "demo")}),
    ("sh", "$ claude mcp add demo -- uvx --from 'demo[x]' demo-srv --port 80", {"demo-srv": (2, "demo[x]")}),
    ("sh", "pipx run demo@latest", {"demo": (2, "demo")}),
    ("json", '{"command": "/bin/uvx",\n "args": ["demo"]}', {"demo": (3, "demo")}),
    ("json", '{"command": "uvx", "args": ["--from", "demo", "demo-srv"]}', {"demo-srv": (2, "demo")}),
    ("toml", 'command = "uvx"\nargs = ["demo"]', {"demo": (3, "demo")}),
    ("json", '{"command": "uvx", "args": ["--from", "demo==0.9", "demo"]}', {}),
    ("sh", "uvx demo@1.2", {}),
    ("sh", "uvx --from git+https://github.com/a/demo demo", {}),
    ("sh", "uvx --with x demo", {}),
    ("sh", "uvx other", {}),
    ("sh", "uv run demo\npipx install demo", {}),
    ("python", "uvx demo", {}),
])
def test_what_runs_in_an_environment_of_its_own(
        lang: str, code: str, found: dict[str, tuple[int, str]]) -> None:
    assert runs_apart(parse(f"```{lang}\n{code}\n```\n"), {"demo"}) == found


def test_which_modules_the_examples_import() -> None:
    readme = ("```python\nimport demo, os\n\nfrom demo.x import y\nfrom . import z\n"
              "try:\n    import a\nexcept ImportError:\n    pass\ndef f():\n    import b\n```\n\n"
              "In 2.x, no longer:\n\n```python\nimport demo.old\n```\n")
    assert example_imports(python_examples(parse(readme))) == {"demo": 2, "os": 2, "demo.x": 4}


JSON_ARGS = '```json\n{"mcpServers": {"x": {"command": "uvx", "args": ["demo-srv"]}}}\n```\n'


@pytest.mark.parametrize(("readme", "ran", "found"), [
    ("```sh\ndemo-srv --token your-token\n```\n", ["pip install demo-srv"], True),
    ("```sh\n$ KEY=x uv run --python 3.12 demo-srv\n```\n", [], True),
    ("```sh\nuvx demo-srv\n```\n", [], False),  # for runs_apart()
    ("```sh\ndemo-srv x.csv\n```\n", ["demo-srv --help"], False),
    ("```sh\ndemo-srv x.csv\n```\n", ["uv run demo-srv"], False),
    ("```sh\ndemo-srvx x.csv\n```\n", [], False),
    (JSON_ARGS, [], False),
    ('```json\n{"command": "/x/bin/demo-srv"}\n```\n', [], True),
    ('```json\n{"command": ["demo_srv", "--port", "80"]}\n```\n', [], True),
    ('```toml\ncommand = "demo-srv"\n```\n', [], True),
    ('```toml\ndependencies = ["demo-srv"]\n```\n', [], False),
    ('```json\n{"command": "docker", "args": ["run", "-i", "demo-srv"]}\n```\n', [], False),
    ("```yaml\ncommand: demo-srv\n```\n", [], False),  # in a container, mostly
    ('```json\n{"mcpServers": {"demo-srv": {"command": "x"}}}\n```\n', [], False),
    ('```python\nx = "demo-srv"\n```\n', [], False),
    ("`demo-srv` is a library.\n", [], False),  # the package has that name, too
    ("Then run the `demo-srv` command.\n", [], True),
    ("Start it: `demo-srv --port 80`.\n", [], True),
    ("Install it with `pip install demo-srv`.\n", [], False),
    # These don't run it.
    ("`demo-srv --port 80`\n", ["cd demo-srv"], True),
    ("`demo-srv --port 80`\n", ["claude mcp add demo-srv -- uvx demo-srv"], True),
])
def test_which_programs_the_readme_names_and_nothing_ran(readme: str, ran: list[str], found: bool) -> None:
    asked = ran, parse(readme), inline_code(readme), {"demo-srv"}
    assert bool(programs_not_run(["demo-srv"], *asked)) is found
    assert not programs_not_run(["demo-other"], *asked)


def test_where_a_program_is_run_and_how_it_is_spelled() -> None:
    blocks = parse('```sh\npip install demo_srv\n```\n\n```json\n{\n"command": "demo_srv"}\n```\n')
    assert programs_not_run(["demo-srv", "demo"], [], blocks, [], {"demo-srv"}) == {"demo_srv": 7}
    with cpu_limit(2):
        for slow in f"```sh\nuv run{' --a' * 5000}\n```\n", f"```json\ncommand={' ' * 50_000}x\n```\n":
            assert not programs_not_run(["demo"], [], parse(slow), [], {"demo"})


def test_a_program_with_a_name_of_its_own_needs_no_more_than_that() -> None:
    readme = "`demo-serve` works if it is on your PATH.\n"
    assert programs_not_run(["demo-serve"], [], [], inline_code(readme), {"demo"}) == {"demo-serve": None}


@pytest.mark.parametrize(("error", "readme", "never"), [
    ("ModuleNotFoundError: No module named 'x_y'", "", True),
    ("ModuleNotFoundError: No module named 'x.y.z'", "It is an x server.", False),
    # Of a folder that packages share, or an object that nobody knows.
    ("ImportError: cannot import name 'a' from 'x' (unknown location)", "", False),
    ("AttributeError: 'Server' object has no attribute 'list_tools'", "", False),
    ("ModuleNotFoundError: No module named 'xyzw_core'", "For your XYZW app.", False),
    ("ModuleNotFoundError: No module named 'xy_core'", "For your XY app.", True),
    ("ModuleNotFoundError: No module named 'google.genai'", "Uses Google's models.", False),
    ("ModuleNotFoundError: No module named 'demo.schema'", "", False),  # for a step to write
    # The README may say how to get it.
    ("ModuleNotFoundError: No module named 'x_y'", "Also needs X-Y.", False),
    ("ModuleNotFoundError: No module named 'x_y'", "pip install 'demo[server]'", False),
    ("ModuleNotFoundError: No module named 'x_y'", "The server is an extra.", False),
    ("ModuleNotFoundError: No module named 'x_y'", "pip install '.[viz]'", False),
    ("ModuleNotFoundError: No module named 'x_y'", "pip install -e '.[dev,viz]'", False),
    ("ModuleNotFoundError: No module named 'x_y'", "pip install -e '.[dev, tests]'", True),
    ("ModuleNotFoundError: No module named 'x_y'", "poetry install --with viz", False),
    ("ModuleNotFoundError: No module named 'x_y'", "poetry install --with dev", True),
    ("ModuleNotFoundError: No module named 'x_y'", "First install `requirements-viz.txt`.", False),
    ("ModuleNotFoundError: No module named 'x_y'", "pip install -r requirements_dev.txt", True),
    ("ModuleNotFoundError: No module named 'x_y'", "Plots need the optional dependencies.", False),
    ("ModuleNotFoundError: No module named 'x_y'", "Optional dependencies for plots:\n\n- z", True),
    # It may be the machine, or a setting.
    ("ModuleNotFoundError: No module named 'winreg'", "", False),
    ("ModuleNotFoundError: No module named '_tkinter'", "", False),
    ("ModuleNotFoundError: No module named 'distutils'", "", False),
    ("ModuleNotFoundError: No module named 'pkg_resources'", "", False),
    ("ModuleNotFoundError: No module named 'win32api'", "", False),
    ("ModuleNotFoundError: No module named 'AppKit'", "", False),
    ("ModuleNotFoundError: No module named 'audioop'", "", False),
    ("ModuleNotFoundError: No module named 'rospy'", "", False),
    ("ModuleNotFoundError: No module named 'sensor_msgs.msg'", "", False),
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
    ("ModuleNotFoundError: No module named 'bs4'", "Uses beautifulsoup4.", False),
    ("ModuleNotFoundError: No module named 'skimage'", "Uses scikit image.", False),
    ("ModuleNotFoundError: No module named 'Bio'", "Uses Biopython.", False),
    ("ModuleNotFoundError: No module named 'dns.resolver'", "Uses dnspython.", False),
    ("ModuleNotFoundError: No module named 'huggingface_hub'", "Uses Hugging Face.", False),
    ("ModuleNotFoundError: No module named 'cv2'", "Uses Pillow.", True),
    ("ImportError: libGL.so.1: cannot open shared object file: No such file or directory", "", False),
])
def test_what_keeps_everyone_from_starting_a_program(error: str, readme: str, never: bool) -> None:
    assert cant_start(Start("demo", "demo.cli", error), readme, {"demo"}) is never


@pytest.mark.parametrize(("error", "readme", "never", "needs"), [
    ("ModuleNotFoundError: No module named 'x.y'", "An x server, extras. Needs `lib-x>=1`.", True, "x.y"),
    ("ImportError: cannot import name 'a' from 'x.y' (/x.py)", "", True, "x.y.a"),
    ("AttributeError: 'Server' object has no attribute 'run'", "", True, "Server.run"),
    ("AttributeError: module 'x' has no attribute 'main'", "", True, "x.main"),
    ("ModuleNotFoundError: No module named 'x.y'", "Get x.y first.", False, "x.y"),
    ("ModuleNotFoundError: No module named 'x.y'", 'Install `"lib_x<2"` beside it.', False, "x.y"),
    ("ModuleNotFoundError: No module named 'x.y'", "pip install lib-x[cli]==1.4", False, "x.y"),
    ("ModuleNotFoundError: No module named 'x.y'", 'pip install "lib-x>=1.2,<2"', False, "x.y"),
    ("ModuleNotFoundError: No module named 'x.y'", "Needs `lib-x` 1.x: 2 doesn't work.", False, "x.y"),
    ("ImportError: cannot import name 'win_service_iter' from 'x' (/x.py)", "", False, "x.win_service_iter"),
    ("ImportError: cannot import name 'a'", "", True, "a"),
])
def test_what_an_installed_package_no_longer_has(error: str, readme: str, never: bool, needs: str) -> None:
    start = Start("demo", "demo.cli", error, "x", "lib-x", "2.1")
    assert cant_start(start, readme, {"demo"}) is never
    assert what_it_needs(start) == f"`{needs}`, which the installed lib-x 2.1 doesn't have"
    assert what_it_needs(Start("demo", "demo", error)) == f"`{needs}`, which nothing here installs"


def test_an_object_of_pythons_own_that_lacks_something() -> None:
    error = "AttributeError: type object 'Thread' has no attribute 'x'"
    assert not cant_start(Start("demo", "demo.cli", error, "threading"), "", {"demo"})
    assert cant_start(Start("demo", "demo.cli", error, "lib", "lib"), "", {"demo"})


def test_loading_a_program_as_its_command_does(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = tmp_path / "demo-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: demo\nVersion: 1\n")
    (info / "top_level.txt").write_text("demo_a\ndemo_b\ndemo_c\ndemo_d\n")
    (info / "entry_points.txt").write_text(
        "[console_scripts]\n"
        "fine = demo_a:main\nkey = demo_b:main\nlost = demo_c.cli:main\nnone = demo_a:gone\n"
        "name = demo_d:main\npart = demo_e:main\nattr = demo_f:main\nspace = demo_g:main\n"
        "late = demo_h:main\nlater = demo_h:other\nmaybe = demo_h:third\n"
        "ends = demo_i:main\npath = demo_j:main\nclick = demo_k:main\n")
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
    (tmp_path / "demo_h.py").write_text(
        "def main():\n    \"\"\"Start.\"\"\"\n    from demo_d import x\n    print(x)\n\n"
        "def other():\n    if input():\n        pass\n    import demo_d\n\n"
        "def third():\n    if input():\n        import demo_d\n    import no_such_module\n")
    (tmp_path / "demo_i.py").write_text(
        "import sys\ndef main():\n    if sys.argv[1:] == ['setup']:\n        return 0\n    import demo_d\n")
    (tmp_path / "demo_j.py").write_text(
        "import sys\ndef main():\n    sys.path.insert(0, 'vendor')\n    import demo_d\n")
    (tmp_path / "demo_k.py").write_text(
        "import os\ndef start():\n    os.environ['X'] = '1'\n    def inner():\n        return 1\n"
        "    import demo_d\ndef main(): pass\nmain.callback = start\n")
    (tmp_path / "demo_g.py").write_text("import shared.gone\n")
    (tmp_path / "demo_a.py").write_text("def main(): raise SystemExit('it ran')\n")
    (tmp_path / "demo_b.py").write_text("import os\nos.environ['NO_SUCH_KEY']\n")
    (tmp_path / "demo_c").mkdir()
    (tmp_path / "demo_c" / "cli.py").write_text("print('hi')\nimport no_such_module\n")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)

    def loaded(*programs: str, modules: tuple[str, ...] = ()) -> list[Start]:
        command = start_command({"demo", "other"}, programs, modules)
        return read_starts(subprocess.run(["bash", "-c", command], text=True, capture_output=True,
                                          check=True).stdout)
    assert loaded("fine", "key", "unknown") == []
    lost = Start("lost", "demo_c.cli", "ModuleNotFoundError: No module named 'no_such_module'")
    none = Start("none", "demo_a", "AttributeError: module 'demo_a' has no attribute 'gone'", "demo_a")
    assert loaded("lost", "fine", "none") == [lost, none]
    # Whose part or name is missing. A folder that packages share says nothing about one of them.
    assert [(s.program, s.lacking, s.package) for s in loaded(
        "name", "part", "attr", "space", "late", "later", "maybe", "ends", "path",
        "click")] == [
        ("name", "libx", "Lib_X"), ("part", "libx", "Lib_X"), ("attr", "libx", "Lib_X"),
        ("space", "shared", ""), ("late", "libx", "Lib_X"), ("later", "libx", "Lib_X"),
        ("click", "libx", "Lib_X")]
    # Unless one of them has that very file.
    for name in "one", "two":
        (tmp_path / f"{name}-3.dist-info").mkdir()
        (tmp_path / f"{name}-3.dist-info/METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: 3\n")
        (tmp_path / f"{name}-3.dist-info/RECORD").write_text(f"shared/{name}/__init__.py,,\n")
        (tmp_path / "shared" / name).mkdir()
        (tmp_path / "shared" / name / "__init__.py").touch()
    (tmp_path / "demo_g.py").write_text("from shared.two import gone\n")
    assert [(s.lacking, s.package, s.version) for s in loaded("space")] == [("shared", "two", "3")]
    # What the examples import, but not what the package itself doesn't have, nor another's.
    assert [(s.program, s.module, s.package) for s in loaded(modules=(
        "demo_a", "demo_b", "demo_c.cli", "demo_c.gone", "demo_d", "libx.gone", "no_such"))] == [
        ("", "demo_c.cli", ""), ("", "demo_d", "Lib_X")]
    # An odd error in one doesn't keep the others from being tried.
    (tmp_path / "demo_g.py").write_text("raise TypeError('odd')\n")
    assert {s.program for s in loaded("space", "name")} == {"space", "name"}
    said = "unrot-start\tx\ty\t\t\tModuleNotFoundError: No module named 'z'. See https://x.dev for more\n"
    assert read_starts(said) == [Start("x", "y", "ModuleNotFoundError: No module named 'z'")]
    assert [s.program for s in loaded("LOST")] == ["LOST"]  # as the README spells it
    assert {s.version for s in loaded("name")} == {"2"}
    # On another system it brings more.
    (info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: demo\nVersion: 1\nRequires-Dist: x; sys_platform == 'darwin'\n")
    assert [s.program for s in loaded("lost", "name")] == ["name"]
