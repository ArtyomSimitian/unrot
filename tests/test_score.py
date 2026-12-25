"""study/score.py: the numbers, without the network."""

import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def score() -> ModuleType:
    spec = importlib.util.spec_from_file_location("score", Path(__file__).parents[1] / "study" / "score.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pairs_and_agreement(score, monkeypatch) -> None:
    text = "```sh\nls\n```\n\n```python\nx\n```\n\n```sh\nexport API_KEY=<your-key>\n```\n"
    monkeypatch.setattr(score, "readme", lambda entry: text)
    entry = {"blocks": [{"id": "demo-0"}, {"id": "demo-1"}, {"id": "demo-2"}, {"id": "demo-9"}]}
    found = score.pairs(entry, {"demo-0": "run", "demo-1": "run", "demo-2": "couldn't-verify"})
    assert found == [("run", "run"), ("run", "skip"), ("couldn't-verify", "couldn't-verify")]
    assert score.agreement(found) == pytest.approx(2 / 3)


def test_the_interval_holds_the_agreement(score) -> None:
    good, bad = [("run", "run")] * 3, [("run", "skip")] * 3
    low, high = score.interval([good] * 6 + [bad] * 4)
    assert 0 < low < 0.6 < high < 1
    assert score.interval([good] * 5) == (1, 1)


def test_both_rates_name_what_they_are_out_of(score, capsys) -> None:
    # 5 executed, 2 of them wrongly; the label says not to for 4.
    found = [("run", "run")] * 2 + [("background", "run"), ("skip", "run"), ("couldn't-verify", "background"),
                                    ("skip", "skip"), ("couldn't-verify", "skip"), ("run", "skip")]
    score.show("demo", [found])
    out = capsys.readouterr().out
    assert "of 5 blocks executed, the label says not to: 2 (40%)" in out
    assert "of 4 blocks the label says not to execute, executed: 2 (50%)" in out
    assert "precision 2/4, recall 2/3" in out  # run
    score.show("none", [[("run", "skip")]])
    assert "of 0 blocks executed, the label says not to: 0\n" in capsys.readouterr().out


def test_every_sampled_block_has_a_known_label(score) -> None:
    labels = score.load("labels.json")
    blocks = [b["id"] for e in json.loads((score.LABELS / "sample.json").read_text()) for b in e["blocks"]]
    assert len(blocks) == len(set(blocks)) and labels.keys() <= set(blocks)
    assert set(labels.values()) <= set(score.ACTIONS)


def test_an_interrupted_download_is_not_kept(score, tmp_path, monkeypatch) -> None:
    """Half a README in its cache would fail every later run."""
    import hashlib
    import io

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
