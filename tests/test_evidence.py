"""How sure a failure is the README's fault (evidence.py). The errors are the
ones the study's READMEs ended with."""

import pytest

from unrot import report
from unrot.evidence import clear_error, effects, left_to_reader, needs_python, wants_other_python
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.runner import BlockResult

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
    ("demo: error: unrecognized arguments: --fast", "no such option or command"),
    ("ImportError: libGL.so.1: cannot open shared object file: No such file or directory",
     "a system library is missing"),
    ("OSError: PortAudio library not found", "a system library is missing"),
    ("  error: `cargo rustc --lib` failed with code 101\n\nhint: `tok` (v0.1) was included because `x` "
     "depends on `tok`\nhint: Build failures usually indicate a problem with the package or the build "
     "environment", "a package doesn't build"),
    ("Traceback (most recent call last):\n  File \"x.py\", line 1, in <module>\n    raise X(\n"
     "pip._vendor.pyproject_hooks._impl.BackendUnavailable: Cannot import 'setuptools.build_meta'",
     "a package doesn't build"),
    ("package github.com/o/r/v4 is not a main package", "what it installs isn't there under that name"),
    ("■  [SKILLS_NO_MATCHING_SKILLS] No matching skills found for: demo\n│\n│  Available skills:\n"
     + "│    - other\n" * 20 + "npm notice\nnpm notice New major version of npm available!",
     "what it installs isn't there under that name"),
    ("no such option: --group", "no such option or command"),
    ("Error: File not found in model 'o/m'.\nURL: https://huggingface.co/o/m/resolve/main/a", "dead link"),
    ("sh: 1: Redirecting...: not found",
     "its download address has moved, and the command doesn't follow it"),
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
    # An unbuilt package can't be imported from inside its own source.
    assert _what("ModuleNotFoundError: No module named 'my_pkg.core'", own={"my-pkg"}) is None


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
])
def test_effects(script, found) -> None:
    assert effects(script) >= found and (found or not effects(script))


@pytest.mark.parametrize(("text", "other"), [
    ("Python 3.9 or later, but less than 3.12, is needed", True), ("python >= 3.9, < 3.12.", True),
    ("Python version `3.8+ <=3.11`", True), ("Python 3.8-3.11 环境", True), ("Python 3.13 to 3.14", True),
    ("Python 3.11 or lower", True), ("Python 3.8+", False), ("Python 3.10, 3.11 or 3.12", False),
    ("Python `>=3.10,<3.13`", False), ("Python 3.10", False), ("conda create -n x python=3.10", False),
    ("Python 3.8+ works. Best with Python 3.8 - 3.11", False), ("", False),
])
def test_wants_other_python(text, other) -> None:
    assert wants_other_python(text, 12) is other


def test_the_python_that_the_readme_names() -> None:
    md = "Needs Python 3.8 - 3.11.\n\n```sh\npip install old\n```\n"
    steps = prepare_all(parse(md), md)
    failed = {0: BlockResult(1, "ERROR: No matching distribution found for old", 1, 0.1)}
    b = report.build("README.md", steps, failed, markdown=md, python=12).blocks[0]
    assert (b.status, b.reason) == ("couldn't-verify", "another Python version")
    assert report.build("README.md", steps, failed, markdown=md, python=10).blocks[0].status == "fail"
    assert report.build("README.md", steps, failed, markdown=md).blocks[0].status == "fail"  # unknown image
    assert needs_python(["ModuleNotFoundError: No module named 'distutils.core'"])


def test_the_table_says_how_sure_it_is(capsys) -> None:
    md = "```sh\npip install old\n```\n"
    steps = prepare_all(parse(md), md)
    for output, shown in (("ERROR: No matching distribution found for old", "[clear: package not found]"),
                          ("boom", "[unclear]")):
        report.print_table(report.build("README.md", steps, {0: BlockResult(1, output, 1, 0.1)}, strict=True))
        out = capsys.readouterr().out
        assert shown in out and ("read the output to tell" in out) is (shown == "[unclear]")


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


def test_a_tool_that_the_readme_leaves_to_the_reader() -> None:
    assert left_to_reader("poetry", "Prerequisites:\n* [Poetry 1.2.1+](https://python-poetry.org)\n")
    assert left_to_reader("conda", "```sh\npip install x\n```\n### conda\n```sh\nconda install x-all\n```\n")
    assert not left_to_reader("conda", "```sh\nconda env create -f x.yml\n```\n")
    assert not left_to_reader("poetry", "Run `poetry install`. [Docs](https://x.org/poetry)\n")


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
