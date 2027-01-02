"""Notes for the README's owner that no step can show (advice.py)."""

from pathlib import Path

import pytest

from unrot import cli, report
from unrot.advice import (files_elsewhere, lacks_what_it_runs, outside_blocks, project_files,
                          python_or_python3)
from unrot.checkout import Checkout
from unrot.parser import parse
from unrot.planner import prepare_all

COMBINE = "python -m demo.combine \\\n  --load data/raw/load.csv \\\n  --wind data/raw/wind.csv"


def _outside(md: str) -> list[str]:
    return outside_blocks(md, prepare_all(parse(md), md))


def _python(md: str) -> list[str]:
    return python_or_python3(md, prepare_all(parse(md), md))


def test_a_command_that_lost_its_code_fence_is_noted() -> None:
    assert _outside(f"# demo\n\nCombine them:\n\n{COMBINE}\n\n```sh\ndemo run\n```\n") == [
        "lines 5-7 look like commands, but aren't in a code block, so unrot doesn't run them: is a line with "
        "``` missing above and below?"]
    [note] = _outside("pip install demo\n\nThen:\n\nnpm install\nnpm start\n")
    assert note.startswith("line 1, lines 5-6 look like commands")
    [note] = _outside("- Then\n\n  uv publish --token x\n")
    assert note.startswith("line 3 looks like a command, but isn't")


@pytest.mark.parametrize("md", [
    f"```sh\n{COMBINE}\n```\n",
    f"    {COMBINE}\n",  # an indented code block
    f"<!--\n{COMBINE}\n-->\n",
    "a\rb\rc\n\nUse:\n```sh\npip install -U demo\n```\n",
    "Run `pip install demo`\n",
    "`pip install demo`\n",
    "pip install demo is all you need.\n",
    "pip installs demo, and git clones it\n",
    "make a wish\n",
    "which produces\n",
    "open settings\n",
    "pre-commit config example:\n",
    "git version 2.43.0\n",
    "ssh config manager\n",
    "docker compose support\n",
    "## Requirements\n\ndocker\n\nuv\n\ngit\n",
    "<!-- unrot: skip \"on purpose\" -->\n\npip install demo\n",
    "<!-- unrot skip -->\n\npip install demo\n",
    "<!--- unrot: skip --->\npip install demo\n",
    "pytest \u4f7f\u7528 Requests\n",
])
def test_ordinary_text_and_code_blocks_are_not(md: str) -> None:
    assert _outside(md) == []


def test_python_before_an_environment_is_noted() -> None:
    both = "```sh\npython -m venv .venv\nsource .venv/bin/activate  # or .venv\\Scripts\\activate\n```\n"
    assert len(_python(both)) == 1
    md = "```sh\n# Create and activate it\npython -m venv .venv\nsource .venv/bin/activate\n```\n"
    assert _python(md) == [
        "line 3 runs `python`: Macs, Debian and Ubuntu only have `python3` until a virtual "
        "environment is active, so it can fail there. unrot's container has both"]


@pytest.mark.parametrize("md", [
    "```sh\npython3 -m venv .venv\nsource .venv/bin/activate\npython -m demo\n```\n",
    "On a Mac, use `python3`.\n\n```sh\npython -m venv .venv\n```\n",
    "```sh\nconda activate demo\npython -m venv .venv\n```\n",
    "Get [Miniconda](https://x.test) first.\n\n```sh\npython -m venv .venv\n```\n",
    "```sh\nmise use python@3.12\npython -m venv .venv\n```\n",
    "```sh\n. env/bin/activate\npython -m venv .venv\n```\n",
    "```powershell\npython -m venv .venv\n```\n",
    "```sh\npython -m venv .venv\n.venv\\Scripts\\activate\n```\n",
    "```sh\npython -m venv .venv\n.venv/Scripts/pip install demo\n```\n",
    "```sh\nuv venv\nsource .venv/bin/activate\npython -m demo\n```\n",
])
def test_python_that_is_there_is_not(md: str) -> None:
    assert _python(md) == []


def test_the_plan_has_both_and_python_only_for_your_own(tmp_path, capsys) -> None:
    md = f"```sh\npython -m venv .venv\n```\n\n{COMBINE}\n"
    (tmp_path / "README.md").write_text(md)
    assert cli.main(["plan", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Note: lines 5-7 look like commands" in out and "Note: line 2 runs `python`" in out
    steps = prepare_all(parse(md), md)
    theirs = report.Target("github", "a/b", None, None, None)
    mine = report.Target("local", None, "/x", None, None)
    assert cli._advice(theirs, md, steps) == outside_blocks(md, steps)
    assert cli._advice(mine, md, steps, "alpine") == outside_blocks(md, steps)


def test_a_readme_without_any_code_block_still_has_the_note(tmp_path, capsys) -> None:
    (tmp_path / "README.md").write_text("# demo\n\npip install --upgrade demo\n")
    for how in ("plan", "run"):
        assert cli.main([how, str(tmp_path)]) == 0
        out = capsys.readouterr().out
        assert "has no code blocks" in out and "Note: line 3 looks like a command, but isn't" in out


def test_only_the_first_of_many_are_named() -> None:
    [note] = _outside("pip install demo\n\n" * 9)
    assert note.startswith("line 1, line 3, line 5, line 7, line 9 and 4 more look like commands")


def test_which_file_of_the_repo_a_path_in_the_container_is(tmp_path) -> None:
    for name in ("core/lib.py", "app/run.py", "app/made.py"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text("")
    md = "```sh\npython made.py > app/log.txt\ncat > made.py <<X\nx\nX\n```\n"
    steps = prepare_all(parse(md), md)
    whole = cli._in_repo(Checkout(tmp_path, "Demo", None, None), steps)
    assert whole("/home/ubuntu/demo/app/run.py") == "app/run.py"
    assert whole("/home/ubuntu/demo/app/../core/lib.py") == "core/lib.py"
    assert whole("/home/ubuntu/demo/app/made.py") is None  # the README's own
    assert whole("/home/ubuntu/other/app/run.py") is None and whole("/home/ubuntu/demo/gone.py") is None
    app = Checkout(tmp_path / "app", "app", None, None, top=tmp_path, top_name="Demo",
                   beside=frozenset({"core", "core/lib.py", "app"}))
    part = cli._in_repo(app, steps)
    assert part("/home/ubuntu/Demo/core/lib.py") == "core/lib.py"
    assert part("/home/ubuntu/Demo/app/run.py") == "app/run.py"


@pytest.mark.parametrize(("command", "there"), [
    ("demo test/a.yml", "tests/a.yml"), ("python examples/run.py --fast", "src/demo/examples/run.py"),
    ("demo --board ./boards/plain.board", "boards/plain.fen"), ("pytest check/unit/test_x.py::test_a",
                                                                "tests/unit/test_x.py"),
    ("demo tests/a.yml", None), ("demo app/models.py", None), ("demo a.yml", None),
    ("python ../test/a.yml", None), ("uv run --directory web python test/a.yml", None),
    ("python venv/test/b.py", None), ("demo runs/exp2/c.toml", None), ("python old/run.py", None),
    ("demo output/index.html", None), ("cd web\ndemo test/a.yml", None), ("demo /x/test/a.yml", None)])
def test_a_path_that_is_elsewhere_in_the_project(tmp_path: Path, command: str, there: str | None) -> None:
    for name in ("tests/a.yml", "src/demo/examples/run.py", "boards/plain.fen", "tests/unit/test_x.py",
                 "src/x/models.py", "src/y/models.py", "docs/index.html", ".git/test/a.yml",
                 "venv/lib/test/b.py", "runs/exp1/c.toml", "x/old/run.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).touch()
    (tmp_path / "old").symlink_to("x/old")
    md = f"# demo\n\n```sh\n{command}\n```\n"
    step, files = prepare_all(parse(md), md)[0], project_files(tmp_path, {"venv"})
    words = command.replace("=", " ").split()

    def noted(said: list[str] | None) -> list[str]:
        return files_elsewhere([(step, said)], files, lambda path: (tmp_path / path).exists())
    notes = noted([f"Error: {word.split('::')[0].removeprefix('./')}: No such file" for word in words])
    assert len(notes) == (there is not None) and all(f", only `{there}`" in n for n in notes)
    assert noted([f"Error: it went wrong in {command}"]) == []
    # One that wasn't run, for want of the reader's file.
    assert noted(None) == (notes if words[0] == "python" else [])


@pytest.mark.parametrize(("command", "lacks"), [
    ("python examples/train.py", "examples/train.py"),
    ("python3 -u ./examples/train.py -v", "examples/train.py"),
    ("python setup.py install", "setup.py"), ("bash examples/get.sh", "examples/get.sh"),
    ("pip install -r examples/requirements.txt", "examples/requirements.txt"),
    ("python demos/train.py", None),  # a folder that it doesn't have: the reader may be elsewhere
    ("python train.py", None), ("python examples/my_train.py", None), ("python ../x/train.py", None),
    ("python examples/there.py", None),  # the project has it
    ("python examples/deep.py", None),  # in `src/examples`, where the README may have gone to
    ("python examples/made.py", None), ("python examples/saved.py", None)])
def test_a_file_that_the_project_lacks(command: str, lacks: str | None) -> None:
    files = {"there.py": ["examples/there.py"], "deep.py": ["src/examples/deep.py"],
             "pyproject.toml": ["pyproject.toml"]}
    readme = "Create `examples/made.py`:\n\n`demo init > examples/saved.py`\n"
    path = next(w for w in command.split() if w.endswith((".py", ".sh", ".txt")))
    said = (f"ERROR: Could not open requirements file: [Errno 2] No such file or directory: '{path}'"
            if "pip" in command else f"bash: {path}: No such file or directory" if "bash" in command else
            f"python: can't open file '/home/ubuntu/demo/{path}': [Errno 2] No such file or directory")
    assert lacks_what_it_runs(command, [said, ""], readme, files) == lacks
    assert lacks_what_it_runs(command, [said, "ValueError: x"], readme, files) is None
    if "setup.py" in command:  # it may be for another tool, or in another folder
        assert lacks_what_it_runs(command, [said], readme, {"a.py": ["a.py"]}) is None
        assert lacks_what_it_runs(command, [said], readme, {**files, "setup.py": ["b/setup.py"]}) is None
