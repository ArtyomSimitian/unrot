"""Install commands that can't work for anyone, by what PyPI and npm say."""

import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from tests.timing import cpu_limit
from unrot import report
from unrot.parser import inline_code, parse
from unrot.planner import prepare_all
from unrot.published import Published, other_index, published
from unrot.registry import cant_work, packages, refused, to_ask
from unrot.runner import _ASK_REGISTRIES, BlockResult, ShellSession

GOOD = BlockResult(0, "", None, 0.1)
FIRST = "# Demo\n\n```sh\npip install demo\n```\n\n"


@pytest.mark.parametrize(("command", "asks"), [
    ("sudo pip3 install -U 'demo_x[a,B-c]' rich==1.2", ["pypi+:demo-x", "pypi:rich"]),
    ("python -m pip install demo", ["pypi:demo"]),
    ("uv add --dev demo --group lint", ["pypi:demo"]),
    ("uvx --from demo-x demo run", ["pypi:demo-x"]),
    ("uv tool run --with rich demo list", ["pypi:demo"]),
    ("uv tool install dm --from demo-x", ["pypi:demo-x"]),
    ("uv tool install demo --from git+https://github.com/a/demo", []),
    ("uv tool install --from=git+https://github.com/a/demo --python 3.12 demo", []),
    ("uv tool install demo --python 3.12 --with rich", ["pypi:demo"]),
    ("easy_install --upgrade 'demo==1.0'", ["pypi:demo"]),
    ("npm i -D typescript @types/node@20", ["npm:typescript", "npm:@types/node"]),
    ("demo check --stdio 'npx -y @demo/server /tmp'", ["npm:@demo/server"]),
    # An option that nobody knows may have a value.
    ("uvx --no-such-option demo list", []),
    ("pip install --group dev", []),
    ("pip install -r requirements.txt", []),
    # From elsewhere, or a file.
    ("pip install demo -i https://pip.demo.dev", []),
    ("pip install --extra-index-url=https://pip.demo.dev demo", []),
    ("npm install demo --registry https://npm.demo.dev", []),
    ("pip install . ./demo demo-1.0-py3-none-any.whl git+https://github.com/a/demo", []),
    ("npm install ./demo a/demo", []),
    # Not a name.
    ("pip install '<name>' your-package my-plugin PACKAGE $NAME example", []),
    ("pip install demo-my-tool yourproject", []),
    ("npx -y @example/server", []),
    ("uvx --with demo python", []),
    ("npm install -g", []),
    ("echo pip install demo", []),
])
def test_what_a_command_asks_for(command: str, asks: list[str]) -> None:
    assert [p.question for p, _ in packages(tuple(shlex.split(command)))] == asks


@pytest.mark.parametrize(("command", "never"), [
    ("uv add demo --extra a,b", True),
    ("uv add demo --extra=a,b", True),
    ("uv add demo --extra a --extra b", False),
    ("uv sync --extra a,b", False),  # takes a list
    ("uv pip install -e . --extra dev", True),
    ("uv pip install . --all-extras", True),
    ("uv pip install -r pyproject.toml --extra dev", False),
    ("uv pip install '.[dev]'", False),
    ("uv install demo", True),
    ("pip install git+git://github.com/a/demo.git", True), ("git clone git://github.com/a/demo", True),
    ("pip install git+https://github.com/a/demo.git", False), ("echo git://github.com/a/demo", False),
    ("pip install demo", False),
    ("sudo", False), ("A=1", False), ("", False),  # no command at all
])
def test_what_never_works(command: str, never: bool) -> None:
    assert (refused(tuple(shlex.split(command))) is not None) == never


def _after(md: str, *results: BlockResult, says: str = "", ours: Published | None = None,
           elsewhere: bool = False) -> report.RunReport:
    """The report, once the registries said this."""
    steps = prepare_all(parse(md), md)
    runs = [s.block.index for s in steps if (s.script or "").strip()]
    r = report.build("README.md", steps, dict(zip(runs, results, strict=False)), markdown=md, own={"demo"})
    codes = inline_code(md) + inline_code(md, tables=True)
    asked = to_ask(r, steps, codes, md, ours or Published(), {"demo"}, elsewhere)
    asks = {p.question for a in asked for p in a.packages}
    cant_work(r, steps, asked, "".join(f"{line}\n" for line in says.split("\n") if line.split()[1:2]
                                       and line.split()[1] in asks), md, {"demo"})
    return r


GONE = "gone pypi:demo-pro\ngone npm:@demo/pro\ngone npm:demo-pro\ngone npm:pro"
FAILS = BlockResult(1, "cat: mine.txt: No such file or directory\n", 1, 0.1)


def test_what_comes_after_a_line_of_a_later_block_that_failed_is_asked_about() -> None:
    # Line 7 also runs in the first block, for `brew install demo`.
    md = "```sh\nbrew install demo\ndemo run\npip install demo-pro\n```\n\n```sh\npip install demo\n```\n"
    b = _after(md, FAILS, GOOD, says=GONE).blocks[0]
    assert (b.status, b.line) == ("fail", 4)


@pytest.mark.parametrize("command", ["pipx install demo-pro", "npm install -g @demo/pro",
                                     "demo check 'npx -y @demo/pro'", "npx demo-pro"])
def test_a_package_that_is_not_there_whatever_ran_before(command: str) -> None:
    md = f"{FIRST}```sh\ncat mine.txt\n\n# More\n{command}\n```\n"
    r = _after(md, GOOD, FAILS, says=GONE)
    b = r.blocks[1]
    assert (r.verdict, b.status, b.line, b.reason) == ("fail", "fail", 11, "no such package")
    assert "can't work: " in b.detail and "has no package" in b.detail
    assert "mine.txt" not in (b.output or "")
    assert _after(md.replace(command, f"{command} || true"), GOOD, FAILS, says=GONE).verdict != "fail"
    # No answer is no blame.
    assert _after(md, GOOD, FAILS).verdict == "couldn't-verify"
    # It ran, so it is there, whoever says what.
    assert _after(md, GOOD, GOOD, says=GONE).verdict == "pass"


@pytest.mark.parametrize(("above", "ours"), [
    ("Not on PyPI yet:", None),
    ("It is proprietary, and not on public PyPI:", None),
    ("On macOS:", None),
    ("Set `PIP_INDEX_URL` to our private index first:", None),
    ("Add your token for GitHub Packages:", None),
    ("If you have access to our private package:", None),
    ("This is planned for the next release:", None),
    ("Once your plugin is on PyPI, others get it with:", None),
    ("When it is published on PyPI:", None),
    ("For customers with a license:", None),
    ("demo stops an agent that makes up a name, or runs a made-up one:", None),
    ("## Roadmap", None),
    ("## Contributing", None),
    ("<!-- unrot: skip -->", None),
    ("Then:", Published(packages={"demo_pro"})),  # one of the repo's own, which may not be out yet
])
def test_a_package_that_the_reader_may_not_expect_there(above: str, ours: Published | None) -> None:
    md = f"{FIRST}{above}\n\n```sh\ncat mine.txt\npip install demo-pro\n```\n"
    assert _after(md, GOOD, FAILS, says=GONE, ours=ours).verdict != "fail"
    assert _after(md.replace(above, "Then:"), GOOD, FAILS, says=GONE).verdict == "fail"


def test_a_comment_says_that_it_is_not_there_yet() -> None:
    for command in ("pip install demo-pro  # not on PyPI yet", "# our internal tools\npip install demo-pro",
                    "pip install demo-pro \\\n  || echo skipped"):
        md = f"{FIRST}```sh\ncat mine.txt\n{command}\n```\n"
        assert _after(md, GOOD, FAILS, says=GONE).verdict == "couldn't-verify", command


def test_output_is_no_command() -> None:
    for shown, verdict in (("$ demo advise\npip install demo-pro", "couldn't-verify"),
                           ("$ pip install demo-pro\nERROR: No matching distribution", "couldn't-verify"),
                           ("$ pip install demo-pro\nCollecting demo-pro", "fail"),
                           ("$ demo \\\n  advise\npip install demo-pro", "couldn't-verify"),
                           ("$ pip install \\\n    demo-pro", "fail"),
                           ("$ cat > x <<EOF\nhi\nEOF\n$ pip install demo-pro", "fail")):
        md = f"{FIRST}```console\n$ cat mine.txt\n{shown}\n```\n"
        assert _after(md, GOOD, FAILS, says=GONE).verdict == verdict, shown


def test_a_uv_command_that_is_shown_as_a_mistake() -> None:
    for above, command, verdict in (("Then:", "uv install demo", "fail"),
                                    ("This does not work:", "uv install demo", "couldn't-verify"),
                                    ("Then:", "uv install demo  # wrong", "couldn't-verify")):
        md = f"{FIRST}{above}\n\n```sh\ncat mine.txt\n{command}\n```\n"
        assert _after(md, GOOD, FAILS).verdict == verdict, (above, command)


def test_the_repo_sets_another_index(tmp_path: Path) -> None:
    md = f"{FIRST}```sh\ncat mine.txt\npip install demo-pro\n```\n"
    assert _after(md, GOOD, FAILS, says=GONE, elsewhere=True).verdict == "couldn't-verify"
    for name, text, other in (
            (".npmrc", "@demo:registry=https://npm.pkg.github.com", True),
            (".npmrc", "registry=https://registry.npmjs.org/", False),
            ("pip.conf", "[global]\nextra-index-url = https://pip.demo.dev/simple", True),
            ("pyproject.toml", '[[tool.uv.index]]\nname = "demo"\nurl = "https://pip.demo.dev"', True),
            ("pyproject.toml", '[[tool.uv.index]]\nurl = "https://test.pypi.org/simple/"', False),
            ("pyproject.toml", '[project.urls]\nSource = "https://github.com/a/demo"', False)):
        (tmp_path / name).write_text(text)
        assert other_index(tmp_path) == other, text
        (tmp_path / name).unlink()


def test_what_the_repo_has_a_project_for(tmp_path: Path) -> None:
    for folder, name, text in (("a", "setup.py", "from setuptools import setup\nsetup(name='demo-a')\n"),
                               ("b", "setup.cfg", "[metadata]\nname = demo-b\n"),
                               ("c", "package.json", '{"name": "@demo/c", "private": true}')):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).write_text(text)
    assert {*published(tmp_path).packages} == {"demo-a", "demo-b", "@demo/c"}


def test_npx_may_run_what_npm_has_put_there() -> None:
    md = f"{FIRST}```sh\ncat mine.txt\nnpx demo-pro build\n```\n"
    assert _after(md, GOOD, FAILS, says=GONE).verdict == "fail"
    assert _after(md.replace("demo-pro", "pro"), GOOD, FAILS, says=GONE).verdict != "fail"  # whose is it?
    for gets in "npm install @demo/tools", "cd web\nnpm install", "npm ci":
        assert _after(f"{md}\n```sh\n{gets}\n```\n", GOOD, FAILS, GOOD, says=GONE).verdict != "fail"


@pytest.mark.parametrize(("text", "noted"), [
    ("It also runs without installing: `uvx demo-pro --help`.", True),
    ("| Pro | `pip install demo-pro` |\n|---|---|\n| Pro | `pip install demo-pro` |", True),
    ("Soon there will be `pip install demo-pro`.", False),
    ("Don't use `pip install demo-pro`.", False),
    ("After `pip install my-plugin` it is there.", False),
    ("Claude makes one with `npx pro new`.", False),
    ("It stops made-up names, as in `pip install pro-x`.", False),
    ("It was renamed: `pip install demo-pro` is now `pip install demo`.", False),
    ("There is no `uv install demo`.", False),
])
def test_a_package_in_a_sentence_is_a_note(text: str, noted: bool) -> None:
    r = _after(f"{FIRST}{text}\n", GOOD, says=f"{GONE}\ngone pypi:my-plugin\ngone pypi:pro-x")
    assert (r.verdict, r.failed) == ("couldn't-verify" if noted else "pass", False)
    assert any("has no package `demo-pro`" in n for n in report.all_notes(r)) == noted


def test_many_commands_in_a_paragraph_are_read_fast() -> None:
    with cpu_limit(8):
        _after(FIRST + "Use `pip install demo-pro` or\n" * 3000, GOOD)
        assert not [*packages(("pip", "install", "a" + " " * 100_000 + "("))]


def test_a_way_that_was_left_out_is_a_note() -> None:
    first = FIRST.replace("install demo", "install demo demo-pro")
    md = f"{first}Or:\n\n```sh\nuv add demo demo-pro\n```\n"
    r = _after(md, GOOD, says=GONE)
    assert (r.verdict, [b.status for b in r.blocks]) == ("couldn't-verify", ["pass", "skipped"])
    assert [line for line, _ in r.broken_ways] == [10]


def test_an_extra_that_nobody_tried_is_a_note() -> None:
    md = f"{FIRST}```sh\ncat mine.txt\npip install 'demo[gui]'\n```\n"
    noted = "line 9 asks for `gui` of demo, which has no such extra on PyPI: nothing more is installed for it"
    assert noted in _after(md, GOOD, FAILS, says="has pypi+:demo web").notes
    assert noted not in _after(md, GOOD, FAILS, says="has pypi+:demo web GUI").notes
    assert noted not in _after(md, GOOD, FAILS, says="gone pypi+:demo").notes
    # The copy has it, so the next release does.
    ours = Published(python={".": {"gui"}})
    assert noted not in _after(md, GOOD, FAILS, says="has pypi+:demo web", ours=ours).notes


@pytest.mark.parametrize(("codes", "says"), [
    ({"npm:x": 404, "npm:npm": 200}, "gone npm:x\n"),
    ({"npm:x": 404, "npm:npm": 404}, ""),  # a proxy that has nothing
    ({"npm:x": 403}, ""),
    ({"npm:x": 503}, ""),
    ({}, ""),  # no network
    ({"pypi:x": 404, "npm:x": 404, "pypi:pip": 200, "npm:npm": 0}, "gone pypi:x\n"),
])
def test_only_a_clear_404_says_that_it_is_not_there(codes: dict[str, int], says: str, tmp_path: Path) -> None:
    stand_in = f"""import io, urllib.error, urllib.request
codes = {codes!r}
def urlopen(request, timeout):
    url = request.full_url.rstrip("/")
    code = codes.get(("npm:" if "npmjs" in url else "pypi:") + url.rpartition("/")[2], 0)
    if code == 200:
        return io.BytesIO(b"")
    raise urllib.error.HTTPError(url, code, "", {{}}, None) if code else OSError("no route")
urllib.request.urlopen = urlopen
"""
    asks = sorted(c for c in codes if c.endswith(":x")) or ["npm:x"]
    assert _told(stand_in, asks) == says
    # Whoever has set another index, in the image or by a step, may find there what PyPI lacks.
    assert _told(stand_in, asks, PIP_EXTRA_INDEX_URL="https://pip.demo.dev") == ""
    (tmp_path / ".npmrc").write_text("@demo:registry=https://npm.demo.dev")
    assert _told(stand_in, asks, HOME=str(tmp_path)) == ""


def _told(stand_in: str, asks: list[str], **env: str) -> str:
    told = subprocess.run([sys.executable, "-I", "-c", stand_in + _ASK_REGISTRIES, *asks], check=False,
                          capture_output=True, text=True, timeout=60, env={"HOME": "/nonexistent", **env})
    assert told.stderr == ""
    return told.stdout


@pytest.mark.parametrize(("about", "says"), [
    ({"provides_extra": ["gui"], "requires_dist": None}, "has pypi+:x gui\n"),
    ({"provides_extra": [], "requires_dist": None}, "has pypi+:x\n"),
    # An old release: PyPI has its extras only there, or not at all.
    ({"provides_extra": None, "requires_dist": ["rich", "blinker; extra == 'web'"]}, "has pypi+:x web\n"),
    ({"provides_extra": None, "requires_dist": None}, ""),
])
def test_the_extras_of_the_newest_release(about: dict[str, object], says: str) -> None:
    stand_in = f"""import io, json, urllib.request
urllib.request.urlopen = lambda request, timeout: io.BytesIO(json.dumps({{"info": {about!r}}}).encode())
"""
    assert _told(stand_in, ["pypi+:x"]) == says


@pytest.mark.docker
@pytest.mark.network
def test_what_the_real_registries_say() -> None:
    with ShellSession() as shell:
        told = shell.ask_registries(["pypi:tabulate-no-such-thing-xyz", "npm:@types/no-such-thing-xyz",
                                     "npm:@types/node", "pypi+:tabulate"])
    assert told.split("\n")[:-1] == ["gone pypi:tabulate-no-such-thing-xyz",
                                     "gone npm:@types/no-such-thing-xyz", "has pypi+:tabulate widechars"]


def test_a_long_block_takes_little_time() -> None:
    md = "```sh\npip install demo\n" + "".join(f"demo run part{i} --fast\n" for i in range(3000)) + "```\n"
    steps = prepare_all(parse(md), md)
    ran = {s.block.index: BlockResult(0, "", None, 0.1) for s in steps}
    r = report.build("README.md", steps, ran, markdown=md)
    with cpu_limit(2):
        to_ask(r, steps, inline_code(md), md, Published(), {"demo"})
