"""ensure_image without Docker: a fake `docker` records what it was asked."""

import os
import stat
import time
from pathlib import Path

import pytest

from unrot import image
from unrot.image import ImageError, default_tag, ensure_image


def _fake_docker(tmp_path: Path, have: set[str], pull_ok: bool = True, build_ok: bool = True,
                 daemon_up: bool = True, pull: str = "exit 0", tag: str = "exit 0") -> tuple[str, Path]:
    log = tmp_path / "calls"
    script = tmp_path / "docker"
    script.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> {log}\n'
        + ("" if daemon_up else
           'echo "Cannot connect to the Docker daemon at unix:///var/run/docker.sock." >&2; exit 1\n')
        + 'case "$1" in\n'
        f'  image) for t in {" ".join(have) or "none"}; do [ "$3" = "$t" ] && exit 0; done\n'
        '         echo "Error response from daemon: No such image: $3" >&2; exit 1 ;;\n'
        + (f"  pull) {pull} ;;\n  tag) {tag} ;;\n" if pull_ok else '  pull) echo "denied" >&2; exit 1 ;;\n')
        + ("  build) exit 0 ;;\n" if build_ok else
           '  build) echo "#7 ERROR: process \\"apt-get install nope\\" did not complete" >&2; exit 1 ;;\n')
        + "esac\n"
    )
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return str(script), log


def test_default_tag_tracks_the_dockerfile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(image.BASE_ENV, raising=False)
    tag = default_tag()
    assert tag.startswith("unrot-base:") and len(tag.split(":")[1]) == 12
    monkeypatch.setattr(image, "_dockerfile", lambda: b"FROM scratch\n")
    edited = default_tag()
    assert edited != tag  # audit 1.4: an edited Dockerfile means a new image
    monkeypatch.setenv(image.BASE_ENV, "my-ubuntu")
    assert default_tag() not in (tag, edited)  # so does another base


def test_default_image_is_built_when_missing(tmp_path: Path) -> None:
    docker, log = _fake_docker(tmp_path, have=set(), pull_ok=False)
    assert ensure_image(docker=docker) == default_tag()
    calls = log.read_text().splitlines()
    assert calls[-1].startswith(f"build --progress=plain -t {default_tag()} ")


def test_published_image_is_downloaded_and_named_like_a_built_one(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv(image.BASE_ENV, raising=False)
    docker, log = _fake_docker(tmp_path, have=set())
    assert ensure_image(docker=docker) == default_tag()
    published = image.published_tag()
    assert published == "ghcr.io/artyomsimitian/" + default_tag()
    assert log.read_text().splitlines()[1:] == [f"pull -q {published}", f"tag {published} {default_tag()}"]
    assert capsys.readouterr().out == ""  # stdout is for --json


def test_unpublished_image_is_built(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                    capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.delenv(image.BASE_ENV, raising=False)
    docker, log = _fake_docker(tmp_path, have=set(), pull_ok=False)
    assert ensure_image(docker=docker) == default_tag()
    assert [c.split()[0] for c in log.read_text().splitlines()] == ["image", "pull", "build"]
    out, err = capsys.readouterr()
    assert out == "" and "there is no ready-made image for this version" in err


@pytest.mark.parametrize(("pull", "tag", "calls"), [
    ("exec sleep 30", "exit 0", ["image", "pull", "build"]),  # a registry that never answers
    ("exit 0", "exit 1", ["image", "pull", "tag", "build"]),
    (r"printf '\377\033[31m##[warning]x\n' >&2; exit 1", "exit 0", ["image", "pull", "build"]),
])
def test_any_failed_download_ends_in_a_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                             capsys: pytest.CaptureFixture[str],
                                             pull: str, tag: str, calls: list[str]) -> None:
    monkeypatch.delenv(image.BASE_ENV, raising=False)
    monkeypatch.setattr(image, "PUBLISHED_TIMEOUT", 1)
    docker, log = _fake_docker(tmp_path, have=set(), pull=pull, tag=tag)
    assert ensure_image(docker=docker) == default_tag()
    assert [c.split()[0] for c in log.read_text().splitlines()] == calls
    err = capsys.readouterr().err
    assert "\x1b" not in err and "##[warning]" not in err


def test_another_base_is_never_downloaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(image.BASE_ENV, "my-ubuntu")
    docker, log = _fake_docker(tmp_path, have=set())
    ensure_image(docker=docker)
    assert [c.split()[0] for c in log.read_text().splitlines()] == ["image", "build"]


def test_build_passes_the_base_and_keeps_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(image.BASE_ENV, "my-ubuntu")
    docker, log = _fake_docker(tmp_path, have=set(), build_ok=False)
    with pytest.raises(ImageError, match=r'(?s)failed, which.*apt-get install nope'):
        ensure_image(docker=docker)
    assert "--build-arg BASE=my-ubuntu" in log.read_text().splitlines()[-1]


@pytest.mark.parametrize("tag", ["", " ", "--help", "-q", "BAD IMAGE", "img\n", "a\tb"])
def test_option_like_image_names_are_refused(tmp_path: Path, tag: str) -> None:
    docker, log = _fake_docker(tmp_path, have=set())
    with pytest.raises(ImageError, match="not a valid image name"):
        ensure_image(tag, docker=docker)
    assert not log.exists()


def test_invalid_reference_is_a_bad_name_not_a_docker_outage(tmp_path: Path) -> None:
    # polish audit, item 6: what docker itself rejects, e.g. upper case
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\necho 'invalid reference format: repository name"
                      " (library/UPPER) must be lowercase' >&2\nexit 1\n")
    docker.chmod(0o755)
    with pytest.raises(ImageError, match="not a valid image name: 'UPPER'"):
        ensure_image("UPPER", docker=str(docker))


def test_every_download_rejects_an_unknown_architecture() -> None:
    # Without a `*)` branch, the build fails later, on a confusing download error.
    dockerfile = image._dockerfile().decode()
    assert dockerfile.count(" aarch64) ") == 4
    assert dockerfile.count('*) echo "unrot-base: unsupported architecture') == 4


def test_daemon_down_is_not_a_missing_image(tmp_path: Path) -> None:
    docker, log = _fake_docker(tmp_path, have=set(), daemon_up=False)
    with pytest.raises(ImageError, match="(?s)Docker isn't running.*Docker said: Cannot connect"):
        ensure_image(docker=docker)
    assert [c.split()[0] for c in log.read_text().splitlines()] == ["image"]  # no build attempt


def test_missing_docker_binary(tmp_path: Path) -> None:
    with pytest.raises(ImageError, match="needs Docker.*docs.docker.com"):
        ensure_image(docker=str(tmp_path / "no-docker"))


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
@pytest.mark.parametrize(("user", "home"), [("root", "/root"), ("dev", "/home/dev")])
def test_custom_image_without_ubuntu_user(tmp_path: Path, base_image: str, user: str, home: str) -> None:
    # Audit 1.4: the checkout used to be chowned to ubuntu, which only
    # exists in unrot-base. A derived image runs as root, or as a non-root
    # user with another uid, and the copy must still be theirs to write.
    import subprocess

    from tests.test_checkout import _make_repo
    from unrot.checkout import from_local
    from unrot.runner import ShellSession

    ctx = tmp_path / "ctx"
    ctx.mkdir()
    setup = "" if user == "root" else f"RUN useradd -m -u 1234 {user}\n"
    (ctx / "Dockerfile").write_text(f"FROM {base_image}\nUSER root\n{setup}USER {user}\nWORKDIR {home}\n")
    import secrets
    tag = f"unrot-test-user-{user}-{secrets.token_hex(4)}"  # unique: tests may run in parallel
    subprocess.run(["docker", "build", "-q", "-t", tag, str(ctx)], check=True, capture_output=True)
    try:
        with ShellSession(tag, checkout=from_local(_make_repo(tmp_path))) as s:
            r = s.run("pwd\nid -un\ncat hello.txt\ntouch new && echo writable\n")
    finally:
        subprocess.run(["docker", "rmi", "-f", tag], capture_output=True, check=False)
    assert r.ok, r.output
    assert r.output == f"{home}/demo\n{user}\nhello\nwritable\n"


def test_docker_desktops_folder_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("bin", "own"):
        (tmp_path / name).mkdir()
    docker = tmp_path / "bin" / "docker"
    docker.write_text("#!/bin/sh\n")
    monkeypatch.setattr(image, "_DESKTOP", (str(tmp_path / "nope"), str(tmp_path / "bin")))
    monkeypatch.setenv("PATH", str(tmp_path / "own"))
    image.find_docker()
    assert os.environ["PATH"] == str(tmp_path / "own")  # it can't be run
    docker.chmod(0o755)
    image.find_docker()
    assert os.environ["PATH"] == f"{tmp_path / 'own'}{os.pathsep}{tmp_path / 'bin'}"
    image.find_docker()
    assert os.environ["PATH"].count(str(tmp_path / "bin")) == 1


def test_a_failed_build_says_why_and_shows_only_the_failing_step(tmp_path: Path) -> None:
    (tmp_path / "log").write_text(
        "#1 [internal] load build definition\n#1 DONE 0.0s\n"
        "#5 [2/7] RUN apt-get update && apt-get install -y curl\n"
        "#5 7.10 Err:1 http://archive.ubuntu.com/ubuntu noble InRelease\n"
        "#5 7.10   Temporary failure resolving 'archive.ubuntu.com'\n"
        "#5 7.11 E: Unable to locate package curl\n"
        '#5 ERROR: process "/bin/sh -c apt-get update" did not complete successfully: exit code: 100\n'
        "------\n > [2/7] RUN apt-get update:\n7.11 E: Unable to locate package curl\n------\n"
        "Dockerfile:24\n" + "  24 | >>> RUN apt-get update && a long command\n" * 100)
    docker, _ = _fake_docker(tmp_path, have=set(), pull_ok=False)
    Path(docker).write_text(Path(docker).read_text().replace(
        "build) exit 0", f"build) cat {tmp_path / 'log'} >&2; exit 1"))
    with pytest.raises(ImageError) as e:
        ensure_image(docker=docker)
    said = str(e.value)
    assert "isn't your README's fault: Docker can't reach the internet" in said
    assert said.endswith("E: Unable to locate package curl") and "long command" not in said


def test_a_long_wait_says_that_it_goes_on(capsys: pytest.CaptureFixture[str]) -> None:
    with image.still("running", every=0.02, of=0.03):
        time.sleep(0.2)
    err = capsys.readouterr().err
    assert "(0.02s, limit 0s) ...\n" in err and "(0.04s, still installing) ...\n" in err
    with image.still("building", every=0.02):
        time.sleep(0.3)
    err = capsys.readouterr().err
    assert err.startswith("unrot: still building (0.02s) ...\n")
    time.sleep(0.05)
    assert capsys.readouterr().err == ""
