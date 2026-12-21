import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _docker_works() -> bool:
    if shutil.which("docker") is None:
        return False
    return subprocess.run(["docker", "info"], capture_output=True, check=False).returncode == 0


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if _docker_works():
        return
    skip = pytest.mark.skip(reason="Docker is not available")
    for item in items:
        if "docker" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(scope="session")
def base_image() -> str:
    """Build src/unrot/docker/Dockerfile once per test run (cached by Docker after that)."""
    from unrot.image import DEFAULT_TAG as tag
    subprocess.run(["docker", "build", "-q", "-t", tag, str(ROOT / "src" / "unrot" / "docker")],
                   check=True, capture_output=True)
    return tag
