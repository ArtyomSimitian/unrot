"""Advice for docker's and git's own errors. The messages are real ones."""

import pytest

from unrot import causes


@pytest.mark.parametrize(("said", "advice"), [
    ("permission denied while trying to connect to the docker API at unix:///var/run/docker.sock",
     "usermod -aG docker"),
    ("permission denied while trying to connect to the Docker daemon socket at unix:///var/run/docker.sock: "
     'Get "http://%2Fvar%2Frun%2Fdocker.sock/v1.24/info": dial unix: connect: permission denied',
     "usermod -aG docker"),
    ("Cannot connect to the Docker daemon at tcp://127.0.0.1:1. Is the docker daemon running?",
     "isn't running"),
    ("failed to connect to the docker API at unix:///var/run/docker.sock; check if the path is correct and "
     "if the daemon is running: dial unix /var/run/docker.sock: connect: no such file or directory",
     "isn't running"),
    ("docker: Error response from daemon: mkdir /var/lib/docker/overlay2/5b1c-init: no space left on device",
     "disk is full"),
    ("toomanyrequests: You have reached your unauthenticated pull rate limit.", "download limit"),
    ('Error response from daemon: Get "https://registry-1.docker.io/v2/": dial tcp: lookup '
     "registry-1.docker.io on 127.0.0.53:53: server misbehaving", "can't reach the internet"),
])
def test_docker(said, advice) -> None:
    assert advice in (causes.docker(said) or "")


def test_an_unknown_error_gets_no_advice() -> None:
    assert causes.docker("Error response from daemon: unknown runtime specified runsc") is None


@pytest.mark.parametrize(("said", "missing", "offline"), [
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled", True, False),
    ("remote: Repository not found.\nfatal: repository 'https://github.com/a/b.git/' not found", True, False),
    ("fatal: unable to access 'https://github.com/a/': Could not resolve host: github.com", False, True),
    ("fatal: early EOF", False, False),
])
def test_git(said, missing, offline) -> None:
    assert (causes.no_such_repo(said), causes.offline(said)) == (missing, offline)


@pytest.mark.parametrize(("log", "advice"), [
    # The Dockerfile's own text, which docker repeats after any error, is no reason.
    ('#9 0.4 curl: (22) The requested URL returned error: 404\n#9 ERROR: process "/bin/sh -c case x in *) '
     'echo unrot-base: unsupported architecture $arch >&2" failed: exit code: 22', None),
    ("#9 0.4 unrot-base: unsupported architecture riscv64 (x86_64 and aarch64 only)\n"
     '#9 ERROR: process "/bin/sh -c x" did not complete successfully: exit code: 1', "x86_64 or arm64"),
    ("#5 1.0 Temporary failure resolving 'archive.ubuntu.com'\n#5 DONE 9.0s\n#9 0.4 E: no\n"
     '#9 ERROR: process "/bin/sh -c x" did not complete successfully: exit code: 1', None),
    ("#9 0.4 Unpacking\n#9 ERROR: failed to write: no space left on device", "disk is full"),
    ("Step 5/9 : RUN echo unrot-base: unsupported architecture\nE: no", None),
])
def test_a_failed_build(log, advice) -> None:
    said = causes.failed_build(log)
    assert advice in (said or "") if advice else said is None


def test_last_line_leaves_out_dockers_hint() -> None:
    assert causes.last_line("docker: no such thing\n\nRun 'docker run --help' for more information\n") == (
        "docker: no such thing")
