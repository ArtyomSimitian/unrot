"""How often the planner agrees with the labels in study/labels.

    uv run python study/score.py            # the first 25 READMEs, tuned on
    uv run python study/score.py held-out   # unseen in round 1, tuned on since
    uv run python study/score.py fresh      # unseen in round 2

The READMEs aren't in this repo: they are downloaded from PyPI, at the
version that was labeled, and checked against its SHA-256.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import sys
import tempfile
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any

from unrot.parser import parse
from unrot.planner import prepare_all

LABELS = Path(__file__).parent / "labels"
CACHE = Path(tempfile.gettempdir()) / "unrot-labeled-readmes"
ACTIONS = ("run", "background", "couldn't-verify", "skip")
STARTS = ("run", "background")  # blocks whose commands are all executed

Pair = tuple[str, str]  # (label, what the planner does)


def readme(entry: dict[str, Any]) -> str:
    path = CACHE / entry["sha256"]
    if not path.exists():
        url = f"https://pypi.org/pypi/{entry['pypi']}/{entry['version']}/json"
        with urllib.request.urlopen(url, timeout=30) as response:
            text = json.load(response)["info"]["description"]
        CACHE.mkdir(exist_ok=True)
        # Under its name only once complete: a run may be stopped halfway.
        part = CACHE / f"{entry['sha256']}.{os.getpid()}"
        part.write_bytes(text.encode())
        os.replace(part, path)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise SystemExit(f"{entry['pypi']} {entry['version']}: not the README that was labeled")
    return str(data, "utf-8")


def load(name: str) -> dict[str, str]:
    return {x["id"]: x["label"] for x in json.loads((LABELS / name).read_text())}


def pairs(entry: dict[str, Any], labels: dict[str, str]) -> list[Pair]:
    text = readme(entry)
    # No checkout, so the planner can't know which files the repo has.
    actions = {s.block.index: s.action for s in prepare_all(parse(text), text) if not s.in_prose}
    return [(labels[i], actions[int(i.split("-")[1])]) for b in entry["blocks"] if (i := b["id"]) in labels]


def agreement(found: list[Pair]) -> float:
    return sum(a == b for a, b in found) / len(found)


def interval(readmes: list[list[Pair]]) -> tuple[float, float]:
    """95% interval for the agreement, resampling whole READMEs: blocks of
    one README tend to be right or wrong together."""
    rng = random.Random(0)
    draws = (rng.choices(readmes, k=len(readmes)) for _ in range(5000))
    scores = sorted(agreement([p for r in draw for p in r]) for draw in draws)
    return scores[125], scores[-126]


def share(part: int, whole: int) -> str:
    return f" ({part / whole:.0%})" if whole else ""


def show(title: str, readmes: list[list[Pair]]) -> None:
    found = [p for r in readmes for p in r]
    counts = Counter(found)
    low, high = interval(readmes)
    print(f"{title}: {len(found)} blocks, {len(readmes)} READMEs, "
          f"agreement {agreement(found):.0%} (95% interval {low:.0%} to {high:.0%})")
    print(f"  {'label / planner':<16}" + "".join(f"{a:>16}" for a in ACTIONS))
    for label in ACTIONS:
        print(f"  {label:<16}" + "".join(f"{counts[label, a]:>16}" for a in ACTIONS))
    for a in ACTIONS:
        right, said, is_ = counts[a, a], sum(p == a for _, p in found), sum(lb == a for lb, _ in found)
        print(f"  {a:<16}precision {right}/{said}, recall {right}/{is_}")
    started = [p for p in found if p[1] in STARTS]
    wrong = sum(p[0] not in STARTS for p in started)
    shouldnt = sum(label not in STARTS for label, _ in found)
    print(f"  of {len(started)} blocks executed, the label says not to: {wrong}{share(wrong, len(started))}")
    print(f"  of {shouldnt} blocks the label says not to execute, executed: {wrong}{share(wrong, shouldnt)}")
    print()


def main() -> None:
    half = sys.argv[1] if len(sys.argv) > 1 else "tune"
    sample = [e for e in json.loads((LABELS / "sample.json").read_text()) if e["half"] == half]
    if not sample:
        raise SystemExit("usage: score.py [tune | held-out | fresh]")
    first = load("labels.json")
    show(half, [pairs(e, first) for e in sample])
    second = load("labels_second.json")  # not of the first 25
    both = [b["id"] for e in sample for b in e["blocks"] if b["id"] in second]
    if both:
        same = {i: first[i] for i in both if first[i] == second[i]}
        print(f"The two labelings agree on {len(same)} of {len(both)} blocks{share(len(same), len(both))}.\n")
        show("where they agree", [p for e in sample if (p := pairs(e, same))])


if __name__ == "__main__":
    main()
