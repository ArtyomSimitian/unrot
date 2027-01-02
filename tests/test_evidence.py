"""How sure a failure is the README's fault (evidence.py). The errors are the
ones the study's READMEs ended with."""

import re
from dataclasses import replace

import pytest

from tests.timing import cpu_limit
from unrot import evidence, report
from unrot.check import Mismatch
from unrot.checkout import Copy
from unrot.evidence import (BUILD, MISSPELT, NO_REPO, TOOL, Kind, MissingExtra, allows, bad_line, clear_error,
                            comes_otherwise, effects, left_to_reader, may_come_from, misnames,
                            missing_extras, misspells, needs_python, not_activated, only_tells,
                            pip_does_it_too, pip_installs, pip_works, pipx_extras, python_for,
                            runs_only, unknown_option, wants_login, wants_other_python)
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.runner import BlockResult
from unrot.shown import ShownFile
from unrot.verdict import sets_up_repo, ssh_key_missing

NOTICE = "\n[notice] A new release of pip is available: 26.1.2 -> 26.3.1\n"


def _what(output: str, command: str = "x", **kw) -> str | None:
    kind = clear_error(output.strip("\n").split("\n"), command, **kw)
    return kind.what if kind else None


@pytest.mark.parametrize(("output", "what"), [
    ("ERROR: Could not find a version that satisfies the requirement a==1 (from versions: 2)" + NOTICE
     + "ERROR: No matching distribution found for a==1", "package not found"),
    ("Reading state information...\nE: Unable to locate package cmake3", "package not found"),
    ("E: Unable to locate package python3.11\nE: Couldn't find any package by glob 'python3.11'\n"
     "E: Unable to locate package docker-compose-plugin", "package not found"),
    ("error: Extra `webui` is not defined in the `optional-dependencies` table for `x`",
     "the project has no such extra or group"),
    ("error: Default group `dev` (from `tool.uv.default-groups`) is not defined in the project's "
     "`dependency-groups` table\n[ERROR] Command failed: uv sync", "the project has no such extra or group"),
    ("  Failed to build tokenizers" + NOTICE + "error: failed-wheel-build-for-install",
     "a package doesn't build"),
    ("error: No virtual environment found; run `uv venv` to create an environment", "no virtual environment"),
    ("Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
     "ImportError: cannot import name 'Mistral' from 'mistralai' (unknown location)", "an import fails"),
    ("Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
     "AttributeError: module 'torch.jit' has no attribute 'load'",
     "the installed versions don't fit together"),
    ("ERROR: Package 'x' requires a different Python: 3.12.13 not in '<3.12,>=3.8'",
     "needs another Python version, which the README doesn't say"),
    ("curl: (22) The requested URL returned error: 404", "dead link"),
    ("  ERROR: HTTP error 404 while getting https://x.dev/a.whl\nERROR: Could not install requirement a from "
     "https://x.dev/a.whl because of HTTP error 404 Client Error: Not Found for url: https://x.dev/a.whl",
     "dead link"),
    ("ERROR: 404 Client Error: Not Found for url: https://x.dev/requirements.txt" + NOTICE, "dead link"),
    ("demo: error: unrecognized arguments: --fast", "no such option or command"),
    ("ImportError: libGL.so.1: cannot open shared object file: No such file or directory",
     "a system library is missing"),
    ("OSError: PortAudio library not found", "a system library is missing"),
    ("/opt/python/current/bin/python3: No module named a.b.__main__; 'a.b' is a package and cannot be "
     "directly executed", "the package can't be run with `python -m`"),
    ("  error: `cargo rustc --lib` failed with code 101\n\nhint: `tok` (v0.1) was included because `x` "
     "depends on `tok`\nhint: Build failures usually indicate a problem with the package or the build "
     "environment", "a package doesn't build"),
    ("Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n    raise X(\n"
     "pip._vendor.pyproject_hooks._impl.BackendUnavailable: Cannot import 'setuptools.build_meta'",
     "a package doesn't build"),
    ("package github.com/o/r/v4 is not a main package", "what it installs isn't there under that name"),
    ("no such option: --group", "no such option or command"),
    ("error: too many arguments. Expected 0 arguments but got 3: a, b, c.", "no such option or command"),
    ("error: The lockfile at `uv.lock` needs to be updated, but `--locked` was provided.\n"
     "  cause: Provided extras for `x==1` differ; added: `a`\n\nhint: To update the lockfile, run `uv lock`.",
     "its lockfile is out of date"),
    ("npm error code EUSAGE\nnpm error\nnpm error `npm ci` can only install packages when your package.json "
     "and package-lock.json or npm-shrinkwrap.json are in sync.", "its lockfile is out of date"),
    ("Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n"
     "TypeError: Descriptors cannot be created directly.\nIf this call came from a _pb2.py file, your "
     "generated code is out of date", "the installed versions don't fit together"),
    ("error: subprocess-exited-with-error\n\n× pip subprocess to install build dependencies did not run "
     "successfully.\n│ exit code: 1\n╰─> See above for output.", "a package doesn't build"),
    ("Error: File not found in model 'o/m'.\nURL: https://huggingface.co/o/m/resolve/main/a", "dead link"),
    ("sh: 1: Redirecting...: not found",
     "its download address has moved, and the command doesn't follow it"),
    # uv as of late 2026, npm, cargo and pip on versions.
    ("error: No solution found when resolving dependencies\n  cause: Because x was not found in the package "
     "registry and you require x, we can conclude that your requirements are unsatisfiable.",
     "package not found"),
    ("  cause: Because there is no version of x==99.1 and you require x==99.1, we can conclude that your "
     "requirements are unsatisfiable.", "package not found"),
    ("  cause: Because x==1.15.0 has no wheels with a matching Python ABI tag (e.g., `cp312`) and you "
     "require x==1.15, we can conclude that your requirements are unsatisfiable.",
     "needs another Python version, which the README doesn't say"),
    ("npm error code ETARGET\nnpm error notarget No matching version found for x@99.9.", "package not found"),
    ("error: could not find `x` in registry `crates-io` with version `*`", "package not found"),
    ("ERROR: ResolutionImpossible: for help visit https://pip.pypa.io/", "the versions it asks for conflict"),
    ('ERROR: unknown command "instal" - maybe you meant "install"', "no such option or command"),
    ('npm error Missing script: "compile"\nnpm error\nnpm error To see a list of scripts, run:',
     "the project has no such script"),
    # A script around pip: what pip printed above the traceback is the error.
    ("ERROR: Package 'x' requires a different Python: 3.10.2 not in '>=3.11'\n"
     "Traceback (most recent call last):\n  File \"build.py\", line 9, in <module>\n    subprocess.run(\n"
     "subprocess.CalledProcessError: Command '['pip3', 'install', 'x']' returned non-zero exit status 1.",
     "needs another Python version, which the README doesn't say"),
])
def test_clear_errors(output, what) -> None:
    assert _what(output) == what


@pytest.mark.parametrize("output", [
    "", "boom", "input.mp4: No such file or directory", "Found 6 diagnostics",
    # apt has only the image's Python, which will do or which the README names itself.
    "E: Unable to locate package python3.10\nE: Couldn't find any package by glob 'python3.10'",
    # A bad connection, not a package that isn't there.
    "WARNING: Retrying (Retry(total=0, connect=None)) after connection broken\n"
    "ERROR: No matching distribution found for requests",
    "RuntimeError: CUDA_HOME is not set\nERROR: Failed to build 'flash-attn'",
    "ImportError: 'torch' module not available. Please install pytorch manually",
    "ImportError: cannot import name 'version' from partially initialized module 'numpy'",
])
def test_errors_that_can_be_anything(output) -> None:
    assert _what(output) is None


def test_a_build_that_uses_what_is_installed_is_unclear() -> None:
    error = "ERROR: Failed to build 'demo'"
    assert _what(error, "pip install demo") == "a package doesn't build"
    assert _what(error, "pip install demo --no-build-isolation") is None


def test_missing_module() -> None:
    error = "ModuleNotFoundError: No module named 'torch'"
    assert _what(error) == "an import fails"
    assert _what(error, "pytest -q") is None and _what(error, "python tests/a.py") is None
    assert _what(error, readme="Requirements:\n- PyTorch 1.12+") is None
    assert _what("ModuleNotFoundError: No module named 'cv2'", readme="`pip install opencv-python`") is None
    # What an installed package no longer has, but for namespaces that packages share.
    gone = "ModuleNotFoundError: No module named 'x.old'"
    assert _what(gone, readme="`pip install x`") == "an import fails"
    assert _what(gone.replace("x.old", "google.old"), readme="`pip install google`") is None
    assert _what("ModuleNotFoundError: No module named 'x.y'", readme="`pip install x.y`") is None
    # A compiled part that wasn't built, maybe for want of a GPU.
    assert _what(gone.replace("x.old", "x._ext"), readme="`pip install x`") is None
    # An unbuilt package can't be imported from inside its own source.
    assert _what("ModuleNotFoundError: No module named 'my_pkg.core'", own={"my-pkg"}) is None


def test_python_m_without_the_module() -> None:
    error = "/usr/bin/python3: No module named wordcount"
    assert _what(error, "python -m wordcount") == "an import fails"
    assert _what(error, "python -m wordcount", own={"wordcount"}) is None
    assert _what(error, "python -m wordcount", readme="`pip install wordcount`") is None
    # unrot may stand in the wrong folder.
    assert _what(error, "python -m wordcount", readme="See `src/wordcount/`") is None


@pytest.mark.parametrize(("lead_in", "script", "status"), [
    ("In the `web` folder, run:", "{}", "couldn't-verify"), ("Run it:", "{}", "fail"),
    ("In the `web` folder, run:", "cd web\n{}", "fail")])
@pytest.mark.parametrize(("command", "error"), [
    ("npm run dev", 'npm error Missing script: "dev"'),
    ("python -m wordcount", "/usr/bin/python3: No module named wordcount")])
def test_a_folder_that_only_the_text_names(lead_in, script, status, command, error) -> None:
    script = script.format(command)
    failed = BlockResult(1, error, len(script.split("\n")), 0.1)
    assert _build(f"{lead_in}\n\n{_sh(script)}", failed).blocks[0].status == status


@pytest.mark.parametrize(("lead_in", "has", "status"), [
    ("In `web`:", {"web": {"dev"}}, "couldn't-verify"),
    ("From `apps/web`, run:", {"apps/web": {"dev"}}, "couldn't-verify"),
    ("## Web app", {"web": {"dev"}}, "couldn't-verify"),
    ("In `web`:", {"web": {"start"}}, "fail"),  # it isn't there either
    ("In `web`:", {"api": {"dev"}}, "fail"), ("Then:", {"web": {"dev"}}, "fail"),
    ("In `package.json` is what this runs:", {"web": {"dev"}}, "fail"), ("In `web`:", {}, "fail")])
@pytest.mark.parametrize(("command", "error"), [
    ("npm run dev", 'npm error Missing script: "dev"'),
    ("uv sync --extra dev", "error: Extra `dev` is not defined in the `optional-dependencies` table for `x`"),
    ("uv sync --group dev", "error: Group `dev` is not defined in the project's `dependency-groups` table")])
def test_a_folder_of_the_repo_that_has_what_is_missing(lead_in, has, status, command, error) -> None:
    failed = BlockResult(1, error, 1, 0.1)
    assert _build(f"{lead_in}\n\n{_sh(command)}", failed, folders=has).blocks[0].status == status


def test_a_missing_script_is_clear_for_npms_own_tests_only() -> None:
    error = 'npm error Missing script: "test"'
    for command in ("npm test", "npm run lint"):
        assert _what(error, command) == "the project has no such script"
    assert _what(error, "pytest") is None and _what("npm error code 1", "npm test") is None


_GO_INSTALL = "go install github.com/me/demo/cmd/demo@latest"
_GO_SAYS = {
    "replace": ("go: downloading github.com/me/demo v1.2.0\n"
                "go: github.com/me/demo/cmd/demo@latest (in github.com/me/demo@v1.2.0):\n"
                "\tThe go.mod file for the module providing named packages contains one or\n"
                "\tmore replace directives. It must not contain directives that would cause\n"
                "\tit to be interpreted differently than if it were the main module."),
    "no such package": ("go: github.com/me/demo/cmd/demo@latest: module github.com/me/demo@latest found "
                        "(v1.2.0), but does not contain package github.com/me/demo/cmd/demo"),
    "another name": ("go: github.com/me/demo/cmd/demo@latest: version constraints conflict:\n"
                     "\tgithub.com/me/demo@v1.2.0: parsing go.mod:\n"
                     "\tmodule declares its path as: example.com/demo\n"
                     "\t        but was required as: github.com/me/demo")}


@pytest.mark.parametrize("what", _GO_SAYS)
def test_what_go_refuses_to_install_for_everybody(what) -> None:
    said = _GO_SAYS[what].replace("replace directives", "exclude directives") + "\nexit"
    for output in (_GO_SAYS[what], said):
        assert what in (_what(output, _GO_INSTALL) or "")
    assert _what(_GO_SAYS[what], "go build ./...") is None  # of something that the project needs
    assert _what(_GO_SAYS[what], "go install github.com/you/other@latest") is None
    assert _what(_GO_SAYS[what], f"{_GO_INSTALL} || make install") is None  # which may be what failed
    assert _what("go: " + "@" * 64_000, _GO_INSTALL) is None
    offline = "dial tcp: lookup proxy.golang.org: Temporary failure in name resolution\n" + _GO_SAYS[what]
    assert _what(offline, _GO_INSTALL) is None


@pytest.mark.parametrize(("origin", "path", "status"), [
    (None, "github.com/Me/demo", "fail"), ("you/other", "github.com/Me/demo", "fail"),
    ("me/demo", "github.com/Me/demo", "couldn't-verify"), ("me/x", "example.com/demo", "couldn't-verify")])
@pytest.mark.parametrize("what", _GO_SAYS)
def test_what_go_refuses_of_a_program_that_may_not_be_released(what, origin, path, status) -> None:
    failed = BlockResult(1, _GO_SAYS[what].replace("github.com/me/demo", path), 1, 0.1)
    command = _GO_INSTALL.replace("github.com/me/demo", path)
    b = _build(_sh(command), failed, copy=Copy(origin=origin)).blocks[0]
    assert b.status == status and ("not yet" in b.detail) is (status != "fail"), b.detail


def test_a_script_that_the_readme_has_its_reader_write() -> None:
    error, what = 'npm error Missing script: "odd"', "the project has no such script"
    for shown, blamed in (('{\n  "scripts": {\n    "odd": "node a.js"\n  }\n}', False),
                          ('"odd" : "x"', False), ('"scripts": {"even": "node a.js"}', True),
                          ("`odd`", True), ('{"odd": 3}', True)):
        assert _what(error, "npm run odd", readme=shown) == (what if blamed else None), shown


def test_a_subcommand_that_isnt_there() -> None:
    error = "usage: x [-h] cmd\nx: error: argument cmd: invalid choice: 'cuont' (choose from 'count')"
    assert _what(error, "x cuont a.txt") == "no such option or command"
    assert _what(error, "x $CMD a.txt") is None
    # What an option takes can depend on the machine.
    assert _what("x: error: argument --device: invalid choice: 'cuda'", "x --device cuda") is None


def test_an_install_that_names_a_test_tool_is_not_a_test() -> None:
    error = "ERROR: No matching distribution found for nope"
    for command in ("pip install nope pytest", "pip install -r tests/requirements.txt"):
        assert _what(error, command) == "package not found"
    assert _what(error, "pip install x && pytest") is None


def test_wrong_folder_after_its_own_clone() -> None:
    error = "ERROR: Could not open requirements file: [Errno 2] No such file or directory: 'requirements.txt'"
    clone = "git clone https://github.com/o/r.git"
    assert _what(error, above=clone) == "wrong folder after its own `git clone`"
    assert _what(error) is None  # unrot may be the one that stands in the wrong folder
    cd = "Cloning into 'r'...\n/tmp/unrot/block_1_a.sh: line 2: cd: old-name: No such file or directory"
    assert _what(cd, above=clone) == "wrong folder after its own `git clone`"


@pytest.mark.parametrize(("script", "found"), [
    ('demo "ask it something"', set()), ("docker run -p 80:80 demo", set()), ("export KEY=x", set()),
    ("hf login", set()), ("$ pip install x", {"packages"}), ("cd demo", {"folder"}),
    ("export PATH=~/x:$PATH", {"a setup script"}), ("make setup", {"a setup script"}),
    ("curl -fsSL https://x.io/install.sh | sh", {"a setup script"}),
    ("python3 -m venv .venv", {"virtual environment"}),
    ("source .venv/bin/activate", {"virtual environment"}),
    # The Python that is there, and apps that nothing else sees.
    ("snap install x", set()), ("flatpak install x", set()), ("gh skill install o/r", set()),
    ("claude plugin install x", set()),
    ("python3.10 -m pip install x", {"python version", "virtual environment"}),
    ("conda activate x", {"python version", "virtual environment", "packages"}),
    ("curl -fsSL https://x.io/get | sudo bash", {"package sources"}), ("sh get-demo.sh", {"package sources"}),
    ("./scripts/install-deps.sh", {"package sources"}), ("npm login", {"package sources"}),
    ("pip config set global.index-url https://x.io", {"package sources"}),
    ("sudo apt install ./demo-release_1_all.deb", {"package sources"}),
    ("export PIP_INDEX_URL=https://x.io", {"package sources"}),
    # Where it is to work, and not what it does.
    ("demo --env prod run deploy", set()), ("demo deploy --env=dev", set()),
    ("demo --env prod setup", {"a setup script"}), ("demo setup --env dev", {"a setup script"}),
    ("demo env create", {"a setup script"}), ("./env.sh --env dev", {"a setup script"}),
])
def test_effects(script, found) -> None:
    assert effects(script) >= found and (found or not effects(script))


@pytest.mark.parametrize(("text", "other"), [
    ("Python 3.9 or later, but less than 3.12, is needed", True), ("python >= 3.9, < 3.12.", True),
    ("Python version `3.8+ <=3.11`", True), ("Python 3.8-3.11 环境", True), ("Python 3.13 to 3.14", True),
    ("Python 3.11 or lower", True), ("Python 3.8+", False), ("Python 3.10, 3.11 or 3.12", False),
    ("Python `>=3.10,<3.13`", False), ("Python 3.10", False), ("conda create -n x python=3.10", False),
    ("| Python | 3.12 - 3.14 | 3.10 - 3.11 |", False), ("Python 3.13+ is not supported yet.", False),
    ("Not compatible with Python 3.13 or later", False),
    ("Python 3.8 and 3.9 are no longer supported.", False),
    ("We dropped support for Python 3.7 and below.", False),
    ("Python 3.11 is the minimum (x dropped 3.10)", False),
    ("X 2 requires Python 3.14. Older ones run on 3.12:", True), ("Needs `Python 3.13`", True),
    ("It doesn't require Python 3.14", False), ("No longer requires Python 3.14", False),
    ("Requires Python 3 (tested on 3.14)", False), ("The optional `jit` extra requires Python 3.14", False),
    ("requires Python 3.10", False), ("Built with Python 3.14", False),
    ("tox  # runs pytest on Python 3.10 and 3.11", False),
    ("Python 3.8 - 3.11 (not compatible with 3.12)", True), ("Python 3.8-3.11, 3.12 isn't supported", True),
    ("Windows is not supported and Python 3.8 to 3.11 is needed", True),
    ("Python 3.8 to 3.11 is needed and Windows is not supported", True),
    ("It doesn't work without Python 3.9 to 3.11", True), ("Python 3.7 and 3.8 are not supported", False),
    ("Run pytest first. Needs Python 3.9 - 3.11", True),
    ("Python 3.8+ works. Best with Python 3.8 - 3.11", False), ("", False),
    ("It can be installed in an existing Python 3.8 environment.", True),
    ("Run it in a Python 3.12 virtual environment", False), ("Create a Python 3.8 environment", False),
    ("It works in a Python 3.8 environment or on Python 3.9+", False),
    ("Benchmarks were run in a Python 3.10 environment.", False),
    ("It can be installed in an existing Python 3.10 environment or newer.", False),
    ("It can be installed in an existing Python 3.11 conda environment; Python 3.12\nis recommended.", False),
    ("Do not install it in a Python 3.8 environment.", False),
    ("* Install Python version 3.14 on your computer.", True), ("1. Install `Python 3.13` first", True),
    ("Install Python 3.11", False), ("To use the editor, install Python 3.14", False),
    ("- Install Python 3.14 or 3.12", False),
])
def test_wants_other_python(text, other) -> None:
    assert wants_other_python(text, 12) is other


def test_the_python_that_the_readme_names() -> None:
    md = "Needs Python 3.8 - 3.11.\n\n```sh\npip install old\n```\n"
    steps = prepare_all(parse(md), md)
    failed = {0: BlockResult(1, "ERROR: No matching distribution found for old", 1, 0.1)}
    b = report.build("README.md", steps, failed, markdown=md, python=12).blocks[0]
    assert (b.status, b.reason) == ("couldn't-verify", "another Python version")
    ignored = ("ERROR: Ignored the following versions that require a different python version: 1 Requires-"
               "Python <3.12\nERROR: Could not find a version that satisfies old (from versions: none)\n")
    later = {0: BlockResult(1, ignored + failed[0].output, 1, 0.1)}
    b = report.build("README.md", steps, later, markdown=md, python=12).blocks[0]
    assert (b.status, b.reason) == ("couldn't-verify", "another Python version")
    assert report.build("README.md", steps, failed, markdown=md, python=10).blocks[0].status == "fail"
    assert report.build("README.md", steps, failed, markdown=md).blocks[0].status == "fail"  # unknown image
    assert needs_python(["ModuleNotFoundError: No module named 'distutils.core'"])


def test_the_table_says_how_sure_it_is(capsys) -> None:
    md = "```sh\npip install old\n```\n"
    steps = prepare_all(parse(md), md)
    for output, shown in (("ERROR: No matching distribution found for old",
                           "exit 1 at line 2: package not found\n"),
                          ("boom", "exit 1 at line 2\n")):
        report.print_table(report.build("README.md", steps, {0: BlockResult(1, output, 1, 0.1)}, strict=True))
        out = capsys.readouterr().out
        assert shown in out and ("read the output to tell" in out) is (output == "boom")


INSTALLED = ("Traceback (most recent call last):\n"
             '  File "/opt/python/lib/python3.12/site-packages/demo/cli.py", line 3, in <module>\n'
             "    from other import gone\n")


@pytest.mark.parametrize(("command", "output", "sure"), [
    ("pip install old", "ERROR: No matching distribution found for old", True),
    ("npm install old", "npm error code E404", False),
    ("pip install old", "error: failed-wheel-build-for-install", False),
    ("demo --old", "demo: error: unrecognized arguments: --old", True),
    ("demo", f"{INSTALLED}ImportError: cannot import name 'gone' from 'other'", True),
    ("python x.py", f"{INSTALLED.replace('/opt/python/lib/python3.12/site-packages', '/home/ubuntu')}"
                    "ImportError: cannot import name 'gone' from 'other'", False),
])
def test_broken_or_only_probably(command: str, output: str, sure: bool, capsys) -> None:
    r = _one(f"```sh\n{command}\n```\n", output, 1, 1)
    [b] = r.blocks
    assert (b.status, b.evidence, b.sure, r.exit_code) == ("fail", "clear", sure, 1)
    assert (r.verdict, r.sure, report.to_json(r)["sure"]) == ("fail", sure, sure)
    assert report.to_json(r)["blocks"][0]["sure"] is sure
    report.print_table(r)
    out = capsys.readouterr().out
    assert ("README: broken\n" in out) is sure
    assert ("README: probably broken, please check\n" in out and "read the output to tell" in out) is not sure


def test_what_the_projects_own_program_knows_depends_on_its_version_only() -> None:
    output = ["demo: error: unrecognized arguments: --old"]
    kind = clear_error(output, "demo --old")
    assert kind is not None and unknown_option(output) and not unknown_option(["demo: error: boom"])
    for undone, may in (("git clone <url>\npip install -e .", False), ("make setup", False),
                        ("pip install demo[all]", False), ("conda create -n x python=3.13", True),
                        ("pip install -U demo", True), ("pip install 'demo>=2'", True)):
        assert may_come_from(kind, [undone], "demo --old", {"demo"}) is may, undone
    # Another program may get it from a plugin, and this one a command.
    assert may_come_from(kind, ["pip install demo[all]"], "demo --old", {"other"})
    assert may_come_from(kind, ["pip install -r x.txt"], "demo dump | python plot.py --old", {"demo"})
    command = clear_error(["Error: No such command 'gpt'."], "demo gpt hi")
    assert command is not None
    assert may_come_from(command, ["pip install -r plugins.txt"], "demo gpt hi", {"demo"})


@pytest.mark.parametrize("undone", [
    "pip install -r requirements.txt", "pip install --requirement=x.txt", "pip install -e .[dev]",
    "uv pip install -r x.txt", "pip install 'other[all]'"])
def test_an_install_that_doesnt_say_what_it_brings_may_have_brought_it(undone: str) -> None:
    for command, said in (("plot x", "bash: line 1: plot: command not found"),
                          ("plot x", "ModuleNotFoundError: No module named 'numpy'")):
        kind = clear_error([said], command) or TOOL
        assert may_come_from(kind, [undone], command, {"demo"}), said
        assert not may_come_from(kind, ["mkdir x"], command, {"demo"}), said


def test_what_a_server_on_this_machine_has_may_come_from_a_step_before() -> None:
    for command, output in (
            ("curl -fO http://localhost:8080/x.zip", "curl: (22) The requested URL returned error: 404"),
            ("pip install --index-url http://127.0.0.1:3141/simple demo-plug",
             "ERROR: No matching distribution found for demo-plug")):
        kind = clear_error([output], command)
        assert kind is not None and may_come_from(kind, ["demo assets"], command, {"demo"}), command
        assert not may_come_from(kind, [], command, {"demo"})
        away = re.sub(r"//[\w.]+(?::\d+)?", "//localhost.example.org", command)
        assert not may_come_from(kind, ["demo assets"], away, {"demo"}), away


@pytest.mark.parametrize(("tool", "text", "told"), [
    ("uv", "Make sure uv is installed.", True), ("conda", "Make sure that Conda is installed", True),
    ("conda", "Requires conda or mamba", True), ("conda", "Prerequisites: git, conda", True),
    ("uv", "**Requirements:** Python 3.12, `uv` 0.5+", True),
    ("uv", "Requires no uv", False), ("uv", "Requires a uv-like tool", False),
    ("uv", "Prerequisites: uv (optional)", False), ("uv", "Requires uv for the tests", False),
    ("uv", "## Contributing\n\nMake sure uv is installed.", False),
    ("uv", "```sh\n# Requires uv\n```", False),
    ("tmux", "**Prerequisites:** Python 3.11+ with [`uv`](https://x.org/uv/), tmux 3.3a or later, and Linux. "
             "Also `npx`.", True),
    ("ffmpeg", "- **Requirements (macOS)**: macOS 15\n- **Requirements (Linux)**: Ubuntu 24.04 or later, "
               "ffmpeg, Wayland; from version 0.11 (see [Docs](https://x.org/#linux))", True),
    ("jq", "Requirements: git (2.30 or newer), jq (>= 1.6), and curl", True),
    ("ffmpeg", "- **Requirements (Windows)**: Windows 11, ffmpeg\n- **Requirements (Linux)**: bash", False),
    ("jq", "Prerequisites: git 2.30, jq (for the tests)", False),
    ("jq", "Prerequisites: [git](https://x.org), no jq", False),
    ("jq", "Prerequisites: a shell. Then jq 1.6, or so, comes with it", False),
])
def test_a_tool_that_the_text_says_is_needed(tool: str, text: str, told: bool) -> None:
    assert left_to_reader(tool, f"# demo\n\n{text}\n") is told


def test_a_badge_tells_nothing_about_a_tool() -> None:
    badge = "![uv](https://img.shields.io/x.json)"
    for alone in badge, f"[{badge}](https://x.org/uv)", f"[![CI](https://x.org/a)](https://x.org) {badge}":
        assert not left_to_reader("uv", f"# demo\n\n{alone}\n"), alone
        assert left_to_reader("uv", f"# demo\n\n{alone}\n\nIt uses [uv](https://x.org/uv).\n"), alone
    assert left_to_reader("uv", "![Install uv](https://x.org/a.svg)")


def test_a_long_word_with_an_extra_takes_no_time() -> None:
    for text in "a" * 40000, "[a" * 20000, "a[" * 20000, "a[b" * 20000:
        with cpu_limit(2, text[:3]):
            pipx_extras(f"pipx install {text}")
            missing_extras([PIP_LACKS.format("gui")], f"pip install {text}")
            evidence.names_folder(f"in {text}", text, "", {"x"})
            evidence.expects_no_extra("gui", text, text, text)


def test_a_long_line_or_many_empty_ones_take_no_time() -> None:
    ran = ".venv/bin/pip install demo\n"
    for text in ("\n" * 20000, " " * 20000, "a && " * 5000):
        with cpu_limit(2, repr(text[:5])):
            evidence._wants_other_system(f"# demo\n\n{text}x\n")
            not_activated("demo", f"{ran}{text}x\n", ran)


@pytest.mark.parametrize(("text", "other"), [
    ("| Windows | Supported |\n| Linux | Not supported |", True),
    ("It needs a Mac. Linux isn't supported yet.", True),
    ("## Requirements\n\n- macOS on Apple Silicon. It has code for more, but Linux is not tested.", True),
    ("It is written on a Mac, and Linux is not tested.", False),  # it may work there
    ("Linux is not supported in the GUI.\n\nOn Ubuntu, use the command line.", False),
    ("| Windows | Not supported |\n| Linux | Supported |", False),
    ("## Requirements\n\n- macOS for the GUI. The rest works everywhere.", False)])
def test_a_project_that_is_not_for_linux(text: str, other: bool) -> None:
    assert evidence._wants_other_system(f"# demo\n\n{text}\n") is other


@pytest.mark.parametrize(("comment", "blamed"), [
    ("", True), ("  # music", True), ("  # currently uninstallable, see its README", False),
    ("  # doesn't install yet", False), ("  # still broken on PyPI", False),
    ("  # works, even if others can't", True)])
def test_a_command_that_the_readme_says_does_not_work(comment: str, blamed: bool) -> None:
    said = ["ERROR: No matching distribution found for demo-hume"]
    assert (clear_error(said, f"pip install demo-hume{comment}") is not None) == blamed


def test_a_tool_with_its_address_behind_it() -> None:
    assert left_to_reader("hatch", "Install Hatch: https://hatch.pypa.io/latest/")
    assert not left_to_reader("hatch", "Install it with Hatch. See https://example.org")


def test_the_minimum_python_in_a_sentence() -> None:
    for said in ("Minimum Python remains 3.14.", "The minimum supported Python version is 3.14"):
        assert wants_other_python(said, 12) and not wants_other_python(said, 14)
    assert not wants_other_python("Minimum Python 3.10", 12)


def test_an_import_that_stops_in_compiled_code() -> None:
    output = [*INSTALLED.splitlines()[:2], '  File "other/lib.pyx", line 42, in init other.lib',
              "ImportError: other requires NumPy 2.0 or newer, found 1.26.4"]
    assert clear_error(output, "demo") is not None


def test_too_many_arguments_and_a_template_that_nobody_filled_in() -> None:
    assert unknown_option(["error: /opt/bin/demo sub: too many arguments, expected 1 argument, got 3"])
    kind = clear_error(["fatal: could not read Username for 'https://github.com'"],
                       "pip install git+https://github.com/GIT_USER_ID/GIT_REPO_ID.git")
    assert kind is not None and "template" in kind.what and not kind.sure


def test_what_pip_cannot_read() -> None:
    url = ["ERROR: Could not install packages due to an OSError: Invalid URL '3.1.3': No scheme supplied. "
           "Perhaps you meant https://3.1.3?"]
    assert clear_error(url, "pip install demo@3.1.3") is not None
    bad = ["ERROR: Invalid requirement: 'demo=1.0': Expected semicolon"]
    assert clear_error(bad, "pip install demo=1.0") is not None
    for command in ("pip install demo==<version>", "pip install demo==x.y.z", "pip install demo==$VERSION"):
        assert clear_error(bad, command) is None, command


def test_a_badge_that_says_which_python() -> None:
    for badge, other in (("python-3.13-blue", True), ("python-3.13%20%7C%203.14-blue.svg", True),
                         ("Python-3.13%2B-3776AB?logo=python", True), ("python-3.10+-blue.svg", False),
                         ("python-3.8-blue", False), ("python-3.9%E2%80%933.14-blue", False),
                         ("python_version-3.10-purple", False), ("python-v3.7--v3.12-blue.svg", False)):
        md = f"![Python](https://img.shields.io/badge/{badge})"
        assert wants_other_python(md, 12) is other, badge


def test_a_value_an_address_and_a_crate_that_do_not_work() -> None:
    value = "demo: error: argument --mode: invalid choice: 'Fast' (choose from fast, slow)"
    for error, command, what in (
            (value, "demo --mode Fast", "the option takes no such value"),
            ("Error: Invalid value for '--mode': 'Fast' is not one of 'fast', 'slow'.", "demo --mode Fast",
             "the option takes no such value"),
            ("curl: (3) URL rejected: Malformed input to a URL function", "curl 'http://x.org/?q=a b'",
             "curl can't read the address"),
            ("curl: (3) URL rejected: Malformed input to a URL function", "curl x.org/i.sh | sh", None),
            ("curl: (3) URL rejected: Malformed input to a URL function", 'curl "$HOST/x"', None),
            ("error: there is nothing to install in `demo v0.3.0`, because it has no binaries",
             "cargo install demo", "the crate has no program to install"),
            ("error: there is nothing to install in `demo v0.3.0 (/home/x/demo)`, because it has no binaries",
             "cargo install --path .", None),
            (value.replace("(choose from fast, slow)", "(choose from 'fast:8b', 'slow')"), "demo --mode Fast",
             None)):
        kind = clear_error([error], command)
        assert (kind and kind.what) == what, error
        assert kind is None or not kind.sure


def test_an_installer_of_uv_brings_nothing_that_python_imports() -> None:
    crash = clear_error(["ModuleNotFoundError: No module named 'gone'"], "python x.py")
    option = clear_error(["error: unexpected argument '--only-group' found"], "uv sync --only-group x")
    assert crash is not None and option is not None
    for gets_it in ("curl -LsSf https://astral.sh/uv/install.sh | sh",
                    "wget -qO- https://astral.sh/uv/install.sh | sh",
                    "curl -sSL https://install.python-poetry.org | python3 -"):
        assert not may_come_from(crash, [gets_it]), gets_it
        assert may_come_from(TOOL, [gets_it]) and may_come_from(option, [gets_it])
        assert may_come_from(crash, [f"{gets_it}\nuv sync"])


def test_what_could_add_a_command_to_the_own_program() -> None:
    kind = clear_error(["Error: No such command 'remote'."], "demo remote --help")
    assert kind is not None
    for undone, may in (("demo review URL", False), ("demo config list", False), ("demo plugin add x", True),
                        ("uv sync", True), ("make", True),
                        ("pip install demo-remote", True)):
        assert may_come_from(kind, [undone], "demo remote --help", {"demo"}) is may, undone


PIP_LACKS = "WARNING: demo-x 1.0 does not provide the extra '{}'"
UV_LACKS = "warning: The package `demo-x{}` does not have an extra named `gui`"


@pytest.mark.parametrize(("script", "by_name"), [
    ("pip install demo-x[gui]", True), ("pip install 'Demo_x[cli, GUI]==1.0'", True),
    (r"pip install demo.x\[gui\]", True), ("uvx --from=demo-x[gui] demo", True),
    ("pip install 'demo-x[gui] @ git+https://x.org/demo'", False), ("pip install -e .[gui]", False),
    ('pip install "/home/me/other[cli,gui]"', False), ("pip install dist/*.whl[gui]", False),
    ('pip install -e "$PWD"[gui]', False), ("pip install git+https://x.org/demo#egg=demo-x[gui]", False),
])
def test_which_extra_is_missing(script: str, by_name: bool) -> None:
    line = PIP_LACKS.format("gui")
    assert missing_extras(["Collecting x", line], script) == [
        (line, MissingExtra("demo-x", "1.0", "gui", by_name))]
    assert bad_line([line], script) == line


def test_what_uv_says_of_a_missing_extra() -> None:
    release, folder = UV_LACKS.format("==1.0"), UV_LACKS.format(" @ file:///home/me/demo")
    assert missing_extras([release], "uv pip install demo-x[gui]") == [
        (release, MissingExtra("demo-x", "1.0", "gui", True))]
    assert missing_extras([folder], "uv pip install -e '.[gui]'") == [
        (folder, MissingExtra("demo-x", "", "gui", False))]
    # A dependency's, as it comes from an index.
    assert missing_extras([release], "uv pip install -e '.[gui]'") == []


def test_an_extra_that_only_unrots_own_project_lacks() -> None:
    error = "error: Extra `dev` is not defined in the `optional-dependencies` table for `{}`"
    assert _what(error.format("demo")) is not None
    assert _what(error.format("my-project")) is None


def test_an_extra_that_another_package_asks_for() -> None:
    line = PIP_LACKS.format("gui")
    assert bad_line([line], "pip install demo[gui]") is None
    for how in "Collecting", "Requirement already satisfied:":
        assert bad_line([f"{how} Demo_X[cli,gui]>=1 (from demo==2.0)", line], "pip install .[gui]") is None
    assert bad_line(["Collecting demo-x[gui] (from -r x.txt (line 1))", line], "pip install .[gui]") == line
    assert bad_line([line], "# or pip install demo-x[gui]\npip install x") is None


def test_only_one_of_several_extras_is_missing() -> None:
    said = [PIP_LACKS.format(extra) for extra in ("all", "dev-tools")]
    script = "pip install 'demo-x[all,cli,Dev_Tools]'"
    assert [lack.extra for _, lack in missing_extras(said, script)] == ["dev-tools"]
    assert bad_line(said[1:], script) == said[1]


def test_a_sample_of_an_extra() -> None:
    for sample, bad in (("extra", False), ("extra1", False), ("x", False), ("your-extra", False),
                        ("optionlist", False), ("all", True), ("provider", True)):
        line, script = PIP_LACKS.format(sample), f"pip install demo-x[{sample.upper()}]"
        assert missing_extras([line], script) == [] and (bad_line([line], script) == line) is bad, sample


def test_the_extras_that_pipx_is_to_bring() -> None:
    script = "pip install x[a]\npipx install -f 'demo[gui, cli]' && python3 -m pipx install .[dev]\npipx list"
    assert pipx_extras(script) == [("demo", "gui"), ("demo", "cli"), ("", "dev")]
    assert pipx_extras("pipx install demo[extra] x\npipx run demo[gui]") == []


def test_a_virtual_environment_that_the_text_asks_for() -> None:
    error = ["error: No virtual environment found; run `uv venv` to create an environment"]
    assert clear_error(error, "uv pip install x", readme="Install:") is not None
    assert clear_error(error, "uv pip install x", readme="1. Set up a Python virtual environment.") is None


def test_strict_is_as_sure_as_without_when_unrot_brought_the_tool() -> None:
    md = "You need [uv](https://docs.astral.sh/uv/).\n\n```sh\nuv pip install nope\n```\n"
    lacks = BlockResult(127, "bash: line 1: uv: command not found\n", 1, 0.1)
    fails = {0: BlockResult(1, "ERROR: No matching distribution found for nope\n", 1, 0.1)}
    steps = prepare_all(parse(md), md)
    for strict in (False, True):
        r = report.build("README.md", steps, fails, markdown=md, lacking={0: [lacks]}, strict=strict)
        assert (r.verdict, r.sure) == ("fail", True)


def test_a_named_virtualenv_python_is_not_another_version() -> None:
    assert effects("virtualenv venv --python=python3") == {"virtual environment"}
    assert effects("virtualenv venv --python=python3.8") >= {"python version"}


def test_the_published_package_is_for_users_under_any_heading() -> None:
    md = "## Development\n\n```sh\npip install demo\n```\n"
    steps = prepare_all(parse(md), md)
    failed = {0: BlockResult(1, "ERROR: No matching distribution found for old", 1, 0.1)}
    assert report.build("README.md", steps, failed, markdown=md, own={"demo"}).blocks[0].status == "fail"
    assert report.build("README.md", steps, failed, markdown=md, own={"x"}).blocks[0].status != "fail"


def test_contributor_steps_and_time_limits_are_never_clear() -> None:
    md = "## Contributing\n\n```sh\npip install old\n```\n"
    steps = prepare_all(parse(md), md)
    bad = BlockResult(1, "ERROR: No matching distribution found for old", 1, 0.1)
    assert report.build("README.md", steps, {0: bad}).blocks[0].evidence == "unclear"
    slow = BlockResult(None, "", None, 9, timed_out=True)
    assert report.build("README.md", steps, {0: slow}).blocks[0].evidence == "unclear"


@pytest.mark.parametrize("comment, status", [
    ("# Development checkout", "couldn't-verify"), ("# For contributors:", "couldn't-verify"),
    ("# dev setup", "couldn't-verify"), ("# Development server", "fail"), ("# Devices", "fail"),
    ("# Everything", "fail"),
])
def test_a_comment_that_says_a_step_is_for_contributors(comment: str, status: str) -> None:
    md = f"## Install\n\n```sh\npip install demo\n\n{comment}\nexport A=1\npip install old\n```\n"
    missing = BlockResult(1, "ERROR: No matching distribution found for old", 5, 0.1)
    steps = prepare_all(parse(md), md)
    assert report.build("README.md", steps, {0: missing}, markdown=md).blocks[0].status == status


def _one(md: str, output: str, code: int, line: int) -> report.RunReport:
    steps = prepare_all(parse(md), md)
    return report.build("README.md", steps, {0: BlockResult(code, output, line, 0.1)}, markdown=md)


def test_a_contributor_line_among_the_users_keeps_no_readme_from_passing() -> None:
    md = "## Install\n\n```sh\npip install demo\n\n# {}\npip install -r reqs.txt\n```\n\n```sh\ndemo\n```\n"
    error = "ERROR: Could not open requirements file: [Errno 2] No such file or directory: 'reqs.txt'\n"
    for comment, verdict in (("Development install", "pass"), ("More", "couldn't-verify"),
                             ("Dev dependencies (required)", "couldn't-verify"),
                             ("Developer preview", "couldn't-verify"),
                             ("Dev\npip install -r reqs.txt\n\ndemo serve\n#", "couldn't-verify")):
        text = md.format(comment)
        steps = prepare_all(parse(text), text)
        results = {0: BlockResult(1, error, 4, 0.1), 1: BlockResult(0, "", None, 0.1)}
        assert report.build("README.md", steps, results, markdown=text).verdict == verdict


@pytest.mark.parametrize(("command", "lacks", "platform", "clear"), [
    ("conda install -c conda-forge --override-channels x", "x", "linux-64", True),
    ("conda install conda-forge::x", "conda-forge::x", "linux-64", True),
    ("conda install conda-forge::y x", "x", "linux-64", False),
    ("conda install conda-forge::y x", "conda-forge::y\n  - x", "linux-64", False),
    ("conda install -c conda-forge x", "x", "linux-64", False),
    ("conda install x  # not with --override-channels", "x", "linux-64", False),
    ("conda create -n y --override-channels z && conda install x", "x", "linux-64", False),
    ("conda activate y && conda install --override-channels x", "x", "linux-64", True),
    ("conda install x", "x", "linux-64", False), ("conda env create -f x.yml", "x", "linux-64", False),
    ("conda install conda-forge::x", "conda-forge::x", "linux-aarch64", False)])
def test_a_package_that_conda_does_not_find(command: str, lacks: str, platform: str, clear: bool) -> None:
    output = [f"Platform: {platform}", "Solving environment: ...working... failed", "",
              "PackagesNotFoundInChannelsError: The following packages are not available from current "
              "channels:", "", *f"  - {lacks}".split("\n"), "", "Current channels:", "",
              "  - https://conda.anaconda.org/conda-forge", ""]
    kind = clear_error(output, command)
    assert (kind is not None and kind.what == "package not found") is clear


@pytest.mark.parametrize(("command", "error", "clear"), [
    ("conda create \u2013name x python", "InvalidMatchSpec: Invalid spec '\u2013name': Invalid spec", True),
    ("demo run \u2014type a", "Error: Invalid value for 'FILE': Path '\u2014type' does not exist.", True),
    ("demo run \u2014type a", "Error: Invalid value for 'FILE': Path 'a' does not exist.", False),
    ("demo run a \u2013 b", "Error: Path '\u2013' does not exist.", False),
    ("curl \u2013fsSL https://x.dev/a", "curl: (6) Could not resolve host: \u2013fsSL", True),
    ("curl \u2013fsSL https://x.dev/a", "\u2013fsSL: x\ncurl: (6) Could not resolve host: x.dev", False),
    ('demo ask "why \u2014explain it"', "why \u2014explain it\nConnectionError: api.x.dev", False),
    ("demo run a.txt # \u2013verbose tells more", "Error: a.txt: \u2013verbose tells more", False),
    ("demo <<EOF\n\u2013verbose tells more\nEOF", "Error: \u2013verbose tells more", False)])
def test_a_long_dash_instead_of_two_short_ones(command: str, error: str, clear: bool) -> None:
    kind = clear_error([error], command)
    assert (kind is not None and "dash" in kind.what) is clear


@pytest.mark.parametrize(("made", "status", "reason"), [
    ("", "couldn't-verify", "needs your conda environment"),
    ("conda env create -f environment.yml", "couldn't-verify", "unclear error"),
    ("mamba create -n other", "couldn't-verify", "unclear error"),
    ("conda env update -f environment.yml", "couldn't-verify", "unclear error"),
    ("conda-lock install -n other", "couldn't-verify", "unclear error")])
def test_a_conda_environment_that_is_not_there(made: str, status: str, reason: str) -> None:
    error = "\nEnvironmentNameNotFound: Could not find conda environment: x\n" \
            "You can list all discoverable environments with `conda info --envs`.\n\n"
    md = f"```sh\n{made or 'true'}\nconda activate x\n```\n"
    [b] = _one(md, error, 1, 2).blocks
    assert (b.status, b.reason) == (status, reason)
    [b] = _one(md, error.replace(": x", ": myenv"), 1, 2).blocks
    assert b.reason == "needs your conda environment"
    if made:  # shown too late
        [b, _] = _one(f"```sh\nconda activate x\n```\n\n```sh\n{made}\n```\n", error, 1, 1).blocks
        assert (b.status, b.reason) == (status, reason)


def test_a_build_that_could_not_download() -> None:
    error = "Exception: Failed to download any of the following: ['http://x.io/a-1.tar.gz'].\n" \
            "ERROR: Failed to build installable wheels for some pyproject.toml based projects (demo)"
    assert _what(error, "pip install demo") is None
    assert _what(error.partition("\n")[2], "pip install demo") is not None


def test_a_whole_package_system_that_the_reader_may_have() -> None:
    md = "```sh\nconda activate x\n```\n"
    error = "/tmp/unrot/block_1.sh: line 1: conda: command not found\n"
    [b] = _one(f"{md}\nOr `pip install x`.\n", error, 127, 1).blocks
    assert (b.status, b.reason, b.missing_tool) == ("couldn't-verify", "another product", "conda")
    assert _one(md, error, 127, 1).blocks[0].reason == "unclear error"


def test_a_build_whose_needs_the_readme_names_too_late() -> None:
    md = "```sh\npip install demo\n```\n\n"
    error = "error: failed-wheel-build-for-install\n"
    assert _one(md, error, 1, 1).verdict == "fail"
    assert _one(md + "```sh\nsudo apt install jq\n```\n", error, 1, 1).verdict == "fail"
    chain = md + "```sh\nsudo apt-get update && sudo apt-get install -y cmake\n```\n"
    assert _one(chain, error, 1, 1).verdict == "couldn't-verify"
    late = _one(md + "```sh\nsudo apt-get install -y cmake libdemo-dev\n```\n", error, 1, 1)
    assert late.blocks[0].status == "couldn't-verify"


def test_a_program_that_asks_for_a_package_the_readme_never_names() -> None:
    click = ["ImportError: `click` is required for the CLI. Please install it with `pip install click`."]
    extra = ["ImportError: MCP support requires the 'mcp' package. Install it with: pip install foo[mcp]"]
    assert clear_error(click, "python -m foo --help", readme="pip install foo") is not None
    assert clear_error(click, "python -m foo --help", readme="The command line needs click.") is None
    assert clear_error(extra, "foo-mcp", readme="pip install foo") is not None
    assert clear_error(extra, "foo-mcp", readme="`pip install foo[mcp]` for the server") is None
    left_out = ["ImportError: The Bar module requires that the Python 'greenlet' library is installed. X"]
    assert clear_error(left_out, "foo new", readme="pip install foo") is not None
    assert clear_error(left_out, "foo new", readme="pip install foo greenlet") is None


def test_a_tool_that_the_readme_leaves_to_the_reader() -> None:
    assert left_to_reader("poetry", "Prerequisites:\n* [Poetry 1.2.1+](https://python-poetry.org)\n")
    assert left_to_reader("conda", "Install [Miniconda](https://x.org).")
    assert left_to_reader("conda", "You need [micromamba](https://x.org) and conda.")
    assert not left_to_reader("conda", "You need [uv](https://x.org), not conda.")
    assert left_to_reader("cargo", "Install [Rust](https://x.org).")
    assert left_to_reader("conda", "```sh\npip install x\n```\n### conda\n```sh\nconda install x-all\n```\n")
    assert not left_to_reader("conda", "```sh\nconda env create -f x.yml\n```\n")
    assert not left_to_reader("poetry", "Run `poetry install`. [Docs](https://x.org/poetry)\n")
    assert left_to_reader("cmake", "You need CMake 3.22 or newer and a C++17 compiler.")
    assert left_to_reader("pipx", "If you used PipX to install Poetry:\n\n```sh\npipx inject poetry x\n```\n")
    assert left_to_reader("uv", "This project requires **uv**.")
    assert not left_to_reader("uv", "You need Python 3.10.\n\n```sh\n# you need uv\nuv sync\n```\n")
    assert not left_to_reader("uv", "If you need speed, uv is faster. You need to run `uv sync`.")


def test_an_unclear_failure_counts_only_if_strict() -> None:
    md = "```sh\ndemo\n```\n\n```sh\ndemo docs\n```\n\n```sh\nls\n```\n\n```sh\npip install gone\n```\n"
    steps = prepare_all(parse(md), md)
    results = {0: BlockResult(2, "boom", 1, 0.1), 1: BlockResult(2, "boom", 1, 0.1),
               2: BlockResult(0, "", None, 0.1),
               3: BlockResult(1, "ERROR: No matching distribution found for gone", 1, 0.1)}
    r = report.build("README.md", steps[:3], results, markdown=md)
    first, second, third = r.blocks
    assert (first.status, first.reason, first.evidence) == ("couldn't-verify", "unclear error", "unclear")
    assert first.detail == "unclear error (exit 2 at line 2)"
    assert (second.reason, third.status) == ("may depend on an earlier step", "pass")
    assert (r.verdict, r.exit_code) == ("couldn't-verify", 0)
    # The run goes on, so a clear failure after it still counts.
    r = report.build("README.md", steps, results, markdown=md)
    assert (r.verdict, r.blocks[3].evidence_reason) == ("fail", "package not found")
    r = report.build("README.md", steps, {0: results[0]}, markdown=md, strict=True)
    assert [b.status for b in r.blocks] == ["fail", *["not reached"] * 3]


def _build(md: str, *results: BlockResult, **kw) -> report.RunReport:
    steps = prepare_all(parse(md), md)
    return report.build("README.md", steps, dict(enumerate(results)), markdown=md, **kw)


def _sh(*scripts: str) -> str:
    return "".join(f"```sh\n{script}\n```\n\n" for script in scripts)


OK = BlockResult(0, "", None, 0.1)
NOT_FOUND = BlockResult(1, "ERROR: No matching distribution found for old", 1, 0.1)


@pytest.mark.parametrize("install", ["pip install -r requirements.txt", 'pip install -e ".[dev]"', "uv sync"])
def test_a_tool_that_a_failed_install_may_bring(install) -> None:
    missing = BlockResult(127, "/tmp/unrot/block_1_x.sh: line 1: pre-commit: command not found", 1, 0.1)
    b = _build(_sh(install, "pre-commit install"), BlockResult(1, "boom", 1, 0.1), missing).blocks[1]
    assert (b.status, b.reason) == ("couldn't-verify", "may depend on an earlier step")
    named = _build(_sh("npm install x", "pre-commit install"), OK, missing).blocks[1]
    assert (named.status, named.reason) == ("couldn't-verify", "unclear error")


@pytest.mark.parametrize("chain", ["cd backend && echo ok", "cd backend && \\\n  echo ok"])
def test_all_of_a_failed_chain_is_undone(chain) -> None:
    extra = BlockResult(2, "error: Extra `dev` is not defined in the project's `x` table", 1, 0.1)
    r = _build(_sh(chain, "uv sync --extra dev"), BlockResult(1, "odd", None, 0.1), extra)
    assert r.blocks[1].reason == "may depend on an earlier step"


def test_a_block_that_only_printed_something_else_left_nothing_undone() -> None:
    md = _sh("conda create -n x python=3.9", "pip install old")
    steps = prepare_all(parse(md), md)
    r = report.build("README.md", steps, {0: OK, 1: NOT_FOUND}, markdown=md,
                     mismatches={0: Mismatch(2, "two", ("one",))})
    assert [b.status for b in r.blocks] == ["couldn't-verify", "fail"]


@pytest.mark.parametrize(("setting", "command", "clear"), [
    ("@acme:registry=https://npm.pkg.github.com", "npm install @acme/ui", False),
    ("registry=https://npm.acme.dev/", "npm install acme-ui", False),
    ("[global]\nextra-index-url = https://pypi.acme.dev/simple", "pip install acme-ui", False),
    ("@acme:registry=https://npm.pkg.github.com", "npm install @acne/ui", True),
    ("registry=https://registry.npmjs.org/", "npm install acme-ui", True),
    ("index-url = https://pypi.tuna.tsinghua.edu.cn/simple", "pip install acme-ui", True),
    ("registry=https://npm.acme.dev/", "pip install acme-ui", True),
    ("extra-index-url = https://download.pytorch.org/whl/cu121", "pip install acme-ui", True),
    ("extra-index-url = https://download.pytorch.org/whl/cu121", "pip install torch==2.1.0+cu121", False),
    ("index-url = https://pypi.acme.dev/simple", "npm install acme-ui", True),
])
def test_a_package_from_an_index_that_only_a_setting_names(setting, command, clear) -> None:
    error = ["npm error code E404", f"npm error 404  '{command.split()[-1]}@*' is not in this registry."] if (
        "npm" in command) else [f"ERROR: No matching distribution found for {command.split()[-1]}"]
    readme = f"Add this:\n\n```ini\n{setting}\n```\n"
    assert (clear_error(error, command, readme=readme) is not None) is clear
    assert clear_error(error, command, readme=readme, ran=setting) is not None  # and it isn't there


def test_an_option_of_the_pip_that_the_readme_asks_for() -> None:
    error = ["Usage: pip install [options] ...", "", "no such option: --group"]
    for said in ("You need pip 25.1 or newer.", "- Python 3.10+, `pip` >= 25.1", "Needs pip (25.1+)"):
        assert clear_error(error, "pip install --group cli", readme=said) is None, said
    for said in ("You need Python 3.10.", "Install it with pip:", "pip install demo==2.10"):
        assert clear_error(error, "pip install --group cli", readme=said) is not None, said
    # This machine's pip has all that an older one has, and no pip has these.
    assert clear_error(error, "pip install --group cli", readme="Needs pip 21.3+.") is not None
    typo = ['ERROR: unknown command "isntall" - maybe you meant "install"']
    assert clear_error(typo, "pip isntall demo", readme="Needs pip 25.1+.") is not None
    other = ["Error: No such option '--group'."]
    assert clear_error(other, "demo --group cli", readme="Needs pip 25.1.") is not None


def test_another_python_doesnt_excuse_npm_or_apt() -> None:
    md = "Needs Python 3.8 - 3.11.\n\n" + _sh("npm install x")
    assert _build(md, BlockResult(1, "npm error code E404", 1, 0.1), python=12).blocks[0].status == "fail"


CRASH = "Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n    import y\n"


@pytest.mark.parametrize(("script", "output", "line"), [
    ("pip install 'x[gui]'", "WARNING: x 4.5.0 does not provide the extra 'gui'\nDone",
     "WARNING: x 4.5.0 does not provide the extra 'gui'"),
    ("uv pip install 'x[gui]'", "warning: The package `x==1` does not have an extra named `gui`",
     "warning: The package `x==1` does not have an extra named `gui`"),
    # A dependency's mistake, not the README's.
    ("uv pip install x", "warning: The package `y==1` does not have an extra named `gui`", None),
    ("eval $(x --alias)", CRASH + "KeyError: 'NAME'", "KeyError: 'NAME'"),
    ("x", CRASH + "KeyError: 'NAME'\nTrying another way ... done", None),
    ("x", "KeyError: 'NAME'", None),
    # An exception's message can have more lines, as pydantic's does.
    ("x", CRASH + "demo.ValidationError: 1 validation error for M\na\n  Input should be a valid integer",
     "demo.ValidationError: 1 validation error for M"),
    ("x", CRASH + "KeyError: 'NAME'\n\nDone:\n  a.txt", None),
    ("x", CRASH + "KeyError: 'NAME'\nDone:\n  a.txt\nall well", None),
    ("x", CRASH + "KeyError: 'NAME'\nGoes on without it\n  a.txt", None),
    # It may stand below an indented text that is no traceback.
    ("x", "Results:\n  a: 1\nKeyError: 3 of them", None),
    ("cat in.txt | wc", "cat: in.txt: No such file or directory\n0",
     "cat: in.txt: No such file or directory"),
    ("./go.sh", "cat: /etc/x: No such file or directory\nok", None),
    ("find lib -type f | wc", "find: \u2018lib\u2019: No such file or directory",
     "find: \u2018lib\u2019: No such file or directory"),
    ("sort in.txt | uniq", "sort: cannot read: in.txt: No such file or directory",
     "sort: cannot read: in.txt: No such file or directory"),
    ("head -3 in.txt | wc", "head: cannot open 'in.txt' for reading: No such file or directory\n0",
     "head: cannot open 'in.txt' for reading: No such file or directory"),
    ("git clone https://x.org/r && ls r\nls", "Cloning into 'r'...\nfatal: could not read Username",
     "fatal: could not read Username"),
    ("git describe || true", "fatal: No names found", None),
    ("nox -s docs", "nox > Session docs skipped: Python interpreter 3.11 not found.",
     "nox > Session docs skipped: Python interpreter 3.11 not found."),
    ("curl x.org/a", "<html>\n<title>500 Internal Server Error</title>",
     "<title>500 Internal Server Error</title>"),
    ("curl https://x.org/a", "404: Not Found", "404: Not Found"),
    ("curl localhost:3000/a", "<body>\n<pre>Cannot GET /a</pre>\n</body>", "<pre>Cannot GET /a</pre>"),
    ("curl -s localhost:8000/a", '{"detail":"Not Found"}', '{"detail":"Not Found"}'),
    ("curl localhost:8080/a", "404 page not found", "404 page not found"),
    ("curl localhost:8000/a", '{"detail":"Item not found"}', None),
    ("curl localhost:8000/a", '{"detail":[],"note":"404 page not found"}', None),
    ("demo routes", "404 page not found", None),
    ("x docs", "<title>404 page</title>", None),
    ("x", "ERROR: pip's dependency resolver does not currently take into account ...", None),
    ("pnpm --filter @x/web dev", 'No projects matched the filters in "/home/ubuntu/x"',
     'No projects matched the filters in "/home/ubuntu/x"'),
    ("pnpm run -F web build\nls", 'No projects matched the filters in "/home/ubuntu/x"\na',
     'No projects matched the filters in "/home/ubuntu/x"'),
    # Nothing changed since, or the project's own script asks.
    ("pnpm --filter '...[origin/main]' test", 'No projects matched the filters in "/home/ubuntu/x"', None),
    ("pnpm build", 'No projects matched the filters in "/home/ubuntu/x"', None),
])
def test_an_error_in_spite_of_exit_code_0(script, output, line) -> None:
    assert bad_line(output.split("\n"), script) == line


LOST = "curl: (6) Could not resolve host: "
REFUSED = "curl: (7) Failed to connect to {} port 80 after 0 ms: x"
WGET = "--2026-01-02 03:04:05--  https://x.dev/i.sh\nHTTP request sent, awaiting response... "
MOVED = (WGET + "302 Found\nLocation: https://y.dev/i.sh [following]\n"
         "--2026-01-02 03:04:06--  https://y.dev/i.sh\nHTTP request sent, awaiting response... ")
WGET_404 = "2026-01-02 03:04:06 ERROR 404: Not Found."


@pytest.mark.parametrize(("script", "output", "dead"), [
    ("curl -fsSL https://x.dev/i.sh | sh\nexport A=b", LOST + "x.dev", True),
    # Without `-s`, its error comes right behind its progress meter.
    ("curl -L https://x.dev/i.sh | sh\nexport A=b", "  % Total    % Received % Xferd  Average Speed\n"
     "  0     0    0     0    0     0      0      0 --:--:-- --:--:-- --:--:--     0\r  0     0    0     0"
     f"    0     0      0      0 --:--:--  0:00:01 --:--:--     0{LOST}x.dev", True),
    ("curl -fsSL x.dev/i.sh | sh\nexport A=b", REFUSED.format("x.dev"), True),
    ("wget -qO- https://x.dev/i.sh | sh\nexport A=b",
     "wget: unable to resolve host address \u2018x.dev\u2019", True),
    ("wget -O- https://x.dev/i.sh | sh\nexport A=b", f"{WGET}404 Not Found\n{WGET_404}", True),
    ("wget -O- https://x.dev/i.sh | sh\nexport A=b", f"{MOVED}404 Not Found\n{WGET_404}", True),
    # An address that the installer tries.
    ("curl -fsSL https://x.dev/i.sh | sh\nexport A=b", LOST + "mirror.y.dev\nTrying another one", False),
    ("curl -fsSL https://x.dev/i.sh | sh\nexport A=b", LOST + "eu.x.dev\nTrying another one", False),
    ("wget -O- https://x.dev/i.sh | sh\nexport A=b",
     f"{WGET}200 OK\n--2026-01-02 03:04:07--  https://x.dev/more\n{WGET_404}", False),
    # Another program's words.
    ("make test\nls", WGET_404, False),
    ("wget -O- https://x.dev/i.sh | sh\nls", "[app] ERROR 500: tried", False),
    # A server that isn't up yet.
    ("curl http://localhost:80 | jq\nls", REFUSED.format("localhost"), False),
    ("curl http://127.0.0.1:80 | jq\nls", REFUSED.format("127.0.0.1"), False),
    # Something that tries again, or goes on without it.
    ("curl --retry 5 https://x.dev/i.sh | sh\nls", LOST + "x.dev", False),
    ("for i in 1 2 3; do curl https://x.dev/up && break; sleep 1; done\nls", LOST + "x.dev", False),
    ("until curl https://x.dev/up; do sleep 1; done\nls", LOST + "x.dev", False),
    ("curl https://x.dev/i.sh | sh || pip install x\nls", LOST + "x.dev", False),
    ("curl https://x.dev/stream | head -1\nls", "curl: (23) Failure writing output to destination", False),
])
def test_a_dead_link_in_a_block_that_goes_on(script: str, output: str, dead: bool) -> None:
    b = _build(_sh(script), BlockResult(0, f"{output}\n", None, 0.1)).blocks[0]
    assert (b.status, b.reason) == (("couldn't-verify", "printed an error") if dead else ("pass", None))


@pytest.mark.parametrize("strict", [False, True])
def test_a_block_that_prints_an_error_isnt_a_pass(strict, capsys) -> None:
    bad = BlockResult(0, "cat: a: No such file or directory\n", None, 0.1)
    r = _build(_sh("cat a | wc", "true"), bad, OK, strict=strict)
    b = r.blocks[0]
    assert (r.verdict, r.exit_code, b.status, b.reason) == (
        "couldn't-verify", 0, "couldn't-verify", "printed an error")
    assert r.blocks[1].status == "pass" and r.blocks[1].bad_line is None
    assert report.to_json(r)["blocks"][0]["bad_line"] == "cat: a: No such file or directory"
    report.print_table(r)
    assert "printed an error: cat: a: No such file or directory" in capsys.readouterr().out
    failed = _build(_sh("cat a | wc"), BlockResult(1, bad.output, 1, 0.1))
    assert failed.blocks[0].bad_line is None


def test_an_error_that_the_block_expects_is_a_pass() -> None:
    assert _build(_sh("cat a || touch a"), BlockResult(0, "cat: a: No such file or directory\n", None, 0.1)
                  ).verdict == "pass"
    crash = BlockResult(0, CRASH + "KeyError: 'NAME'", None, 0.1)
    assert _build(_sh("x --check || true\ny"), crash).verdict == "pass"
    assert _build(_sh("eval $(x --alias)"), crash).verdict == "couldn't-verify"


@pytest.mark.parametrize(("command", "output", "reason"), [
    ("demo run", "Error: API key not found. Run 'demo setup'.", "secret"),
    ("demo check ./site", "[ERROR] File ./site not found.", "needs your file"),
    ("demo-build talkDict", "ERROR    build.py: File talkDict not found.", "needs your file"),
    ("demo show -f talk.xpm", "Error -> No talk.xpm detected ! check it !", "needs your file"),
    ("demo show -f talk", "Error -> No talk detected ! check it !", "printed an error"),
    ("demo list plugins", "ERROR: No plugins found", "printed an error"),
    ("demo recipe hello", "Error: Not found: hello", "printed an error"),
    ("demo run examples/a.yaml", "Error: File examples/a.yaml not found.", "printed an error"),
    ("demo show -f test.xpm", "Error -> No test.xpm detected ! check it !", "needs your file"),
    ("demo init --template basic", "Error: template folder basic not found", "printed an error"),
    # What a file says is not what went wrong, but what a program says is.
    ("grep -i error x.log", "Error: disk full", None), ("cat x.log | tail -n 1", "Error: disk full", None),
    ("demo run 2>&1 | tail -n 1", "Error: disk full", "printed an error"),
    ("cat x.log | demo run", "Error: disk full", "printed an error"),
    # The project's tests have files that are wrong on purpose.
    ("find . -name '*.md' -exec demo {} \\;", "Error: ./tests/a/b.md: not valid", None),
    ("find . -name '*.md' -exec demo {} \\;", "Error: ./tests/a/b.md: not valid\nError: ./c.md: not valid",
     "printed an error"),
    ("demo tests/a.md", "Error: tests/a.md: not valid", "printed an error"),
    ("demo .", "Error: ./tests/x.yml not found", "printed an error"),
    ("demo show talk", "Error: talk went wrong", "printed an error"),
    ("demo run", "Reading ...\n2026-01-02 03:04:05,678 - ERROR - Input path not found: ./out",
     "printed an error"),
    ("demo run", "ERROR    demo.py: nothing to do", "printed an error"),
    ("demo run", "\u274c Error: x is not installed.", "printed an error"),
    ("demo run", "Error: 0.02", None), ("demo run", "Errors: 3 files", None),
    ("demo run", "Error: none", None),
    ("demo run", "Error: x failed\nTrying another way\ndone", None), ("demo run", "Error analysis: ok", None),
    ("demo run", "ERROR [demo] argument -a is required.", "printed an error"),
    ("ls src", "app.py\nerror.py", None), ("tree src", "src\n\u2514\u2500\u2500 error.py", None),
    ("demo run", "Error-free build complete", None), ("demo run", "Error(s): 0", None),
    ("demo run", "Error: No errors found.", None), ("cat a.yml", "error: true", None),
    ("demo run", "error     low", None),
    ("demo run || true", "Error: x is not installed.", None),
    ("curl localhost:80/a", '{"error": "no such thing"}', None),
])
def test_an_error_at_the_end_isnt_a_pass(command: str, output: str, reason: str | None) -> None:
    b = _build(_sh(command), BlockResult(0, f"{output}\n", None, 0.1)).blocks[0]
    assert (b.status, b.reason) == (("pass", None) if reason is None else ("couldn't-verify", reason))
    assert b.bad_line == (output.split("\n")[-1] if reason else None)


@pytest.mark.parametrize(("says", "error", "reason"), [
    ("Set `smtp_host` first.", "Could not connect to SMTP server at :0.", "another product"),
    ("Set `DEMO_MAIL_SERVER` first.", "IMAP: connection refused", "another product"),
    ("It sends mail with SMTP.", "Could not connect to SMTP server at :0.", "printed an error"),
    ("Set `smtp_host` first.", "Could not connect to demo at :0.", "printed an error"),
    ("Set `smtp_host` first.", "SMTP: no sender", "printed an error"),
])
def test_a_mail_server_that_the_readme_has_as_a_setting(says: str, error: str, reason: str) -> None:
    b = _build(f"{says}\n\n{_sh('demo')}", BlockResult(0, f"CRITICAL: {error}\n", None, 0.1)).blocks[0]
    assert (b.status, b.reason) == ("couldn't-verify", reason)


def test_a_file_that_an_earlier_step_was_to_make_is_not_the_readers() -> None:
    r = _build(_sh("demo init talkDict", "demo-build talkDict"), OK,
               BlockResult(0, "Error: File talkDict not found.\n", None, 0.1))
    assert r.blocks[1].reason == "printed an error"
    gone = BlockResult(0, "Error: File talkDict not found.\n", None, 0.1)
    r = _build("This creates `talkDict`:\n\n" + _sh("demo-build talkDict"), gone)
    assert r.blocks[0].reason == "printed an error"


def test_a_file_that_two_steps_read_is_the_readers_in_both() -> None:
    gone = BlockResult(0, "Error: talk.csv not found.\n", None, 0.1)
    r = _build(_sh("demo-build -f talk.csv", "demo-show -f talk.csv"), gone, gone)
    assert [b.reason for b in r.blocks] == ["needs your file"] * 2


@pytest.mark.parametrize(("md", "status"), [
    ("```console\n$ demo check a\nError: a is empty\n```\n", "pass"),
    ("```sh\ndemo check a\n```\n\nIt prints `Error: a is empty`.\n", "pass"),
    ("```sh\ndemo check a\n```\n\nIt ends with an error, as it should:\n\n"
     "```\nstart\nError: a is empty\n```\n", "pass"),
    ("```sh\ndemo check a\n```\n\n```sh\ndemo b\n```\n\nIt prints `Error: a is empty`.\n",
     "couldn't-verify"),
])
def test_an_error_that_the_readme_shows_is_a_pass(md: str, status: str) -> None:
    assert _build(md, BlockResult(0, "Error: a is empty\n", None, 0.1), OK).blocks[0].status == status


@pytest.mark.parametrize("printed", ["cat: a: No such file or directory", "Error: x went wrong"])
def test_a_printed_error_excuses_no_later_failure(printed: str) -> None:
    r = _build(_sh("cat a | wc", "pip install nope"), BlockResult(0, f"{printed}\n", None, 0.1),
               BlockResult(1, "ERROR: No matching distribution found for nope", 1, 0.1))
    assert [(b.status, b.reason) for b in r.blocks] == [
        ("couldn't-verify", "printed an error"), ("fail", "exit code")]
    r = _build(_sh("cat a | wc", "demo x"), BlockResult(0, f"{printed}\n", None, 0.1),
               BlockResult(1, "boom", 1, 0.1))
    assert "may depend" not in r.blocks[1].detail


@pytest.mark.parametrize(("above", "below", "error", "reason"), [
    ("", "uv sync", "ModuleNotFoundError: No module named 'dotenv'", "installed further down"),
    ("", "pip install -r requirements.txt", "ModuleNotFoundError: No module named 'dotenv'",
     "installed further down"),
    ("", "pip install other", "ModuleNotFoundError: No module named 'dotenv'", "exit code"),
    ("```sh\npip install .\n```", "uv sync", "ModuleNotFoundError: No module named 'dotenv'", "exit code"),
    # unrot doesn't run a command in a sentence, but its reader does.
    ("Run `pip install .`.", "uv sync", "ModuleNotFoundError: No module named 'dotenv'", "unclear error"),
    ("Run `pip install demo`.", "uv sync", "ModuleNotFoundError: No module named 'dotenv'", "exit code"),
    # It is there, but in a version that doesn't fit.
    ("", "uv sync", "ImportError: cannot import name 'x' from 'y'", "exit code"),
])
def test_usage_shown_above_the_setup_of_the_repo(above: str, below: str, error: str, reason: str) -> None:
    md = f"# Demo\n\n{above}\n\n```sh\npython main.py\n```\n\n```sh\n{below}\n```\n"
    steps = prepare_all(parse(md), md)
    at = next(i for i, s in enumerate(steps) if "main.py" in s.block.text)
    trace = f"Traceback (most recent call last):\n  File \"main.py\", line 1\n{error}\n"
    failed = BlockResult(1, trace, 1, 0.1)
    results = {s.block.index: OK for s in steps[:at] if s.script} | {steps[at].block.index: failed}
    r = report.build("README.md", steps, results, markdown=md, own={"demo"})
    assert r.blocks[at].reason == reason


@pytest.mark.parametrize(("line", "above", "expected"), [
    ("pipx install demo", "Install this via pip or pipx (or your favourite package manager):", True),
    ("uv add demo  # or: pip install demo", "", True),
    ("uv pip install demo", "Install it with `uv pip`:", False),
    ("poetry add demo  # or: uv pip install demo", "", False),
    ("poetry add demo  # not pip", "Pip won't do. Use uv or poetry:", False),
])
def test_a_readme_that_says_pip_does_it_too(line: str, above: str, expected: bool) -> None:
    assert pip_does_it_too(line, above) is expected


def test_what_an_earlier_step_makes_is_no_missing_package() -> None:
    error = ["ModuleNotFoundError: No module named 'demo_pb2'"]
    assert clear_error(error, "demo --proto demo_pb2", readme="protoc --python_out=. demo.proto") is None
    assert clear_error(error, "demo --proto demo_pb2", readme="pip install demo") is not None
    choice = ["demo: error: argument command: invalid choice: 'run' (choose from init, ai)"]
    assert clear_error(choice, "demo run x", lead_in="From the workspace root:") is None
    assert clear_error(choice, "demo run x", lead_in="Then:") is not None


@pytest.mark.parametrize("command", [
    "pipx install my-demo", "poetry add my-demo", "conda install my-demo", "cmake -B build", "jq . x.json"])
def test_a_tool_that_the_readme_never_mentions_is_only_named(command: str) -> None:
    md, tool = f"## Quick start\n\n```sh\n{command}\n```\n", command.split()[0]
    missing = BlockResult(127, f"/tmp/unrot/block_1.sh: line 1: {tool}: command not found\n", 1, 0.1)
    r = _build(md, missing, own={"my-demo"})
    assert r.verdict == "couldn't-verify" and r.blocks[0].detail.startswith("assumes a tool")
    assert r.notes == [f"the README doesn't say how to get {tool}, which line 4 needs"]


@pytest.mark.parametrize(("command", "kind"), [
    ("git clone https://github.com/jane/demo.git", NO_REPO),
    ("pip install git+https://github.com/jane/demo", NO_REPO),
    ("git clone https://github.com/your-name/demo.git", None),
    ("git clone https://github.com/myorg/demo.git", None),
    ("git clone https://github.com/GIT_USER_ID/demo.git", None),
    ("git clone https://github.com/handsome-examples/demo.git", NO_REPO),
    ("git clone https://github.com/example-org/demo.git", None),
    ("git clone https://github.com/username_here/demo.git", None),
    ("git clone https://github.com/user-or-org/demo.git", None),
    ("git clone https://github.com/tu-usuario/demo.git", None),
    ("git clone https://github.com/utilisateur/demo.git", None),
    ("git clone https://github.com/PLACEHOLDER/demo.git", None),
    ("git clone https://github.com/tunome/demo.git", NO_REPO),  # a name of its own
])
def test_a_repository_that_a_stranger_cannot_get(command: str, kind: Kind | None) -> None:
    error = ["Cloning into 'demo'...",
             "fatal: could not read Username for 'https://github.com': No such device or address"]
    assert clear_error(error, command) is kind
    assert clear_error(error, command, readme="First run `gh auth login`.") is None


ASKED = "fatal: could not read Username for 'https://github.com'"


def test_only_a_repository_that_github_hides_twice_is_a_clear_failure() -> None:
    md = "```sh\ngit clone https://github.com/jane/demo\n```\n"
    asked = BlockResult(128, f"Cloning into 'demo'...\n{ASKED}: No such device or address\n", 1, 0.1)
    for result, status in ((asked, "couldn't-verify"), (replace(asked, asks_login=True), "fail")):
        r = report.build("README.md", prepare_all(parse(md), md), {0: result}, markdown=md)
        assert r.blocks[0].status == status
    # The user's own project, of which unrot has the copy, may not be public yet.
    for origin, status in (("jane/demo", "couldn't-verify"), ("jane/other", "fail"), (None, "fail")):
        r = report.build("README.md", prepare_all(parse(md), md), {0: replace(asked, asks_login=True)},
                         markdown=md, copy=Copy(origin=origin), strict=True)
        assert r.blocks[0].status == status
        assert ("jane/demo isn't on GitHub yet, or isn't public" in r.blocks[0].detail) is (status != "fail")


def test_a_404_that_is_not_of_the_readmes_link() -> None:
    error = "  ERROR: HTTP error 404 while getting https://x.dev/demo.whl"
    assert clear_error([error], "pip install demo") is not None
    # An index has a link that is gone, and GitLab's API hides private projects.
    assert clear_error([f"{error} (from https://x.dev/simple/demo/)"], "pip install demo") is None
    hidden = error.replace("x.dev/", "gitlab.com/api/v4/projects/1/packages/")
    assert clear_error([hidden], "pip install https://gitlab.com/api/v4/projects/1/packages/demo.whl") is None


def test_a_file_that_github_may_only_hide() -> None:
    error = "  ERROR: HTTP error 404 while getting https://github.com/jane/demo/releases/download/v1/demo.whl\n"
    assert evidence.repo_of_link(error) == "https://github.com/jane/demo"
    raw = "ERROR: 404 Client Error: Not Found for url: https://raw.githubusercontent.com/jane/demo/main/a.txt"
    assert evidence.repo_of_link(raw) == "https://github.com/jane/demo"
    assert evidence.repo_of_link(error.replace("github.com", "x.dev")) is None
    gone = BlockResult(1, error, 1, 0.1)
    for result, status in ((gone, "fail"), (replace(gone, asks_login=True), "couldn't-verify")):
        assert _build(_sh("pip install demo.whl"), result).blocks[0].status == status


def test_a_file_of_the_users_own_project_that_github_does_not_have_yet() -> None:
    md = _sh("pip install -r https://raw.githubusercontent.com/jane/demo/main/a.txt")
    raw = "ERROR: 404 Client Error: Not Found for url: https://raw.githubusercontent.com/Jane/demo/main/a.txt"
    for origin, status in (("jane/demo", "couldn't-verify"), ("jane/other", "fail"), (None, "fail")):
        r = report.build("README.md", prepare_all(parse(md), md), {0: BlockResult(1, raw, 1, 0.1)},
                         markdown=md, copy=Copy(origin=origin))
        assert r.blocks[0].status == status


@pytest.mark.parametrize("asks", [
    "V=$(python3 --version | cut -d' ' -f2 | cut -d. -f1-2)",
    "V=$(python3 -c 'import sys; print(\"%d.%d\" % sys.version_info[:2])')"])
def test_a_link_for_the_python_that_runs_here(asks: str) -> None:
    error = ["ERROR: 404 Client Error: Not Found for url: https://x.dev/constraints-3.12.txt"]
    command = 'pip install demo -c "https://x.dev/constraints-$V.txt"'
    assert clear_error(error, command, above=asks) is None
    for above in ("V=3.12", "python3 --version\nV=3.12"):
        assert clear_error(error, command, above=above) is not None


def test_a_link_without_the_version_that_an_api_did_not_tell() -> None:
    command = 'pip install "https://github.com/jane/demo/archive/$V/demo.tar.gz"'
    for said in ("HTTP error 404 while getting", "404 Client Error: Not Found for url:"):
        for version, clear in (("", False), ("v", False), ("null", False), ("v1.2", True), ("vnull2", True)):
            error = [f"  ERROR: {said} https://github.com/jane/demo/archive/{version}/demo.tar.gz"]
            assert (clear_error(error, command) is not None) is clear, version


@pytest.mark.parametrize(("output", "script", "url"), [
    (f"Cloning into 'a'...\n{ASKED}: x",
     "git clone https://github.com/jane/a.git", "https://github.com/jane/a.git"),
    (f"  Cloning https://github.com/jane/b.git to /tmp/x\n  {ASKED}: x",
     "pip install -r requirements.txt", "https://github.com/jane/b.git"),
    (f"{ASKED}: x",
     "git clone https://github.com/jane/a\ngit clone https://github.com/jane/b", None),
    (ASKED.replace("hub", "lab"), "git clone https://github.com/jane/a", None),
    ("fatal: repository not found", "git clone https://github.com/jane/a", None),
])
def test_which_repository_wants_a_login(output: str, script: str, url: str | None) -> None:
    assert wants_login(output, script) == url


@pytest.mark.parametrize(("readme", "clear"), [
    ("Requires: Python 3.9+, R 4.0+.", False),
    ("## Requirements\n\n- numpy\n- R", False),
    ("It uses:\n\n * R\n * numpy", False),
    ("For r in the data, see below.", True),
    ("Requires numpy.\n\n## News\n\nR users are welcome.", True),
    ("```sh\n# requires R\n```", True),
    ("It requires a reader for r files.", True),
])
def test_a_build_that_lacks_what_the_readme_asks_for(readme: str, clear: bool) -> None:
    error = ["  Unable to determine R home: [Errno 2] No such file or directory: 'R'",
             "ERROR: Failed to build 'rpy2' when getting requirements to build wheel"]
    assert clear_error(error, "pip install demo", readme=readme) is (BUILD if clear else None)


@pytest.mark.parametrize(("error", "needs"), [
    ("Error: pg_config executable not found.", "PostgreSQL with its headers"),
    ("error: can't find Rust compiler", "A Rust compiler (rustc)"),
    ("Cargo, the Rust package manager, is not installed or is not on PATH.", "Rust 1.80+"),
    ("Exception: Can not find valid pkg-config name.", "MySQL (`default-libmysqlclient-dev`)"),
    ('../meson.build:31:12: ERROR: Dependency "cairo" not found, tried pkgconfig and cmake', "cairo"),
    ('  Could not find a package configuration file provided by "OpenCV" with any of', "OpenCV 4"),
    ("  Could NOT find OpenSSL, try to set the path to OpenSSL root folder", "OpenSSL"),
    ("The headers or library files could not be found for jpeg,", "libjpeg and zlib"),
    ("Error: Please make sure the libxml2 and libxslt development packages are installed.", "libxml2"),
    ("error: command 'swig' failed: No such file or directory", "swig"),
    ("../meson.build:80:0: ERROR: Unknown compiler(s): [['gfortran'], ['flang']]", "gfortran"),
    ("Package libffi was not found in the pkg-config search path.", "libffi"),
    ("RuntimeError: CMake must be installed to build the following extensions: demo", "CMake 3.20"),
    ("/usr/bin/ld: cannot find -lzmq: No such file or directory", "ZeroMQ (libzmq)"),
    ("JAVA_HOME is not set", "Java 17"),
    ("./build.sh: line 3: go: command not found", "go 1.22")])
def test_a_build_that_says_in_its_own_words_what_it_lacks(error: str, needs: str) -> None:
    output = [f"      {error}", "      [end of output]", "ERROR: Failed building wheel for demo"]
    readme = f"## Requirements\n\n- Python 3.10\n- {needs}\n"
    assert clear_error(output, "pip install demo", readme=readme) is None
    for other in ("## Requirements\n\n- Python 3.10\n- numpy\n", f"## News\n\n{needs} was no help.\n"):
        assert clear_error(output, "pip install demo", readme=other) is BUILD, other


@pytest.mark.parametrize(("says", "clear"), [
    ("**You don't need Rust to install demo!** There are wheels.", True),
    ("No Rust toolchain is required.", True), ("Rust isn't required.", True),
    ("It requires Python 3.10. Rust is optional.", True),
    ("If you want to use Rust, install the additional dependencies.", True),
    ("No GPU needed, but Rust is required.", False), ("With no wheel you need Rust.", False),
    ("If you don't have Rust installed, get it: it is required.", False)])
def test_a_build_that_lacks_what_the_readme_says_it_does_not_need(says: str, clear: bool) -> None:
    output = ["      error: can't find Rust compiler", "ERROR: Failed building wheel for demo"]
    assert clear_error(output, "pip install demo", readme=says) is (BUILD if clear else None)


def test_a_package_for_a_database_is_not_the_database() -> None:
    output = ["      Error: pg_config executable not found.", "ERROR: Failed building wheel for psycopg2"]
    readme = "Drivers are installed based on your needs:\n\n- SQLite: nothing\n- PostgreSQL: {}\n"
    assert clear_error(output, "pip install demo", readme=readme.format("`psycopg2`")) is BUILD
    assert clear_error(output, "pip install demo", readme=readme.format("`libpq-dev`")) is None
    # CMake goes on after this one, and the error comes later.
    output = ["-- Could NOT find OpenSSL (missing: OPENSSL_LIBRARIES)", "x.c:3: error: expected ';'",
              "ERROR: Failed building wheel for demo"]
    assert clear_error(output, "pip install demo", readme="Requires OpenSSL.") is BUILD


def test_a_build_whose_headers_the_readme_installs_further_down() -> None:
    error = ["x.c:9:10: fatal error: portaudio.h: No such file or directory",
             "ERROR: Failed building wheel for PyAudio"]
    get = "sudo apt-get install python3-dev portaudio19-dev"
    assert clear_error(error, "pip install demo", readme="# Demo") is BUILD
    assert clear_error(error, "pip install demo", readme=f"On Linux, first:\n\n{get}\n") is None
    assert clear_error(error, "pip install demo", readme=f"On Linux, first:\n\n{get}\n", ran=get) is BUILD
    assert clear_error(error, "pip install demo", readme=get, above=f"{get}\n") is BUILD


@pytest.mark.parametrize(("frame", "name", "clear"), [
    ('  File "setup.py", line 3, in <module>', "VERSION", True),
    ('  File "setup.py", line 3, in <module>', "requirements.txt", True),
    ('  File "subprocess.py", line 1955, in _execute_child', "gdal-config", False),
])
def test_a_file_that_a_build_reads_is_no_program(frame: str, name: str, clear: bool) -> None:
    readme = "Requires Python version 3.9 and GDAL, see requirements.txt. VERSION is needed."
    error = [frame, f"FileNotFoundError: [Errno 2] No such file or directory: '{name}'",
             "ERROR: Failed to build 'demo' when getting requirements to build wheel"]
    assert (clear_error(error, "pip install demo", readme=readme) is BUILD) is clear


def test_the_readers_own_project_and_files_are_no_mistake() -> None:
    gone = ["bash: line 2: cd: /home/ubuntu/code/foo: No such file or directory"]
    clone = "git clone https://github.com/x/demo ~/code/demo"
    assert clear_error(gone, "cd ~/code/foo && ~/code/demo/demo", above=clone) is None
    assert clear_error(gone, "cd demo2", above=clone) is not None
    error = ["ModuleNotFoundError: No module named 'train'"]
    assert clear_error(error, "demo show examples/train.py", readme="demo show examples/train.py") is None
    assert left_to_reader("cmake", "The library is built with CMake (3.20 or later).")
    assert not left_to_reader("uv", "Built with uv and love.")


@pytest.mark.parametrize(("asked", "readme", "clear"), [
    ("pip install pyaudio.", "pip install pyaudio", False),
    ("pip install -U pyaudio", "pip install pyaudio", False),
    ("pip install python_dotenv", "pip install python-dotenv", False),
    ("pip install -U pyaudio", "pip install demo", True),
])
def test_the_package_that_a_program_asks_for(asked: str, readme: str, clear: bool) -> None:
    error = [f"ImportError: it is required for this. Please install it with {asked}"]
    assert (clear_error(error, "demo", readme=readme) is not None) is clear


@pytest.mark.parametrize(("module", "command", "readme", "clear"), [
    ("openai", "demo", "├── openai.py\n└── providers/openai.py", True),
    ("openai", "demo", "Create `openai.py`", False),
    ("x_pb2", "demo", "It speaks the protocol.", True),
    ("x_pb2", "demo", "python -m grpc_tools.protoc x.proto", False),
    ("train", "python demo.py examples/train.py", "", False),
    ("yaml", "python x.py", "How to install it is in [INSTALL.md](docs/INSTALL.md).", False),
    ("yaml", "python x.py", "pip install demo\n\nMore is in [INSTALL.md](docs/INSTALL.md).", True),
    ("yaml", "python x.py", "uvx demo\n\nMore is in [INSTALL.md](docs/INSTALL.md).", True),
    ("yaml", "python x.py", "Get [uv](https://docs.example.org/install.html) first.", True),
])
def test_a_module_that_the_readme_may_bring(module: str, command: str, readme: str, clear: bool) -> None:
    error = [f"ModuleNotFoundError: No module named '{module}'"]
    assert (clear_error(error, command, readme=readme) is not None) is clear


def test_many_links_to_an_install_page_take_no_time() -> None:
    with cpu_limit(2):
        clear_error(["ModuleNotFoundError: No module named 'x'"], "demo", readme="[a](install.md#" * 14_000)


@pytest.mark.parametrize(("tool", "readme", "told"), [
    ("just", "You need just one command.", False),
    ("just", "You need `just`.", True),
    ("uv", "This requires no uv.", False),
    ("virtualenv", "Assuming that you have Python and `virtualenv` installed:", True),
    ("poetry", "Follow the instructions for installing `poetry` [here](https://x.org).", True),
    ("uvx", "No `uv`? Install it with pip:", True),
    ("uv", "Prefer pip? Omit `uv run` from the commands below.", True),
    ("uv", "If you don't have uv installed, get it first.", True),
    ("uv", "## Troubleshooting\n\n`uvx: command not found`", True),
    ("uv", "There is no uv plugin.", False),
    ("uv", "Using [uv][]:\n\n[uv]: https://x.org/uv/\n", True), ("uv", "[uv-docs]: https://x.org\n", False),
    ("nix", "If you have `nix` installed:", True), ("poetry", "If you have trouble with poetry, ask.", False),
    ("uvx", "### Prerequisites\n\n1. **uv** installed ([guide](https://x.org))\n", True),
    ("pipx", "## Requirements\n\nThe only thing you *always* need is **Python 3.9+ with `pipx`**:\n", True),
    ("uv", "## Requirements\n\n| Tool | For |\n|--|--|\n| **uv** | installing |\n", True),
    ("uv", "## Requirements\n\n- Python 3.12+\n\n## Usage\n\n- `uv` runs it\n", False),
    ("uv", "## Requirements\n\n- Python 3.12+ (`uv` brings it)\n- ffmpeg\n", False),
    ("uv", "## Requirements\n\n- Python 3.12+: `uv` handles it\n- `uv sync` installs the rest\n", False),
    ("uv", "## Requirements\n\n- uv (for development)\n- no uv\n- uv is optional\n", False),
    ("uv", "## Development\n\n### Requirements\n\n- uv\n", False),
    ("uv", "## Requirements and installation\n\n- Install with uv:\n- Works with uv\n", False),
    ("uv", "## Requirements\n\n1. Install `uv` from its site\n", True),
    ("uv", "## Requirements\n\n**Installation**\n\n- uv\n", False),
    ("uv", "## Requirements\n\n**Always required**\n\n- uv\n", True),
    ("uv", "# requirements-tidy\n\n- Reads uv lockfiles\n", False),
    ("uv", "# Demo\n\n# Requirements\n\n- uv\n", True),
    ("just", "## Requirements\n\n- just Python\n", False), ("just", "## Requirements\n\n- `just`\n", True),
    ("uv", "需要已安装的 uv 和 CPython 3.11。", True), ("uv", "不需要 uv。", False),
    ("uv", "没有 `uv` 的话，先装 `uv`，再跑：", True), ("uv", "无需先安装 uv。", False),
    ("uv", "不需要先安装 uv。", False), ("uv", "请先安装 uv。", True),
    ("uv", "Needs macOS, `tmux`, `uv`, CAO 2.5.4 and `git`.", True), ("uv", "Needs no `uv`.", False),
    ("uv", "Needs `uv` for development only.", False),
    ("uv", "本项目没有 uv 依赖。", False),
    ("uv", "uv が必要です。", True), ("uv", "uv 是可选的。", False),
    ("mamba", "Install it into an existing conda environment with `mamba install x`.", True),
    ("mamba", "It makes a conda environment.", False),
    ("uv", '<img alt="install uv" src="https://x.org/a">', True),
    ("uv", '<img alt="uv" src="https://x.org/a">', False),
    ("uv", "The easiest way is to use [`uv tool`][tool].\n\n[tool]: https://x.org\n", True),
    ("uv", "The easiest way is to use [`uv tool`][tool].\n\n[docs]: https://x.org\n", False),
    ("uv", "[Install `uv`][b] on your computer.\n\n[b]: https://x.org\n", True),
    *(("uv", f"{says}\n\n[b]: https://x.org\n", False) for says in (
        "Unlike [uv][b], it is small.", "Inspired by [uv][b].", "There is no need to use [uv][b].",
        "![uv version][b]", "[![uv][b]][b]", "You don't have to install uv.", "No need to install uv first.",
        "Never just install uv.", "To work on demo, first install uv.",
        "## Contributing\n\nFirst install uv.",
        "**Prerequisites**\n\n- Python\n- No need for uv", "**No requirements**\n\n- uv installs it")),
    ("uv", "## Contributing\n\nSend it.\n\n## Usage\n\nYou need no pip, just install uv.", True),
    ("uv", "The best way is to just install `uv` and run:", True), ("uv", "First install uv.", True),
    ("uv", "Just install uv-demo and run:", False), ("uv", "You can also install uv plugins first.", False),
    ("uv", "```markdown\n```python\nx\n```\n\nJust install `uv` and run:\n\n```sh\nuv x\n```\n", True),
    ("pipx", "**Prerequisites**\n\n| | |\n|--|--|\n| **pipx** or **uv** | to install it |\n", True),
    ("gh", "**Prerequisites**\n\n| | |\n|--|--|\n| **gh** | optional, for the status |\n", False),
    ("uv", "**Prerequisites**\n\n- git\n\nThen choose one:\n\n- uv\n- pip\n", False),
    ("uv", "## Development\n\n**Prerequisites:**\n\n- uv\n", False),
])
def test_what_tells_a_reader_about_a_tool(tool: str, readme: str, told: bool) -> None:
    assert left_to_reader(tool, readme) is told


@pytest.mark.parametrize("lead_in", ["Do not use pip or conda, use uv:", "Much faster than pip or poetry:"])
def test_a_readme_that_warns_of_pip(lead_in: str) -> None:
    assert not pip_does_it_too("uv add demo", lead_in)


def _kind_of(error: str, command: str = "pip install demo", lead_in: str = "", readme: str = "",
             path: str = "") -> Kind | None:
    output = _crash(error, path) if path else error.split("\n")
    return clear_error(output, command, readme=readme, own={"demo"}, lead_in=lead_in)


def test_a_system_that_the_reader_was_told_of() -> None:
    build = "ERROR: Failed to build 'demo'"
    needs = "# Demo\n\n## Requirements\n\n- Python 3.12\n- {}\n\n## Install\n"
    for item in ("macOS 26.0+ (Sequoia or later)", "**macOS** with the app", "Windows 11",
                 "macOS 14 or later"):
        assert _kind_of(build, readme=needs.format(item)) is None, item
    for item in ("macOS, Linux", "**macOS**: `brew install x`", "Windows users: see below",
                 "macOS (optional, for the tray icon)", "macOS 14 or later (for the tray icon)",
                 "macOS\n- Fedora or Arch"):
        assert _kind_of(build, readme=needs.format(item)), item
    assert _kind_of(build, readme=needs.format("macOS 26.0+") + "On Linux, ...")
    assert _kind_of(build, readme="# Demo\n\n## Tested\n\n- macOS 14\n")
    assert _kind_of("Error: No such command 'x'", "demo x", readme=needs.format("macOS 14"))
    none = ("ERROR: Could not find a version that satisfies the requirement x==9 (from versions: {})\n"
            "ERROR: No matching distribution found for x==9")
    assert _kind_of(none.format("none"), readme=needs.format("macOS 14")) is None
    assert _kind_of(none.format("0.1, 0.2"), readme=needs.format("macOS 14"))


def test_a_system_that_a_sentence_asks_for() -> None:
    build = "ERROR: Failed to build 'demo'"
    for says, clear in (("**Note:** This package can only be installed and run on z/OS systems.\n\n"
                         "It speaks to z/OS UNIX.", False),
                        ("This tool only works on Windows.", False), ("Requires Windows 10 or later.", False),
                        ("This tool only works on macOS and Linux.", True),
                        ("Requires macOS or Linux.", True),
                        ("Requires Windows 10 or later. See below for Linux.", True),
                        ("The tray icon only works on Windows.", True),
                        ("This app only runs on macOS.\n\nThe CLI runs on Linux, too.", True),
                        ("This tool only works on Windows with `--tray`.", True),
                        ("## Install\n\nRequires Windows 10.", False),
                        ("## Tray icon\n\nRequires Windows.", True), ("- Requires Windows", True)):
        assert (_kind_of(build, readme=f"# Demo\n\n{says}\n") is not None) is clear, says
    conflict = "ERROR: ResolutionImpossible: for help visit https://pip.pypa.io"
    assert _kind_of(conflict) and _kind_of(conflict, readme="Requires Windows.") is None


def test_the_environment_of_another_program() -> None:
    build = "ERROR: Failed to build 'x'"
    for lead_in, clear in (("Activate the virtual environment of your Demo Server, then:", False),
                           ("Make sure you're in the virtual environment of your demo installation", False),
                           ("Activate the virtual environment of your Demo Suite, then:", False),
                           ("Activate your Demo Suite virtualenv first, then:", False),
                           ("Activate your Python virtual environment first:", True),
                           ("Activate the virtual environment of your Python, then:", True),
                           ("In the venv of your Project:", True),
                           ("In the venv of your Demo Project:", True),
                           ("Activate the virtual environment of your choice:", True)):
        assert (_kind_of(build, lead_in=lead_in) is not None) is clear, lead_in
    gone = "ERROR: No matching distribution found for x"
    assert _kind_of(gone, lead_in="Activate the virtual environment of your Demo Suite, then:")
    assert clear_error([build], "pip install x", "# Activate your Demo Suite virtualenv first\n") is None


def test_an_option_that_a_variable_stands_in_for() -> None:
    said = ["Error: Missing option '--id' (env var: 'DEMO_PROCESS')."]
    assert clear_error(said, "demo login", readme="Set `DEMO_PROCESS` first.") is None
    assert clear_error(said, "demo login", readme="Set `DEMO_PROCESS_NAME` first.") is not None


@pytest.mark.parametrize(("above", "command", "clear"), [
    ("pip install demo", "demo fit  # slow (needs the [plot] extra; gets data once)", False),
    ("pip install demo\n# Requires the `[plot]` extra.", "demo fit", False),
    ("pip install demo\ndemo plot  # needs the [plot] extra", "demo fit", True),
    ("pip install demo", "demo fit  # needs nothing extra", True),
    ("pip install demo", "demo fit  # needs the extra, see below", True),
    *((has, "demo fit  # needs the [plot] extra", True) for has in (
        "pip install 'demo[all]'", "uv sync --extra plot", "uv sync --all-extras", "poetry install -E plot")),
    ("pip install 'demo[plot]'", "demo fit  # needs the [plot] extra", True),
    ("pip install demo", "demo fit  # needs no extra", True),
    ("pip install demo", "demo fit  # needs one extra minute", True),
])
def test_an_extra_that_a_comment_names(above: str, command: str, clear: bool) -> None:
    error = _crash("ModuleNotFoundError: No module named 'other'", "/x/site-packages/demo/fit.py")
    assert (clear_error(error, command, above=above, own={"demo"}) is not None) is clear


INSTALL = "# demo\n\n## Install\n\n```sh\npip install demo\n```\n\n"


def _without(module: str, md: str, file: str = "/x/site-packages/demo/web.py") -> report.BlockReport:
    """The last block's row, if it ended as this module isn't there and all above it worked."""
    steps = [s for s in prepare_all(parse(md), md, own=("demo",)) if s.script is not None]
    output = _crash(f"ModuleNotFoundError: No module named '{module}'", file)
    failed = BlockResult(1, "\n".join(output), 1, 0.1)
    return _build(md, *[OK] * (len(steps) - 1), failed, own={"demo"}).blocks[-1]


@pytest.mark.parametrize("says", [
    "## Web\n\nThe web UI needs the `web` extra: `pip install \"demo[web]\"`:\n\n```sh\ndemo serve\n```\n",
    "## GUI\n\n```sh\ndemo serve\n```\n\nThis needs `pip install '.[web]'`.\n",
    # Further away, but a word of the command, or of the module's package, says which one.
    "For the web UI: `pip install \".[web]\"`\n\n## Usage\n\n```sh\ndemo web\n```\n",
    "For the server: `pip install demo[server]`\n\n## Usage\n\n```sh\ndemo serve\n```\n",
    "| Extra | What |\n|---|---|\n| `web` | the UI |\n\n## Usage\n\n```sh\ndemo web\n```\n",
    "### Optional extras\n\n- `viz`: plots\n- **gpu**: fast\n\n## Usage\n\n```sh\ndemo plot\n```\n",
    "All of them: `demo[viz, fastapi]`\n\n## Usage\n\n```sh\ndemo up\n```\n",
    "Extras: `api` (FastAPI)\n\n## Usage\n\n```sh\ndemo up\n```\n",
    "Or `uv sync --extra web`.\n\n## Usage\n\n```sh\npython -m demo web\n```\n",
    "Install the extra for your part: `api` here, or `web`.\n\n## Usage\n\n```sh\ndemo web\n```\n",
    "The extras are `cli` and `web`.\n\n## Usage\n\n```sh\nuv run demo web\n```\n",
    "Providers: `demo[openai]`, `demo[groq]`\n\n## Usage\n\n```sh\ndemo ask --model openai\n```\n"])
def test_an_extra_that_only_the_text_names(says: str) -> None:
    b = _without("fastapi", INSTALL + says)
    assert (b.status, b.reason) == ("couldn't-verify", "unclear error")


@pytest.mark.parametrize(("md", "module"), [
    (f"{INSTALL}## Usage\n\n```sh\ndemo web\n```\n", "fastapi"),
    (f"{INSTALL}Needs `pip install demo[dev]`:\n\n```sh\ndemo start\n```\n", "fastapi"),
    (f"{INSTALL}Needs `pip install uvicorn[standard]`:\n\n```sh\ndemo start\n```\n", "fastapi"),
    (f"{INSTALL}See the [web](https://demo.dev) extra.\n\n## Usage\n\n```sh\ndemo web\n```\n", "fastapi"),
    # The package is there, but not that part of it.
    (f"{INSTALL}The web UI needs the `web` extra:\n\n```sh\ndemo web\n```\n", "mcp.server"),
    # Said of something else than an extra of the package.
    (f"{INSTALL}No extras or flags are needed, only a `token`.\n\n```sh\ndemo start\n```\n", "fastapi"),
    (f"{INSTALL}`--json` prints no extra output, so `jq` can read it:\n\n```sh\ndemo start\n```\n",
     "fastapi"),
    (f"{INSTALL}Extra arguments go to `curl`.\n\n```sh\ndemo start\n```\n", "fastapi"),
    (f"{INSTALL}Errors only: `demo list | grep -E bad`\n\n```sh\ndemo start\n```\n", "fastapi"),
    (f"{INSTALL}Its path: `demo list | jq '.[0].path'`\n\n```sh\ndemo start\n```\n", "fastapi"),
    ("```sh\npip install 'demo[web]'\n```\n\nThe `web` extra:\n\n```sh\ndemo web\n```\n", "fastapi"),
    ("```sh\npip install 'demo[all]'\n```\n\nThe `web` extra:\n\n```sh\ndemo web\n```\n", "fastapi")])
def test_an_extra_that_brings_nothing_is_no_excuse(md: str, module: str) -> None:
    b = _without(module, md)
    assert (b.status, b.sure) == ("fail", True)


@pytest.mark.parametrize(("says", "command"), [
    ("For plots: `demo[viz]`", "demo serve"),
    # Words that they share say nothing of what the command is for.
    ('For plots: `uv add "demo[viz]"`', "uv run demo serve"),
    ("For plots: `demo[viz]`, see https://demo.dev/viz", "demo fetch https://example.com/a"),
    ("For plots and the requests: `demo[viz]`", "demo serve  # reads the config and starts")])
def test_an_extra_for_something_else_is_only_a_doubt(says: str, command: str) -> None:
    b = _without("requests", f"{INSTALL}{says}\n\n## Usage\n\n```sh\n{command}\n```\n")
    assert (b.status, b.sure) == ("fail", False)


@pytest.mark.parametrize(("says", "status", "sure"), [
    ("For AI apps, `pip install demo-mcp` brings a server:", "couldn't-verify", False),
    ("For AI apps there is [demo-mcp](https://github.com/acme/demo-mcp):", "couldn't-verify", False),
    ("For AI apps there is a server:", "fail", True)])
def test_a_package_of_its_own_beside_the_projects(says: str, status: str, sure: bool) -> None:
    gone = BlockResult(127, "bash: line 1: demo-mcp: command not found\n", 1, 0.1, own_commands=("demo",),
                       own_packages=("demo",))
    b = _build(f"{INSTALL}{says}\n\n```sh\ndemo-mcp\n```\n", OK, gone, own={"demo"}).blocks[1]
    assert (b.status, b.sure) == (status, sure)


@pytest.mark.parametrize("says", [
    "- `demo-dl: command not found`: run `pipx ensurepath`", "[demo-dl](https://github.com/acme/demo-dl)",
    "Or `brew install demo-dl`."])
def test_a_misnamed_command_that_the_text_names_as_well(says: str) -> None:
    gone = BlockResult(127, "bash: line 1: demo-dl: command not found\n", 1, 0.1, own_commands=("demo_dl",),
                       own_packages=("demo",))
    b = _build(f"{INSTALL}```sh\ndemo-dl x\n```\n\n{says}\n", OK, gone, own={"demo"}).blocks[1]
    assert (b.status, b.sure) == ("fail", True) and "demo_dl" in b.detail


@pytest.mark.parametrize(("says", "clear"), [
    ("Install the packages from `requirements.txt` first.", False),
    ("Set it up with `pip3 install -r requirements.txt`.", False),
    ("Run `poetry install` once.", False),
    ("You don't have to install `requirements.txt`.", True),
    ("Install `requirements-dev.txt` for the tests.", True),
    ("The docs need `pip install -r docs/requirements.txt`.", True),
    ("`pip install -r requirements-gpu.txt` adds CUDA.", True),
    ("There is no need to install `requirements.txt`.", True),
    ("The Dockerfile will install `requirements.txt`.", True),
    ("`pip install .` isn't supported.", True),
    ("## Contributing\n\nInstall `requirements.txt`.", True),
    ("It has no requirements.", True)])
def test_a_repo_that_only_a_sentence_sets_up(says: str, clear: bool) -> None:
    md = f"# demo\n\n{says}\n\n## Usage\n\n```sh\npython main.py\n```\n"
    b = _without("requests", md, "/home/ubuntu/demo/main.py")
    assert b.status == ("fail" if clear else "couldn't-verify")
    # A command did it, and the module still isn't there.
    md = md.replace("# demo\n", "# demo\n\n```sh\npip install -r requirements.txt\n```\n", 1)
    assert _without("requests", md, "/home/ubuntu/demo/main.py").status == "fail"


def test_a_crash_while_it_says_that_a_file_is_not_there() -> None:
    error = ["FileNotFoundError: [Errno 2] No such file or directory: 'cars.dbc'", "",
             "During handling of the above exception, another exception occurred:", "",
             *_crash("TypeError: print() got an unexpected keyword argument 'err'",
                     "/x/site-packages/demo/cli.py")]
    assert clear_error(error, "demo show cars.dbc", own={"demo"}) is None
    assert clear_error(error, "demo show", own={"demo"}) is not None
    assert clear_error(error, "demo show cars.dbc", above="demo new cars.dbc", own={"demo"}) is not None
    for path in ("cars", "s.dbc", "demo"):
        said = [error[0].replace("cars.dbc", path), *error[1:]]
        assert clear_error(said, "demo show --cars cars.dbc", own={"demo"}) is not None, path


def test_a_bad_connection_is_no_missing_package() -> None:
    gone = "ERROR: No matching distribution found for demo"
    for says in ("HTTPSConnectionPool(host='pypi.org', port=443): Read timed out.",
                 "ConnectionResetError: [Errno 104] Connection reset by peer", "read ECONNRESET",
                 "connect ETIMEDOUT 1.2.3.4:443", "getaddrinfo EAI_AGAIN pypi.org"):
        assert _kind_of(f"{says}\n{gone}") is None, says
    assert _kind_of(f"Read the docs\n{gone}")


def test_a_package_of_a_newer_release() -> None:
    gone = "E: Unable to locate package python3-demo"
    for lead_in, clear in (("- Ubuntu 26.04 LTS (`resolute`) from `universe`:", False),
                           ("On Ubuntu 24.04:", True), ("- Debian unstable (`sid`):", False),
                           ("On Debian for testing:", True),
                           ("Ubuntu 24.04 or 26.04", True),
                           ("Debian and Ubuntu", True), ("Ubuntu 22.04", True)):
        assert (_kind_of(gone, "sudo apt install python3-demo", lead_in) is not None) is clear, lead_in
    assert _kind_of("ERROR: No matching distribution found for x", lead_in="Ubuntu 26.04:")
    for readme, clear in (("These steps install demo on Debian 12 (bookworm, Python 3.11).", False),
                          ("The following commands are for Ubuntu 22.04 only.", False),
                          ("These steps work on Ubuntu 24.04.", True),
                          ("These steps are for Debian 12. On Ubuntu, leave out the first.", True),
                          ("These steps are for Ubuntu 22.04, and do on Ubuntu 24.04.", True),
                          ("Tested on Ubuntu 22.04.", True)):
        assert (_kind_of(gone, "sudo apt install python3-demo", readme=readme) is not None) is clear, readme


def test_a_package_that_the_reader_is_to_make() -> None:
    gone = "ERROR: No matching distribution found for team-demos"
    for toml, clear in (('[project]\nname = "team-demos"', False), ('team_demos = "team_demos"', True),
                        ('[project.entry-points."x.y"]\nteam_demos = "team_demos"', False),
                        ('[project.scripts]\nteam-demos = "team_demos.main:run"', True),
                        ('[deps]\nteam-demos = "^1.0"', True),
                        ('dependencies = ["team-demos"]', True), ('name = "team-demos-x"', True)):
        assert (_kind_of(gone, readme=f"Yours:\n\n```toml\n{toml}\n```\n") is not None) is clear, toml
    assert _kind_of(gone.replace("team-demos", "demo"), readme='```toml\nname = "demo"\n```\n')


def test_what_stands_for_the_readers_own() -> None:
    assert _kind_of("Error: No such command 'COMMAND'.", "demo COMMAND --help") is None
    assert _kind_of("Error: No such command 'TIDY'.", "demo TIDY --help")
    no_path = ["ERROR: Invalid requirement: './{0}': Expected package name at the start",
               "Hint: It looks like a path. File './{0}' does not exist."]
    assert _kind_of("\n".join(no_path).format("demo"), "pip install ./demo") is None
    assert clear_error("\n".join(no_path).format("demo").split("\n"), "pip install ./demo",
                       "git clone https://x.org/a/demo && cd demo")
    assert _kind_of("\n".join(no_path).replace("./{0}", "acme/demo"), "pip install acme/demo")
    assert _kind_of("\n".join(no_path).format("<!-- x -->1"), "pip install demo==<!-- x -->1")


def test_a_library_to_install_before_a_build() -> None:
    error = "x.i:1: Error: Unable to find 'zork/zork.h'\nERROR: Failed to build 'demo'"
    assert _kind_of(error, readme="To build from source, install Zork first, then run") is None
    assert _kind_of(error, readme="It calls Zork.")


def test_a_module_that_the_text_above_brings() -> None:
    gone, script = "ModuleNotFoundError: No module named 'cv2'", "/home/ubuntu/demo/x.py"
    says = "Run it (needs `pip install -r src/x/requirements.txt`):"
    assert _kind_of(gone, "python x.py", says, path=script) is None
    assert _kind_of(gone, "python x.py", says, path="/x/site-packages/demo/cli.py")
    assert _kind_of(gone, "python x.py", says, "```sh\npip install -r src/x/requirements.txt\n```\n", script)
    for says in ("After `pip install demo`:", "Run it (for plots, also `pip install matplotlib`):"):
        assert _kind_of(gone, "python x.py", says, path=script), says


def test_errors_from_somewhere_else_than_the_package() -> None:
    gone = "ModuleNotFoundError: No module named 'other_app'"
    assert _kind_of(gone, "demo --all", path="<string>") is None
    assert _kind_of(gone, 'python -c "import other_app"', path="<string>")
    assert _kind_of(gone, "python -c'import other_app'", path="<string>")
    part = "ImportError: cannot import name 'fast' from 'demo.parts' ({}/demo/parts/__init__.py)"
    checkout, installed = "/home/ubuntu/demo", "/opt/lib/python3.12/site-packages"
    readme = "```sh\npip install demo\n```\n"
    own_code = f"{checkout}/demo/a.py"
    assert _kind_of(part.format(checkout), "python -m demo", readme=readme, path=own_code) is None
    assert _kind_of(part.format(checkout), "python -m demo", path=own_code)
    assert _kind_of(part.format(installed), "demo", readme=readme, path="/opt/bin/demo")


def test_uv_without_an_environment_beside_plain_pip() -> None:
    error = "error: No virtual environment found; run `uv venv` to create an environment"
    assert _kind_of(error, "uv pip install demo", readme="```sh\nuv pip install demo\n```\n")
    assert _kind_of(error, "uv pip install demo", readme="```sh\npip install demo\n```\n") is None


def test_a_lockfile_that_an_earlier_step_would_have_updated() -> None:
    md = "```sh\nnpm install <package>\n```\n\n```sh\nnpm ci\n```\n"
    old = ("npm error `npm ci` can only install packages when your package.json and package-lock.json "
           "are in sync.")
    for text, status in ((md, "couldn't-verify"), (md.replace("npm install <package>", "echo"), "fail")):
        steps = prepare_all(parse(text), text)
        results = {0: BlockResult(0, "", None, 0.1), 1: BlockResult(1, f"{old}\n", 1, 0.1)}
        results = {i: r for i, r in results.items() if steps[i].action == "run"}
        assert report.build("README.md", steps, results, markdown=text).blocks[1].status == status


def test_patterns_are_fast_on_a_long_line() -> None:
    with cpu_limit(10):
        for text in ("pip install ", "pip install a ", "[a ", "you need a ", "no `uv ",
                     "## Requirements\n- a ", "- macOS 1", "install x", "```toml\n",
                     "```toml\n[project.entry-points.x]\n", "## Requirements\n**install ",
                     "## Requirements\n- install with ", "[uv ", "to use [uv ",
                     "## x\nRequires Windows\n", "## x\nfirst install uv\n"):
            left_to_reader("uv", text * 8000)
            pip_installs("demo", text * 8000)
            clear_error([f"No such file or directory: '{text * 20}'", "ERROR: Failed to build 'x'"],
                        "pip install x", readme=text * 8000)
            sets_up_repo(text * 8000)


@pytest.mark.parametrize(("pattern", "text"), [
    (evidence._FILTERS, "pnpm "), (evidence._SPACE_IN_URL, "curl "), (evidence._BRANCH, "git clone "),
    (evidence._ANOTHER_VERSION, "install "), (evidence._NEEDS_EXTRA, " #requires"),
    (evidence._NOT_THERE, ": cd: "), (evidence._NO_CD, ": cd: "), (evidence._FROM_SOURCE, "install -"),
    (evidence._GETS_A_TOOL, "wget -a--"),
    (evidence._OTHER_INDEX, "@a:registry=http://"), (evidence._ITS_VERSION, "v "), (evidence._GOES, " \n"),
    (evidence._RUNS_PYTHON, " \n"), (evidence._PROMPT, "\n"), (evidence._WITH_ITS_REPO, "repo."),
    (evidence._NO_PLUGINS, "\n"),
], ids=lambda v: v if isinstance(v, str) else "")
def test_a_pattern_does_not_go_to_the_end_from_each_word(pattern: re.Pattern[str], text: str) -> None:
    with cpu_limit(1):
        assert pattern.sub("", text * (150_000 // len(text))) is not None


def test_words_in_a_long_line_of_a_readme_or_command_are_found_fast() -> None:
    with cpu_limit(1):
        assert evidence._DEV_LIST.fullmatch("dev_" * 40_000) is None
        assert evidence._FENCED.sub("", "`" * 50_000 + " `a`")
        error = ["ModuleNotFoundError: No module named 'demo'"]
        assert evidence.only_apts_python_has(error, "apt install " * 5000 + "\n" + "apt " * 30_000) is None
        clear_error(["/usr/bin/python: No module named demo"], "python -m demo",
                    readme="source demo/bin/activate\n" + "env " * 40_000)


@pytest.mark.parametrize(("pattern", "text", "found"), [
    # The first of the words may be the one that counts, or the last.
    (evidence._FILTERS, "pnpm i; pnpm -r x pnpm --filter web dev", True),
    (evidence._FILTERS, "pnpm --filter web exec pnpm i", True),
    (evidence._FILTERS, "pnpm i; x -F web", False),
    (evidence._SPACE_IN_URL, "curl -s x && curl 'http://localhost/?q=a b'", True),
    (evidence._SPACE_IN_URL, "curl 'http://localhost/?q=a b' && curl x", True),
    (evidence._SPACE_IN_URL, "curl x | sh 'http://localhost/?q=a b'", False),
    (evidence._BRANCH, "git clone a && git clone -b dev b", True),
    (evidence._BRANCH, "ls\ngit clone a --branch dev && git clone b", True),
    (evidence._BRANCH, "git clone a\nx -b dev", False),
    (evidence._ANOTHER_VERSION, "a\npip install b 'c>=2'", True),
    (evidence._ANOTHER_VERSION, "pip install a\nb==2", False),
    (evidence._NOT_THERE, "x: line 1: cd: a: cd: b: No such file or directory", True),
    (evidence._NO_CD, "x: line 1: cd: : No such file or directory", True),
])
def test_a_pattern_finds_what_it_is_for(pattern: re.Pattern[str], text: str, found: bool) -> None:
    assert (pattern.search(text) is not None) is found


def test_the_last_extra_that_a_comment_names_counts() -> None:
    for text in ("x # a # needs the [b] extra", "x # needs the [a] extra # needs the [b] extra",
                 "x  # a\n# requires `[b]` extra"):
        assert (m := evidence._NEEDS_EXTRA.search(text)) and m[1] == "b", text


@pytest.mark.parametrize(("readme", "works"), [
    ("```sh\npip install my-demo\n```", True),
    ("Not published yet.\n\n## Install\n\nRun:\n\n```sh\npip install my-demo\n```", True),
    ("PyPI (not published yet): `pip install my_demo`", False),
    ("You can use pip once it's published:\n\n```sh\npip install my-demo\n```", False),
    ("Soon: `uv pip install my-demo`", False),
])
def test_plain_pip_works_once_there_is_a_package(readme: str, works: bool) -> None:
    assert pip_works(readme, {"my-demo"}) is works


def test_blank_output_is_read_fast() -> None:
    with cpu_limit(10):
        assert wants_login("\n" * 60_000, "git clone x") is None
        clear_error(["\n" * 60_000, "ERROR: Failed to build 'demo' when getting requirements"],
                    "pip install x", readme="Requires R.")


def _crash(error: str, path: str = "/opt/lib/python3.12/site-packages/demo/cli.py") -> list[str]:
    return ["Traceback (most recent call last):", f'  File "{path}", line 3, in main', "    x", error]


@pytest.mark.parametrize(("output", "what"), [
    (_crash("NameError: name 'sys' is not defined. Did you forget to import 'sys'?"),
     "its own code has a mistake"),
    (_crash("AttributeError: 'Namespace' object has no attribute 'json'"), "its own code has a mistake"),
    (_crash("NameError: name 'x' is not defined", "<string>"), None),
    (_crash("NameError: name '_C' is not defined"), None),
    (["./build.sh: line 2: --gpu: command not found"], None),
    (_crash("AttributeError: 'Server' object has no attribute 'list_tools'"),
     "the installed versions don't fit together"),
    (_crash("AttributeError: 'Response' object has no attribute 'json'"), None),
    (_crash("AttributeError: 'NoneType' object has no attribute 'json'"), None),
    (_crash("AttributeError: 'str' object has no attribute 'json'"), None),
    (["/tmp/unrot/block_1.sh: line 2: --name: command not found"], "a line break cuts the command in two"),
    (["+- Error -+", "\u2502 Got unexpected extra argument(s) (80)   \u2502", "+---+"],
     "no such option or command"),
    (["\u2502 No such option: --all \u2502"], "no such option or command"),
])
def test_mistakes_in_the_project_itself(output: list[str], what: str | None) -> None:
    kind = clear_error(output, "demo run")
    assert (kind.what if kind else None) == what


@pytest.mark.parametrize(("first", "blamed"), [
    ("httpx.ConnectError: [Errno -2] Name or service not known", False), ("KeyError: 'model'", True)])
def test_a_mistake_in_what_handles_a_missing_connection(first: str, blamed: bool) -> None:
    said = ["Traceback (most recent call last):", first, "", *["    x"] * 50,
            "During handling of the above exception, another exception occurred:", "",
            *_crash("TypeError: Console.print() got an unexpected keyword argument 'file'")]
    assert (clear_error(said, "demo chat") is not None) == blamed


@pytest.mark.parametrize(("readme", "own", "blamed"), [
    ("", ["demo-tools"], True), ("", ["Demo_Tools"], True),
    ("Run `poetry install --no-root`.", ["demo-tools"], False), ("", ["demo"], False)])
def test_poetry_finds_no_code_of_the_project(readme: str, own: list[str], blamed: bool) -> None:
    said = ["Installing the current project: demo-tools (2.0)", "",
            "Error: The current project could not be installed: No file/folder found for package demo-tools",
            "If you do not want to install the current project use --no-root."]
    assert (clear_error(said, "poetry install", readme=readme, own=own) is not None) == blamed


@pytest.mark.parametrize(("command", "blamed"), [
    ("pip install -e .", True), ("pip install --no-build-isolation -e .", False)])
def test_a_pyproject_that_setuptools_cannot_read(command: str, blamed: bool) -> None:
    said = ["  error: subprocess-exited-with-error", "      Traceback (most recent call last):",
            "      ValueError: invalid pyproject.toml config: `project.license`.",
            "      configuration error: `project.license` must be valid exactly by one definition",
            *["          - {type: string}"] * 20, "",
            "error: subprocess-exited-with-error", "",
            "\u00d7 Getting requirements to build editable did not run successfully."]
    kind = clear_error(said, command)
    assert (kind.what if kind else None) == (
        "its pyproject.toml isn't valid, so it can't be installed" if blamed else None)


def test_a_build_for_a_gpu_that_is_not_here() -> None:
    error = ["RuntimeError: hipcc was not found. Install ROCm/HIP to build demo.",
             "ERROR: Failed to build 'demo' when getting requirements to build wheel"]
    assert clear_error(error, "pip install demo") is None


@pytest.mark.parametrize(("command", "lead_in", "clear"), [
    ("pip install demo", "", True),
    ("pip install demo[db]  # (this only works in our network)", "", False),
    ("pip install demo[db]  # only for Python 3.12", "", True),
    ("pip install demo", "Stay in the virtual environment (venv) of your Big Server\ninstallation.", False),
    ("pip install demo", "Make a virtual environment for your project.", True),
])
def test_what_only_some_readers_have(command: str, lead_in: str, clear: bool) -> None:
    error = ["ERROR: No matching distribution found for inhouse"]
    assert (clear_error(error, command, lead_in=lead_in) is not None) is clear


def test_an_error_while_cleaning_up_is_not_the_reason() -> None:
    error = ["ValueError: Model path does not exist: x.gguf",
             "Exception ignored in: <function Llama.__del__ at 0x7f>",
             *_crash("AttributeError: 'Llama' object has no attribute 'sampler'")]
    assert clear_error(error, "demo run") is None


def test_a_module_name_that_python_cannot_have() -> None:
    def kind(name: str, readme: str = "") -> Kind | None:
        return clear_error([f"/usr/bin/python3: No module named {name}"], f"python -m {name}", readme=readme,
                           own={"my-demo"})
    assert (found := kind("my-demo")) and found.causes == {"folder", "a setup script"}
    assert kind("my-demo", "It is in `my-demo/`.") is None
    assert kind("my_demo") is None and (found := kind("other.server")) and found.causes


def test_node_packages_and_copied_settings_break_no_python_program() -> None:
    crash = clear_error(_crash("ModuleNotFoundError: No module named 'gone'"), "demo run")
    assert crash is not None
    assert not may_come_from(crash, ["npm install -g demo", "cp .env.example .env", "helm install demo ."])
    assert may_come_from(crash, ["mv setup.py.example setup.py"])
    assert may_come_from(crash, ["pip install demo"])


def test_an_import_by_installed_code_does_not_depend_on_the_folder() -> None:
    error = "ModuleNotFoundError: No module named 'gone'"
    installed, local = (clear_error(_crash(error, path), "demo") for path in (
        "/opt/lib/python3.12/site-packages/demo/cli.py", "/home/ubuntu/demo/cli.py"))
    assert installed and local and local.causes - installed.causes == {"folder"}


def test_a_module_that_only_windows_has() -> None:
    error = _crash("ModuleNotFoundError: No module named 'pythoncom'", "/x/site-packages/demo/a.py")
    assert clear_error(error, "demo", readme="Runs demos.") is not None
    assert clear_error(error, "demo", readme="It needs Windows.") is None


def test_an_option_that_the_command_needs() -> None:
    for error in ("demo lock: error: the following arguments are required: --password",
                  "Error: Missing option '--timeout' / '-t'.",
                  "error: --content or --content-file is required; it needs a title"):
        assert (found := clear_error([error], "demo lock")) and "option" in found.what
        assert clear_error([error], "demo lock [--force]") is None
    assert clear_error(["demo: error: the following arguments are required: file"], "demo") is None
    for error in ("Error: --service is required in non-interactive mode.",
                  "Aborted: --blid is required (or set the DEMO_BLID env var).",
                  "Error: --project is required. You can also set DEMO_PROJECT.",
                  "Error: --project is required; it can come from demo.toml"):
        assert clear_error([error], "demo lock") is None
    assert clear_error(["error: --key is required"], "demo lock", readme="Get a `--key` first.") is None


def test_an_option_that_cyclopts_does_not_know() -> None:
    found = clear_error(["│ Unknown option: --no-x. Did you mean --x?      │"], "demo sync --no-x")
    assert found is not None and found.what == "no such option or command"


def test_other_ways_to_get_the_project_do_not_mend_it() -> None:
    error = "ModuleNotFoundError: No module named 'gone'"
    crash = clear_error(_crash(error, "/x/site-packages/demo/a.py"), "demo")
    assert crash is not None
    for other in ("pip install --extra-index-url https://<host>/simple demo",
                  "pip install -i https://x.dev demo", "../env/env_<Name>.hcl",
                  "git clone <repo_url>.git\ncd <local_repo_folder>\npip install -e ."):
        assert not may_come_from(crash, [other], "demo", {"demo"}, "pip install demo"), other
    for other in ("git clone <repo_url>.git\ncd <folder>\npip install -e .",
                  "git clone <url>\ncd <plugin-repo>\npip install -e .",
                  "pip install -i https://x.dev gone"):
        assert may_come_from(crash, [other], "demo", {"demo"}, "pip install demo"), other


def test_a_package_that_was_published_without_its_code() -> None:
    error = ["Traceback (most recent call last):",
             '  File "/opt/python/current/bin/demo", line 3, in <module>',
             "    from demo.cli import main", "ModuleNotFoundError: No module named 'demo'"]
    assert clear_error(error, "demo", readme="pip install demo", own={"demo"}) is not None
    assert clear_error(error, "demo", readme="pip install demo, or pip install -e .", own={"demo"}) is None
    assert clear_error(error, "demo", readme="Runs demos.", own={"demo"}) is None


def test_a_value_in_quotes_that_is_no_choice() -> None:
    error = ["demo: error: argument command: invalid choice: 'select 1' (choose from query, create)"]
    assert clear_error(error, 'demo "select 1"') is not None
    assert clear_error(error, "demo $x") is None


def test_a_header_of_a_library_that_the_readme_names() -> None:
    error = ["a.c:9:10: fatal error: portaudio.h: No such file or directory",
             "ERROR: Failed building wheel for pyaudio", "error: failed-wheel-build-for-install"]
    assert clear_error(error, "pip install demo", readme="Plays sounds.") is not None
    assert clear_error(error, "pip install demo", readme="It also needs the PortAudio library:") is None
    error[0] = "  Could not find G2C_INCLUDE_DIR using the following files: grib2.h"
    assert clear_error(error, "pip install demo", readme="Reads files. Run: `x`") is not None
    assert clear_error(error, "pip install demo", readme="The NCEPLIBS-g2c library is required.") is None


def test_a_module_that_the_prose_has_the_reader_install() -> None:
    error = ['  File "/home/ubuntu/demo/serve.py", line 2, in <module>', "    import uvicorn",
             "ModuleNotFoundError: No module named 'uvicorn'"]
    for said in ("Install FastAPI, Uvicorn, or any other\nframework separately.",
                 "You have to install v1.2 of uvicorn yourself."):
        assert clear_error(error, "python serve.py", readme=said) is None, said
    for other in ("It runs on Uvicorn.", "Install it yourself. Uvicorn serves it.",
                  "To install it:\n\n- uvicorn", "```\nInstall uvicorn yourself\n```",
                  "Install all of it:\n\nUvicorn, or build it yourself."):
        assert clear_error(error, "python serve.py", readme=other) is not None, other


def test_setuptools_is_a_tool_like_any_other() -> None:
    error = ['  File "/home/ubuntu/demo/setup.py", line 1, in <module>',
             "ModuleNotFoundError: No module named 'setuptools'"]
    install = "```sh\npython setup.py install\n```\n"
    assert clear_error(error, "python setup.py install", readme=install, own={"demo"}) is not None
    assert clear_error(error, "python setup.py install", readme=f"`pip install demo`\n\n{install}",
                       own={"demo"}) is None


def test_a_host_that_cannot_be_reached() -> None:
    error = ["Err:1 https://example.org/apt ./ InRelease", "  Could not resolve 'example.org'",
             "E: Unable to locate package demo"]
    assert clear_error(error, "sudo apt install demo") is None
    assert clear_error(error[2:], "sudo apt install demo") is not None


def test_a_package_that_is_only_for_another_python() -> None:
    error = ["ERROR: Ignored the following versions that require a different python version: "
             "1.0 Requires-Python >=3.14",
             "ERROR: Could not find a version that satisfies the requirement x (from versions: none)",
             "ERROR: No matching distribution found for x"]
    assert (found := clear_error(error, "pip install x")) and "another Python version" in found.what
    assert (found := clear_error(error[1:], "pip install x")) and found.what == "package not found"
    for more in (["ERROR: No matching distribution found for x==9.9"],
                 [error[2], "ERROR: Could not find a version that satisfies y (from versions: 1)",
                  "ERROR: No matching distribution found for y"]):
        assert (found := clear_error([*error[:2], *more], "pip install x")) and "not found" in found.what


def test_a_header_whose_name_only_comes_up() -> None:
    for header, readme in (("numpy/arrayobject.h", "Fast numpy arrays."),
                           ("Python.h", "Requires Python 3.9+."),
                           ("version.h", "Shows the version.")):
        error = [f"a.c:9:10: fatal error: {header}: No such file or directory",
                 "ERROR: Failed building wheel for x"]
        assert clear_error(error, "pip install demo", readme=readme) is not None, header


def test_an_option_that_the_readme_names_or_only_the_reader_has() -> None:
    for error in ("Error: Missing option '--{}'.", "demo: error: the following arguments are required: --{}"):
        assert clear_error([error.format("size")], "demo run", readme="Runs.") is not None
        assert clear_error([error.format("size")], "demo run", readme="Pass `--size` for more.") is None
        assert clear_error([error.format("api-key")], "demo run", readme="Runs.") is not None
        assert clear_error([error.format("api-key")], "demo run", readme="Set DEMO_API_KEY first.") is None


def test_a_package_without_main_in_a_folder_that_unrot_does_not_follow() -> None:
    error = ["python3: No module named app.__main__; 'app' is a package and cannot be directly executed"]
    assert clear_error(error, "python -m app", readme="x") is not None
    assert clear_error(error, "python -m app", readme="x", lead_in="In the `web` folder, run:") is None
    assert clear_error(error, "python -m app", readme="Look at app/cli.py") is None


@pytest.mark.parametrize(("text", "works"), [
    ("```sh\npip install .\n```", True), ("```sh\ncd demo && pip install .\n```", True),
    ("Run `pip install .`", True),
    ("```\nRUN pip install .\n```", False), ("Don't run `pip install .`", False),
    ("```sh\ncd ../other && pip install .\n```", False),
    ("## Contributing\n\n```sh\npip install .\n```", False),
])
def test_pip_from_the_clone(text, works) -> None:
    assert pip_works(text, {"demo"}) is works


def test_a_build_that_a_package_from_apt_saves() -> None:
    error = ["ERROR: Failed to build 'pygobject' when installing build dependencies for pygobject"]
    assert clear_error(error, "pip install demo", readme="pip install demo") is not None
    assert clear_error(error, "pip install demo", readme="sudo apt install python3-gi python3-pip") is None
    other = ["ERROR: Failed to build 'numpy' when installing build dependencies for numpy"]
    assert clear_error(other, "pip install demo", readme="sudo apt install python3-gi") is not None


@pytest.mark.parametrize(("text", "works"), [
    ("Install with pipx (or `pip install` inside a venv)", True),
    ("or pip install it in a virtual environment", True),
    ("Not on PyPI yet: clone it, or pip install in a venv", False),
    ("```sh\npython -m pip install .\n```", True), ("pip install -e .", False), ("pip install .[dev]", False),
    ("Don't `pip install` in a venv", False), ("Don't use sudo or pip install in a venv.", False),
    ("pip install other", False),
])
def test_pip_in_an_environment_of_your_own(text: str, works: bool) -> None:
    assert pip_works(text, {"demo"}) is works


def test_an_installed_module_that_refuses_to_be_imported() -> None:
    def crash(error: str, path: str = "/opt/lib/python3.12/site-packages/parser/old.py",
              where: str = "<module>") -> Kind | None:
        return clear_error(["Traceback (most recent call last):", f'  File "{path}", line 13, in {where}',
                            "    raise ImportError(MESSAGE)", error], "demo build")
    gone = "ImportError: 'parser.old' is removed in version 1.0."
    assert (found := crash(gone)) and "folder" not in found.causes
    assert crash(gone, "/home/ubuntu/demo/old.py") is None
    assert crash(gone, where="load") is None
    for other in ("demo needs an extra, see the docs", "Python 3.13 or newer is required",
                  "This module is only supported on Windows.", "Could not find ffmpeg",
                  "ROCm runtime missing", "Python versions below 3.13 are no longer supported",
                  "SQLite 3.30 is no longer supported", "Support for 32-bit was removed",
                  "Support for this platform was removed"):
        assert crash(f"ImportError: {other}") is None


@pytest.mark.parametrize(("command", "has", "wrong"), [
    ("my_demo", ("my-demo",), True), ("demo", ("demo-mcp",), True), ("demo-cli", ("demo",), True),
    ("datasette", ("datasette-apps",), False), ("poetry", ("poetry",), False),
    ("demo-desktop", ("demo",), False),
    ("demo", ("demo", "demo-mcp"), False), ("demo", ("other",), False), ("demo", (), False),
    ("dem", ("demo",), False), ("demo-work-search", ("search-work", "other"), True),
    ("demo-search", ("search-work",), False), ("search-work", ("demo-search", "demo-work"), False),
    ("tree-sitter", ("tree-sitter-demo",), False), ("redis-server", ("redis-server-manager",), False),
])
def test_misnamed_commands(command: str, has: tuple[str, ...], wrong: bool) -> None:
    assert misnames(command, has) is wrong


@pytest.mark.parametrize(("readme", "requires", "minor"), [
    ("Requires Python 3.13 or newer.", ">=3.13", 13), ("Python 3.14+", ">=3.14", 14),
    ("Python 3.9 to 3.11", ">=3.9,<3.12", 11), ("Requires Python 3.13+.", ">=3.10", None),
    ("Requires Python 3.13+.", "", None), ("Runs anywhere.", ">=3.13", None),
    ("Python 3.10+", ">=3.10", None),
])
def test_the_python_that_a_reader_gets_first(readme: str, requires: str, minor: int | None) -> None:
    assert python_for(readme, requires, 12) == minor


def test_whether_a_requires_python_allows_a_python() -> None:
    for requires in ("", "*", ">=3.9", ">=3.9,<4.0", ">= 3.8, !=3.9.*", "==3.12.*", "^3.9", "^2.7 || ^3.6",
                     "~=3.11", "~3.12", ">=3.10.12,<3.13,!=3.11.0", "!=3.12.1", ">=3"):
        assert allows(requires, 12), requires
    for requires in ("==3.11.*", ">=3.13", "^3.13", "~3.11", "~=3.11.0", ">=3.9,<3.12", "!=3.12.*", "<3",
                     ">=3.12.9", "==3.12", "<=3.12", "^2.7", "some words"):
        assert not allows(requires, 12), requires
    # As pip reads it, 3.12.3 > 3.12. Only npm takes that for 3.13.
    assert allows(">3.12", 12) and allows(">3.12.0", 12) and allows(">3.11,<4", 12)
    assert not allows(">3.12.5", 12) and not allows("<=3.12", 12) and not allows(">3.13", 12)


@pytest.mark.parametrize(("readme", "output", "command"), [
    ("\n" * 200_000, "error: No virtual environment found", "uv pip install demo"),
    ("pytorch " * 25_000, "ModuleNotFoundError: No module named 'torch'", "python -c 'import torch'"),
    ("install " * 25_000, "ModuleNotFoundError: No module named 'torch'", "python -c 'import torch'"),
    ("", "0" * 65_000, "demo x"),
    ("", ":" * 65_000, "demo x"),
    ("", "\n" * 65_000 + "x", "demo x"),
])
def test_a_text_built_to_be_slow(readme: str, output: str, command: str) -> None:
    md = f"# demo\n\n```sh\n{command}\n```\n{readme}\nend\n"
    steps = prepare_all(parse(md), md)
    with cpu_limit(2):
        report.build("README.md", steps, {0: BlockResult(1, output + "\n", 1, 0.1)}, markdown=md,
                     own={"demo"}, python=12, strict=True)


def test_the_words_about_pytorch_and_a_venv() -> None:
    for text, found in (("Get PyTorch 2", True), ("pytorch, then install", True),
                        ("install the\tpytorch", True),
                        ("2 install", False), ("pytorch\n2", False), ("install\npytorch", False),
                        ("install pytorchx pytorch", True), ("xpytorch 2", False)):
        assert (evidence._PYTORCH.search(text) is not None) is found, text
    for text, found in (("\n \nCreate a venv", True), ("\n \n # Create a venv", False),
                        ("#\nmake a venv", True)):
        assert (evidence._MAKES_A_VENV.search(text) is not None) is found, text


@pytest.mark.parametrize(("output", "command", "what"), [
    ("error: unknown option '--limit'\n(Did you mean --lines?)", "demo count --limit 5",
     "no such option or command"),
    ("error: unknown command 'cuont'", "demo cuont", "no such option or command"),
    ("error: 'tokens.Reader' object has no attribute 'cut'", "demo x",
     "the installed versions don't fit together"),
    ("AttributeError: 'tokens.Reader' object has no attribute 'cut'. Did you mean: 'uncut'?", "demo x",
     "the installed versions don't fit together"),
    ("error: 'NoneType' object has no attribute 'cut'", "demo x", None),
    ("error: Failed to parse: `demo[a,`\n  cause: Missing closing bracket (expected ']', found end)",
     "uv add demo[a, b]", "pip can't read what it should install"),
    ("Usage: demo init [OPTIONS] NAME\n\nError: Missing argument 'NAME'.", "demo init",
     "the command needs an argument that isn't there"),
    ("\u2502 Missing argument 'name'.  \u2502", "uv run demo init",
     "the command needs an argument that isn't there"),
    ("error: missing required argument 'name'", "demo init",
     "the command needs an argument that isn't there"),
    # Only what the program is called.
    ("demo: error: the following arguments are required: command", "demo", None),
    ("demo: error: the following arguments are required: command", "pipx run demo", None),
    ("demo: error: the following arguments are required: command", "uvx demo  # its commands", None),
])
def test_errors_that_name_the_mistake(output: str, command: str, what: str | None) -> None:
    assert _what(output, command) == what


def test_a_command_that_is_shown_in_full_elsewhere_lacks_nothing() -> None:
    lacks = "Error: Missing argument 'NAME'."
    assert _what(lacks, "demo init", readme="demo init\ndemo init  # asks for more\n") is not None
    assert _what(lacks, "demo init", readme="demo init\n\nThen `demo init my-app`.\n") is None


@pytest.mark.parametrize(("command", "readme", "clear"), [
    ("demo get $(demo list | head -1)", "", False),
    ("demo list | xargs demo get", "", False),
    ("python train.py", "", False),
    ("uv run python3 train.py  # train it", "", False),
    ("python train.py small", "", True),
    ("demo show  # show one", "demo new  # make one\n$ demo show  # show one\n", False),
    ("demo show", "demo new\ndemo show\ndemo rm\n", False),
    ("demo show", "demo new\ndemo show\n", True),
    ("demo show  # show one", "demo show  # show one\n\ndemo rm  # delete one\n", True),
    ("demo show  # show one", "cd x  # there\ndemo show  # show one\n", True),
])
def test_an_argument_that_is_left_out_on_purpose(command: str, readme: str, clear: bool) -> None:
    lacks = "demo: error: the following arguments are required: name"
    assert (_what(lacks, command, readme=readme) is not None) is clear


@pytest.mark.parametrize(("error", "file", "clear"), [
    ("TypeError: Engine.run() missing 2 required positional arguments: 'a' and 'b'", "demo_x/cli.py", True),
    ("TypeError: Engine.run() missing 2 required positional arguments: 'a' and 'b'", "other/cli.py", False),
    ("NotImplementedError", "demo_x/jobs.py", True),
    ("NotImplementedError", "other/jobs.py", False),
    ("NotImplementedError: CUDA is not available", "demo_x/jobs.py", False),
])
def test_a_call_that_can_never_work(error: str, file: str, clear: bool) -> None:
    out = ("Traceback (most recent call last):\n"
           f'  File "/opt/lib/python3.12/site-packages/{file}", line 3, in run\n    go()\n{error}')
    assert (_what(out, "demo-x go", own={"demo-x"}) == "its own code has a mistake") is clear


@pytest.mark.parametrize(("file", "clear"), [
    ("/home/me/demo/demo/cli.py", True),
    ("/home/me/demo/src/demo/jobs/cli.py", True),
    ("/home/me/demo/.venv/lib/python3.12/site-packages/demo/cli.py", True),
    ("/home/me/demo/.venv/lib/python3.12/site-packages/other/x.py", False),
    ("/home/me/demo/.venv/lib/python3.12/site-packages/demo_other/demo/x.py", False),
    ("/home/me/demo/x.py", False),
    ("/home/me/demo/examples/x.py", False),
])
def test_whose_code_a_call_is_in(file: str, clear: bool) -> None:
    out = ('Traceback (most recent call last):\n'
           '  File "/home/me/demo/demo/cli.py", line 9, in main\n    x()\n'
           f'  File "{file}", line 3, in run\n    go()\nNotImplementedError')
    assert (_what(out, "demo go", own={"demo"}) == "its own code has a mistake") is clear


@pytest.mark.parametrize(("text", "ran", "found"), [
    ("pip install demo\nuv tool install -U demo\npip install 'demo>=1.0'", "", False),
    ("$ pip install 'demo[all]'", "pip install 'demo[all]'", False),
    ("pip install 'demo[cli]'", "", True),
    ("pip install demo-cli", "", True),
    ("`pip install demo` or `brew install demo`", "", True),
    ("conda install -c conda-forge demo", "", True),
    ("npm install -g @x/demo", "", True),
    ("curl -fsSL https://demo.dev/install.sh | sh", "", True),
    ("Get it from [here](https://github.com/x/demo/releases).", "", True),
    ("The program is a separate Rust binary.", "", True),
    ("alias demo='x run'", "", True),
    ("demo() { x run \"$@\"; }", "", True),
    ("cd demo\nmake install", "", True),
    ("brew install other\ndemo run -o demo.json", "", False),
])
def test_other_ways_to_get_a_command(text: str, ran: str, found: bool) -> None:
    assert comes_otherwise("demo", text, ran) is found


def test_the_name_of_a_folder_is_no_pattern() -> None:
    out = "error: No virtual environment found; run `uv venv` to create an environment"
    for name in "demo(1", "demo[", "*demo", "demo\\", "demo (1)", "g++", "Demo_x.y":
        assert _what(out, "uv pip install x", own={name}) is not None, name
        assert _what(out, "uv pip install x", own={name}, readme=f"pip install {name}") is None, name
        assert not pip_installs(name, "pip install demo g"), name
    assert pip_installs("demo-x.y", "pip install Demo_x-y")
    assert not pip_installs("demo.x", "pip install demo1x")
    out = "Package `demo(1` does not provide any executables."
    assert _what(out, "uvx x", readme='```toml\nname = "demo(1"\n```') is None


def test_long_lines_take_no_time() -> None:
    n = 20_000
    gone = ["ModuleNotFoundError: No module named 'demo'"]
    with cpu_limit(10):
        for text in ("npm install ", "pip install -x ", "separate a b ", "-o "):
            assert not comes_otherwise("demo", text * n)
        for text in ("A=;", "A=b;A=b "):
            assert clear_error(gone, text * n, own={"demo"}) is None
        assert clear_error([f"error: Failed to parse: `{'a[' * n}"], "uv add x") is None
        assert clear_error([f'  File "{"/site-packages/" * n}", line 3, in x', "NotImplementedError"],
                           "demo x", own={"demo"}) is None


_NO_MODULE = ("/opt/bin/python: Error while finding module specification for 'demo.cli' "
              "(ModuleNotFoundError: No module named '{}')")


@pytest.mark.parametrize(("output", "command", "ran", "readme", "what"), [
    (_NO_MODULE.format("demo"), "python -m demo.cli", "pip install demo", "",
     "the installed package has no module of that name"),
    (_NO_MODULE.format("demo.cli"), "python -m demo.cli",
     "$ python -m pip install 'demo[x]'", "",
     "the installed package has no module of that name"),
    ("ModuleNotFoundError: No module named 'demo'", 'python -c "import demo"', "pip install -U demo", "",
     "the installed package has no module of that name"),
    # It isn't installed, or not where this Python is.
    (_NO_MODULE.format("demo"), "uv run python -m demo.cli", "pip install demo", "", None),
    (_NO_MODULE.format("demo"), "python -m demo.cli", "pip install other", "", None),
    (_NO_MODULE.format("demo"), "python -m demo.cli", "v/bin/pip install demo", "", None),
    (_NO_MODULE.format("demo"), "python -m demo.cli", "pip install demo\ndeactivate", "", None),
    # A part that is compiled, a folder of the repo, and an error that the README shows.
    (_NO_MODULE.format("demo._core"), "python -m demo.cli", "pip install demo", "", None),
    (_NO_MODULE.format("demo.cli"), "python -m demo.cli", "pip install demo",
     "see `demo/cli.py`", None),
    ("ModuleNotFoundError: No module named 'demo'", 'python -c "import demo"', "uv tool install demo",
     "ModuleNotFoundError: No module named 'demo'", None),
    ("ModuleNotFoundError: No module named 'demo'", 'python -c "import demo"', "uv tool install demo", "",
     "installed only as a tool of its own, where Python doesn't find it"),
    ("ModuleNotFoundError: No module named 'demo'", 'python -c "import demo"', "pipx install demo",
     "Or `pip install demo`.", None),
    ("ModuleNotFoundError: No module named 'demo'", 'python -c "import demo"', "pipx install demo",
     "uv sync", None),
    ("ModuleNotFoundError: No module named 'demo'", "python app.py", "pip install demo", "", None),
    # The project's own folder, where unrot runs it, has the source without what pip would build.
    ('  File "/home/ubuntu/demo/demo/__init__.py", line 4, in <module>\n'
     "ModuleNotFoundError: No module named 'demo.posix'", 'python -c "import demo"', "pip install demo", "",
     None),
])
def test_the_projects_own_module_isnt_there(output, command, ran, readme, what) -> None:
    assert _what(output, command, ran=ran, readme=readme, own={"demo"}) == what


def test_a_make_target_that_a_clone_does_not_have() -> None:
    gone = "Cloning into 'tools'...\nmake: *** No rule to make target 'setup'.  Stop."
    clone = "git clone --depth 1 https://github.com/o/tools.git\ncd tools\n# then"
    what = "the project that it clones has no such make target"
    assert _what(gone, "make setup", above=clone) == what
    for above in ("cd tools", "git clone https://github.com/o/tools", clone.replace('cd tools', 'cd ..')):
        assert _what(gone, "make setup", above=above) != what
    assert _what(gone, "make setup", above=clone, own={"tools"}) != what


@pytest.mark.parametrize(("target", "readme", "clear"), [
    ("~/.bash_completion.d/demo", "", True),
    ("$HOME/.local/share/bash-completion/completions/demo  # bash", "", True),
    ("~/.bash_completion.d/demo", "mkdir -p ~/.bash_completion.d", False),
    ("~/.config/fish/completions/demo.fish", "", False),  # fish makes it
    ("out/demo", "", False),
])
def test_a_folder_that_nobody_has_made(target: str, readme: str, clear: bool) -> None:
    path = target.split(" ")[0].replace("~", "/home/me").replace("$HOME", "/home/me")
    out = f"/tmp/unrot/block_1.sh: line 1: {path}: No such file or directory"
    what = _what(out, f"demo completions bash > {target}", readme=readme)
    assert (what == "it writes into a folder that nobody has made") is clear


def test_what_an_import_error_can_come_from() -> None:
    crash = clear_error(['  File "/opt/lib/python3.12/site-packages/demo/a.py", line 3, in <module>',
                         "ModuleNotFoundError: No module named 'gone.x'"], "demo")
    assert crash is not None and crash.sure
    for undone, may in (("sudo apt install demod\nsudo systemctl start demod", False),
                        ("uvx tool install demo", False), ("cargo install tectonic", False),
                        ("sudo apt install python3-gone", True),
                        ("uvx pip install gone", True), ("pip install gone", True)):
        assert may_come_from(crash, [undone], "demo") is may, undone
    assert not may_come_from(crash, ["demo build ."], "uv run --extra web demo serve")
    assert not may_come_from(crash, ["demo build ."], "python -m demo serve")
    assert may_come_from(BUILD, ["sudo apt install libdemo-dev"])


@pytest.mark.parametrize(("script", "only"), [
    ("demo count path/to/file.txt", True),
    ("$ uv run demo list --json\n$ cat x.txt", True),
    ("demo build path/to/dir", False),
    ("demo count x > counts.txt", False),
    ("demo list --output x.json", False),
    ("demo count x\ncd web", False),
    ("export A=1", False),
    ("pip list", False),
    ("", False),
])
def test_commands_that_only_tell_something(script: str, only: bool) -> None:
    assert only_tells(script) is only


def test_go_run_in_a_library() -> None:
    error = ["package example.com/demo is not a main package"]
    shows = "```go\npackage main\n```\n"
    assert clear_error(error, "go run .") is not None
    assert clear_error(error, "go run .", readme=shows) is None  # it is for that program
    assert clear_error(error, "go install example.com/demo@latest", readme=shows) is not None


@pytest.mark.parametrize("undone", [
    "python setup.py install", "python3 install.py --all", "demo init", "hf auth login",
    "sudo apt install ./demo_1_all.deb",
])
def test_what_a_package_index_does_not_depend_on(undone: str) -> None:
    for output in ("ERROR: No matching distribution found for gone", "E: Unable to locate package gone"):
        kind = clear_error([output], "pip install gone")
        assert kind is not None and not may_come_from(kind, [undone])
        assert may_come_from(kind, [undone, "curl https://x.io/setup | sh"])


@pytest.mark.parametrize("undone", [
    "sudo dpkg -i /tmp/ros2-apt-source.deb", "sudo apt-add-repository ppa:o/x", "npm adduser",
    "sudo /usr/share/demo/pgdg/apt.demo.org.sh", "sudo ./demo.sh 21", "sudo bash demo.sh 21", "./add-repo",
    "demo configure --token abc", "demo auth --license abc", "jf pip-config --server <id>",
    "echo 'machine x.io login me' >> ~/.netrc",
])
def test_what_changes_where_packages_come_from(undone: str) -> None:
    kind = clear_error(["E: Unable to locate package gone"], "apt install gone")
    assert kind is not None and may_come_from(kind, [undone])


def test_a_package_that_the_readme_calls_unpublished() -> None:
    out = "ERROR: No matching distribution found for demo"
    assert _what(out, "pip install demo") == "package not found"
    assert _what(out, "pip install demo", above="# Not yet released") is None
    for says, clear in (
            ("It isn't on PyPI yet, but soon:", False), ("The package hasn\u2019t been published:", False),
            ("It has not been released to PyPI yet.", False), ("After the first release:", False),
            ("Once it's on PyPI:", False), ("It will be published to PyPI:", False),
            ("It is released on PyPI:", True), ("It isn't on conda-forge yet, so use PyPI:", True),
            ("It isn't published on conda-forge yet, so use pip:", True),
            ("The Docker image isn't published yet. Use pip:", True),
            ("The unreleased features are in here:", True), ("`demo` isn't published yet:", False),
            ("demo is unreleased:", False), ("After the first run:", True),
            ("Released after the first release candidate:", True)):
        assert (_what(out, "pip install demo", lead_in=says) is not None) is clear, says


def test_removing_what_was_never_installed() -> None:
    error = "Reading state information...\nE: Unable to locate package demo"
    for command in ("sudo apt remove demo", "sudo apt-get purge -y demo", "apt-get -y autoremove demo"):
        assert _what(error, command) is None, command
    for command in ("sudo apt install demo", "apt remove demo && apt install demo", "apt install remove",
                    "apt-get install -y demo && apt-get autoremove -y",
                    "apt install demo  # undo: apt remove demo"):
        assert _what(error, command) == "package not found", command


def test_an_apt_source_that_only_the_text_has_the_reader_add() -> None:
    gone = "E: Unable to locate package demo"
    for says, clear in (("Set up the [Acme repository](https://x.dev) first, then:", False),
                        ("Follow its repository setup instructions before running:", False),
                        ("Add our PPA:", False), ("You don't have to add a repository:", True),
                        ("It has been added to the official Ubuntu repositories:", True),
                        ("It was added to the [Ubuntu repository](https://x.dev):", True),
                        ("## Setting up the repository", True), ("Add the repository to your PATH:", True),
                        ("Clone the repository, then:", True), ("On Ubuntu:", True)):
        assert (_what(gone, "sudo apt install demo", lead_in=says) is not None) is clear, says
    for added in ("sudo add-apt-repository ppa:acme/demo", "echo x | tee /etc/apt/sources.list.d/x.list"):
        assert _what(gone, "sudo apt install demo", lead_in="Add our PPA:", ran=added), added
    assert _what("ERROR: No matching distribution found for demo", lead_in="Add our PPA:")


@pytest.mark.parametrize(("command", "error", "before", "name"), [
    ("uvx --with my-package demo read my-package", "demo: error: distribution 'my-package' has no plugin", "",
     "my-package"),
    ("pytest --demo-module=my_package", "ERROR: Module 'my_package' not found (no 'my_package/' here).",
     "pip install demo", "my_package"),
    # It was made, or may have been under another name; or the error is about something else.
    ("demo load my-plugin", "Error: my-plugin not found", "demo plugin new myplugin", None),
    ("demo new my-app", "Error: template for my-app not found", "", None),
    ("demo --fast my-app", "Error: no such option: --fast", "", None),
    ("demo run my-app", "Error: config.toml not found", "", None),
    ("demo run my-app", "Error: my-app-base not found", "", None),
    ("cd my-app", "bash: cd: my-app: No such file or directory", "", None),
    ("demo run other-app", "Error: other-app not found", "", None),
])
def test_a_command_on_a_package_of_the_readers(
        command: str, error: str, before: str, name: str | None) -> None:
    assert evidence.given_readers_package(command, ["Starting", error], before, {"demo"}) == name


@pytest.mark.parametrize(("name", "clear"), [
    ("myplugin", False), ("my-package", False), ("demo-my-tool", False), ("your_module", False),
    ("mypy-plugin", True), ("mylibs", True), ("mytorch", True), ("demo-plugin", True)])
def test_a_package_that_only_its_writer_has(name: str, clear: bool) -> None:
    assert evidence.is_readers_package(name) is not clear
    pip = f"ERROR: No matching distribution found for {name}"
    npm = f"npm error code E404\nnpm error 404\nnpm error 404  '{name}@*' is not in this registry."
    assert (_what(pip, f"pip install {name}") is not None) is clear
    assert (_what(npm, f"npm install {name}") is not None) is clear
    # The project's own, or one that something else asks for.
    assert _what(pip, f"pip install {name}", own={name})
    assert _what(pip, "pip install demo")


@pytest.mark.parametrize("command", [
    "pip install --find-links dist demo", "pip install --no-index --find-links=dist demo",
    "python -m pip install -f dist demo",
])
def test_a_package_from_a_folder_may_need_a_build(command: str) -> None:
    kind = clear_error(["ERROR: No matching distribution found for demo"], command)
    assert kind is not None
    for undone in ("python setup.py bdist_wheel", "sh release.sh", "uv build", "python -m build",
                   "pip wheel ."):
        assert may_come_from(kind, [undone], command)
        assert may_come_from(kind, [undone], "pip install demo") is undone.endswith(".sh")


@pytest.mark.parametrize(("ran", "to", "between", "clear"), [
    ("git clone https://x.io/o/Unzip.git", "Unzip-main", "```\n\n```sh\n", True),
    ("git clone https://x.io/o/demo", "demo-master", "```\n2. Move to its folder:\n```sh\n# here\n", True),
    ("git clone https://x.io/o/demo-app", "demo", "```\n\n```sh\n", False),
    ("git clone https://x.io/o/demo", "demo-data", "```\n\n```sh\n", False),
    ("git clone https://x.io/o/demo.git\ncd demo", "demo-main", "```\n\n```sh\n", False),
    ("git clone https://x.io/o/demo.git here", "demo-main", "```\n\n```sh\n", False),
    ("git clone https://x.io/o/demo", "demo-main", "```\nOr download the ZIP:\n```sh\n", False),
    ("git clone https://x.io/o/demo", "demo-main", "```\nGo into the folder:\n```sh\n", False),
    ("git clone https://x.io/o/demo", "demo-main", "```\nIf you have the release archive:\n```sh\n", False),
    ("git clone https://x.io/o/demo", "demo-main", "```\nWith the tarball:\n```sh\n", False),
    ("git clone https://x.io/o/demo", "demo-main", "./x.sh\n```\n\n```sh\n", False),  # left out
    ("git clone https://x.io/o/demo", "demo-main", "```\n```bat\nx\n```\n```sh\n", False),  # skipped
])
def test_a_clone_under_another_name(ran: str, to: str, between: str, clear: bool) -> None:
    out = f"/tmp/x.sh: line 1: cd: {to}: No such file or directory"
    readme = f"```sh\n{ran}\n{between}cd {to}\n```\n"
    what = _what(out, f"cd {to}", ran=ran, readme=readme)
    assert (what == "wrong folder after its own `git clone`") is clear
    if clear:
        assert _what(out, f"cd {to}", ran=ran, readme=f"Or get the ZIP file.\n{readme}") is None


_IN_THE_PACKAGE = ['  File "/opt/lib/python3.12/site-packages/demo/a.py", line 3, in <module>',
                   "ImportError: cannot import name 'gone' from 'other' (/opt/lib/x.py)"]


@pytest.mark.parametrize(("undone", "may"), [
    # The same package again, in another way: that it doesn't start isn't for want of this.
    ("git clone <url>\ncd demo\npip install -r requirements.txt\npip install -e .", False),
    ("cd demo/python\npip install -e '.[dev]'", True), ("pip install -r dev-requirements.txt", True),
    ("python -m venv x\nsource x/bin/activate\npip install -U demo", False),
    ("uv tool install demo", False),
    ("other init -i", False), ("other configure", False),
    # But for what may bring something else, or another version of it.
    ("pip install 'demo[gui]'", True), ("pip install demo==1.0", True), ("pip install demo other", True),
    ("pip install git+https://github.com/o/demo.git", True), ("pip install demo-sdk", True),
    ("virtualenv -p python3.8 x\nsource x/bin/activate", True), ("uv venv -p 3.9", True),
    ("mkvirtualenv -p python3.8 x", True), ("python3.8 -m venv x", True), ("mkdir -p x", False),
    ("pip install demo[device]", True), ("pip install demo[docs]", True), ("demo self update", True),
    ("demo install-deps", True), ("pipx inject demo other", True),
    ("cd demo/server\npip install -e .", True), ("cd ../server && pip install .", True),
    ("pip install -r requirements.txt", True),
    ("cd packages/other\npip install -e .", True), ("pip install -e .\npip install other", True),
    ("conda create -n x python=3.10\nconda activate x\npip install -e .", True), ("make install", True),
    ("git clone -b next <url>\ncd demo\npip install -e .", True), ("python3 -m pip install -e .", False),
    ("demo setup", True), ("demo bootstrap", True), ("engine download x", True), ("buf generate", True),
    ("maturin develop", True), ("demo runs download-3", False),
    ("other setup", True), ("./other init", True), ("pip install -c constraints.txt demo", True),
])
def test_another_way_to_install_what_is_installed(undone: str, may: bool) -> None:
    crash = clear_error(_IN_THE_PACKAGE, "demo run")
    assert crash is not None and crash.sure
    assert may_come_from(crash, [undone], "demo run", {"demo", "demo-sdk"}, "$ pip install demo") is may
    if "dev]" in undone or "dev-" in undone:  # another program may need it, but no user the project's own
        assert not may_come_from(crash, [undone], "demo run", {"demo"}, "pip install demo", [undone])
        assert may_come_from(crash, [undone], "other run", {"demo"}, "pip install demo", [undone])
    if "install" in undone and "other" not in undone:  # none of it is there yet
        assert may_come_from(crash, [undone], "demo run", {"demo"}, "pip install else")


@pytest.mark.parametrize(("ran", "command", "undone", "may"), [
    # The source that is there did without these steps.
    ("pip install .", "demo run", "make deps\npip install .", True),
    ("pip install .", "demo run", "git submodule update --init\npip install .", True),
    ("pip install .", "demo run", "pip install -r requirements-gpu.txt\npip install .", True),
    ("pip install .", "demo run", "git clone <url>\ncd demo\npip install -e .", False),
    ("pip install demo", "demo run", "make deps\npip install .", False),
    # An extra for developers, which the command is about.
    ("pip install demo", "demo docs", "pip install demo[docs]", True),
    ("pip install demo", "demo test x", "pip install demo[testing]", True),
    ("pip install demo", "demo docs", "pip install -r requirements-docs.txt", True),
    ("pip install demo", "demo docs", "pip install demo[dev,test]", False),
    ("pip install demo[docs]", "demo docs", "pip install demo[docs]", False),
    # Another package of the same project.
    ("cd demo/core && pip install .", "demo run", "cd ../server\npip install -e .", True),
    ("pip install demo-sdk", "demo run", "pip install demo", True),
    ("pip install .", "demo run", "pip install demo", True),  # which of the two is it?
])
def test_what_the_other_way_to_install_it_may_add(ran: str, command: str, undone: str, may: bool) -> None:
    crash = clear_error(_IN_THE_PACKAGE, command)
    assert crash is not None
    assert may_come_from(crash, [undone], command, {"demo", "demo-sdk"}, ran, [undone]) is may


def test_an_extra_for_developers_that_users_are_offered() -> None:
    error = "\n".join([_IN_THE_PACKAGE[0], "ModuleNotFoundError: No module named 'gone'"])
    for title, status in (("Live reload", "couldn't-verify"), ("Contributing", "fail")):
        md = ("# demo\n\n```sh\npip install demo\n```\n\n"
              f"## {title}\n\n```sh\npip install 'demo[dev]'\n```\n\n"
              "## Usage\n\n```sh\ndemo serve --reload\n```\n")
        steps = prepare_all(parse(md), md, own={"demo"})
        results = {0: BlockResult(0, "", None, 0.1), 1: BlockResult(1, "boom", 1, 0.1),
                   2: BlockResult(1, error, 1, 0.1)}
        assert report.build("README.md", steps, results, markdown=md, own={"demo"}).blocks[2].status == status


def test_what_an_error_of_the_installed_program_can_come_from() -> None:
    mistake = clear_error([_IN_THE_PACKAGE[0], "NameError: name 'Gone' is not defined"], "demo run")
    option = clear_error(["Error: No such option '--old'."], "demo run --old")
    command = clear_error(["Error: No such command 'old'."], "demo old")
    pipx = clear_error(["pipx: error: unrecognized arguments: --old"], "pipx install --old demo")
    assert mistake and option and command and pipx
    ran = "pip install demo[web]"
    for kind, line, undone, may in (
            (mistake, "demo run", "pip install demo[all]", True),  # `torch`, imported only if it's there
            (mistake, "demo run", "pip install demo[web]", False),
            (mistake, "demo run", "pip install -r requirements.txt", True),
            (option, "demo run --old", "conda env create -f x.yml\nconda activate x", False),
            (option, "demo run --old", "conda create -n x python=3.14", True),
            (option, "demo run --old", "pip install -U demo", False),
            (command, "demo old", "pip install demo[web]", False),
            (command, "demo old", "pip install demo[all]", True),
            (command, "demo old", "demo task update 3", False), (command, "demo old", "demo update", True),
            (command, "demo old", "demo library install x", True),
            (command, "demo old", "# The plugin system\ndemo list", False),
            (command, "demo old", "demo list --plugins x", True),
            (command, "demo old", "cat > demo.toml <<EOF\n[plugins]\nold = true\nEOF", True),
            (command, "demo old", "export DEMO_PLUGINS=old", True),
            (command, "demo old", "demo list  # no plugin", False),
            (command, "demo old", "demo self update", True),
            (option, "demo run --old", "demo self upgrade", True),
            (option, "demo run --old", "demo self update", True),
            (option, "demo run --old", "pip install git+https://x.io/o/demo", True),
            (option, "demo run --old", "uv venv -p 3.9", True),
            (pipx, "pipx install --old demo", "pip install -U demo", True)):
        assert may_come_from(kind, [undone], line, {"demo"}, ran) is may, undone


@pytest.mark.parametrize(("readme", "clear"), [
    ("", True), ("The path of a file.", True), (".venv/bin/python -m pytest", True),
    ("# .\\.venv\\Scripts\\python.exe -m pip install demo", True),
    ("Then activate it.", False), ("Add it to your PATH.", False), ("Run .venv/bin/demo", False),
    ("Or `pip install demo`.", False), ("Or `uv tool install demo`.", False),
    ("Allow `direnv` to load it.", False), ("Prefix them: `uv run demo init`.", False),
    ("Put the folder on your path.", False), ("Give the path to a file.", True),
    ("Choose it as the interpreter in VS Code.", False),
    ("The commands below are in `.venv/bin`.", False), ("With the environment active, run:", False),
    ("Inside the venv:", False), ("cd .venv/bin", False), ("Then copy it to /usr/local/bin.", False),
    ("Or `brew install demo`.", False), ("Set the environment variable DEMO.", True),
    ("[![x](https://x.io/v.svg)](https://github.com/o/demo/releases)", True), ("#!/bin/sh", True),
    ('<a href="https://github.com/o/demo/releases">Releases</a>', True),
    ("Or download it from https://github.com/o/demo/releases.", False),
])
def test_a_command_in_an_environment_that_nothing_activates(readme: str, clear: bool) -> None:
    ran = "python -m venv .venv && .venv/bin/python -m pip install demo"
    assert not_activated("demo", f"{ran}\n{readme}\ndemo run", ran) is clear
    assert not not_activated("other", f"{ran}\n{readme}\ndemo run", ran)
    assert not not_activated("demo", "pip install demo\ndemo run", "pip install demo")


@pytest.mark.parametrize(("folder", "program"), [
    ("./.venv", ".venv"), ("~/.demo", "$HOME/.demo"), ("$HOME/.demo", "~/.demo"), (".venv", "./.venv"),
    ('"${HOME}/.demo"', "~/.demo"), ("/opt/demo", "/opt/demo"),
])
def test_where_a_command_is_that_nothing_activates(folder: str, program: str) -> None:
    ran = f"{folder.strip(chr(34))}/bin/pip install demo"
    assert not_activated("demo", f"{ran}\nThe program is ready.", ran)
    assert not not_activated("demo", f"{ran}\nThe program is `{program}/bin/demo`.", ran)


@pytest.mark.parametrize(("out", "command", "clear"), [
    ("Error: unknown flag: --human", "demo add x --human", True),
    ("Error: unknown flag: --human", "demo add x --human=1", True),
    ("Incorrect Usage: flag provided but not defined: -human", "demo add --human x", True),
    ("Error: unknown flag: --human", "demo add x", False),  # of what it runs
    ("unknown flag: --human", "demo add [--human] x", False),
    ("unknown flag: --human", "demo exec x -- other get --human", False),
    ("unknown flag: --human", "demo exec x -- other \\\n  --human", False),
    ("unknown flag: --human", "demo exec --human x -- other", True),
])
def test_a_flag_that_a_go_program_does_not_know(out: str, command: str, clear: bool) -> None:
    assert (_what(out, command) == "no such option or command") is clear


def test_a_flask_command_without_an_app() -> None:
    unknown = ["Usage: flask [OPTIONS] COMMAND [ARGS]...", "Try 'flask --help' for help.", "",
               "Error: No such command 'db'."]
    no_app = ["Error: Could not locate a Flask application. Use the 'flask --app' option, 'FLASK_APP' "
              "environment variable, or a 'wsgi.py' or 'app.py' file in the current directory.", ""]
    assert clear_error([*no_app, *unknown], "flask db init") is None
    # The project is the app, and its README doesn't say where that is.
    clone = "git clone https://github.com/acme/demo\ncd demo\npip install -r requirements.txt"
    assert clear_error([*no_app, *unknown], "flask db init", readme=clone, ran=clone, own={"demo"})
    for installed in ("pip install demo", "pip install ."):
        assert clear_error([*no_app, *unknown], "flask db init", readme=f"{clone}\n{installed}", ran=clone,
                           own={"demo"}) is None
    assert clear_error(unknown, "flask db init") is not None


_GONE = ["go: go.mod file not found in current directory or any parent directory.",
         "\t'go get' is no longer supported outside a module.",
         "\tTo build and install a command, use 'go install' with a version,",
         "\tlike 'go install example.com/cmd@latest'"]


@pytest.mark.parametrize(("command", "shown", "broken"), [
    ("go get github.com/acme/demo", "demo --help", True),
    ("go get -u github.com/acme/tools/cmd/demo@latest", "$ demo run", True),
    ("go get github.com/acme/demo/v2", "demo run", True),
    # A library, which the README doesn't run.
    ("go get github.com/acme/demo", "go run .", False),
    ("go get github.com/acme/demo", 'import "github.com/acme/demo"\n\ndemo.Run()\ndemo := 1', False),
    ("go get github.com/acme/demo", "demo := demo.New()", False),
    ("go get github.com/acme/demo/sdk/go/...", "go run .", False),
    ("go get github.com/acme/docker", "docker run x", False),
    ("go get github.com/acme/demo", "demo\n├── go.mod\n└── main.go", False),
    # The README has the way that works, too.
    ("go get github.com/acme/demo", "go install github.com/acme/demo@latest\ndemo", False),
    ("go get github.com/acme/demo", "brew install acme/tap/demo\ndemo run", False),
    ("go get github.com/acme/demo", "git clone https://github.com/acme/demo\nmake install\ndemo run", False),
])
def test_go_get_for_a_program(command: str, shown: str, broken: bool) -> None:
    md = f"# Demo\n\nRun demo:\n\n{_sh(command)}```\n{shown}\n```\n"
    b = _build(md, BlockResult(1, "\n".join(_GONE) + "\n", 1, 0.1), OK, own={"demo"}).blocks[0]
    assert (b.status, b.reason) == (("fail", "exit code") if broken else (
        "couldn't-verify", "needs your project"))
    if broken:
        assert b.evidence_reason is not None and "go install" in b.evidence_reason


def test_go_install_without_a_version() -> None:
    said = ("go: 'go install' requires a version when current directory is not in a module\n"
            "\tTry 'go install github.com/acme/demo@latest' to install the latest version\n")
    md = f"# Demo\n\nRun demo:\n\n{_sh('go install github.com/acme/demo')}{_sh('demo --help')}"
    b = _build(md, BlockResult(1, said, 1, 0.1), OK, own={"demo"}).blocks[0]
    assert (b.status, b.reason) == ("couldn't-verify", "needs your project")


@pytest.mark.parametrize("md", [
    "## CLI\n\n{run}## Go library\n\n{get}", "## CLI\n\n{run}## Go\n\n{get}",
    "## Use as a library\n\n{get}## CLI\n\n{run}",
    "## Go\n\n{get}## CLI\n\nDownload it from the [releases](https://github.com/acme/demo/releases):\n\n{run}"])
def test_go_get_for_the_library_of_a_program(md: str) -> None:
    get = _sh("go get github.com/acme/demo")
    gone = BlockResult(1, "\n".join(_GONE) + "\n", 1, 0.1)
    md = md.format(get=get, run=_sh("demo run"))
    at = int(md.index("go get") > md.index("demo run"))
    for strict in (True, False):
        b = _build(md, *[OK] * at, gone, own={"demo"}, strict=strict).blocks[at]
        assert (b.status, b.reason) == ("couldn't-verify", "needs your project")


def test_only_another_version_would_know_the_flag() -> None:
    assert runs_only("./dm add --x", {"dm"}) and not runs_only("./other add --x", {"dm"})
    kind = clear_error(["Error: unknown flag: --x"], "dm add --x")
    assert kind is not None and not kind.sure
    assert not may_come_from(kind, ["dm init"], "dm add --x", {"dm"})
    assert may_come_from(kind, ["go install example.com/dm@latest"], "dm add --x", {"other"})


def test_a_note_that_npm_takes_for_a_folder() -> None:
    out = "npm error code ENOENT\nnpm error path /install/package.json\nnpm error errno -2"
    what = "npm takes the note after `//` for a folder to install"
    assert _what(out, "npm install demo -g  //install demo") == what
    assert _what(out, "npm install demo -g") != what
    assert _what(out, "npm install /install") != what


@pytest.mark.parametrize(("readme", "clear"), [
    ("Run `npm run build`.", True),
    ("Needs Node.js 16.", False),
    ("Needs node (>= 12).", False),
    ("`nvm use` first.", False),
    ("Needs an older Node (see .nvmrc).", False),
    ("| Node | npm |\n|--|--|\n| 14 | 6 |", False),
    ("- **Node.js**\n  16.x", False),
    ("Node.js version: see `package.json`.", False),
    ("Needs Node.js and npm.", True),
])
def test_a_build_that_needs_an_older_node(readme: str, clear: bool) -> None:
    out = "  reason: 'unsupported',\n  code: 'ERR_OSSL_EVP_UNSUPPORTED'\n}\n\nNode.js v26.1.0"
    what = _what(out, "npm run build", readme=readme)
    assert (what == "needs an older Node.js, which the README doesn't say") is clear


_AT = "/opt/lib/python3.12/site-packages/demo/a.py"


def _on_import(error: str) -> list[str]:
    return ["Traceback (most recent call last):", f'  File "{_AT}", line 3, in <module>', "    x", error]


def _drawn(error: str, where: str = "<module>", package: str = "demo") -> list[str]:
    """As typer has it drawn: a box, with a long path broken in two."""
    lines = ["Usage: demo", "\u256d\u2500 Traceback (most recent call last) \u2500\u256e",
             "/opt/lib/python3.12/site-packages/typer/main.py:7 in main", "", "\u2771 7 \u2502   demo()",
             f"/opt/lib/python3.12/site-packages/{package[:2]}", f"{package[2:]}/a.py:4 in {where}", "",
             "\u2771 4 from x import y", "in __new__:106"]
    return [*lines[:2], *(f"\u2502 {line:<70} \u2502" for line in lines[2:]), "\u2570\u2500\u256f", error]


@pytest.mark.parametrize("error", [
    "TypeError: Cannot create a consistent method resolution order (MRO) for bases X, Y",
    "AttributeError: 'Server' object has no attribute 'old_name'"])
def test_an_installed_package_that_fails_while_it_is_imported(error: str) -> None:
    plain = clear_error(_on_import(error), "demo", own={"demo"})
    drawn = clear_error(_drawn(error), "demo", own={"demo"})
    assert plain is not None and drawn is not None and not drawn.sure
    # Once it runs, a file or a key may be behind it; and another package has other users.
    assert clear_error(_drawn(error, "main"), "demo", own={"demo"}) is None
    assert clear_error(_drawn(error, package="other"), "demo", own={"demo"}) is None
    # Python 3.14 doesn't look at annotations so early.
    assert clear_error(_on_import("TypeError: unsupported operand type(s) for |: 'str' and 'NoneType'"),
                       "demo", own={"demo"}) is None
    assert clear_error(_drawn("TypeError: 'NoneType' object is not iterable"), "demo", own={"demo"}) is None


def test_an_environment_to_work_in_brings_no_command() -> None:
    kind = clear_error(["Error: No such command 'init'."], "demo init", own={"demo"})
    assert kind is not None
    assert not may_come_from(kind, ["dm --env prod run deploy"], "demo init", {"demo"})
    for undone in ("dm --env prod install x", "dm setup --env prod"):
        assert may_come_from(kind, [undone], "demo init", {"demo"}), undone


def test_no_command_of_a_program_helps_it_to_start() -> None:
    lacks = "ImportError: The X module requires that the Python 'other' library is installed."
    start = ["Traceback (most recent call last):", '  File "/usr/bin/demo", line 3, in <module>',
             f'  File "{_AT}", line 5, in <module>']
    library = '  File "/opt/lib/python3.12/site-packages/x/y.py", line 8, in check'
    kind = clear_error([*start, library, lacks], "demo run", own={"demo"})
    assert kind is not None and not kind.sure
    for undone, may in (("demo run\ndemo setup  # the database", False), ("demo setup && ./setup.sh", True),
                        ("pip install x[more]", True), ("./setup.sh", True), ("other setup", True)):
        assert may_come_from(kind, [undone], "demo run", {"demo"}) is may, undone
    # It is only what `demo run` needs: `demo setup` may well get it.
    later = clear_error([*start[:2], f'  File "{_AT}", line 9, in run', *start[2:], library, lacks],
                        "demo run", own={"demo"})
    assert later is not None and may_come_from(later, ["demo setup"], "demo run", {"demo"})


def test_a_program_with_another_name_than_its_package() -> None:
    command = clear_error(["error: unknown command 'gone'"], "x-run gone")
    assert command is not None
    apt = "curl https://x.io/key | sudo tee /etc/apt/sources.list.d/x.list\nsudo apt install x-run"
    for undone, may in ((apt, False), ("pip install demo-gone", True), ("x-run plugin add gone", True),
                        ("sudo apt install ./x-run-gone_<version>.deb", True),
                        ("make", True)):
        assert may_come_from(command, [undone], "x-run gone", {"demo"}, commands={"x-run"}) is may, undone
        assert may_come_from(command, [undone], "x-run gone", {"demo"})
    crash = clear_error(_on_import("AttributeError: 'Server' object has no attribute 'gone'"), "x-run")
    again = "cd demo/python\npip install -e '.[dev]'"
    assert crash is not None and may_come_from(crash, [again], "x-run", {"demo"}, "pip install demo", [again])
    assert not may_come_from(crash, [again], "x-run", {"demo"}, "pip install demo", [again], {"x-run"})


def test_the_wheel_that_was_just_built_is_the_same_package() -> None:
    kind = clear_error(["demo add: error: the following arguments are required: --name"], "demo add")
    assert kind is not None
    for undone, may in (("python -m build --wheel\npip install dist/demo-1.2-py3-none-any.whl", False),
                        ("pip install dist/other-1.2-py3-none-any.whl", True),
                        ("pip install downloads/demo-1.2-py3-none-any.whl", True)):
        assert may_come_from(kind, [undone], "demo add", {"demo"}, "pip install demo") is may, undone


def test_words_that_a_program_takes_for_more_arguments() -> None:
    error = ["UsageError: Got unexpected extra argument(s) (tool for logs)"]
    kind = clear_error(error, "demo init a tool for logs")
    assert kind is not None and not kind.sure
    assert not may_come_from(kind, ["demo list", "sudo apt install demo"], "demo init a b", {"demo"})
    assert clear_error(error, "demo init NAME [--all]") is None


def test_a_virtual_environment_made_without_the_venv_module() -> None:
    said = ["/usr/bin/python: No module named demo-venv"]
    makes = "```sh\npython -m demo-venv\nsource {}/bin/activate\n```\n"
    kind = clear_error(said, "python -m demo-venv", readme=makes.format("demo-venv"))
    assert kind is not None and not kind.sure and not may_come_from(kind, ["export KEY=<key>"])
    assert clear_error(said, "python -m demo-venv", readme="See demo-venv/x.py.") is None
    for made in ("python -m venv demo-venv", "virtualenv -p python3.12 demo-venv", "uv venv ./demo-venv"):
        assert clear_error(said, "python -m demo-venv", readme=makes.format("demo-venv") + made) is None


@pytest.mark.parametrize(("command", "has", "wrong"), [
    ("demo-live-stream", ("demo-livestream", "demo-x"), True), ("demolive", ("demo-live",), True),
    ("demo", ("_demo",), False), ("demo-live", ("demo-live",), False),
    ("demo-stream", ("demo-streams",), False),
])
def test_misspelt_commands(command: str, has: tuple[str, ...], wrong: bool) -> None:
    assert misspells(command, has) is wrong


def test_settings_that_unrot_wrote_dont_make_two_packages_fit() -> None:
    md = "```yaml\n# {0}\n{1}\n```\n\n```sh\ndemo --config {0}\n```\n"

    def run(error: str, shown: str = "a: 1", more: tuple[ShownFile, ...] = ()) -> report.BlockReport:
        text = md.format("demo.yaml", shown)
        step = prepare_all(parse(text), text)[1]
        assert [f.name for f in step.files] == ["demo.yaml"]
        result = BlockResult(1, "\n".join(_on_import(error)), 1, 0.1)
        return report.build("README.md", [replace(step, files=(*step.files, *more))], {1: result},
                            markdown=text).blocks[0]
    gone = "ImportError: cannot import name 'Gone' from 'other.x' (/x/y.py)"
    b = run(gone)
    assert (b.status, b.evidence, b.sure) == ("fail", "clear", False)
    assert run(gone, "uses: other").status == "couldn't-verify"
    assert run(gone, more=(ShownFile("demo_conf.py", "import a", 9),)).status == "couldn't-verify"
    assert run("ModuleNotFoundError: No module named 'other'").status == "couldn't-verify"


@pytest.mark.parametrize("told", [
    "Requires uv 0.5 or later.", "Requires Python 3.12 and uv 0.5 or later.", "This project needs uv >= 0.5.",
    "uv 0.5+ is required.", "`uv` must be installed.", "Make sure uv is installed.",
    "Assumes uv is installed.", "Make sure Python 3.12 and uv are installed.",
    "Make sure you've installed uv.", "Install uv first.",
    "Install uv if you haven't already.", "Prerequisites: uv 0.5+", "**Requirements:** uv, Git",
    "Prerequisites: uv (0.5+). That's it.", "**Requires:** Git, uv 0.5+. Then run:",
    "Requires Git 2 and uv 0.5. Python isn't needed.", "Requirements:\n\n- uv\n- Git",
    "## Dependencies\n\n- uv\n", "## Before you start\n\n- Install uv\n",
    "## Requirements\n\nPython 3.12 and uv.\n",
])
def test_a_sentence_that_tells_to_have_a_tool(told: str) -> None:
    assert left_to_reader("uv", f"# Demo\n\n{told}\n\n```sh\nuv sync\n```\n")
    # What people who work on it need, users don't have to know.
    assert not left_to_reader("uv", f"# Demo\n\n## Development\n\n#{told}\n" if told.startswith("##")
                              else f"# Demo\n\n## Development\n\n{told}\n")


@pytest.mark.parametrize("said", [
    "Install with uv:", "We use uv to manage dependencies.", "This project uses uv.", "uv is not required.",
    "Neither pip nor uv is required.", "You don't need to install uv first.",
    "uv is required only for development.", "If uv is required, it says so.", "Requires no uv.",
    "Requires Python 3.12 but not uv.", "Once uv is installed, it is fast.",
    "To contribute, make sure uv is installed.",
    "## Dependencies\n\nWe use uv to manage dependencies.\n", "## Dependencies\n\n- managed by uv\n",
    "Requirements: Python 3.12 (not uv)",
    "Requirements are managed with uv.", "uv is installed by the script.",
    "The uv-build backend is required.",
])
def test_a_sentence_that_only_speaks_of_a_tool(said: str) -> None:
    assert not left_to_reader("uv", f"# Demo\n\n{said}\n\n```sh\nuv sync\n```\n")


@pytest.mark.parametrize("said", ["This requires just one command.", "Prerequisites: just one thing",
                                  "## Dependencies\n\n- just the standard library\n"])
def test_a_tool_with_a_common_word_for_its_name(said: str) -> None:
    assert not left_to_reader("just", said)
    assert left_to_reader("just", "Requires `just`.")


def test_an_index_that_turns_us_away_says_nothing_of_the_package() -> None:
    gone = ("  \u00d7 No solution found when resolving dependencies:\n  \u2570\u2500\u25b6 Because x was not "
            "found in the package registry and you require x, we can conclude that your requirements are "
            "unsatisfiable.\n")
    hint = "\nhint: An index (https://pip.demo.dev/simple) returned a 403 Forbidden error. Check the URL."
    assert _what(gone) == "package not found"
    assert _what(gone + hint) is None
    # PyTorch's says 403 for a package or a folder that isn't there.
    assert _what(gone + hint.replace("pip.demo.dev/simple", "download.pytorch.org/whl/cu999")) == (
        "package not found")


@pytest.mark.parametrize("said", [
    "For the docs, make sure uv is installed.", "uv is needed for benchmarks.", "On Mac, uv is required.",
    "uv is required to run the tests.", "For running the unit tests, uv must be installed.",
    "For GPU support, uv is required.", "If you want the web UI, uv is required.",
    "Optionally, uv is needed for plugins.", "The installer will ensure that uv is installed.",
])
def test_a_tool_that_only_something_else_needs(said: str) -> None:
    assert not left_to_reader("uv", f"# Demo\n\n{said}\n\n## Install\n\n```sh\nuv sync\n```\n")
    assert left_to_reader("uv", f"# Demo\n\n{said}\n\nuv is required to run the demo.\n")
    assert left_to_reader("uv", "If you want to use it, uv is required. The GPU is optional.")


HOME = "/home/ubuntu/demo/"


def _traceback(error: str, *files: str) -> list[str]:
    frames = [[f'  File "{file}", line {n}, in f', "    f()"] for n, file in enumerate(files, 1)]
    return ["Traceback (most recent call last):", *sum(frames, []), error]


def _raised(output: list[str]) -> evidence.Place | None:
    return evidence.raised_in(output, lambda path: path.removeprefix(HOME) if path.startswith(HOME) else None,
                              {"demo-tool"})


PYTHON = "/opt/python/cpython-3.12.13-linux-aarch64-gnu/lib/python3.12/"


def test_an_error_from_the_projects_own_code_says_where() -> None:
    exists = "FileExistsError: [Errno 17] File exists: 'runs/1'"
    own = HOME + "demo/run.py"
    assert _raised(["ok", *_traceback(exists, "<frozen runpy>", own, own, PYTHON + "pathlib.py")]) == (
        "demo/run.py", 3, False)
    assert _raised(_traceback(exists, own, "<frozen os>")) == ("demo/run.py", 1, False)
    installed = PYTHON + "site-packages/demo_tool/cli.py"
    assert _raised(_traceback("AssertionError", installed)) == ("demo_tool/cli.py", 1, True)
    assert _raised(_traceback("AssertionError", own, PYTHON + "site-packages/demo_tool.py")) == (
        "demo_tool.py", 2, True)
    assert _raised(_traceback("AssertionError", own, HOME + "lib/python3/x.py")) == (
        "lib/python3/x.py", 2, False)
    assert _raised([*_traceback("TypeError: bad call:", own), "a", "  expected b"]) == (
        "demo/run.py", 1, False)
    # Of two, the one that ended it.
    chained = [*_traceback("KeyError: 'a'", own), "", "During handling of the above exception, another "
               "exception occurred:", "", *_traceback("TypeError: x", own, HOME + "b.py")]
    assert _raised(chained) == ("b.py", 2, False)


@pytest.mark.parametrize("output", [
    # About what the code was given, or where it ran.
    _traceback("FileNotFoundError: [Errno 2] No such file or directory: 'data.csv'", HOME + "run.py"),
    _traceback("ModuleNotFoundError: No module named 'pandas'", HOME + "run.py"),
    _traceback("ValueError: unknown model 'x'", HOME + "run.py"),
    _traceback("demo.TypeErrors: x", HOME + "run.py"),
    # Somebody else's code.
    _traceback("TypeError: x", "/home/ubuntu/other/run.py"),
    _traceback("TypeError: x", HOME + "run.py", "<string>"),
    _traceback("TypeError: x", PYTHON + "site-packages/other/cli.py"),
    # Something else came last, or no Python wrote it.
    [x.replace("line 1,", f"line {'9' * 5000},") for x in _traceback("TypeError: x", HOME + "run.py")],
    [*_traceback("TypeError: x", HOME + "run.py"), "1 failed, 3 passed"],
    [],
])
def test_no_place_for_an_error_that_may_be_right(output: list[str]) -> None:
    assert _raised(output) is None


@pytest.mark.parametrize(("command", "refused", "kind"), [
    ("demo render x.topo $(demo preview) -o x.png", "\u2580\u2580\u2580", None),
    ("demo render x.topo `demo preview` -o x.png", "\u2580\u2580\u2580", None),
    ("demo render x.topo $(demo preview) --out x.png", "--out", "no such option or command"),
    ("demo render x.topo --out x.png", "--out", "no such option or command"),
])
def test_what_a_command_filled_in_is_not_the_readmes_mistake(
        command: str, refused: str, kind: str | None) -> None:
    output = [f"error: unexpected argument '{refused}' found", "", "Usage: demo render <INPUT>"]
    said = clear_error(output, command)
    assert (said and said.what) == kind


_SITE = "/home/ubuntu/.local/lib/python3.12/site-packages/"


def _importing(error: str, *files: str) -> list[str]:
    return [line.replace(", in f", ", in <module>") for line in _traceback(error, *files)]


def test_a_part_that_the_released_package_lacks() -> None:
    error = ("ImportError: cannot import name 'pdf' from partially initialized module 'demo.importers' "
             "(most likely due to a circular import) ({}demo/importers/__init__.py)")
    said = clear_error(_importing(error.format(_SITE), "/usr/bin/demo", _SITE + "demo/importers/__init__.py"),
                       "demo")
    assert said is evidence.INSTALLED_IMPORT
    # A file of the reader's that has the name of a module.
    theirs = _importing(error.format(HOME), HOME + "random.py", _SITE + "demo/importers.py")
    assert clear_error(theirs, "python x.py") is None


def test_an_old_typer_with_a_new_click() -> None:
    said = clear_error(["TypeError: Secondary flag is not valid for non-boolean flag."], "demo run")
    assert said is evidence.CLASH


def test_what_runs_in_an_environment_of_its_own_needs_no_step_before_it() -> None:
    undone = ["uv pip install --python .venv demo"]
    for command in ("uvx --python 3.13 --from 'demo[gui]' demo.gui", "pipx run demo", "uv tool run demo"):
        assert not may_come_from(evidence.INSTALLED_CLASH, undone, command)
        assert may_come_from(evidence.INSTALLED_CLASH, ["export UV_PYTHON=3.11", *undone], command)
    for command in ("demo run", "uvx --from . demo", "uvx --from './demo' demo", "uvx --from $PWD demo",
                    "uvx demo init && demo run"):
        assert may_come_from(evidence.INSTALLED_CLASH, undone, command)


def test_a_sound_library_that_the_readers_desktop_has() -> None:
    output = _importing("OSError: libpulse.so.0: cannot open shared object file: No such file or directory",
                        _SITE + "pulse/lib.py")
    assert clear_error(output, "demo", readme="Requirements: Linux with PipeWire") is None
    assert clear_error(output, "demo", readme="Casts what you hear") is evidence.LIBRARY


def test_a_system_library_that_the_readme_names() -> None:
    output = _importing("OSError: PortAudio library not found", _SITE + "sounddevice.py")
    for readme in ("- **Linux:** Requires PortAudio library (`sudo apt-get install portaudio19-dev`)",
                   "## Requirements\n\n- PortAudio"):
        assert clear_error(output, "demo", readme=readme) is None
    for readme in ("", "Plays what PortAudio can play.", "PortAudio is not needed."):
        assert clear_error(output, "demo", readme=readme) is evidence.LIBRARY


def test_a_missing_extra_that_changes_nothing() -> None:
    said = "WARNING: demo 1.0 does not provide the extra 'rdf'"
    for got in ("Requirement already satisfied: rdflib>=7.0 in ./lib (from demo[rdf]) (7.1)",
                "Collecting rdflib>=7.0 (from demo==1.0)"):
        assert "`rdf`" in evidence.has_it_anyway([said, got], "pip install 'demo[rdf]'", said)
    for got in ("Collecting rdflib>=7.0 (from other==1.0)", "Collecting lxml (from demo==1.0)",
                "Collecting rdflib>=7.0 (from other>=2->demo==1.0)"):
        assert not evidence.has_it_anyway([said, got], "pip install 'demo[rdf]'", said)


def test_a_command_that_is_missing_as_its_plugin_could_not_be_downloaded() -> None:
    output = ["Warning: Failed to download extension \"x\" (ERROR Could not establish connection)",
              "Error: No such command 'view'."]
    assert clear_error(output, "demo tool view x.py") is None
    assert clear_error(output[1:], "demo tool view x.py") is not None


def test_a_step_of_only_comments_before_a_program_that_never_starts() -> None:
    assert evidence._without_setup("# demo setup\n", {"demo"}) == ""
    assert evidence._without_setup("demo setup\nmake x\n", {"demo"}) == "make x"


@pytest.mark.parametrize("said", [
    "An executable named `demo-x` is not provided by package `demo`.\n"
    "The following executables are available:\n- demo",
    "Package `demo` does not provide any executables."])
def test_a_program_that_the_package_for_uvx_does_not_have(said: str) -> None:
    kind = clear_error(said.split("\n"), "uvx demo-x")
    assert kind is not None and kind.sure
    # No plugin or setup brings it. Another index has another package, and another Python another release.
    assert not may_come_from(kind, ["pip install demo-web", "demo init", "git clone https://github.com/o/x"])
    assert may_come_from(kind, ["export UV_INDEX_URL=https://pip.x.io/simple"])
    assert may_come_from(kind, ["uv python pin 3.13"])


@pytest.mark.parametrize(("command", "readme", "lead_in", "clear"), [
    ("uvx --from . demo-x", "", "", True), ("uvx --from . demo-x", "", "In the `cli` folder, run:", False),
    ("demo setup", "", "", False), ("uv tool run demo-x", "", "", True),
    ("uvx demo-x", "export UV_INDEX_URL=https://pip.x.io/simple", "", False),
    ("uvx demo-x", "Or `uvx --index x=https://pip.x.io/simple demo`.", "", False),
    ("uvx demo-x", "[[tool.uv.index]]\nname = 'x'", "", False),
    ("uvx demo-x", "uvx --default-index https://pypi.tuna.tsinghua.edu.cn/simple demo", "", True),
    ("uvx demo-x", '```toml\n[project]\nname = "demo-x"\n```', "", False)])
def test_whose_package_uvx_took(command: str, readme: str, lead_in: str, clear: bool) -> None:
    said = ["An executable named `demo-x` is not provided by package `demo-x`.", "- x"]
    assert (clear_error(said, command, readme=readme, lead_in=lead_in) is not None) is clear


@pytest.mark.parametrize(("readme", "clear"), [
    ("Install Poetry.", True), ("Needs Poetry 2.1.", True), ("Needs Poetry 1.8.", False),
    ("poetry>=1.2,<2", False), ("poetry self add poetry-plugin-shell", False), ("Poetry (< 2)", False),
    ("poetry run demo --epochs 1", True), ("poetry add x==1.0", True),
    ("Version 1.8 of Poetry", False), ("1. Install Poetry", True), ("With the shell plugin of Poetry", False),
    ("In Poetry 2, `eval $(poetry env activate)`", False)])
def test_the_shell_command_that_poetry_no_longer_has(readme: str, clear: bool) -> None:
    said = ["", "Since Poetry (2.0.0), the shell command is not installed by default. You can use,", ""]
    kind = clear_error(said, "poetry shell", readme=readme)
    assert (kind is not None) is clear
    if kind:  # a script may bring an older Poetry, but not another product
        assert may_come_from(kind, ["./setup.sh"]) and not may_come_from(kind, ["ollama pull x"])


@pytest.mark.parametrize(("readme", "clear"), [
    ("Works on Linux and macOS.", True), ("A window for macOS.", False),
    ("On Linux, install `python3-gi`.", False), ("Ubuntu: apt install libwebkit2gtk-4.1-0", False),
    ("- [ ] Linux", False), ("| Linux | ❌ |", False), ("Linux: in progress", False),
    ("Linux support is planned.", False), ("Doesn't run on Linux yet.", False),
    ("On a Linux server, use `demo serve`.", False), ("For macOS.\nLinux: tested on Fedora.", True)])
def test_a_window_without_gtk_or_qt(readme: str, clear: bool) -> None:
    said = ["webview.errors.WebViewException: You must have either QT or GTK with Python extensions "
            "installed in order to use pywebview."]
    assert (clear_error(said, "demo", readme=readme) is not None) is clear
    # The program goes on without a window, and ends for something else.
    said = ["No window (You must have either QT or GTK with Python extensions installed): opening a browser",
            "odd"]
    assert clear_error(said, "demo", readme=readme) is None


def test_what_pip_says_inside_pipx() -> None:
    said = ["Fatal error from pip prevented installation. Full pip output in file:", "    /home/x.log", "",
            "Some possibly relevant errors from pip install:",
            "    ERROR: Could not find a version that satisfies the requirement demo (from versions: none)",
            "    ERROR: No matching distribution found for demo", "", "Error installing demo."]
    kind = clear_error(said, "pipx install demo")
    assert kind is not None and kind.what == "package not found"
    said[-1] = "Error installing demo from spec 'demo[x]'."
    assert clear_error(said, "pipx install 'demo[x]'") == kind
    # As for pip itself: the README may show another index, or the reader's own package.
    assert clear_error(said, "pipx install demo", readme="extra-index-url = https://pip.x.io/simple") is None
    assert clear_error(said, "pipx install demo", readme='```toml\n[project]\nname = "demo"\n```') is None
    # It has no release for this Python, but for another one.
    said.insert(4, "    ERROR: Ignored the following versions that require a different python version: "
                   "1.0 Requires-Python >=3.13")
    kind = clear_error(said, "pipx install demo")
    assert kind is not None and kind.what == "needs another Python version, which the README doesn't say"
    # Words of pip that something else shows.
    assert clear_error(said[:-1], "demo setup") is None


@pytest.mark.parametrize(("said", "readme", "clear"), [
    ("AttributeError: module 'ctypes' has no attribute 'WINFUNCTYPE'. Did you mean: 'CFUNCTYPE'?",
     "仅 Windows", False),
    ("ImportError: cannot import name 'windll' from 'ctypes' (/usr/lib/python3.12/ctypes/__init__.py)",
     "For Windows.", False),
    ("ImportError: cannot import name 'windll' from 'ctypes' (/usr/lib/python3.12/ctypes/__init__.py)",
     "For everyone.", True),
    ("AttributeError: module 'os' has no attribute 'add_dll_directory'", "仅支持Windows系统", False),
    ("ModuleNotFoundError: No module named 'winreg'", "支持Win10/11", False)])
def test_what_python_has_only_on_windows(said: str, readme: str, clear: bool) -> None:
    trace = ["Traceback (most recent call last):", '  File "/x/site-packages/demo/a.py", line 3, in <module>',
             "    x", said]
    assert (clear_error(trace, "demo run", readme=readme, own=["demo"]) is not None) is clear


def test_a_command_that_a_plugin_in_the_settings_brings() -> None:
    said = ["error: unknown command 'gone'"]
    assert clear_error(said, "demo gone", readme="```yaml\nplugins: more\n```") is None
    assert clear_error(said, "demo gone", readme="It has no plugins: none.") is not None
    assert clear_error(said, "demo gone", readme="```js\n  plugins: [react()],\n```") is not None
    said = ["error: unknown command 'instal'"]
    assert clear_error(said, "npm instal demo", readme="plugins: x") is not None
    said = ["demo: error: argument command: invalid choice: 'gone' (choose from a, b)"]
    for readme in "plugins:\n  - more", "[plugins]", "[tool.demo.plugins]", '{ "plugins": ["more"] }':
        assert clear_error(said, "demo gone", readme=readme) is None
    assert clear_error(said, "demo gone") is not None


def test_a_word_that_stands_for_the_argument_itself() -> None:
    said = "x.py: error: argument brand_name: invalid choice: '{}' (choose from a, b)"
    for word in "brand_name", "Brand-Name", "<brand_name>":
        assert clear_error([said.format(word)], f"python x.py user '{word}'") is None
    assert clear_error([said.format("acme")], "python x.py user acme") is not None


_CRASH = ["Traceback (most recent call last):",
          '  File "/opt/lib/python3.12/site-packages/demo/cli.py", line 9, in main', "    x"]


@pytest.mark.parametrize(("said", "readme", "asks"), [
    ("Error: Boards is not installed. Install it with: pip install 'demo[boards]'", "", True),
    ("Error: Boards is not installed. Install it with: pip install 'demo[boards]'",
     "`pip install demo[boards]` for the boards", False),
    ("ImportError: boards is required. Run: uv add boards-lib", "", True),
    ("ImportError: boards is required. Run: uv add fast-tiles", "", False),
    ("ImportError: boards is required. Run: uv add boards-lib", "Or set `DEMO_BACKEND=tiles`.", False),
    ("ImportError: boards is required. Run: uv add boards-lib", "See the optional dependencies.", False),
    ("ImportError: boards is required. Run: uv add boards-lib", "Your own config (optional).", True),
    ("Error: Boards is not installed. Install it with: pip install 'demo[boards]'", "pip install demo[all]",
     False),
    ("Error: Boards is not installed. Install it with: pip install 'demo[boards]'",
     "See [Installation](docs/installation.md).", False),
    ("Error: PyTorch is not installed. Install it with: pip install torch", "Needs PyTorch for your GPU.",
     False),
    ("CUDA is not available. To run on the CPU: pip install onnxruntime", "", False),
    ("Error: no model.\nTip: llama-cpp is required for local ones: pip install llama-cpp-python", "", False),
    ("Redis is required. Start it, or for a test run: pip install fakeredis", "", False),
    ("ImportError: Please install demo-parts from conda-forge to enable it", "", True),
    ("ImportError: Please install demo-parts from conda-forge to enable it", "It needs demo_parts.", False),
    ("Error: demo is not installed. Run: pip install demo", "", False),  # it is there
])
def test_a_program_that_tells_what_to_install(said: str, readme: str, asks: bool) -> None:
    kind = clear_error([said], "demo show", readme=readme, own={"demo"})
    assert (kind is not None and "asks for a package" in kind.what) is asks
    if kind and asks:
        assert not kind.sure and may_come_from(kind, ["pip install -r all.txt"], "demo show", {"demo"})
        assert not may_come_from(kind, ["demo login"], "demo show", {"demo"})


def test_a_script_that_imports_the_folder_it_is_in() -> None:
    def crash(file: str, module: str, readme: str = "") -> Kind | None:
        return clear_error(["Traceback (most recent call last):", f'  File "{file}", line 3, in <module>',
                            f"    from {module} import x",
                            f"ModuleNotFoundError: No module named '{module}'"],
                           "python examples/more.py", own={"demo"}, readme=readme)
    found = crash("/home/ubuntu/demo/examples/more.py", "examples")
    assert found and "the folder that it is in" in found.what
    assert found == crash("/home/ubuntu/demo/examples/more.py", "examples", "It has examples.")
    for readme in ("export PYTHONPATH=.", "Add the folder to your Python path.",
                   "Install the package itself with `pip install -e .`, then:"):
        told = crash("/home/ubuntu/demo/examples/more.py", "examples", readme)
        assert told is None or "the folder that it is in" not in told.what, readme
    other = crash("/home/ubuntu/demo/examples/more.py", "helpers")
    assert other is None or "the folder that it is in" not in other.what


@pytest.mark.parametrize(("command", "said", "wrong"), [
    ("demo 1473305798", "ValueError: Invalid isoformat string: '1473305798'", True),
    ("demo --at=12:30", "ValueError: invalid literal for int() with base 10: '12:30'", True),
    ("demo $(date +%s)9", "ValueError: Invalid isoformat string: '$(date +%s)9'", False),
    ("demo 2025-MM-01", "ValueError: Invalid isoformat string: '2025-MM-01'", False),
    ("demo item12", "ValueError: invalid literal for int() with base 10: 'item12'", False),
    ("demo now", "ValueError: Invalid isoformat string: 'now'", False),
    ("demo x.csv", "ValueError: invalid literal for int() with base 10: '4.5'", False),  # from the file
])
def test_a_value_that_the_program_cant_read(command: str, said: str, wrong: bool) -> None:
    kind = clear_error([*_CRASH, said], command, own={"demo"})
    assert (kind is not None and "can't read a value" in kind.what) is wrong


def test_a_value_that_was_looked_for_first_is_no_mistake() -> None:
    first = [*_CRASH, "KeyError: '7f3a9c'", "",
             "During handling of the above exception, another exception occurred:", ""]
    said = "ValueError: invalid literal for int() with base 10: '7f3a9c'"
    assert clear_error([*first, *_CRASH, said], "demo 7f3a9c", own={"demo"}) is None


def test_a_project_that_is_to_lie_beside_this_one() -> None:
    said = ["error: Failed to generate package metadata for `demo-core==0.3 @ editable+../demo-core`",
            "  cause: Distribution not found at: file:///home/ubuntu/demo-core"]
    kind = clear_error(said, "uv sync", own={"demo"})
    assert kind is not None and "beside its own" in kind.what
    assert not may_come_from(kind, ["export KEY=x"]) and may_come_from(kind, ["cd ../x"])
    assert clear_error(said, "uv sync", own={"demo"}, readme="git clone https://x.y/a/demo-core") is None
    for told in ("Put `demo-core` beside it.", "You need ../demo-core, too.",
                 "Download these:\n\n- demo-core", "Get both repositories:\n\nhttps://x.y/a/demo\nhttps://x.y/a/demo-core"):
        assert clear_error(said, "uv sync", own={"demo"}, readme=told) is None, told
    assert clear_error(said, "uv sync", own={"demo"}, readme="It has local parts: `demo-core`.") == kind


def test_an_option_that_the_projects_own_parser_refuses() -> None:
    for said in ("ValueError: Unknown argument or flag: --fast", "error: unrecognized option '--fast'"):
        kind = clear_error([said], "demo go --fast", own={"demo"})
        assert kind is not None and kind.causes, said
        assert clear_error([said], "demo go", own={"demo"}) is None  # from elsewhere
        assert clear_error([f"{said}, ignored"], "demo go --fast", own={"demo"}) is None


def test_what_python_ignores_says_nothing_of_the_error_above() -> None:
    crash = ["Traceback (most recent call last):",
             '  File "/opt/lib/python3.12/site-packages/demo/cli.py", line 1, in <module>', "    import y",
             "ModuleNotFoundError: No module named 'y'"]
    after = ["Exception ignored in: <function X.__del__ at 0x7f>", "Traceback (most recent call last):",
             '  File "/opt/lib/python3.12/site-packages/z.py", line 3, in __del__', "    self.x",
             "AttributeError: 'X' object has no attribute 'x'"]
    assert clear_error([*crash, *after], "demo", own={"demo"}) == clear_error(crash, "demo", own={"demo"})
    assert clear_error(after, "demo", own={"demo"}) is None
    last = "demo.errors.ServerError: no server at the address in your settings"
    assert clear_error([*crash, *after, last], "demo", own={"demo"}) is None


def test_what_another_package_no_longer_takes() -> None:
    def crash(file: str, error: str) -> Kind | None:
        return clear_error([*_CRASH, f'  File "{file}", line 3, in go', "    x", error], "demo go",
                           own={"demo"})
    lib, no_bytes = "/opt/lib/python3.12/site-packages/lib/a.py", "TypeError: expected bytes, str found"
    found = crash(lib, no_bytes)
    assert found is not None and "don't fit together" in found.what and not found.sure
    assert found == crash(lib, "TypeError: Unknown option 'sample_rate'")
    assert crash("/opt/lib/python3.12/site-packages/demo/a.py", no_bytes) is None  # its own, or a file
    for unset in ("TypeError: expected str, got NoneType", "TypeError: Expecting a PEM-formatted key.",
                  "TypeError: key must be a string."):  # a setting that isn't there
        assert crash(lib, unset) is None, unset


def test_a_program_that_says_which_part_of_it_is_not_there() -> None:
    said = ["Error: 'demo mcp' is unavailable: could not import 'demo.mcp.cli' "
            "(ModuleNotFoundError: No module named 'demo.mcp.cli')"]
    readme = "```sh\npip install demo\ndemo mcp\n```\n"

    def judged(readme: str, ran: str = "pip install demo") -> Kind | None:
        return clear_error(said, "demo mcp", readme=readme, own={"demo"}, ran=ran)
    found = judged(readme)
    assert found is not None and "package" in found.what
    for more in ("See `demo/mcp/cli.py`.", "It comes with `pip install demo-mcp`."):
        assert judged(readme + more) is None, more
    assert judged("```sh\ndemo mcp\n```\n") is None
    assert may_come_from(found, ["pip install demo-mcp"], "demo mcp", {"demo"})


def test_an_own_extra_is_no_package() -> None:
    error = [*_CRASH[:1], '  File "/opt/lib/python3.12/site-packages/demo/cli.py", line 9, in <module>',
             "    import web", "ModuleNotFoundError: No module named 'web'"]
    install = "pip install demo[web]"
    found = clear_error(error, "demo", readme=install, own={"demo"}, ran=install)
    assert found is not None and not may_come_from(found, [], "demo", {"demo"})
    for undone, may in (("pip install demo[web]", False), ("pip install demo[cuda]", True),
                        ("pip install web", True)):
        assert may_come_from(found, [undone], "demo", {"demo"}, "pip install demo[all]") is may, undone


def test_a_program_that_tells_others_of_itself_adds_nothing() -> None:
    for undone, may in (("demo mcp install claude-code", False), ("demo hooks install", False),
                        ("demo skill install claude-code", False), ("demo skills install acme/pdf", True),
                        ("demo plugins install x", True)):
        assert bool(effects(undone, {"demo"})) is may, undone


@pytest.mark.parametrize(("command", "has", "wrong"), [
    ("video-demos", ("videos-demos",), True), ("demot", ("demo-tool",), True),
    ("demo", ("demo-tool",), False),
    ("demos", ("videos",), False), ("ruff", ("ruff-demo",), False), ("dem", ("demo-tool",), False)])
def test_commands_with_a_letter_too_few(command: str, has: tuple[str, ...], wrong: bool) -> None:
    assert misspells(command, has) is wrong


def test_the_command_that_it_has_does_not_bring_the_misspelt_one() -> None:
    assert not may_come_from(MISSPELT, ["demo-tool -f x.log"], "demot -f x.log", {"demo-tool"})
    assert may_come_from(MISSPELT, ["pip install demot"], "demot -f x.log", {"demo-tool"})


def test_an_argument_that_no_earlier_step_gives() -> None:
    lacks = clear_error(["Error: Missing argument 'AGENT'."], "demo show", own={"demo"})
    assert lacks is not None
    for undone, may in (("demo doctor --live\n\n# Newest version\ndemo update", False), ("demo init", False),
                        ("source <your-env-file>", True), ("pip install demo==<version>", True)):
        assert may_come_from(lacks, [undone], "demo show", {"demo"}, "pip install demo") is may, undone


def test_an_update_of_the_readers_data_brings_no_command() -> None:
    gone = clear_error(["Error: No such command 'add-tag'."], "demo add-tag 1 x", own={"demo"})
    assert gone is not None
    for undone, may in (("demo update repeat <task_id> 'every month'", False), ("demo update", True),
                        ("demo update plugins <name>", True), ("demo update <name>", True)):
        assert may_come_from(gone, [undone], "demo add-tag 1 x", {"demo"}, "pip install demo") is may, undone


def test_an_unknown_keyword_argument_without_a_traceback() -> None:
    says = ["Error decoding: Demo.verify() got an unexpected ", "keyword argument 'key_provider'"]
    for command, clear in (("python -m demo.cli decode", True), ("demo decode", True),
                           ("demo decode --key-provider x", False), ("python run.py", False),
                           ("other decode", False)):
        found = clear_error(says, command, own={"demo-ai"})
        assert (found is not None and found.what == "its own code has a mistake") is clear, command
    assert clear_error([*says, "Trying the old way"], "demo decode", own={"demo-ai"}) is None


def test_an_option_that_settings_may_stand_in_for() -> None:
    click = clear_error(["Error: Missing option '--project'."], "demo report", own={"demo"})
    argparse = clear_error(["demo: error: the following arguments are required: --project"], "demo report",
                           own={"demo"})
    assert click is not None and argparse is not None
    for undone, may in (("source <your-env-file>", True), ("./setup.sh <your-project>", True),
                        ("demo setup", False), ("demo login", False)):
        assert may_come_from(argparse, [undone], "demo report", {"demo"}, "pip install demo") is may, undone
        assert may_come_from(click, [undone], "demo report", {"demo"}, "pip install demo") is (
            undone != "demo login"), undone


def test_an_address_with_a_name_for_a_port() -> None:
    said = ["  ssh: Could not resolve hostname github.com:demo: Name or service not known",
            "  fatal: Could not read from remote repository."]
    command = "pip install git+ssh://git@github.com:demo/demo.git"
    kind = clear_error(said, command)
    assert kind is not None and not may_come_from(kind, ["ssh-keygen"]) and not ssh_key_missing(
        command, "\n".join(said))
    for host in "github.com", "github.com:PORT":
        other = [said[0].replace("github.com:demo", host), said[1]]
        assert clear_error(other, command) is None and ssh_key_missing(command, "\n".join(other)), host
