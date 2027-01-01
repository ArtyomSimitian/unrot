"""The script in action.yml, run by bash with stand-ins for uv and for the unrot it installs."""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

ACTION = Path(__file__).parent.parent / "action.yml"
KEYS = "key=${ANTHROPIC_API_KEY-unset}/${UNROT_AI_KEY-unset}"
UV = f"""#!/bin/bash
echo "uv $*, cache=${{UV_CACHE_DIR-unset}}, PYTHONPATH=${{PYTHONPATH-unset}}, {KEYS}"
"""
UNROT = f"""#!/bin/bash
echo "unrot $*"
echo "PYTHONPATH=${{PYTHONPATH-unset}}, {KEYS}"
"""


def start_action(tmp_path: Path, path: str, uv: str = UV, unrot: str = UNROT,
                 **env: str) -> subprocess.Popen[str]:
    script = ACTION.read_text().split("      run: |\n")[1]
    fake = tmp_path / "bin" / "uv"
    for program, text in ((fake, uv), (tmp_path / "unrot-venv" / "bin" / "unrot", unrot)):
        program.parent.mkdir(parents=True, exist_ok=True)
        program.write_text(text)
        program.chmod(0o755)
    inputs = {"UNROT_TARGET": path, "UNROT_FILE": "", "UNROT_BLOCK_TIMEOUT": "", "UNROT_TOTAL_TIMEOUT": "",
              "UNROT_STRICT": "", "UNROT_AI": "", "UNROT_AI_KEY": "", "UNROT_AI_LIMIT": "",
              "RUNNER_OS": "Linux", "GITHUB_WORKSPACE": str(tmp_path / "work"),
              "RUNNER_TEMP": str(tmp_path), "GITHUB_ACTION_PATH": str(tmp_path),
              "GITHUB_OUTPUT": str(tmp_path / "output")}
    return subprocess.Popen(["bash", "-e", "-o", "pipefail", "-c", script], cwd=tmp_path / "work", text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={
                                **os.environ, **inputs, **env, "PATH": f"{fake.parent}:{os.environ['PATH']}"})


def run_action(tmp_path: Path, path: str, uv: str = UV, unrot: str = UNROT,
               **env: str) -> tuple[int, str, str]:
    with start_action(tmp_path, path, uv, unrot, **env) as step:
        printed, _ = step.communicate(timeout=30)
    return step.returncode, printed, (tmp_path / "output").read_text()


@pytest.fixture
def work(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    (work / "docs" / "api").mkdir(parents=True)
    return work


@pytest.mark.parametrize("path", [".", "docs", "./docs/api/", "docs/../docs"])
def test_a_folder_is_run(tmp_path: Path, work: Path, path: str) -> None:
    code, printed, output = run_action(tmp_path, path)
    assert (code, output) == (0, "exit-code=0\n")
    assert f"unrot run --annotations -- {path}\n" in printed


def test_a_full_path_is_run(tmp_path: Path, work: Path) -> None:
    code, printed, _ = run_action(tmp_path, str(work.resolve() / "docs"))
    assert code == 0, printed


def test_the_workspace_may_be_behind_a_link(tmp_path: Path, work: Path) -> None:
    linked = tmp_path / "linked"
    linked.symlink_to(work)
    (work / "bad").symlink_to("/")
    assert run_action(tmp_path, f"{linked}/docs", GITHUB_WORKSPACE=str(linked))[0] == 0
    assert run_action(tmp_path, f"{linked}/bad", GITHUB_WORKSPACE=str(linked))[0] == 2


@pytest.mark.parametrize("target", [".", "/", "docs"])
@pytest.mark.parametrize("path", ["linked", "linked/", "docs/../linked"])
def test_a_link_is_refused(tmp_path: Path, work: Path, target: str, path: str) -> None:
    # A pull request can make it lead to files the workflow never named.
    (work / "linked").symlink_to(target)
    code, printed, output = run_action(tmp_path, path)
    assert (code, output) == (2, "exit-code=2\n")
    assert "must not go through a link" in printed
    assert "uv " not in printed


def test_the_tested_repos_python_modules_are_not_used(tmp_path: Path, work: Path) -> None:
    code, printed, _ = run_action(tmp_path, ".", PYTHONPATH="src", PYTHONHOME="src", UV_CACHE_DIR="cache")
    assert code == 0
    assert "cache=unset, PYTHONPATH=unset" in printed
    assert "\nPYTHONPATH=unset" in printed


def test_the_jobs_settings_dont_leave_unrot_out(tmp_path: Path, work: Path) -> None:
    # They are for `uv sync` in a Docker build, or for torch, and unrot is a project, too.
    names = ["UV_NO_INSTALL_PROJECT", "UV_NO_INSTALL_LOCAL", "UV_NO_INSTALL_WORKSPACE",
             "UV_NO_BUILD_ISOLATION"]
    uv = f"#!/bin/bash\necho \"{' '.join(f'${{{name}-unset}}' for name in names)}\"\n"
    code, printed, _ = run_action(tmp_path, ".", uv, **dict.fromkeys(names, "1"))
    assert code == 0
    assert printed.startswith("unset unset unset unset\nunrot run")


@pytest.mark.parametrize("code", [1, 2, 137])
def test_the_exit_code_is_unrots(tmp_path: Path, work: Path, code: int) -> None:
    done, _, output = run_action(tmp_path, ".", unrot=f"#!/bin/bash\nexit {code}\n")
    assert (done, output) == (code, f"exit-code={code}\n")


@pytest.mark.parametrize(("value", "passed_on"), [
    ("", False), ("false", False), ("False", False), ("true", True), ("TRUE", True)])
def test_strict_is_only_on_if_asked_for(tmp_path: Path, work: Path, value: str, passed_on: bool) -> None:
    code, printed, _ = run_action(tmp_path, ".", UNROT_STRICT=value)
    assert code == 0
    assert f"unrot run --annotations{' --strict' * passed_on} -- .\n" in printed


def test_a_mistyped_strict_stops_the_job(tmp_path: Path, work: Path) -> None:
    # Taken as `false`, it would hide failures from somebody who asked for them.
    code, printed, output = run_action(tmp_path, ".", UNROT_STRICT="yes")
    assert (code, output) == (2, "exit-code=2\n")
    assert "`strict` must be true or false" in printed and "uv " not in printed


def test_the_inputs_reach_unrot(tmp_path: Path, work: Path) -> None:
    code, printed, _ = run_action(tmp_path, ".", UNROT_FILE="docs/a b.md", UNROT_BLOCK_TIMEOUT="7",
                                  UNROT_TOTAL_TIMEOUT="8")
    assert code == 0
    assert ("unrot run --annotations --file=docs/a b.md --block-timeout=7 --total-timeout=8 -- .\n"
            in printed)


def test_the_key_reaches_only_unrot(tmp_path: Path, work: Path) -> None:
    code, printed, _ = run_action(tmp_path, ".", UNROT_AI="true", UNROT_AI_KEY=" k3y\n",
                                  UNROT_AI_LIMIT="0.25", ANTHROPIC_API_KEY="of the job")
    installed, started, settings = printed.splitlines()
    assert code == 0
    assert "--locked --extra ai," in installed and installed.endswith("key=unset/unset")
    assert started == "unrot run --annotations --ai --ai-limit=0.25 -- ."
    assert settings.endswith("key=k3y/unset")


@pytest.mark.parametrize(("env", "said"), [
    ({"UNROT_AI": "false", "UNROT_AI_KEY": "k3y"}, ""),
    ({"UNROT_AI": "true"}, "::notice title=unrot::AI check skipped: no key"),
    ({"UNROT_AI": "true", "UNROT_AI_KEY": "k\u00e9y"}, "isn't an API key"),
    ({"UNROT_AI": "true", "UNROT_AI_KEY": "k3y", "UNROT_AI_LIMIT": "0.00"}, "`ai-limit` must be dollars"),
    ({"UNROT_AI": "yes", "UNROT_AI_KEY": "k3y"}, "`ai` must be true or false")])
def test_without_a_right_ai_setup_the_rest_still_runs(
        tmp_path: Path, work: Path, env: dict[str, str], said: str) -> None:
    code, printed, _ = run_action(tmp_path, ".", **env)
    assert code == 0 and said in printed and "--extra" not in printed
    assert "unrot run --annotations -- .\n" in printed and printed.endswith("key=/unset\n")


@pytest.mark.parametrize("code", [1, 2])
def test_a_failed_install_is_not_a_broken_readme(tmp_path: Path, work: Path, code: int) -> None:
    done, printed, output = run_action(tmp_path, ".", f"#!/bin/bash\nexit {code}\n")
    assert (done, output) == (2, "exit-code=2\n")
    assert "unrot could not be installed" in printed and "unrot run" not in printed


@pytest.mark.parametrize("stop", [signal.SIGINT, signal.SIGTERM])
def test_a_cancelled_job_lets_unrot_clean_up(tmp_path: Path, work: Path, stop: signal.Signals) -> None:
    # GitHub's runner sends the signal to the step's bash only.
    unrot = ("#!/bin/bash\ntrap 'sleep 0.5; echo cleaned up; exit 2' TERM\n"
             "touch started; for i in {1..300}; do sleep 0.1; done\n")  # not for ever, if the test fails
    before = signal.signal(signal.SIGINT, signal.SIG_DFL)  # ignored if pytest itself is in the background
    try:
        step = start_action(tmp_path, ".", unrot=unrot)
    finally:
        signal.signal(signal.SIGINT, before)
    with step:
        for _ in range(100):
            if (work / "started").exists():
                break
            time.sleep(0.1)
        step.send_signal(stop)
        try:
            printed, _ = step.communicate(timeout=20)
        finally:
            step.kill()
    assert printed.endswith("cleaned up\n") and step.returncode == 2
    assert (tmp_path / "output").read_text() == "exit-code=2\n"
