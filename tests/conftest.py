import os
import shutil
import subprocess

import pytest

# Set in CI: there, a broken Docker must fail the run, not quietly skip
# every docker-marked test and pass green.
REQUIRE_DOCKER = "UNROT_REQUIRE_DOCKER"


def pytest_configure() -> None:
    # The tests make repos and commits: not with the hooks, the signing or the ignored files that whoever
    # runs them has set. A test with a gitconfig of its own takes this away again.
    os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
    # Or the made-up reports would be on the page of the CI run.
    os.environ.pop("GITHUB_STEP_SUMMARY", None)


def _docker_works() -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        r = subprocess.run(["docker", "info"], capture_output=True, check=False, timeout=10)
    except (subprocess.TimeoutExpired, OSError):  # e.g. docker on PATH but not executable
        return False
    return r.returncode == 0


# trylast: run after other plugins' hooks (e.g. -m deselection), so only
# docker tests that will actually run decide whether Docker is needed.
@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    needs_docker = [item for item in items if "docker" in item.keywords]
    if not needs_docker or _docker_works():
        return
    if os.environ.get(REQUIRE_DOCKER, "").strip().lower() in {"1", "true", "yes"}:
        raise pytest.UsageError(f"{REQUIRE_DOCKER} is set but Docker is not available (`docker info` failed)")
    skip = pytest.mark.skip(reason="Docker is not available")
    for item in needs_docker:
        item.add_marker(skip)


@pytest.fixture(scope="session")
def base_image() -> str:
    """The bundled image, built through the same code path as `unrot run`.
    Its tag is a hash of the Dockerfile, so an edit means a rebuild."""
    from unrot.image import ensure_image

    return ensure_image()
