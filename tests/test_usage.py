"""What a pass of a README that only installs things says (usage.py)."""

import subprocess

import pytest

from unrot import report
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.runner import BlockResult, ShellSession
from unrot.usage import (Import, commands_command, only_installs, read_commands, read_import,
                         read_packages)

MD = "```sh\npip install x\n```\n"


@pytest.mark.parametrize(("script", "only"), [
    ("pip install x\n", True),
    ("sudo apt-get install -y ffmpeg\npython -m pip install -U x  # latest\n", True),
    ("git clone https://github.com/o/x\ncd x\npython3 -m venv v\n. v/bin/activate\npip install .\n", True),
    ("uv venv && uv pip install x\n", True),
    ("pip install x\nx --version\n", True),
    ("pip install x\nx run\n", False),
    ("pip install x\npython -c 'import x'\n", False),
    ("npm install && npm start\n", False),
    ("pipenv install x\n", True),
    ("pip install x\nsudo make install\n", True),
    ("python setup.py install\n", True),
    ("pip install x\nmake\n", False),
    ("git clone https://github.com/o/x\n", False),  # installs nothing
    ("echo hello\n", False),
])
def test_only_installs(script: str, only: bool) -> None:
    assert only_installs([script]) is only


def test_read_import() -> None:
    assert read_import("noise\n\nunrot-import\tx\n") == Import("x", None)
    assert read_import("unrot-import\tx\tImportError: no y\n") == Import("x", "ImportError: no y")
    assert read_import("Traceback\n") is None


def test_the_note(capsys: pytest.CaptureFixture[str]) -> None:
    steps = prepare_all(parse(MD), MD)
    r = report.build("README.md", steps, {0: BlockResult(0, "", None, 0.1)}, markdown=MD)
    assert (r.verdict, r.only_installs) == ("pass", True)
    data = report.to_json(r)
    assert data["only_installs"] is True and data["import"] is None
    assert data["notes"] == ["only the install was tested: no command here does more with it than "
                             "`--version` or `--help`"]
    r.imported = Import("x", "ImportError: no \x1b[31my")
    report.print_table(r)
    out = capsys.readouterr().out
    assert "README: pass\nNote: only the install was tested" in out
    assert "`import x` fails: ImportError: no y" in out
    assert report.to_json(r)["import"]["module"] == "x"
    failed = report.build("README.md", steps, {0: BlockResult(1, "", 1, 0.1)}, markdown=MD)
    assert failed.only_installs is False and not report.to_json(failed)["notes"]


_FAKE = """mkdir -p pkg/{good_one,src/bad_one} && cd pkg
cat > good_one/__init__.py <<X
import threading, time
print("noise")
threading.Thread(target=time.sleep, args=(600,)).start()
X
echo 'raise ValueError("old\\nstory")' > src/bad_one/__init__.py
for n in good_one bad_one; do
  d=$([ $n = good_one ] && echo . || echo src)
  mkdir -p $n-dist && cp -r $d/$n $n-dist/
  printf '[project]\\nname = "%s"\\nversion = "1"\\n' $n > $n-dist/pyproject.toml
done
"""


@pytest.mark.docker
@pytest.mark.network
def test_import_in_the_shell_as_the_readme_left_it(base_image: str) -> None:
    for install, names, want in (
        ("python -m venv v && . v/bin/activate && pip install ./good_one-dist", {"good-one"},
         Import("good_one", None)),
        ("pip install -e ./bad_one-dist", {"bad-one", "nothing"}, Import("bad_one", "ValueError: old")),
        ("pip install ./good_one-dist", {"nothing"}, None),
    ):
        with ShellSession(base_image) as shell:
            r = shell.run(_FAKE + install + "\n", timeout=120)
            assert r.ok, r.output
            assert shell.try_import(names) == want


def test_packages_and_their_commands() -> None:
    def says(command: str) -> str:
        return subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=True).stdout
    out = says(commands_command(["pytest", "no-such"]))
    assert read_packages(out) in ((), ("pytest",)) and "no-such" not in read_commands(out)
