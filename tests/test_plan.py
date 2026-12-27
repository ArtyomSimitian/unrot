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
        "The commands start in the project's folder.",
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
    assert "start in the home folder" in capsys.readouterr().out


def test_readme_without_blocks(repo, capsys) -> None:
    (repo / "README.md").write_text("# Demo\n")
    assert main(["plan", str(repo)]) == EXIT_PASS
    assert capsys.readouterr().out == "README.md has no code blocks, so there is nothing to check. " \
        "unrot doesn't run commands that are inside a sentence.\n"


def test_files_are_looked_up_in_the_repo_only(repo, tmp_path) -> None:
    (tmp_path / "outside.py").write_text("")
    (repo / "link.py").symlink_to(tmp_path / "outside.py")
    exists = cli._repo_files(repo)
    assert exists("README.md") and exists("./README.md")
    assert not any(map(exists, ["missing.py", "../outside.py", str(tmp_path / "outside.py"), "link.py",
                                "a\0b", "x" * 5000]))


def test_an_ignored_file_is_not_there(repo) -> None:
    (repo / "dist" / "sub").mkdir(parents=True)
    (repo / "dist" / "sub" / "x.sh").write_text("")
    exists = cli._repo_files(repo, {"dist"})
    assert exists("README.md") and not exists("dist") and not exists("./dist/sub/x.sh")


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


@pytest.mark.parametrize(("script", "line"), [
    ("git clone https://x.org/a/demo\npip install -e .", 9),
    ("$ git clone https://x.org/a/demo\n$ pip3 install .", 9),
    ("git clone https://x.org/a/demo\ncd demo\npip install .", None),
    ("git clone https://x.org/a/demo && cd demo\npip install .", None),
    ("git clone https://x.org/a/demo .\npip install .", None),
])
def test_another_way_to_install_that_never_enters_the_clone(script: str, line: int | None) -> None:
    md = f"## Install\n```sh\npip install demo\n```\nOr from source:\n\n```sh\n{script}\n```\n"
    steps = prepare_all(parse(md), md, own=("demo",))
    assert (steps[1].skip_reason or "").startswith("alternative to line")
    assert [n.split(" installs from")[0] for n in notes(steps)] == ([] if line is None else [f"line {line}"])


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


def test_planning_has_a_time_limit(tmp_path, monkeypatch, capsys) -> None:
    (tmp_path / "README.md").write_text("```sh\necho hi\n```\n")
    monkeypatch.setattr(cli, "PLAN_TIMEOUT", 1)
    monkeypatch.setattr(cli, "prepare_all", lambda *args: time.sleep(10))
    start = time.monotonic()
    assert cli.main(["plan", str(tmp_path)]) == 2
    assert time.monotonic() - start < 5
    assert "planning README.md took longer than 1s" in capsys.readouterr().err
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_a_plan_that_stops_at_a_blank_agrees_with_itself(tmp_path, capsys) -> None:
    (tmp_path / "README.md").write_text("```sh\necho a\necho <your name>\n```\n")
    assert main(["plan", str(tmp_path)]) == EXIT_PASS
    out, err = capsys.readouterr()
    assert "1 of 1 blocks to run (1 not to the end)" in err
    assert "has a blank for the reader to fill in (line 3), runs up to there" in out
    assert "No block would run" not in out


@pytest.mark.parametrize(("fence", "reason"), [
    ("powershell", "for another system (powershell)"), ("cmd", "for another system (cmd)"),
    ("fish", "for another shell than bash (fish)"), ("python", "not shell (python)"),
    ("", "has no language label and doesn't look like commands"),
])
def test_a_skipped_block_says_what_it_is(tmp_path, capsys, fence, reason) -> None:
    (tmp_path / "README.md").write_text(f"```{fence}\nx = 1\n```\n")
    assert main(["plan", str(tmp_path)]) == EXIT_PASS
    out = capsys.readouterr().out
    assert reason in out
    assert ("unrot runs its commands on Linux" in out) is (fence in ("powershell", "cmd"))
