"""Files that a README shows and tells its reader to make."""

import pytest

from unrot.parser import parse
from unrot.planner import prepare_all

APP = "import os\n\nprint(os.name)\nprint(1)\n"


def _files(md: str, exists=lambda _: False) -> list[tuple[str, int, bool]]:
    """(name, line, guessed) of what the last block needs written."""
    return [(f.name, f.line, f.guessed) for f in prepare_all(parse(md), md, exists)[-1].files]


def _md(lead_in: str, info: str = "python", code: str = APP, then: str = "Run it:",
        command: str = "python main.py") -> str:
    return f"# Demo\n\n{lead_in}\n\n```{info}\n{code}```\n\n{then}\n\n```sh\n{command}\n```\n"


@pytest.mark.parametrize("md, guessed", [
    (_md("Create a file `main.py` with:"), False),
    (_md("Create an app, in `main.py`:", command="uvicorn main:app"), False),
    (_md("Save this as `main.py`:"), False),
    (_md("Create `main.py`:", command="python -m uvicorn main:app"), False),
    (_md("Create `main.py`:", code="def f():\n    ...  # swap for your own\n\n\n"), False),
    (_md("Now update `main.py`:", command="uv run python main.py --help"), False),
    (_md("An app:", 'python title="main.py"'), False),
    (_md("An app:", "python", "# main.py\n" + APP), False),
    (_md("An app:", then="Save the code as `main.py`, then run:"), False),
    (_md("An app:", then="Save this in `main.py` and run it like so:"), False),
    # Nothing says so, but it comes right before the command.
    (_md("An app:"), True),
    (_md("An app:", then="Run the `app` in `main.py`:", command="uvicorn main:app"), True),
])
def test_shown_files(md: str, guessed: bool) -> None:
    assert _files(md) == [("main.py", 6, guessed)]


@pytest.mark.parametrize("md", [
    _md("An app:", command="python my_script.py", code="x = 1\n"),  # one line is no script
    _md("Create `main.py`:", code="def f(:\n" + APP),
    _md("Create `main.py`:", code=">>> import os\n>>> os.name\n"),
    _md("Create `main.py`:", code="import os\n# ...\nprint(1)\n"),
    _md("Create `main.py`:", code='import demo\ndemo.api_key = "abc"\n\n\n'),
    _md("Create `main.py`:", code='import demo\ndemo.run("<your name>")\n\n\n'),
    _md("Create `main.py`:", "text"),
    _md("Create `app/main.py`:", command="python app/main.py"),
    _md("Create `main.py`:", command="cd app\npython main.py"),  # it belongs in there, or not
    _md("Create `other.py`:"),
    _md("An app:").replace("Run it:", "## Later"),
    _md("Create `config.json`:", "json", '{"a": 1,}\n', command="demo --config config.json"),
])
def test_what_is_not_written(md: str) -> None:
    assert _files(md) == []
    assert prepare_all(parse(md), md, lambda _: False)[-1].unverified == "needs your file"


def test_a_json_file_for_a_tool() -> None:
    md = _md("Metadata looks like this:", "json", '{\n "a": 1\n}\n', "Save this in `metadata.json`:",
             "demo serve -m metadata.json")
    assert _files(md) == [("metadata.json", 6, False)]


def test_the_newest_version_is_written() -> None:
    first, second = _md("Create `main.py`:"), _md("Update `main.py`:")
    assert _files(first + second) == [("main.py", 22, False)]
    # The same file, going by how it begins, though the README doesn't name it.
    assert _files(first + "\n## Two commands\n" + _md("Add a command:")) == [("main.py", 24, True)]
    # Something else.
    other = "```python\nimport json\n\nprint(json)\nprint(2)\n```\n"
    assert _files(f"{first}\n## Library\n\n{other}\n## Again\n\n```sh\npython main.py\n```\n") == [
        ("main.py", 6, True)]


def test_the_files_beside_it_are_written_too() -> None:
    md = _md("Create `tools.py`:", command="ls") + _md("Create `main.py`:", code="import tools\n" + APP)
    assert _files(md) == [("tools.py", 6, False), ("main.py", 22, False)]
    # One with a key to fill in: what fails may come from that.
    config = _md("Create `config.toml`:", "toml", 'key = "YOUR_KEY"\n', command="ls")
    assert _files(config + _md("Create `main.py`:")) == [("main.py", 19, True)]


def test_a_file_that_the_repo_has() -> None:
    md = _md("Create a `main.py`:")
    # A reader who only installs the package makes their own.
    assert _files("```sh\npip install demo\n```\n" + md, lambda _: True) == [("main.py", 9, False)]
    assert _files("```sh\npip install -e .\n```\n" + md, lambda _: True) == []
    assert _files(_md("An app:"), lambda _: True) == []


def test_the_plan_says_so() -> None:
    md = _md("Create `main.py`:")
    assert prepare_all(parse(md), md)[-1].reason == "shell block (sh), writes main.py from line 6"
