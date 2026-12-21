"""`unrot plan`: what would run and why, without Docker."""

import json
import subprocess

import pytest

from tests.test_checkout import _make_repo
from unrot import cli
from unrot.cli import EXIT_ERROR, EXIT_PASS, main

README = (
    "# Demo\n\n## Install\n\n"
    "```bash\npip install demo\n```\n\n"             # line 6
    "```console\n$ demo --version\ndemo 1.0\n```\n\n"  # line 10
    "```python\nimport demo\n```\n\n"                # line 15
    "```sh\ncd app\nuvicorn app:app\n```\n"          # line 19
)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A local repo, with Docker made unusable: plan must not touch it."""
    def no_docker(*args, **kwargs):
        raise AssertionError("unrot plan used Docker")

    monkeypatch.setattr(cli, "ensure_image", no_docker)
    monkeypatch.setattr(cli, "ShellSession", no_docker)
    path = _make_repo(tmp_path)
    (path / "README.md").write_text(README)
    return path


def test_table_lists_every_block_with_action_and_reason(repo, capsys) -> None:
    assert main(["plan", str(repo)]) == EXIT_PASS
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "BLOCK         LANG     ACTION      REASON",
        "README.md:6   bash     run         shell block (bash)",
        "README.md:10  console  run         shell block (console), output compared with line 11",
        "README.md:15  python   skip        not shell (python)",
        "README.md:19  sh       background  shell block (sh), starts a server at line 20",
        "",
        "2 run, 1 background, 1 skip",
        "The shell starts inside the repo.",
    ]


def test_json_is_one_object_with_the_script(repo, capsys) -> None:
    assert main(["plan", str(repo), "--json"]) == EXIT_PASS
    plan = json.loads(capsys.readouterr().out)
    assert plan["schema"] == 1 and plan["readme"] == "README.md" and plan["start_in_repo"] is True
    assert plan["target"]["kind"] == "local"
    assert [b["action"] for b in plan["blocks"]] == ["run", "run", "skip", "background"]
    assert plan["blocks"][0]["script"] == "pip install demo\n"
    assert plan["blocks"][0]["headings"] == ["Demo", "Install"]
    assert plan["blocks"][1]["script"] == "demo --version\n"
    assert plan["blocks"][2]["script"] is None


def test_says_when_the_shell_starts_in_the_home_folder(repo, capsys) -> None:
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/example/demo"],
                   cwd=repo, check=False)
    (repo / "README.md").write_text("```bash\ngit clone https://github.com/example/demo\n```\n")
    assert main(["plan", str(repo)]) == EXIT_PASS
    assert "starts in the home folder" in capsys.readouterr().out


def test_readme_without_blocks(repo, capsys) -> None:
    (repo / "README.md").write_text("# Demo\n")
    assert main(["plan", str(repo)]) == EXIT_PASS
    assert capsys.readouterr().out == "No code blocks in README.md.\n"


def test_files_are_looked_up_in_the_repo_only(repo, tmp_path) -> None:
    (tmp_path / "outside.py").write_text("")
    (repo / "link.py").symlink_to(tmp_path / "outside.py")
    exists = cli._repo_files(repo)
    assert exists("README.md") and exists("./README.md")
    assert not any(map(exists, ["missing.py", "../outside.py", str(tmp_path / "outside.py"), "link.py",
                                "a\0b", "x" * 5000]))


def test_errors_exit_2_and_stay_json(repo, capsys) -> None:
    assert main(["plan", str(repo), "--file", "missing.md", "--json"]) == EXIT_ERROR
    error = json.loads(capsys.readouterr().out)
    assert error["exit_code"] == 2 and "missing.md" in error["error"]


def test_readme_text_cannot_write_escapes_or_workflow_commands(repo, capsys) -> None:
    (repo / "::error::x.md").write_text(
        "```\x1b[31mred\nx\n```\n<!-- unrot: skip \"\x1b[2J\" -->\n```sh\nx\n```\n")
    assert main(["plan", str(repo), "--file", "::error::x.md"]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert not any(line.startswith("::") for line in out.splitlines())
