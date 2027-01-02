"""A tool the README takes for granted: a note says so (with --strict it fails for
that), and the rest of it is run with the tool installed."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from unrot import report
from unrot.cli import main
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.retry import _lacks
from unrot.runner import BlockResult, ShellSession
from unrot.supply import install_command, shell_command

NO_UV = "/tmp/unrot/block_1.sh: line 1: uv: command not found"
NO_POETRY = NO_UV.replace("uv:", "poetry:")


def _result(code: int, output: str = "") -> BlockResult:
    return BlockResult(code, output, None if code == 0 else 1, 0.1)


def _build(blocks: list[str], results: list[BlockResult],
           lacking: dict[int, list[BlockResult]], intro: str = "", strict: bool = False) -> report.RunReport:
    md = "# T\n\n" + intro + "\n\n".join(f"```sh\n{b}\n```" for b in blocks) + "\n"
    steps = prepare_all(parse(md), md)
    done = {s.block.index: r for s, r in zip(steps, results, strict=False)}
    return report.build("README.md", steps, done, markdown=md, lacking=lacking, strict=strict)


def test_a_package_of_its_own_for_every_tool() -> None:
    assert "install -q --no-cache-dir uv " in (install_command("uvx") or "")
    assert " corepack " in f"{install_command('corepack')} "
    assert "rust-just" in (install_command("just") or "")
    assert install_command("some-project") is None and shell_command("uv") is None


def test_a_python_beside_the_images_own() -> None:
    script = install_command("python3.11") or ""
    assert "install -q 3.11\n" in script and '"$py" /usr/local/bin/python3.11\n' in script
    assert "%" not in script and "/usr/local/bin/$n" not in script  # `python` stays what it is
    assert install_command("python3") is None and install_command("python3.11-config") is None


def test_a_step_with_another_python_counts_once_it_is_there() -> None:
    lacks = _result(127, "/tmp/unrot/block_1.sh: line 1: python3.11: command not found")
    r = _build(["python3.11 -m venv x"], [_result(0)], {0: [lacks]})
    assert r.verdict == "pass" and "with python3.11 installed by unrot" in r.blocks[0].detail
    r = _build(["python3.11 -m venv x"], [lacks], {})
    assert (r.verdict, r.blocks[0].reason) == ("couldn't-verify", "another Python version")


def test_conda_and_mamba_come_together() -> None:
    conda = install_command("conda") or ""
    assert conda == install_command("mamba") != install_command("micromamba")
    assert "sha256sum -c" in conda and "sha256sum -c" in (install_command("micromamba") or "")
    assert "anaconda.com" not in conda and "defaults" not in conda
    assert shell_command("conda") == shell_command("mamba") != shell_command("micromamba")
    assert "$HOME/miniforge3" not in conda + (shell_command("conda") or "")  # a README may put its own there


def test_an_install_ends_in_the_container_too(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, ...]] = []
    monkeypatch.setattr(ShellSession, "_docker", lambda self, *args, timeout: asked.append(args))
    shell = ShellSession("x")
    shell.container_id = "c"
    assert shell.supply("uv") and asked[0][:3] == ("exec", "c", "timeout")


def test_the_readme_fails_if_strict_and_later_blocks_are_judged() -> None:
    lacking = {0: [_result(127, NO_POETRY)]}
    r = _build(["poetry install", "poetry run x"], [_result(0), _result(0)], lacking, strict=True)
    assert r.verdict == "fail" and [b.status for b in r.blocks] == ["fail", "pass"]
    first = r.blocks[0]
    assert first.missing_tool == "poetry" and first.supplied is not None and first.supplied.status == "pass"
    assert report.to_json(r)["blocks"][0]["supplied"]["status"] == "pass"


def test_what_the_rest_of_the_block_came_to_decides_about_later_blocks() -> None:
    lacking = {0: [_result(127, NO_POETRY)]}
    results = [_result(1, "odd"), _result(1, "cat: made-by-it: No such file")]
    r = _build(["poetry install", "cat made-by-it"], results, lacking)
    assert [b.status for b in r.blocks] == ["couldn't-verify", "couldn't-verify"]
    assert r.blocks[1].reason == "may depend on an earlier step"


def test_a_readme_that_links_to_the_tool_is_judged_on_the_rest() -> None:
    lacking = {0: [_result(127, NO_UV)]}
    r = _build(["uv venv"], [_result(0)], lacking, "You need [uv](https://docs.astral.sh/uv/).\n\n")
    assert r.verdict == "pass" and r.blocks[0].supplied is None and r.blocks[0].missing_tool == "uv"
    assert "with uv installed by unrot" in r.blocks[0].detail
    r = _build(["uv venv"], [_result(1, "odd")], lacking, "You need [uv](https://docs.astral.sh/uv/).\n\n")
    assert r.verdict == "couldn't-verify"


def test_an_earlier_step_that_did_not_happen_may_bring_the_tool() -> None:
    lacking = {1: [_result(127, NO_UV)]}
    r = _build(["./setup.sh", "uv venv"], [_result(1, "odd"), _result(0)], lacking)
    assert [b.status for b in r.blocks] == ["couldn't-verify", "pass"]


@pytest.mark.docker
@pytest.mark.network
def test_the_rest_of_the_readme_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "README.md").write_text(
        "# T\n\n```sh\necho once >> log\njust --version\n```\n\n```sh\njust --version && cat log\n```\n")
    assert main(["run", str(tmp_path), "--json", "--strict"]) == 1
    first, second = json.loads(capsys.readouterr().out)["blocks"]
    assert first["status"] == "fail" and first["reason"] == "assumes a tool"
    assert first["supplied"]["status"] == "pass"
    assert second["status"] == "pass" and second["output_tail"].count("once") == 1


@pytest.mark.docker
@pytest.mark.network
def test_conda_as_in_a_new_terminal(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def python(minor: int) -> str:
        return f"python -c 'import sys; assert sys.version_info[:2] == (3, {minor}), sys.version'"

    blocks = [f"{python(12)}\nconda create -n demo python=3.11 && conda activate demo\n{python(11)}",
              f"{python(11)}\nconda deactivate\n{python(12)}\nsource activate demo\n{python(11)}",
              f"conda deactivate\nmamba activate demo\n{python(11)}\nmamba deactivate\nconda run -n demo ls",
              "conda activate myenv"]
    (tmp_path / "README.md").write_text("\n\n".join(
        ["# T\n\nYou need [conda](https://conda.io).", *(f"```sh\n{b}\n```" for b in blocks)]) + "\n")
    main(["run", str(tmp_path), "--json"])
    result = json.loads(capsys.readouterr().out)
    assert [(b["status"], b["reason"]) for b in result["blocks"]] == [("pass", None)] * 3 + [
        ("couldn't-verify", "needs your conda environment")], result
    assert result["verdict"] == "works-so-far"


@pytest.mark.docker
@pytest.mark.network
def test_conda_installs_beside_pip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "README.md").write_text(
        "# T\n\n```sh\npip install six\n```\n\n```sh\nconda install tqdm\n```\n\n"
        "```sh\npython -c 'import six, tqdm, sys; assert sys.version_info[:2] == (3, 12)'\n```\n")
    main(["run", str(tmp_path), "--json"])
    assert [b["status"] for b in json.loads(capsys.readouterr().out)["blocks"]] == ["pass"] * 3


@pytest.mark.docker
@pytest.mark.network
def test_micromamba(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "README.md").write_text(
        "# T\n\nYou need [micromamba](https://mamba.readthedocs.io).\n\n"
        "```sh\nmicromamba create -n demo python=3.11\nmicromamba activate demo\n```\n\n"
        "```sh\npython -c 'import sys; assert sys.version_info[:2] == (3, 11)'\nmicromamba deactivate\n```\n")
    main(["run", str(tmp_path), "--json"])
    assert {b["status"] for b in json.loads(capsys.readouterr().out)["blocks"]} == {"pass"}


@pytest.mark.docker
@pytest.mark.network
def test_conda_and_micromamba_side_by_side(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def python(minor: int) -> str:
        return f"python -c 'import sys; assert sys.version_info[:2] == (3, {minor}), sys.version'"

    blocks = ["micromamba create -n mm python=3.11", "conda create -n cc python=3.10",
              f"micromamba activate mm\n{python(11)}\nmicromamba deactivate",
              f"mamba activate cc\n{python(10)}\nmamba deactivate", "conda install tqdm\nconda deactivate",
              "! conda activate my-env"]
    (tmp_path / "README.md").write_text("\n\n".join(
        ["# T\n\nYou need [micromamba](https://mamba.readthedocs.io) and [conda](https://conda.io).",
         *(f"```sh\n{b}\n```" for b in blocks)]) + "\n")
    main(["run", str(tmp_path), "--json"])
    assert {b["status"] for b in json.loads(capsys.readouterr().out)["blocks"]} == {"pass"}


def test_the_version_in_the_conda_environment_counts() -> None:
    error = "ERROR: Could not find a version that satisfies the requirement x (from versions: none)\n" \
            "ERROR: No matching distribution found for x"
    md = "Requires Python 3.9 - 3.11.\n\n```sh\npip install x\n```\n"
    steps = prepare_all(parse(md), md)

    def status(python: int | None) -> tuple[str, str]:
        result = replace(_result(1, error), python=python)
        [b] = report.build("README.md", steps, {0: result}, markdown=md, python=12).blocks
        return b.status, b.reason or ""

    assert status(None) == status(13) == ("couldn't-verify", "another Python version")
    assert status(10)[0] == "fail"


@pytest.mark.parametrize(("made", "status"), [
    ("conda create -n x python=3.9", "fail"), ("conda create -n x 'python==3.9.1' y", "fail"),
    ("conda create -n x python", "couldn't-verify"), ("conda create -n x python=3.10", "couldn't-verify"),
    ("echo python=3.9", "couldn't-verify")])
def test_a_version_that_the_readme_chose_itself(made: str, status: str) -> None:
    error = "ERROR: Ignored the following versions that require a different python version: 1.0 " \
            "Requires-Python >=3.10\nERROR: Could not find a version that satisfies the requirement x " \
            "(from versions: none)\nERROR: No matching distribution found for x"
    md = f"Requires Python 3.10 or newer.\n\n```sh\n{made}\nconda activate x\npip install x\n```\n"
    steps = prepare_all(parse(md), md)
    result = replace(_result(1, error), python=9, failed_line=3)
    [b] = report.build("README.md", steps, {0: result}, markdown=md, python=12).blocks
    assert b.status == status and (status == "fail") == (b.reason != "another Python version")


def test_a_module_from_before_the_conda_environment() -> None:
    error = "Traceback (most recent call last):\n  File \"<string>\", line 1, in <module>\n" \
            "ModuleNotFoundError: No module named 'part'"
    md = "```sh\npip install demo\n```\n\n```sh\npython -c 'import part'\n```\n"
    steps = prepare_all(parse(md), md)
    for other, status in ((False, "fail"), (True, "couldn't-verify")):
        results = {0: _result(0), 1: replace(_result(1, error), python=11, other_python=other)}
        assert report.build("README.md", steps, results, markdown=md).blocks[1].status == status


@pytest.mark.docker
@pytest.mark.network
def test_pipx_accepts_the_folders_that_unrot_made(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # It refuses to install anything below a folder that a group can write to.
    (tmp_path / "README.md").write_text("# T\n\n```sh\npipx install pycowsay\n```\n")
    main(["run", str(tmp_path), "--json"])
    [block] = json.loads(capsys.readouterr().out)["blocks"]
    assert block["status"] == "pass" and "with pipx installed by unrot" in block["detail"]


@pytest.mark.parametrize("script, found", [
    ("uvx foo", ("uv", 1)), ("curl -LsSf https://astral.sh/uv/install.sh | sh\nuv sync", None)])
def test_a_tool_that_only_the_text_mentions_is_installed_too(
        script: str, found: tuple[str, int] | None) -> None:
    md = f"# T\n\nYou can install uv with your package manager: `brew install uv`.\n\n```sh\n{script}\n```\n"
    steps = prepare_all(parse(md), md)
    line = script.count("\n") + 1
    result = BlockResult(127, NO_UV.replace("line 1", f"line {line}"), line, 0.1)
    assert _lacks(steps[0], steps, result, md, set()) == found


@pytest.mark.docker
@pytest.mark.network
def test_the_python_that_the_readme_asks_for(base_image: str, tmp_path: Path,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "demo"\nrequires-python = ">=3.13"\n')
    (tmp_path / "README.md").write_text(
        "# Demo\n\nRequires Python 3.13 or newer.\n\n```sh\npython3 --version\npip --version\n"
        "pip install pyfiglet && pyfiglet hi\npython3.13 -m venv x\n"
        "python -c 'import sys; assert sys.version_info >= (3, 13)'\n```\n")
    assert main(["run", str(tmp_path), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["verdict"] == "pass"
    assert any("Python 3.13" in note for note in result["notes"])


def test_the_runners_of_a_projects_tasks() -> None:
    assert "go-task-bin" in (install_command("task") or "") and "cmake" in (install_command("ctest") or "")


def test_the_reader_has_the_command_of_an_account_they_need() -> None:
    lacks = _result(127, "/tmp/unrot/block_1.sh: line 1: gh: command not found")
    r = _build(["gh release download x/demo", "demo run"], [lacks, _result(0)], {})
    assert (r.blocks[0].status, r.blocks[0].reason) == ("couldn't-verify", "another product")
