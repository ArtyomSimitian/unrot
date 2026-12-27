"""Run unrot on the READMEs of popular Python repos (docs/design.md, section 7).

    uv run --locked python study/batch.py --out DIR --runtime runsc --pilot   # 20 repos
    uv run --locked python study/batch.py --out DIR --runtime runsc
    uv run --locked python study/batch.py --out OTHER --runtime runsc --count 100 --not-in DIR/full

The last one takes candidates that an earlier run never looked at, in a random
order: a check of unrot on READMEs that its rules weren't written for.

Every step is written to DIR once it is complete, and what is there isn't done
again: stop it and start it at any time. Its summary counts what unrot said.
No failure is the README's until it has been reviewed.

Everything a repo gives us (its description, its README, unrot's output about
it) is text from strangers: it is stored, never run or used in a path.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from unrot.cli import MAX_README_BYTES
from unrot.image import default_tag, ensure_image
from unrot.parser import parse
from unrot.report import MEMORY, clean
from unrot.runner import LABEL
from unrot.verdict import MAY_DEPEND, PRINTED_ERROR, PROBABLY_FAIL, UNCLEAR_ERROR, installs

HERE = Path(__file__).resolve().parent
SEARCH = "https://api.github.com/search/repositories"
UNSURE = (MAY_DEPEND, UNCLEAR_ERROR, PRINTED_ERROR)  # it went wrong, but perhaps not by the README's fault
PAGE, SEARCH_LIMIT = 100, 1000  # GitHub gives no more than 1,000 results per search
SEARCH_PAUSE = 7.0  # seconds: 10 searches a minute without a token
POOL = 3  # candidates per repo wanted: most lists and books have nothing to run
PILOT, SEED = 10, 20261223
TRIES = 3  # for what isn't the README's fault: a failed clone, an outage, unrot itself
RETRY_AFTER = (60, 600)  # seconds between those: GitHub's limits last minutes
IN_A_ROW = 5  # repos that end in an error one after the other: it isn't the repos
PLAN_KILL, RUN_KILL = 900, 3600  # seconds; unrot's own limits are lower, these are for a hang
STOP_GRACE = 90  # seconds for unrot to remove its container
FREE_DISK = 10 << 30  # below this, wait
PROBE_EVERY = 60.0
# The first is what `git clone` asks first, so it also shows when clones without a login are refused.
PROBES = ("https://github.com/ArtyomSimitian/unrot/info/refs?service=git-upload-pack", "https://pypi.org/simple/pip/",
          "https://files.pythonhosted.org/packages/b7/ce/"
          "149a00dd41f10bc29e5921b496af8b574d8413afcd5e30dfa0ed46c2cc5e/six-1.17.0-py2.py3-none-any.whl",
          "https://registry.npmjs.org/-/ping",
          "http://archive.ubuntu.com/ubuntu/dists/noble/Release")

LIMITS = {"--memory": "7g", "--cpus": "2"}  # four of these fit in 32 GB and 8 CPUs
ALONE = {"--memory": "24g"}  # all CPUs. Same time limits, so they are the same rule for every README
OUT_OF = ("timed out", "README timeout", MEMORY)  # reasons to repeat it with those

# What tools/Dockerfile adds. A README that lacks one of them is run again with all.
TOOLS = ("uv", "uvx", "conda", "mamba", "pipx", "poetry", "pdm", "hatch", "pipenv", "tox", "nox",
         "pre-commit", "virtualenv", "just", "pnpm", "yarn", "bun", "bunx", "deno", "gh", "jq", "cmake",
         "ninja", "ffmpeg")
BUILD_KILL = 1800
BATCH_NAME = "unrot-study-batch"
# What uv says to `uv pip install` outside a virtual environment. Counted as a
# failure, with a line of its own.
_NO_VENV = re.compile(r"^error: No virtual environment found", re.MULTILINE)

# As in unrot's CLI; GitHub has no owner with "_" or "." in it, so
# owner__repo is one folder per repo.
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
_SHA = re.compile(r"[0-9a-f]{40}")
_TO_CHECK = re.compile(
    r"\b(?:osint|pen-?test\w*|penetration|exploit\w*|brute-?\s?forc\w*|hacking|hackers?|hack-?tools?|recon|"
    r"reconnaissance|red-?\s?team\w*|phish\w*|d?dos|botnets?|malware|vulnerabilit\w+|scann(?:er|ers|ing)|"
    r"port-?\s?scan\w*|sql-?\s?injection|xss|payloads?|password-?\s?crack\w*|infosec|spam\w*|miners?|"
    r"keyloggers?|spoof\w*|offensive|c2|jailbreak\w*|fuzz(?:er|ing))\b", re.IGNORECASE)

Json = dict[str, Any]


class Stopped(Exception):
    """Asked to stop: what is running is dropped, and done again next time."""


class GitHubError(Exception):
    pass


class TooManyErrors(Exception):
    pass


def checked_name(name: str) -> str:
    if not _NAME.fullmatch(name) or name.split("/")[1].lower() in (".", "..", ".git"):
        raise ValueError(f"not an owner/repo name: {name!r}")
    return name


def write(path: Path, data: Json | bytes) -> None:
    """Under its name only once it is complete and on the disk."""
    raw = data if isinstance(data, bytes) else (json.dumps(data, indent=1) + "\n").encode()
    part = path.with_name(path.name + ".part")
    with open(part, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(part, path)


def read(path: Path) -> Json | None:
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise SystemExit(f"{path}: not a JSON object")
    return data


def names(*files: Path) -> dict[str, str]:
    """{lowercase owner/repo: reason} of "owner/repo  # reason" lines."""
    found = {}
    for file in files:
        if not file.exists():
            continue
        for n, line in enumerate(file.read_text().splitlines(), 1):
            name, _, reason = (part.strip() for part in line.partition("#"))
            if not name:
                continue
            try:
                found[checked_name(name).lower()] = reason
            except ValueError as e:
                raise SystemExit(f"{file}:{n}: {e}") from None
    return found


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# -- the network ---------------------------------------------------------------


def get(url: str, limit: int, timeout: float = 30) -> bytes:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            data: bytes = response.read(limit)
    except http.client.HTTPException as e:  # a cut connection, say
        raise OSError(f"{type(e).__name__}: {e}") from None
    return data


def answers(url: str) -> bool:
    try:
        get(url, 1000, timeout=15)
    except OSError:  # also HTTPError: 429 and 5xx are no answer
        return False
    return True


class Watch:
    """Whether the services READMEs download from answer, looked at every
    minute. While one doesn't, nothing starts, and what ran in the meantime
    is done again."""

    def __init__(self, stop: threading.Event, check: Callable[[], list[str]]) -> None:
        self.stop, self.check = stop, check
        self.looking = threading.Lock()
        self.looked = float("-inf")  # when the last look began
        self.up = threading.Event()
        self.last_down = float("-inf")
        self.what = ""

    def look(self, since: float | None = None) -> None:
        """With `since`, only if the last look began before that."""
        with self.looking:
            if since is None or self.looked < since:
                self.looked = time.monotonic()
                self._look()

    def _look(self) -> None:
        down = self.check()
        if down and not self.stop.wait(5):
            down = self.check()  # one lost answer is no outage
        if down:
            self.last_down, self.what = time.monotonic(), ", ".join(down)
            if self.up.is_set():
                print(f"waiting: no answer from {self.what}", flush=True)
            self.up.clear()
        else:
            self.up.set()

    def loop(self) -> None:
        while not self.stop.is_set():
            self.look()
            self.stop.wait(PROBE_EVERY)

    def wait(self) -> None:
        while not self.up.wait(1):
            if self.stop.is_set():
                break
        if self.stop.is_set():
            raise Stopped

    def down_since(self, start: float) -> str:
        return self.what if self.last_down >= start else ""


# -- the study -----------------------------------------------------------------


@dataclass
class Study:
    root: Path
    count: int = 500
    pilot: bool = False
    jobs: int = 4
    runtime: str | None = None
    unrot: tuple[str, ...] = (sys.executable, "-m", "unrot.cli")
    lists: tuple[Path, ...] = (HERE,)
    """Folders with left_out.txt and checked.txt, and maybe the candidates.json
    of an earlier search and a pinned.json; the results' folder is one more.
    pinned.json has the commit to run a repo at, as an earlier run did, and
    what its review noted about lines of that README."""
    not_in: Path | None = None
    """An earlier run's results: only candidates that it didn't look at, in
    a random order, without those a person should look at first."""
    stop: threading.Event = field(default_factory=threading.Event)
    check: Callable[[], list[str]] | None = None

    def __post_init__(self) -> None:
        self.watch = Watch(self.stop, self.check or self._down)
        self.running: set[subprocess.Popen[str]] = set()
        self.lock = threading.Lock()
        self.repos: list[Json] = []
        self.errors_in_a_row = 0
        self.root.mkdir(parents=True, exist_ok=True)
        folders = (*self.lists, self.root)
        self.left_out = names(*(f / "left_out.txt" for f in folders))
        self.checked = names(*(f / "checked.txt" for f in folders))
        self.pinned: dict[str, Json] = {}
        for f in folders:
            self.pinned |= read(f / "pinned.json") or {}

    def _down(self) -> list[str]:
        down = [urllib.parse.urlsplit(url).netloc for url in PROBES if not answers(url)]
        if shutil.disk_usage(self.root).free < FREE_DISK:
            down.append("the disk (almost full)")
        try:
            docker = subprocess.run(["docker", "info"], capture_output=True, check=False, timeout=30)
            if docker.returncode != 0:
                down.append("Docker")
        except (OSError, subprocess.TimeoutExpired):
            down.append("Docker")
        return down

    def pause(self, seconds: float) -> None:
        if self.stop.wait(max(0.0, seconds)):
            raise Stopped

    def terminate(self) -> None:
        self.stop.set()
        with self.lock:
            for p in self.running:
                p.terminate()  # unrot removes its container on SIGTERM

    def folder(self, repo: Json) -> Path:
        return self.root / "repos" / checked_name(repo["repo"]).replace("/", "__")

    def each(self, pool: ThreadPoolExecutor, do: Callable[[Json], None], repos: Iterable[Json]) -> None:
        """All of them. An error stops the others too: the rest is for next time."""
        futures = [pool.submit(do, repo) for repo in repos]
        try:
            for f in futures:
                f.result()
        except BaseException:
            for f in futures:
                f.cancel()
            self.terminate()
            raise

    # 1. select

    def search(self, query: str, page: int) -> Json:
        url = SEARCH + "?" + urllib.parse.urlencode(
            {"q": query, "sort": "stars", "order": "desc", "per_page": PAGE, "page": page})
        problem = ""
        for attempt in range(10):
            try:
                found = json.loads(get(url, 50 << 20))
                if isinstance(found, dict) and not found.get("incomplete_results"):
                    return found
                problem, wait = "the search was incomplete", 30.0
            except urllib.error.HTTPError as e:
                problem, wait = f"HTTP {e.code}", _retry_after(e)
                if e.code not in (403, 429) and e.code < 500:
                    raise GitHubError(f"the search failed: {problem}") from None
            except (OSError, ValueError) as e:
                problem, wait = str(e), 30.0 * (attempt + 1)
            print(f"search: {problem}, waiting {wait:.0f}s", flush=True)
            self.pause(wait)
        raise GitHubError(f"the search failed: {problem}")

    def select(self) -> None:
        """The candidates by stars, frozen. Archived repos and forks aren't in it."""
        file = self.root / "candidates.json"
        wanted = POOL * self.count
        if self.not_in is not None and not file.exists():
            write(file, self.others(self.not_in, wanted))
        if (done := read(file)) is None:
            for folder in self.lists:
                listed = read(folder / "candidates.json")
                if listed is not None and len(listed["repos"]) >= wanted:
                    done = {**listed, "repos": listed["repos"][:wanted]}
                    write(file, done)
        if done is None:
            found: dict[str, Json] = {}
            most: int | None = None  # stars; results past the 1,000th need a new search from there
            while len(found) < wanted:
                before = len(found)
                query = "language:python archived:false fork:false"
                query += f" stars:<={most}" if most is not None else " stars:>=1"
                for page in range(1, SEARCH_LIMIT // PAGE + 1):
                    items = self.search(query, page)["items"]
                    for item in items:
                        most = int(item["stargazers_count"])
                        name = checked_name(item["full_name"])
                        found.setdefault(name.lower(), {
                            "repo": name, "stars": most, "description": item.get("description") or "",
                            "topics": item.get("topics") or []})
                    self.pause(SEARCH_PAUSE)
                    if len(items) < PAGE or len(found) >= wanted:
                        break
                if len(found) == before:
                    break  # nothing new: that's all there is
            ranked = sorted(found.values(), key=lambda r: (-r["stars"], r["repo"].lower()))[:wanted]
            done = {"selected": now(), "repos": ranked}
            write(file, done)
        self.repos = done["repos"]
        print(f"{len(self.repos)} candidates, selected {done['selected']}", flush=True)

    def others(self, earlier: Path, wanted: int) -> Json:
        listed = read(earlier / "candidates.json")
        if listed is None:
            raise SystemExit(f"{earlier} has no candidates.json")
        seen = {folder.name.lower() for folder in (earlier / "repos").iterdir()}
        repos = [r for r in listed["repos"] if self.folder(r).name.lower() not in seen
                 and r["repo"].lower() not in self.left_out and not self.to_check(r)]
        random.Random(SEED).shuffle(repos)
        return {**listed, "repos": repos[:wanted]}

    # 2. plan

    def plan(self, repo: Json) -> None:
        """Pin the repo to its commit in pinned.json, or else of now, and keep its README and plan."""
        folder = self.folder(repo)
        if repo["repo"].lower() in self.left_out or (folder / "plan.json").exists():
            return
        folder.mkdir(parents=True, exist_ok=True)

        def keep_readme(plan: Json) -> str:
            if "error" in plan or not _to_try(plan):
                return ""
            sha = plan["target"]["sha"]
            if not _SHA.fullmatch(sha or ""):
                return f"not a commit: {sha!r}"
            url = f"https://raw.githubusercontent.com/{repo['repo']}/{sha}/{urllib.parse.quote(plan['readme'])}"
            try:
                text = get(url, MAX_README_BYTES + 1)
            except OSError as e:
                return f"downloading the README failed: {e}"
            write(folder / "README.md", text)
            return ""

        sha = self.pinned.get(repo["repo"], {}).get("sha")
        args = ["plan", _url(repo), "--json", *(["--ref", sha] if sha else []), *self.notes(repo)]
        self.attempt(folder, "plan", args, {}, PLAN_KILL, keep_readme)

    def notes(self, repo: Json) -> list[str]:
        """The review's notes on this README, as unrot's options."""
        return [f"--{n['do']}-line={n['line']}" for n in self.pinned.get(repo["repo"], {}).get("notes", ())]

    def why_passed_over(self, repo: Json) -> str | None:
        """None if the README has commands to try."""
        if repo["repo"].lower() in self.left_out:
            return "left out"
        plan = read(self.folder(repo) / "plan.json")
        if plan is None:
            return "not planned"
        report = plan["report"]
        if plan["error"]:
            if not _no_readme(report):
                return "couldn't plan"
            return "not Markdown" if " (only " in report["error"] else "no README"
        return None if _to_try(report) else "no commands"

    def walk(self, repos: list[Json], count: int, pool: ThreadPoolExecutor) -> tuple[list[Json], list[Json]]:
        """The first `count` with commands to try, and all looked at on the way."""
        at = 0
        chosen: list[Json] = []
        while len(chosen) < count and at < len(repos):
            batch = repos[at:at + max(count - len(chosen), self.jobs)]
            self.each(pool, self.plan, batch)
            for repo in batch:
                at += 1
                if self.why_passed_over(repo) is None:
                    chosen.append(repo)
                    if len(chosen) == count:
                        break
            print(f"planned {at}: {len(chosen)} of {count} have commands to try", flush=True)
        return chosen, repos[:at]

    def choose(self, pool: ThreadPoolExecutor) -> tuple[list[Json], list[Json]]:
        if not self.pilot:
            return self.walk(self.repos, self.count, pool)
        top, seen = self.walk(self.repos, PILOT, pool)
        rest = self.repos[len(seen):self.count]
        random.Random(SEED).shuffle(rest)
        others, also_seen = self.walk(rest, PILOT, pool)
        return top + others, seen + also_seen

    # 3. run

    def attempt(self, folder: Path, name: str, args: list[str], limits: dict[str, str], kill_after: float,
                then: Callable[[Json], str] = lambda report: "") -> None:
        """Run unrot until it has something to say, TRIES times at most, and
        write it to NAME.json. `then` may still find a problem."""
        command = [*self.unrot, *args, *(word for option in limits.items() for word in option)]
        problems: list[str] = []
        while True:
            self.watch.wait()
            start, at = time.monotonic(), now()
            code, out, err = self.call(command, kill_after)
            report, problem = _report(code, out)
            # systemd's SIGTERM may reach unrot a moment before us.
            if self.stop.is_set() or (problem == "interrupted" and self.stop.wait(5)):
                raise Stopped
            problem = problem or then(report)
            if problem or report.get("verdict") in ("fail", PROBABLY_FAIL) or any(
                    b.get("reason") in UNSURE for b in report.get("blocks", ())):
                # A service that is down makes READMEs fail within seconds:
                # look now, not when the next minute is over.
                self.watch.look(time.monotonic())
            if (down := self.watch.down_since(start)) and not _no_readme(report):
                problem = f"no answer from {down} in the meantime"
            if problem:
                problems.append(problem)
            if not problem or _no_readme(report) or len(problems) == TRIES:
                break
            self.pause(RETRY_AFTER[len(problems) - 1])
        with self.lock:
            self.errors_in_a_row = self.errors_in_a_row + 1 if problem and not _no_readme(report) else 0
            if self.errors_in_a_row >= IN_A_ROW:
                raise TooManyErrors(f"{IN_A_ROW} repos in a row ended in an error, the last with: {problem}")
        write(folder / f"{name}.json", {
            "started": at, "seconds": round(time.monotonic() - start, 1), "options": args[2:],
            "limits": limits, "exit_code": code, "error": problem, "problems": problems,
            "report": report, "stderr": err[-20_000:]})

    def call(self, command: list[str], kill_after: float) -> tuple[int | None, str, str]:
        """Exit code (None: killed after that long), stdout and stderr."""
        with self.lock:
            if self.stop.is_set():
                raise Stopped
            p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True,
                                 errors="replace", stderr=subprocess.PIPE, cwd=self.root)
            self.running.add(p)
        try:
            try:
                out, err = p.communicate(timeout=kill_after)
                return p.returncode, out, err
            except subprocess.TimeoutExpired:
                p.terminate()
            try:
                out, err = p.communicate(timeout=STOP_GRACE)
            except subprocess.TimeoutExpired:
                p.kill()
                out, err = "", ""
                with contextlib.suppress(subprocess.TimeoutExpired):  # a child of its own has the pipe
                    out, err = p.communicate(timeout=10)
            return None, out, err
        finally:
            with self.lock:
                self.running.discard(p)

    def run(self, repo: Json, name: str, limits: dict[str, str]) -> None:
        folder = self.folder(repo)
        if (folder / f"{name}.json").exists():
            return
        plan = read(folder / "plan.json")
        assert plan is not None
        args = ["run", _url(repo), "--json", "--ref", plan["report"]["target"]["sha"],
                *self.notes(repo)]
        if self.runtime:
            args += ["--runtime", self.runtime]
        if name.startswith("tools-"):
            args += ["--image", tools_tag()]
        self.attempt(folder, name, args, limits, RUN_KILL)
        print(f"{repo['repo']}: {name}: {self.said(repo, name)}", flush=True)

    def said(self, repo: Json, name: str) -> str | None:
        """What unrot said: its verdict, or "error"; None if it hasn't run."""
        result = read(self.folder(repo) / f"{name}.json")
        if result is None:
            return None
        return "error" if result["error"] else str(result["report"]["verdict"])

    def blocks(self, repo: Json, name: str) -> list[Json]:
        result = read(self.folder(repo) / f"{name}.json")
        return [] if result is None or result["error"] else result["report"]["blocks"]

    def missing(self, repo: Json, name: str) -> Json | None:
        """The block that stopped for want of a tool. Not one that unrot
        doesn't hold against the README (`another product`, `install by
        download`): the run goes on after it."""
        return next((b for b in self.blocks(repo, name)
                     if b["missing_tool"] and (b["status"] == "fail" or b["reason"] in UNSURE)), None)

    def lacks(self, repo: Json) -> Json | None:
        """The same on a new user's machine. A run that was out of time may
        get to the tool only when it is alone."""
        return self.missing(repo, "run-1") or self.missing(repo, "run-alone")

    def series(self, repo: Json) -> str:
        """Which runs count: those with the usual tools, if it needs one."""
        block = self.lacks(repo)
        return "tools" if block and block["missing_tool"] in TOOLS else "run"

    def needs_more(self, repo: Json) -> bool:
        """Out of time or memory, which four at once and gVisor make likelier.
        Also if unrot adds that it may depend on an earlier step."""
        return any(b["reason"] in OUT_OF or (b["timed_out"] and b["reason"] in UNSURE)
                   for n in "12" for b in self.blocks(repo, f"{self.series(repo)}-{n}"))

    def readme_says(self, repo: Json, tool: str) -> str:
        """What the README says about a tool that it needs, for the review:
        how to install it, only its name (in a sentence, not a command), or
        nothing."""
        text = (self.folder(repo) / "README.md").read_bytes().decode(errors="replace")
        if installs(tool, text):
            return "how to install it"
        lines = text.splitlines()
        for block in parse(text):
            lines[block.start_line - 1:block.end_line] = [""] * (block.end_line - block.start_line + 1)
        prose = re.sub(r"`[^`\n]*\s[^`\n]*`", "", "\n".join(lines))
        name = {"uvx": "uv", "bunx": "bun"}.get(tool, tool)
        named = re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", prose, re.IGNORECASE)
        return "its name" if named else "nothing"

    def passed_before(self, repo: Json, series: str, last: str) -> bool:
        """Whether a block passed in one run and failed in another, except
        for a lack of time or memory."""
        runs = [self.blocks(repo, f"{series}-{n}") for n in dict.fromkeys(("1", "2", last))]
        passed = {b["start_line"] for run in runs for b in run if b["status"] == "pass"}
        return any(b["status"] == "fail" and b["reason"] not in OUT_OF and b["start_line"] in passed
                   for run in runs for b in run)

    def lacks_venv(self, repo: Json) -> bool:
        """Whether it fails because it never makes the virtual environment
        that its `uv pip install` needs."""
        return any(b["status"] == "fail" and _NO_VENV.search(b["output_tail"] or "") for b in self.last(repo))

    def to_check(self, repo: Json) -> list[str]:
        """The words that say a person should look at it before it runs."""
        if repo["repo"].lower() in self.checked:
            return []
        text = "\n".join([repo["repo"].split("/")[1], repo["description"], *repo["topics"]])
        return sorted({m.group().lower() for m in _TO_CHECK.finditer(text)})

    def status(self, repo: Json) -> str:
        if self.to_check(repo):
            return "to check"
        series = self.series(repo)
        first, second, alone = (self.said(repo, f"{series}-{n}") for n in ("1", "2", "alone"))
        if first is None:
            return "not run"
        if "error" in (first, second, alone):
            return "not tested"
        if alone is None and (self.needs_more(repo) or (first == "fail" and second is None)):
            return "not run"  # not to its end
        if alone is None and first == "fail" and second != "fail":
            return "unstable"
        last = alone or first
        if self.passed_before(repo, series, "alone" if alone else "2"):
            return "unstable"
        block = self.missing(repo, f"{series}-{'alone' if alone else '1'}")
        if last == "fail" and block and block["reason"] == "assumes a tool":
            return "missing tool"  # one that isn't in TOOLS either
        if last == "fail" and all(b["reason"] in OUT_OF for b in self.last(repo) if b["status"] == "fail"):
            return "out of time"  # also with the machine to itself: nothing broke that we saw
        return last

    def last(self, repo: Json) -> list[Json]:
        """The blocks of the run that counts."""
        series = self.series(repo)
        return self.blocks(repo, f"{series}-alone") or self.blocks(repo, f"{series}-1")

    # all of it

    def go(self) -> None:
        self._same_unrot()
        self.forget_errors()
        threading.Thread(target=self.watch.loop, daemon=True).start()
        self.select()
        with ThreadPoolExecutor(self.jobs) as pool:
            chosen, seen = self.choose(pool)
            ready = [r for r in chosen if not self.to_check(r)]
            self.summary(chosen, seen)
            self.watch.wait()
            remove_containers()
            ensure_image()
            ensure_tools_image()
            self.each(pool, lambda r: self.run(r, "run-1", LIMITS), ready)
            self.summary(chosen, seen)
            lacking = [r for r in ready if self.series(r) == "tools"]
            self.each(pool, lambda r: self.run(r, "tools-1", LIMITS), lacking)
            self.summary(chosen, seen)
            # A second time only now, hours later for most.
            failed = [r for r in ready
                      if self.said(r, f"{self.series(r)}-1") == "fail" and not self.needs_more(r)]
            self.each(pool, lambda r: self.run(r, f"{self.series(r)}-2", LIMITS), failed)
        remove_containers()
        for repo in ready:
            if self.needs_more(repo):
                self.run(repo, f"{self.series(repo)}-alone", ALONE)
            if self.series(repo) == "tools" and self.said(repo, "tools-1") is None:  # seen only now
                self.run(repo, "tools-1", LIMITS)
                if self.said(repo, "tools-1") == "fail" and not self.needs_more(repo):
                    self.run(repo, "tools-2", LIMITS)
                if self.needs_more(repo):
                    self.run(repo, "tools-alone", ALONE)
        self.summary(chosen, seen)
        waiting = len(chosen) - len(ready)
        print(f"done, {waiting} to check first: see to_check in {self.root / 'summary.json'}" if waiting
              else "done", flush=True)

    def forget_errors(self) -> None:
        """What ended in an error, and not a verdict, gets another chance at each start."""
        for file in self.root.glob("repos/*/*.json"):
            result = read(file)
            if result is not None and result["error"] and not _no_readme(result["report"]):
                file.unlink()

    def _same_unrot(self) -> None:
        """One set of results is from one version of unrot."""
        file = self.root / "study.json"
        this = {**unrot_version(), "image": default_tag(), "tools_image": tools_tag(),
                "runtime": self.runtime, "count": self.count,
                "limits": LIMITS, "limits_alone": ALONE,
                "pinned": hashlib.sha256(json.dumps(self.pinned, sort_keys=True).encode()).hexdigest()[:12]}
        before = read(file)
        if before is None:
            write(file, {"started": now(), **this})
            return
        # The commit may move on, by a line in left_out.txt say; the code may not.
        changed = [k for k, v in this.items() if k != "commit" and before.get(k) != v]
        if changed:
            raise SystemExit(f"{self.root} has results of another {', '.join(changed)}: use a new --out")

    def summary(self, chosen: list[Json], seen: list[Json]) -> None:
        rows = []
        lacking: list[Json] = []
        for repo in chosen:
            plan = read(self.folder(repo) / "plan.json")
            assert plan is not None
            row = {"repo": repo["repo"], "stars": repo["stars"], "sha": plan["report"]["target"]["sha"],
                   "status": self.status(repo)}
            if block := self.lacks(repo):
                tool = block["missing_tool"]
                row |= {"missing_tool": tool, "readme_says": self.readme_says(repo, tool)}
                lacking.append(row)
            if row["status"] == "fail" and self.lacks_venv(repo):
                row["no_virtual_environment"] = True
            # For the review: a real failure can hide in one of these.
            if unsure := {b["line"] or b["start_line"]: b["reason"] for b in self.last(repo)
                          if b["status"] == "couldn't-verify"
                          and (b["exit_code"] or b["timed_out"] or b["reason"] in UNSURE)}:
                row["not_verified"] = unsure
            if noted := self.pinned.get(repo["repo"], {}).get("notes"):
                row["notes"] = len(noted)
            rows.append(row)
        passed = {r["repo"]: why for r in seen if (why := self.why_passed_over(r)) is not None}
        write(self.root / "summary.json", {
            "note": "What unrot said. No failure is the README's until it has been reviewed.",
            "written": now(), "study": read(self.root / "study.json"), "pilot": self.pilot,
            "wanted": 2 * PILOT if self.pilot else self.count, "chosen": len(chosen),
            "statuses": dict(Counter(r["status"] for r in rows).most_common()),
            "fail_for_no_virtual_environment": sum("no_virtual_environment" in r for r in rows),
            "missing_tools": dict(Counter(r["missing_tool"] for r in lacking).most_common()),
            "readme_says": dict(Counter(r["readme_says"] for r in lacking).most_common()),
            "passed_over": dict(Counter(passed.values()).most_common()),
            "to_check": {r["repo"]: words for r in chosen if (words := self.to_check(r))},
            "repos": rows, "passed_over_repos": passed})


def _retry_after(e: urllib.error.HTTPError) -> float:
    """Seconds GitHub asks to wait, an hour at most."""
    for header, start in (("retry-after", 0.0), ("x-ratelimit-reset", time.time())):
        value = e.headers.get(header) if e.headers else None
        if value and value.isdecimal():
            return min(max(float(value) - start, 0) + 2, 3600)
    return 60


def _url(repo: Json) -> str:
    return f"https://github.com/{checked_name(repo['repo'])}"  # never taken for a local folder


def _report(code: int | None, out: str) -> tuple[Json, str]:
    """unrot's JSON, and what went wrong if it has no verdict or plan."""
    try:
        report = json.loads(out)
    except ValueError:
        report = None
    if not isinstance(report, dict):
        report = {}
    if code is None:
        return report, "killed: unrot didn't finish"
    if code in (0, 1) and "blocks" in report:
        return report, ""
    return report, clean(str(report.get("error") or f"no JSON, exit code {code}"))


def _no_readme(report: Json) -> bool:
    return str(report.get("error", "")).startswith("no README.md in ")


def _to_try(plan: Json) -> bool:
    return any(b["action"] != "skip" for b in plan["blocks"])


def tools_tag() -> str:
    text = (HERE / "tools" / "Dockerfile").read_bytes()
    return "unrot-study-tools:" + hashlib.sha256(b"\0".join(
        [text, " ".join(TOOLS).encode(), default_tag().encode()])).hexdigest()[:12]


def ensure_tools_image() -> None:
    """Built from the image the study uses, which has to be there."""
    tag = tools_tag()
    if subprocess.run(["docker", "image", "inspect", tag], capture_output=True, check=False).returncode == 0:
        return
    print(f"building {tag}", flush=True)
    built = subprocess.run(
        ["docker", "build", "--progress=plain", "-t", tag, "--build-arg", f"BASE={default_tag()}",
         "--build-arg", f"TOOLS={' '.join(TOOLS)}", str(HERE / "tools")],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False, timeout=BUILD_KILL)
    if built.returncode != 0:
        raise SystemExit(f"building {tag} failed:\n{built.stderr[-3000:]}")


def remove_containers() -> None:
    """Those of an unrot that was killed. Only while none of ours run."""
    found = subprocess.run(["docker", "ps", "-aq", "--filter", f"label={LABEL}"],
                           capture_output=True, text=True, check=True, timeout=60).stdout.split()
    if found:
        subprocess.run(["docker", "rm", "-f", *found], capture_output=True, check=False, timeout=300)


def unrot_version() -> Json:
    def git(*args: str) -> str:
        # The checkout may be another user's.
        return subprocess.run(["git", "-c", f"safe.directory={HERE.parent}", "-C", str(HERE.parent), *args],
                              capture_output=True, text=True, check=True, timeout=60).stdout.strip()
    if git("status", "--porcelain", "--", "src"):
        raise SystemExit("src/ has changes that aren't committed: the results couldn't be traced to a commit")
    return {"commit": git("rev-parse", "HEAD"), "src": git("rev-parse", "HEAD:src")}


@contextlib.contextmanager
def only_one(out: Path) -> Iterator[None]:
    """A second batch would remove the first one's containers, also if its
    results go elsewhere: so there is a name, which the kernel frees when the
    process ends, for the whole machine. Services have a /tmp and HOME of their own."""
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "lock", "w") as f, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as machine:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(f"another batch is running in {out}") from None
        if sys.platform == "linux":  # only there are such names no files
            try:
                machine.bind(f"\0{BATCH_NAME}")
            except OSError:
                raise SystemExit("another batch is running on this machine") from None
        yield


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Run unrot on popular Python repos.")
    p.add_argument("--out", type=Path, required=True, help="folder for the results")
    p.add_argument("--count", type=int, default=500, help="READMEs with commands (default: %(default)s)")
    p.add_argument("--pilot", action="store_true",
                   help=f"only {PILOT} from the top and {PILOT} at random, in a folder of their own")
    p.add_argument("--not-in", type=Path, metavar="DIR",
                   help="only repos that an earlier run (its folder with candidates.json) didn't look at")
    p.add_argument("--jobs", type=int, default=4, help="READMEs at once (default: %(default)s)")
    p.add_argument("--runtime", help="Docker runtime, e.g. runsc")
    args = p.parse_args(argv)
    if args.count < 1 or args.jobs < 1:
        p.error("--count and --jobs must be at least 1")
    out = args.out.resolve()
    with only_one(out):
        root = out / ("pilot" if args.pilot else "full")
        study = Study(root, args.count, args.pilot, args.jobs, args.runtime, not_in=args.not_in)
        for s in (signal.SIGTERM, signal.SIGINT):
            signal.signal(s, lambda *_: threading.Thread(target=study.terminate).start())
        try:
            study.go()
        except Stopped:
            print("stopped: start it again to go on", flush=True)
        except (GitHubError, TooManyErrors) as e:
            print(f"error: {e}", file=sys.stderr, flush=True)
            return 1
        finally:
            study.terminate()
    return 0


if __name__ == "__main__":
    sys.exit(main())
