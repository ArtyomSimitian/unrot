"""study/batch.py, with a fake unrot and no network."""

import importlib.util
import io
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests.test_checkout import _make_repo
from unrot.cli import EXIT_PASS, main

BATCH = Path(__file__).parents[1] / "study" / "batch.py"
SHA = "a" * 40

# Does what plan.txt / run-<n>.txt next to it say for the repo: a verdict, a
# reason (and the missing tool), an error, or how long to hang. Logs each call.
FAKE = '''
import json, sys, time
from pathlib import Path
here = Path(__file__).parent
command, url = sys.argv[1:3]
repo = url.removeprefix("https://github.com/")
with open(here / "calls", "a") as f:
    print(*sys.argv[1:], file=f)
said = json.loads((here / "says.json").read_text()).get(repo, {}).get(command)
if isinstance(said, list):
    n = sum(line.startswith(f"{command} {url} ") for line in (here / "calls").read_text().splitlines())
    said = said[min(n, len(said)) - 1]
if said == "hang":
    time.sleep(60)
if said == "crash":
    sys.exit("Traceback")
if said and said.startswith("error: "):
    print(json.dumps({"error": said[7:], "exit_code": 2}))
    sys.exit(2)
target = {"sha": "a" * 40}
if command == "plan":
    action = said or "run"
    print(json.dumps({"target": target, "readme": "README.md", "blocks": [{"action": action}]}))
else:
    verdict, _, reason = (said or "pass").partition(": ")
    reason, _, tool = reason.partition(": ")
    line, _, reason = reason.rpartition("@")  # "2@timed out": the block on line 1 passed
    blocks = [{"reason": None, "missing_tool": None, "status": "pass", "start_line": n, "output_tail": "",
               "line": None, "exit_code": 0, "timed_out": False}
              for n in range(1, int(line or 1))]
    no_venv, slow = tool == "venv", tool == "slow"
    blocks.append({"reason": reason or None, "missing_tool": None if no_venv or slow else tool or None,
                   "status": verdict, "start_line": int(line or 1), "line": None, "exit_code": 1,
                   "timed_out": slow,
                   "output_tail": "error: No virtual environment found; run `uv venv`" if no_venv else "x"})
    print(json.dumps({"verdict": verdict, "blocks": blocks}))
    sys.exit(verdict == "fail")
'''


@pytest.fixture
def batch(monkeypatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("batch", BATCH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "batch", module)  # dataclasses look it up
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "get", lambda url, limit, timeout=30: url.encode())
    monkeypatch.setattr(module, "remove_containers", lambda: None)
    monkeypatch.setattr(module, "ensure_image", lambda: "img")
    monkeypatch.setattr(module, "ensure_tools_image", lambda: None)
    monkeypatch.setattr(module, "tools_tag", lambda: "with-tools")
    monkeypatch.setattr(module, "unrot_version", lambda: {"commit": "c0", "src": "s0"})
    monkeypatch.setattr(module, "SEARCH_PAUSE", 0)
    return module


@pytest.fixture
def study(batch, tmp_path, monkeypatch):
    """study(names, says) makes one with these candidates, best first."""
    fake = tmp_path / "unrot.py"
    fake.write_text(FAKE)
    monkeypatch.setattr(batch.Study, "pause", lambda self, seconds: None)

    def make(repos: list[str], says: dict[str, dict[str, object]], **options):
        (tmp_path / "says.json").write_text(json.dumps(says))
        root = tmp_path / "out"
        root.mkdir(exist_ok=True)
        batch.write(root / "candidates.json", {"selected": "today", "repos": [
            {"repo": r, "stars": 1000 - i, "description": "", "topics": []} for i, r in enumerate(repos)]})
        options = {"count": 500, "check": lambda: [], "lists": (), **options}
        return batch.Study(root, unrot=(sys.executable, str(fake)), **options)
    return make


def _calls(tmp_path: Path) -> list[str]:
    return (tmp_path / "calls").read_text().replace("https://github.com/", "").splitlines()


def _summary(study) -> dict[str, Any]:
    found: dict[str, Any] = json.loads((study.root / "summary.json").read_text())
    return found


def _statuses(study) -> dict[str, str]:
    return {r["repo"]: r["status"] for r in _summary(study)["repos"]}


def test_what_is_run_again_and_what_it_comes_to(study, tmp_path) -> None:
    s = study(["o/pass", "o/fail", "o/flaky", "o/slow", "o/big", "o/broken", "o/secret"], {
        "o/fail": {"run": "fail: exit code"},
        "o/flaky": {"run": ["fail: exit code", "pass"]},
        "o/slow": {"run": ["fail: timed out", "pass"]},
        "o/big": {"run": ["couldn't-verify: out of memory", "fail: exit code"]},
        "o/broken": {"run": "crash"},
        "o/secret": {"run": "couldn't-verify: secret"},
    }, runtime="runsc")
    s.go()
    assert _statuses(s) == {
        "o/pass": "pass", "o/fail": "fail", "o/flaky": "unstable", "o/slow": "pass", "o/big": "fail",
        "o/broken": "not tested", "o/secret": "couldn't-verify"}
    runs = [c for c in _calls(tmp_path) if c.startswith("run")]
    usual = f"--json --ref {SHA} --runtime runsc --memory 7g --cpus 2"
    assert runs.count(f"run o/pass {usual}") == 1
    assert runs.count(f"run o/fail {usual}") == 2
    assert runs.count(f"run o/broken {usual}") == 3
    alone = f"--json --ref {SHA} --runtime runsc --memory 24g"
    assert runs[-2:] == [f"run o/slow {alone}", f"run o/big {alone}"]
    folder = s.root / "repos" / "o__fail"
    assert {f.name for f in folder.iterdir()} == {"README.md", "plan.json", "run-1.json", "run-2.json"}
    readme = f"https://raw.githubusercontent.com/o/fail/{SHA}/README.md"
    assert (folder / "README.md").read_text() == readme
    broken = json.loads((s.root / "repos" / "o__broken" / "run-1.json").read_text())
    assert broken["error"] == "no JSON, exit code 1" and "Traceback" in broken["stderr"]
    assert _summary(s)["study"]["limits"] == {"--memory": "7g", "--cpus": "2"}


def test_a_block_that_fails_only_sometimes(study) -> None:
    s = study(["o/sometimes", "o/further", "o/slow", "o/same", "o/lost"], {
        "o/sometimes": {"run": ["fail: 1@exit code", "fail: 2@timed out", "fail: 1@exit code"]},
        "o/further": {"run": ["fail: 1@exit code", "fail: 2@exit code"]},
        "o/slow": {"run": ["fail: 1@timed out", "fail: 2@timed out"]},  # alone, it gets further
        "o/same": {"run": ["fail: 2@exit code", "fail: 2@exit code"]},
        "o/lost": {"run": ["fail: 1@exit code", "fail: 2@timed out", "pass: 3@"]},
    })
    s.go()
    assert _statuses(s) == {"o/sometimes": "unstable", "o/further": "unstable", "o/slow": "out of time",
                            "o/same": "fail", "o/lost": "unstable"}


def test_out_of_time_after_an_earlier_step_is_run_again_alone(study) -> None:
    slow = "couldn't-verify: may depend on an earlier step: slow"
    s = study(["o/slow"], {"o/slow": {"run": [slow, "pass"]}})
    s.go()
    assert _statuses(s) == {"o/slow": "pass"}


def test_a_tool_that_is_missed_only_when_alone(study, tmp_path) -> None:
    late = ["fail: 1@timed out", "fail: 2@assumes a tool: uv"]
    s = study(["o/works", "o/broken", "o/slow"], {
        "o/works": {"run": [*late, "pass"]}, "o/broken": {"run": [*late, "fail: exit code"]},
        "o/slow": {"run": [*late, "fail: 3@timed out", "pass"]}})
    s.go()
    assert _statuses(s) == {"o/works": "pass", "o/broken": "fail", "o/slow": "pass"}
    assert _summary(s)["missing_tools"] == {"uv": 3}
    runs = [c for c in _calls(tmp_path) if c.startswith("run o/broken")]
    assert ["with-tools" in c for c in runs] == [False, False, True, True]


def test_no_virtual_environment_has_a_line_of_its_own(study) -> None:
    s = study(["o/no-venv", "o/broken", "o/slow"], {
        "o/no-venv": {"run": ["fail: assumes a tool: uv", "fail: exit code: venv"]},
        "o/broken": {"run": "fail: exit code"},
        "o/slow": {"run": ["fail: timed out", "fail: exit code: venv"]},
    })
    s.go()
    summary = _summary(s)
    assert set(_statuses(s).values()) == {"fail"} and summary["fail_for_no_virtual_environment"] == 2
    assert [r["repo"] for r in summary["repos"] if r.get("no_virtual_environment")] == [
        "o/no-venv", "o/slow"]


def test_another_product_is_not_a_missing_tool(study) -> None:
    s = study(["o/skill"], {"o/skill": {"run": "couldn't-verify: another product: claude"}})
    s.go()
    summary = _summary(s)
    assert _statuses(s) == {"o/skill": "couldn't-verify"} and summary["missing_tools"] == {}


def test_a_missing_tool_is_counted_apart(study, tmp_path) -> None:
    assumes = "fail: assumes a tool: uv"
    names = ("works", "broken", "flaky", "slow", "other", "second", "own", "later", "gone")
    s = study([f"o/{name}" for name in names], {
        "o/works": {"run": [assumes, "pass"]},
        "o/broken": {"run": [assumes, "fail: exit code"]},
        "o/flaky": {"run": [assumes, "fail: exit code", "pass"]},
        "o/slow": {"run": [assumes, "fail: timed out", "pass"]},
        "o/other": {"run": "fail: assumes a tool: claude"},
        "o/second": {"run": [assumes, "fail: assumes a tool: claude"]},
        "o/own": {"run": "fail: exit code: own"},  # the README installs it, but it isn't there
        "o/later": {"run": ["couldn't-verify: may depend on an earlier step: conda",
                            "couldn't-verify: secret"]},
        "o/gone": {"run": [assumes, "crash"]},
    })
    s.go()
    assert _statuses(s) == {
        "o/works": "pass", "o/broken": "fail", "o/flaky": "unstable", "o/slow": "pass",
        "o/other": "missing tool", "o/second": "missing tool", "o/own": "fail",
        "o/later": "couldn't-verify", "o/gone": "not tested"}
    runs = [c for c in _calls(tmp_path) if c.startswith("run")]
    with_tools = "--image with-tools"
    assert [with_tools in c for c in runs if "o/broken" in c] == [False, True, True]
    assert [with_tools in c for c in runs if "o/other" in c] == [False, False]
    assert with_tools in runs[-1] and "o/slow" in runs[-1] and "--memory 24g" in runs[-1]
    summary = _summary(s)
    assert summary["missing_tools"] == {"uv": 6, "claude": 1, "own": 1, "conda": 1}
    assert summary["repos"][0]["missing_tool"] == "uv" and summary["repos"][0]["readme_says"] == "nothing"
    n = len(_calls(tmp_path))
    (s.root / "repos" / "o__broken" / "tools-2.json").unlink()
    s.go()
    assert sorted(c.split()[1] for c in _calls(tmp_path)[n:]) == ["o/broken"] + ["o/gone"] * 3


@pytest.mark.parametrize(("readme", "says"), [
    ("First, [install `uv`](https://docs.astral.sh/uv/getting-started/), then:", "how to install it"),
    ("```sh\nuv sync\n```\n\n## Notes\n\n`pip install uv` works too.", "how to install it"),
    ("Needs Python 3.11 and uv (or pipx):\n\n```sh\nuv sync\n```", "its name"),
    ("Needs `uv`:\n\n```sh\nuv sync\n```", "its name"),
    ("Run `uv sync` first.\n\n```sh\n# uv is fast\nuv sync\n```", "nothing"),
    ("Install it with uvicorn or pre-uv:\n\n```sh\nuv sync\n```", "nothing"),
])
def test_what_the_readme_says_about_a_tool(study, readme: str, says: str) -> None:
    s = study(["o/a"], {})
    folder = s.root / "repos" / "o__a"
    folder.mkdir(parents=True)
    (folder / "README.md").write_text(readme)
    assert s.readme_says({"repo": "o/a"}, "uv") == says


@pytest.mark.docker
@pytest.mark.network
def test_the_image_with_tools(tmp_path, base_image, monkeypatch, capsys) -> None:
    spec = importlib.util.spec_from_file_location("batch_tools", BATCH)
    assert spec is not None and spec.loader is not None
    batch = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "batch_tools", batch)
    spec.loader.exec_module(batch)
    if platform.machine() != "x86_64":
        pytest.skip("x86_64 only")
    batch.ensure_tools_image()  # checks that every tool is there
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text(
        "```sh\nuv venv\nuv pip install six\n```\n\n"
        "```sh\nconda create -n demo python\nconda activate demo\n```\n\n"
        "```sh\n[ $(command -v python) = /opt/conda/envs/demo/bin/python ]\n```\n")
    assert main(["run", str(repo), "--image", batch.tools_tag()]) == EXIT_PASS, capsys.readouterr().out


def test_what_is_done_is_not_done_again(study, tmp_path) -> None:
    says: dict[str, dict[str, object]] = {"o/b": {"run": "fail: exit code"}}
    study(["o/a", "o/b"], says).go()
    before = _calls(tmp_path)
    s = study(["o/a", "o/b"], says)
    (s.root / "repos" / "o__b" / "run-2.json").unlink()
    (s.root / "repos" / "o__a" / "run-1.json.part").write_text("{")  # cut off by a crash
    s.go()
    assert [c.split()[:2] for c in _calls(tmp_path)[len(before):]] == [["run", "o/b"]]
    assert _statuses(s) == {"o/a": "pass", "o/b": "fail"}


def test_the_first_readmes_with_commands(study, tmp_path) -> None:
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "left_out.txt").write_text("# why\n\nO/Scanner  # scans\n")
    s = study(["o/list", "o/scanner", "o/rst", "o/bare", "o/one", "o/gone", "o/docker", "o/three"], {
        "o/list": {"plan": "skip"},
        "o/rst": {"plan": "error: no README.md in o/rst (only README.rst, which isn't Markdown)"},
        "o/bare": {"plan": "error: no README.md in o/bare"},
        "o/gone": {"plan": "error: could not clone o/gone"},
        "o/docker": {"plan": "couldn't-verify"},
    }, count=2, jobs=1)
    s.go()
    assert _statuses(s) == {"o/one": "pass", "o/docker": "pass"}
    assert _summary(s)["passed_over_repos"] == {
        "o/list": "no commands", "o/scanner": "left out", "o/rst": "not Markdown", "o/bare": "no README",
        "o/gone": "couldn't plan"}
    calls = [c.split()[1] for c in _calls(tmp_path)]
    assert "o/scanner" not in calls and "o/three" not in calls
    assert (calls.count("o/rst"), calls.count("o/gone")) == (1, 3)


def test_a_likely_scanner_waits_for_a_person(study, batch, tmp_path) -> None:
    s = study(["o/subfind", "o/ok"], {})
    candidates = json.loads((s.root / "candidates.json").read_text())
    candidates["repos"][0].update(description="Fast port-scanner", topics=["osint"])
    batch.write(s.root / "candidates.json", candidates)
    s.go()
    assert _statuses(s) == {"o/subfind": "to check", "o/ok": "pass"}
    assert _summary(s)["to_check"] == {"o/subfind": ["osint", "port-scanner"]}
    assert not any(c.startswith("run o/subfind") for c in _calls(tmp_path))
    (s.root / "checked.txt").write_text("o/subfind\n")
    again = batch.Study(s.root, unrot=s.unrot, check=lambda: [], lists=())
    again.go()
    assert _statuses(again) == {"o/subfind": "pass", "o/ok": "pass"}


def test_the_pilot_is_some_from_the_top_and_some_at_random(study, batch, tmp_path) -> None:
    repos = [f"o/r{i}" for i in range(100)]
    s = study(repos, {"o/r0": {"plan": "skip"}}, pilot=True)
    s.go()
    chosen = list(_statuses(s))
    assert chosen[:10] == repos[1:11]
    assert len(set(chosen)) == 20 and chosen[10:] != repos[11:21]
    n = len(_calls(tmp_path))
    batch.Study(s.root, pilot=True, unrot=s.unrot, check=lambda: [], lists=()).go()
    assert list(_statuses(s)) == chosen and len(_calls(tmp_path)) == n


def test_what_ran_during_an_outage_is_run_again(study, batch, tmp_path) -> None:
    s = study(["o/a"], {"o/a": {"run": ["fail: exit code", "pass"]}})
    s.repos = json.loads((s.root / "candidates.json").read_text())["repos"]
    s.watch.up.set()
    s.plan(s.repos[0])
    call = s.call

    def with_an_outage(command, kill_after):
        result = call(command, kill_after)
        if len(_calls(tmp_path)) == 2:
            s.watch.last_down, s.watch.what = time.monotonic(), "pypi.org"
        return result
    s.call = with_an_outage
    s.run(s.repos[0], "run-1", {})
    result = json.loads((s.root / "repos" / "o__a" / "run-1.json").read_text())
    assert result["report"]["verdict"] == "pass" and not result["error"]
    assert result["problems"] == ["no answer from pypi.org in the meantime"]


@pytest.mark.parametrize("said", ["fail: exit code", "couldn't-verify: unclear error"])
def test_a_failure_is_not_kept_if_a_service_is_down_right_then(study, said: str) -> None:
    s = study(["o/a"], {"o/a": {"run": [said, "pass"]}})
    s.repos = json.loads((s.root / "candidates.json").read_text())["repos"]
    s.watch.up.set()
    s.plan(s.repos[0])
    answers = iter([["pypi.org"], ["pypi.org"], []])  # down, and the next minute's look finds it up

    def check() -> list[str]:
        return next(answers, [])
    s.watch.check = check
    s.watch.stop.wait = lambda timeout=None: False
    wait = s.watch.wait

    def look_and_wait() -> None:
        if not s.watch.up.is_set():
            s.watch.look()
        wait()
    s.watch.wait = look_and_wait
    s.run(s.repos[0], "run-1", {})
    result = json.loads((s.root / "repos" / "o__a" / "run-1.json").read_text())
    assert result["report"]["verdict"] == "pass"
    assert result["problems"] == ["no answer from pypi.org in the meantime"]


def test_errors_in_a_row_stop_the_study_and_are_tried_again(study, batch, tmp_path) -> None:
    refused = "error: git clone failed: The requested URL returned error: 429"
    repos = [f"o/r{i}" for i in range(20)]
    s = study(repos, {r: {"plan": refused} for r in repos}, jobs=1)
    with pytest.raises(batch.TooManyErrors, match="5 repos in a row"):
        s.go()
    assert not (s.root / "summary.json").exists()
    s = study(repos, {}, jobs=1)
    s.go()
    assert set(_statuses(s).values()) == {"pass"} and len(_statuses(s)) == 20


def test_nothing_starts_while_a_service_is_down(batch) -> None:
    down = ["pypi.org"]
    stop = threading.Event()
    watch = batch.Watch(stop, lambda: down)
    stop.wait = lambda timeout=None: stop.is_set()  # type: ignore[method-assign]
    start = time.monotonic()
    watch.look()
    assert not watch.up.is_set() and watch.down_since(start) == "pypi.org"
    down.clear()
    watch.look()
    assert watch.up.is_set() and not watch.down_since(time.monotonic())
    answers = iter([["pypi.org"], []])
    lost_one = batch.Watch(stop, lambda: next(answers))
    lost_one.look()
    assert lost_one.up.is_set() and not lost_one.down_since(start)
    stop.set()
    with pytest.raises(batch.Stopped):
        batch.Watch(stop, lambda: ["pypi.org"]).wait()


def test_stopping_leaves_nothing_half_done(study, batch, tmp_path) -> None:
    s = study(["o/a", "o/b"], {"o/a": {"run": "hang"}}, jobs=1)

    def stop_once_it_runs() -> None:
        while not (tmp_path / "calls").exists() or "run o/a" not in "\n".join(_calls(tmp_path)):
            time.sleep(0.05)
        s.terminate()
    threading.Thread(target=stop_once_it_runs).start()
    start = time.monotonic()
    with pytest.raises(batch.Stopped):
        s.go()
    assert time.monotonic() - start < 30
    assert not list(s.root.glob("repos/*/run-*"))


def test_an_unrot_that_hangs_is_killed(study, batch) -> None:
    s = study(["o/a"], {"o/a": {"run": "hang"}})
    code, out, _ = s.call([*s.unrot, "run", "https://github.com/o/a", ""], 1)
    assert (code, out) == (None, "")
    assert batch._report(code, out)[1] == "killed: unrot didn't finish"


def test_the_search_goes_on_past_its_limit(batch, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(batch, "PAGE", 2)
    monkeypatch.setattr(batch, "SEARCH_LIMIT", 4)
    monkeypatch.setattr(batch.Study, "pause", lambda self, seconds: None)
    stars = [90, 80, 80, 70, 70, 70, 50, 40, 30]
    queries = []

    def search(self, query, page):
        queries.append((query.split()[-1], page))
        most = int(query.rpartition("<=")[2]) if "<=" in query else 1000
        found = [{"full_name": f"o/r{i}", "stargazers_count": n} for i, n in enumerate(stars) if n <= most]
        return {"items": found[(page - 1) * 2:page * 2]}
    monkeypatch.setattr(batch.Study, "search", search)
    s = batch.Study(tmp_path / "out", count=3, lists=())
    s.select()
    assert [r["repo"] for r in s.repos] == [f"o/r{i}" for i in range(9)]
    assert queries[:3] == [("stars:>=1", 1), ("stars:>=1", 2), ("stars:<=70", 1)]
    asked = len(queries)
    batch.Study(tmp_path / "out", count=3, lists=()).select()  # frozen
    assert len(queries) == asked
    s = batch.Study(tmp_path / "all", count=100, lists=())
    s.select()
    assert len(s.repos) == 9


def test_a_list_from_before_needs_no_search(batch, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(batch.Study, "search", lambda *args: pytest.fail("searched"))
    s = batch.Study(tmp_path / "out", count=500)
    s.select()  # the one in the repo
    assert len(s.repos) == 1500 and s.root.joinpath("candidates.json").exists()
    assert all(batch.checked_name(r["repo"]) for r in s.repos)
    assert not [r["repo"] for r in s.repos if r["repo"].lower() not in s.left_out and s.to_check(r)]
    with pytest.raises(pytest.fail.Exception, match="searched"):
        batch.Study(tmp_path / "more", count=501).select()  # too short for that


def test_repos_that_an_earlier_run_did_not_look_at(batch, tmp_path) -> None:
    earlier = tmp_path / "earlier"
    (earlier / "repos" / "o__Seen").mkdir(parents=True)
    repos = [{"repo": name, "stars": 1, "description": text, "topics": []} for name, text in [
        ("o/seen", ""), ("o/out", ""), ("o/odd", "a port scanner"), *((f"o/r{i}", "") for i in range(9))]]
    batch.write(earlier / "candidates.json", {"selected": "today", "repos": repos})
    lists = tmp_path / "lists"
    lists.mkdir()
    (lists / "left_out.txt").write_text("o/out  # why\n")

    def picked(name: str) -> list[str]:
        s = batch.Study(tmp_path / name, count=2, lists=(lists,), not_in=earlier)
        s.select()
        return [r["repo"] for r in s.repos]
    first = picked("a")
    assert len(first) == 6 and set(first) <= {f"o/r{i}" for i in range(9)} and first != sorted(first)
    assert picked("b") == first
    # Frozen, as for the study.
    (earlier / "repos" / first[0].replace("/", "__")).mkdir()
    assert picked("a") == first
    with pytest.raises(SystemExit, match="no candidates"):
        batch.Study(tmp_path / "c", count=2, lists=(), not_in=tmp_path).select()


def test_the_search_waits_when_github_says_so(batch, tmp_path, monkeypatch) -> None:
    waited = []
    monkeypatch.setattr(batch.Study, "pause", lambda self, seconds: waited.append(seconds))
    headers = Message()
    headers["retry-after"] = "30"
    limited, wrong = (urllib.error.HTTPError("u", code, "", headers, io.BytesIO()) for code in (403, 422))
    replies = iter([limited,
                    b'{"incomplete_results": true, "items": []}', OSError("cut"), b'{"items": []}'])

    def get(url, limit, timeout=30):
        reply = next(replies)
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(batch, "get", get)
    s = batch.Study(tmp_path / "out", lists=())
    assert s.search("q", 1) == {"items": []}
    assert len(waited) == 3 and waited[0] == 32
    replies = iter([wrong])
    with pytest.raises(batch.GitHubError, match="HTTP 422"):
        s.search("q", 1)
    limited.close()  # or Python 3.14 warns
    wrong.close()


@pytest.mark.parametrize("name", ["../x", "o/..", "o/.git", "-o/x", "o/x/y", "o", "o/x\n", "o/$(id)"])
def test_a_name_that_is_no_repo(batch, name) -> None:
    with pytest.raises(ValueError, match="not an owner/repo name"):
        batch.checked_name(name)


def test_one_set_of_results_is_from_one_unrot(study, batch, monkeypatch) -> None:
    study(["o/a"], {}).go()
    monkeypatch.setattr(batch, "unrot_version", lambda: {"commit": "c1", "src": "s0"})
    study(["o/a"], {}).go()  # only the lists changed, say
    monkeypatch.setattr(batch, "unrot_version", lambda: {"commit": "c2", "src": "s1"})
    with pytest.raises(SystemExit, match="results of another src"):
        study(["o/a"], {}).go()


def test_only_one_batch_at_a_time(batch, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(batch, "BATCH_NAME", str(tmp_path))
    with batch.only_one(tmp_path):
        with pytest.raises(SystemExit, match="another batch"), batch.only_one(tmp_path):
            pass
        if sys.platform == "linux":  # it would remove the first one's containers
            with pytest.raises(SystemExit, match="on this machine"), batch.only_one(tmp_path / "other"):
                pass
    with batch.only_one(tmp_path / "other"):
        pass


@pytest.mark.skipif(shutil.which("timeout") is None, reason="needs GNU timeout")
def test_stopping_the_fresh_service_tells_the_batch(tmp_path) -> None:
    """`systemctl stop` sends SIGTERM to the script only."""
    tools, lib, fresh = tmp_path / "bin", tmp_path / "lib", tmp_path / "fresh"
    for folder in (tools, lib, fresh / "unrot" / ".git"):
        folder.mkdir(parents=True)
    said = tmp_path / "said"
    batch = (f'case "$*" in *batch.py*) trap "echo cleaned >{said}; exit 0" TERM; echo started >{said}; '
             "while :; do sleep 0.1; done ;; esac")
    for file, does in ((tools / "setpriv", batch), (tools / "systemctl", "echo inactive"),
                       (lib / "network.sh", ":"), (lib / "check.sh", ":")):
        file.write_text(f"#!/bin/bash\n{does}\n")
        file.chmod(0o755)
    p = subprocess.Popen(["bash", str(BATCH.parent / "machine" / "fresh.sh"), "work", "a" * 40, "2100-01-01"],
                         stdout=subprocess.DEVNULL, env={
                             **os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "LIB": str(lib),
                             "FRESH": str(fresh)})
    try:
        until = time.monotonic() + 20
        while not said.exists() and time.monotonic() < until:
            time.sleep(0.05)
        p.terminate()
        assert p.wait(20) == 0
        assert said.read_text() == "cleaned\n" and (fresh / "status").read_text() == "stopped\n"
    finally:
        p.kill()


def test_the_list_in_the_repo_is_valid(batch) -> None:
    left_out = batch.names(BATCH.parent / "left_out.txt")
    assert "sqlmapproject/sqlmap" in left_out and all(left_out.values())


def test_what_the_review_noted(study, batch, tmp_path) -> None:
    lists = tmp_path / "lists"
    lists.mkdir()
    old = "b" * 40
    (lists / "pinned.json").write_text(json.dumps({
        "o/noted": {"sha": old, "notes": [{"line": 7, "do": "skip", "why": "x"},
                                         {"line": 9, "do": "stop", "why": "y"}]},
        "o/pinned": {"sha": old}}))
    s = study(["o/noted", "o/pinned", "o/new"], {"o/pinned": {"run": "couldn't-verify: needs Docker"}},
              lists=(lists,))
    s.go()
    assert sorted(_calls(tmp_path))[:3] == [
        "plan o/new --json", f"plan o/noted --json --ref {old} --skip-line=7 --stop-line=9",
        f"plan o/pinned --json --ref {old}"]
    [run] = [c for c in _calls(tmp_path) if c.startswith("run o/noted")]
    assert "--skip-line=7 --stop-line=9" in run
    noted, pinned, new = _summary(s)["repos"]
    assert noted["notes"] == 2 and "notes" not in pinned and "not_verified" not in new
    assert pinned["not_verified"] == {"1": "needs Docker"}
    (lists / "pinned.json").write_text("{}")
    with pytest.raises(SystemExit, match="results of another pinned"):
        study(["o/noted"], {}, lists=(lists,)).go()


def test_the_notes_in_the_repo_are_valid(batch) -> None:
    pinned = json.loads((BATCH.parent / "pinned.json").read_text())
    for repo, entry in pinned.items():
        assert batch.checked_name(repo) == repo and len(entry["sha"]) == 40
        for note in entry.get("notes", ()):
            assert note["do"] in ("skip", "stop") and note["line"] > 0 and note["why"], repo
