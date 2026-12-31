"""The script in action.yml, run by bash with a stand-in for uv."""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

ACTION = Path(__file__).parent.parent / "action.yml"
UV = """#!/bin/bash
echo "uv $1, cache=${UV_CACHE_DIR-unset}, PYTHONPATH=${PYTHONPATH-unset}, last=${*: -1}"
"""


def start_action(tmp_path: Path, path: str, uv: str = UV, **env: str) -> subprocess.Popen[str]:
    script = ACTION.read_text().split("      run: |\n")[1]
    fake = tmp_path / "bin" / "uv"
    fake.parent.mkdir(exist_ok=True)
    fake.write_text(uv)
    fake.chmod(0o755)
    inputs = {"UNROT_TARGET": path, "UNROT_FILE": "", "UNROT_BLOCK_TIMEOUT": "", "UNROT_TOTAL_TIMEOUT": "",
              "UNROT_STRICT": "", "UNROT_AI": "", "UNROT_AI_KEY": "", "UNROT_AI_LIMIT": "",
              "RUNNER_OS": "Linux", "GITHUB_WORKSPACE": str(tmp_path / "work"),
              "RUNNER_TEMP": str(tmp_path), "GITHUB_ACTION_PATH": str(tmp_path),
              "GITHUB_OUTPUT": str(tmp_path / "output")}
    return subprocess.Popen(["bash", "-e", "-o", "pipefail", "-c", script], cwd=tmp_path / "work", text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env={
                                **os.environ, **inputs, **env, "PATH": f"{fake.parent}:{os.environ['PATH']}"})


def run_action(tmp_path: Path, path: str, uv: str = UV, **env: str) -> tuple[int, str, str]:
    with start_action(tmp_path, path, uv, **env) as step:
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
    assert f"PYTHONPATH=unset, last={path}\n" in printed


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
    assert "uv sync, cache=unset, PYTHONPATH=unset" in printed
    assert "uv run, cache=unset, PYTHONPATH=unset" in printed


def test_the_jobs_settings_dont_leave_unrot_out(tmp_path: Path, work: Path) -> None:
    # They are for `uv sync` in a Docker build, or for torch, and unrot is a project, too.
    names = ["UV_NO_INSTALL_PROJECT", "UV_NO_INSTALL_LOCAL", "UV_NO_INSTALL_WORKSPACE",
             "UV_NO_BUILD_ISOLATION"]
    uv = f"#!/bin/bash\necho \"{' '.join(f'${{{name}-unset}}' for name in names)}\"\n"
    code, printed, _ = run_action(tmp_path, ".", uv, **dict.fromkeys(names, "1"))
    assert (code, printed) == (0, "unset unset unset unset\n" * 2)


@pytest.mark.parametrize("code", [1, 2, 137])
def test_the_exit_code_is_unrots(tmp_path: Path, work: Path, code: int) -> None:
    done, _, output = run_action(tmp_path, ".", f"#!/bin/bash\n[[ $1 != run ]] || exit {code}\n")
    assert (done, output) == (code, f"exit-code={code}\n")


@pytest.mark.parametrize(("value", "passed_on"), [
    ("", False), ("false", False), ("False", False), ("true", True), ("TRUE", True)])
def test_strict_is_only_on_if_asked_for(tmp_path: Path, work: Path, value: str, passed_on: bool) -> None:
    uv = '#!/bin/bash\necho "uv $*"\n'
    code, printed, _ = run_action(tmp_path, ".", uv, UNROT_STRICT=value)
    assert code == 0
    assert f"unrot run --annotations{' --strict' * passed_on} -- .\n" in printed


def test_a_mistyped_strict_stops_the_job(tmp_path: Path, work: Path) -> None:
    # Taken as `false`, it would hide failures from somebody who asked for them.
    code, printed, output = run_action(tmp_path, ".", UNROT_STRICT="yes")
    assert (code, output) == (2, "exit-code=2\n")
    assert "`strict` must be true or false" in printed and "uv " not in printed


@pytest.mark.parametrize("stop", [signal.SIGINT, signal.SIGTERM])
def test_a_cancelled_job_lets_unrot_clean_up(tmp_path: Path, work: Path, stop: signal.Signals) -> None:
    # GitHub's runner sends the signal to the step's bash only.
    uv = ("#!/bin/bash\n[[ $1 == run ]] || exit 0\ntrap 'sleep 0.5; echo cleaned up; exit 2' TERM\n"
          "touch started; for i in {1..300}; do sleep 0.1; done\n")  # not for ever, if the test fails
    before = signal.signal(signal.SIGINT, signal.SIG_DFL)  # ignored if pytest itself is in the background
    try:
        step = start_action(tmp_path, ".", uv)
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
