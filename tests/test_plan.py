"""`unrot plan`: what would run and why, without Docker."""

import json
import signal
import subprocess
import time

import pytest

from tests.test_checkout import _make_repo
from unrot import cli
from unrot.cli import EXIT_ERROR, EXIT_PASS, main
from unrot.parser import parse
from unrot.planner import apt_without_update, notes, prepare_all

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


@pytest.mark.parametrize(("line", "blocks"), [
    (2, ["sudo apt install jq"]),
    (3, ["echo hi\nsudo apt-get -y install jq\napt update"]),
    (6, ["echo hi", "sudo -E apt-get install \\\n  jq"]),
    (2, ["cd x && apt install jq"]),
    (None, ["sudo apt update && sudo apt install jq"]),
    (None, ["sudo apt-get -qq update", "sudo apt install jq"]),
    (None, ["sudo add-apt-repository ppa:a/b\nsudo apt install jq"]),
    (None, ["curl -fsSL https://deb.nodesource.com/setup_26.x | sudo -E bash -\nsudo apt install nodejs"]),
    (2, ["echo jq | xargs sudo apt-get install -y"]),
    (2, ["ls | xargs -n 5 apt-get install"]),
    (2, ["sudo bash -c 'apt-get install -y jq'"]),
    (2, ["timeout 60 sudo apt-get install -y jq"]),
    (2, ["nice -n 10 sh -ec \"cd /; apt install jq\""]),
    (2, ["sudo /usr/bin/apt-get install -y jq"]),
    (3, ["curl -s https://deb.nodesource.com/gpgkey/nodesource.gpg.key\nsudo apt install jq"]),
    (None, ["sudo bash -c 'apt-get update && apt-get install -y jq'"]),
    (None, ["bash apt install", "sh -c"]),
    (None, ["pip install apt", "echo apt install", "# apt install jq\nls"]),
])
def test_apt_install_without_an_update(line: int | None, blocks: list[str]) -> None:
    md = "\n".join(f"```sh\n{b}\n```\n" for b in blocks)
    steps = prepare_all(parse(md), md)
    assert apt_without_update(steps) == line
    assert [f"on line {line}:" in n for n in notes(steps)] == ([] if line is None else [True])


def test_an_apt_install_that_does_not_run_needs_no_update() -> None:
    md = "<!-- unrot: skip -->\n```sh\nsudo apt install jq\n```\n"
    assert apt_without_update(prepare_all(parse(md), md)) is None


@pytest.mark.parametrize(("line", "readme"), [
    (3, "<!-- unrot: skip -->\n```sh\nsudo apt update\n```\n"),
    (4, "```console\n$ echo a\n$ echo <your-name>\n$ sudo apt-get -y update\n```\n"),
])
def test_an_update_that_is_not_run_is_noted_as_such(line: int, readme: str) -> None:
    md = readme + "\n```sh\nsudo apt install jq\n```\n"
    [note] = notes(prepare_all(parse(md), md))
    install = readme.count("\n") + 3
    assert note == (f"the `apt update` on line {line} isn't run here: unrot runs one before "
                    f"the `apt install` on line {install}")


@pytest.mark.parametrize("other", ["```dockerfile\nRUN apt update\n```\n", "```sh\n# apt update\nls\n```\n"])
def test_an_update_that_no_reader_runs_does_not_count(other: str) -> None:
    md = other + "\n```sh\nsudo apt install jq\n```\n\n<!-- unrot: skip -->\n```sh\napt update\n```\n"
    [note] = notes(prepare_all(parse(md), md))
    assert note.startswith("no `apt update` before")


def test_plan_knows_which_files_the_repo_has(repo, capsys) -> None:
    (repo / "there.py").write_text("")
    (repo / "README.md").write_text("```sh\npython there.py\n```\n\n```sh\npython missing.py\n```\n")
    assert main(["plan", str(repo), "--json"]) == EXIT_PASS
    blocks = json.loads(capsys.readouterr().out)["blocks"]
    assert [(b["action"], b["reason"]) for b in blocks] == [
        ("run", "shell block (sh)"), ("couldn't-verify", "needs your file at line 6")]


def test_a_huge_path_is_not_looked_up(tmp_path) -> None:
    import time
    (tmp_path / "loop").symlink_to(".")
    exists = cli._repo_files(tmp_path)
    assert exists("loop/" * 20 + "loop")
    start = time.monotonic()
    assert not exists("loop/" * 100_000) and not exists("a/" * 100_000)
    assert time.monotonic() - start < 1


def test_an_interrupted_download_is_not_kept(tmp_path, monkeypatch) -> None:
    """study/score.py: half a README in its cache would fail every later run."""
    import hashlib
    import importlib.util
    import io
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("score", Path(__file__).parents[1] / "study" / "score.py")
    assert spec is not None and spec.loader is not None
    score = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(score)
    monkeypatch.setattr(score, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(score.urllib.request, "urlopen", lambda *a, **k: io.StringIO(
        json.dumps({"info": {"description": "# Demo"}})))
    entry = {"pypi": "demo", "version": "1", "sha256": hashlib.sha256(b"# Demo").hexdigest()}

    def cut_short(self: Path, data: bytes) -> None:
        with open(self, "wb") as f:
            f.write(data[:3])
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(Path, "write_bytes", cut_short)
        with pytest.raises(KeyboardInterrupt):
            score.readme(entry)
    assert score.readme(entry) == "# Demo"
    assert [p.name for p in (tmp_path / "cache").iterdir() if "." not in p.name] == [entry["sha256"]]


def test_planning_has_a_time_limit(tmp_path, monkeypatch, capsys) -> None:
    (tmp_path / "README.md").write_text("```sh\necho hi\n```\n")
    monkeypatch.setattr(cli, "PLAN_TIMEOUT", 1)
    monkeypatch.setattr(cli, "prepare_all", lambda *args: time.sleep(10))
    start = time.monotonic()
    assert cli.main(["plan", str(tmp_path)]) == 2
    assert time.monotonic() - start < 5
    assert "planning README.md took longer than 1s" in capsys.readouterr().err
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0
