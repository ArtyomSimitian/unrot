"""A tool the README takes for granted: it fails for that, and the rest of it
is run with the tool installed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from unrot import report
from unrot.cli import main
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.retry import _lacks
from unrot.runner import BlockResult
from unrot.supply import install_command

NO_UV = "/tmp/unrot/block_1.sh: line 1: uv: command not found"


def _result(code: int, output: str = "") -> BlockResult:
    return BlockResult(code, output, None if code == 0 else 1, 0.1)


def _build(blocks: list[str], results: list[BlockResult],
           lacking: dict[int, list[BlockResult]], intro: str = "") -> report.RunReport:
    md = "# T\n\n" + intro + "\n\n".join(f"```sh\n{b}\n```" for b in blocks) + "\n"
    steps = prepare_all(parse(md), md)
    done = {s.block.index: r for s, r in zip(steps, results, strict=False)}
    return report.build("README.md", steps, done, markdown=md, lacking=lacking)


def test_a_package_of_its_own_for_every_tool() -> None:
    assert "install -q --no-cache-dir uv " in (install_command("uvx") or "")
    assert "rust-just" in (install_command("just") or "")
    assert install_command("some-project") is None and install_command("conda") is None


def test_the_readme_still_fails_and_later_blocks_are_judged() -> None:
    lacking = {0: [_result(127, NO_UV)]}
    r = _build(["uv venv", "uv run x"], [_result(0), _result(0)], lacking)
    assert r.verdict == "fail" and [b.status for b in r.blocks] == ["fail", "pass"]
    first = r.blocks[0]
    assert first.missing_tool == "uv" and first.supplied is not None and first.supplied.status == "pass"
    assert report.to_json(r)["blocks"][0]["supplied"]["status"] == "pass"


def test_what_the_rest_of_the_block_came_to_decides_about_later_blocks() -> None:
    lacking = {0: [_result(127, NO_UV)]}
    results = [_result(1, "odd"), _result(1, "cat: made-by-uv: No such file")]
    r = _build(["uv venv", "cat made-by-uv"], results, lacking)
    assert [b.status for b in r.blocks] == ["fail", "couldn't-verify"]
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
def test_the_rest_of_the_readme_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "README.md").write_text(
        "# T\n\n```sh\necho once >> log\nuv --version\n```\n\n```sh\nuv --version && cat log\n```\n")
    assert main(["run", str(tmp_path), "--json"]) == 1
    first, second = json.loads(capsys.readouterr().out)["blocks"]
    assert first["status"] == "fail" and first["reason"] == "assumes a tool"
    assert first["supplied"]["status"] == "pass"
    assert second["status"] == "pass" and second["output_tail"].count("once") == 1


@pytest.mark.docker
def test_pipx_accepts_the_folders_that_unrot_made(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # It refuses to install anything below a folder that a group can write to.
    (tmp_path / "README.md").write_text("# T\n\n```sh\npipx install pycowsay\n```\n")
    main(["run", str(tmp_path), "--json"])
    [block] = json.loads(capsys.readouterr().out)["blocks"]
    assert block["supplied"]["status"] == "pass"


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
