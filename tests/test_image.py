"""ensure_image without Docker: a fake `docker` records what it was asked."""

import stat
from pathlib import Path

import pytest

from unrot import image
from unrot.image import ImageError, default_tag, ensure_image


def _fake_docker(tmp_path: Path, have: set[str], pull_ok: bool = True) -> tuple[str, Path]:
    log = tmp_path / "calls"
    script = tmp_path / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        'case "$1" in\n'
        f'  image) for t in {" ".join(have) or "none"}; do [ "$3" = "$t" ] && exit 0; done; exit 1 ;;\n'
        f"  pull) exit {0 if pull_ok else 1} ;;\n"
        "  build) exit 0 ;;\n"
        "esac\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script), log


def test_default_tag_tracks_the_dockerfile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(image.BASE_ENV, raising=False)
    tag = default_tag()
    assert tag.startswith("unrot-base:") and len(tag.split(":")[1]) == 12
    monkeypatch.setattr(image, "_dockerfile", lambda: b"FROM scratch\n")
    assert default_tag() != tag  # audit 1.4: an edited Dockerfile means a new image
    monkeypatch.setenv(image.BASE_ENV, "my-ubuntu")
    assert default_tag() != tag


def test_default_image_is_built_when_missing(tmp_path: Path) -> None:
    docker, log = _fake_docker(tmp_path, have=set())
    assert ensure_image(docker=docker) == default_tag()
    calls = log.read_text().splitlines()
    assert calls[-1].startswith(f"build -q -t {default_tag()}")


def test_existing_image_is_left_alone(tmp_path: Path) -> None:
    docker, log = _fake_docker(tmp_path, have={default_tag()})
    ensure_image(docker=docker)
    assert [c.split()[0] for c in log.read_text().splitlines()] == ["image"]


def test_custom_image_is_pulled_never_built(tmp_path: Path) -> None:
    docker, log = _fake_docker(tmp_path, have=set())
    assert ensure_image("python:3.12-slim", docker=docker) == "python:3.12-slim"
    calls = log.read_text().splitlines()
    assert calls[-1] == "pull -q python:3.12-slim"
    assert not any(c.startswith("build") for c in calls)  # audit 1.4


def test_custom_image_that_cannot_be_pulled(tmp_path: Path) -> None:
    docker, _ = _fake_docker(tmp_path, have=set(), pull_ok=False)
    with pytest.raises(ImageError, match="could not be pulled"):
        ensure_image("nope:1", docker=docker)


@pytest.mark.docker
def test_custom_image_without_ubuntu_user(tmp_path: Path, base_image: str) -> None:
    # Audit 1.4: the checkout used to be chowned to ubuntu, which only
    # exists in unrot-base. Run as root in a derived image instead.
    import subprocess

    from tests.test_checkout import _make_repo
    from unrot.checkout import from_local
    from unrot.runner import ShellSession

    ctx = tmp_path / "ctx"
    ctx.mkdir()
    (ctx / "Dockerfile").write_text(f"FROM {base_image}\nUSER root\nWORKDIR /root\n")
    tag = "unrot-test-root"
    subprocess.run(["docker", "build", "-q", "-t", tag, str(ctx)], check=True, capture_output=True)
    with ShellSession(tag, checkout=from_local(_make_repo(tmp_path))) as s:
        r = s.run("pwd\nid -un\ncat hello.txt\n")
    assert r.ok, r.output
    assert r.output == "/root/demo\nroot\nhello\n"
