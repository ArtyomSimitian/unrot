"""The packages that a repo publishes."""

from pathlib import Path

import pytest

from unrot.published import Published, published, read_settings


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_the_packages_of_each_language(tmp_path) -> None:
    _write(tmp_path, {
        "package.json": '{"name": "@demo/repo", "private": true, "bin": {"own": "x.js"}}',
        "packages/a/package.json": '{"name": "@Demo/a", "bin": {"dm": "x.js"}}',
        "packages/b/package.json": '{"name": "@demo/b", "bin": "x.js"}',
        "node_modules/react/package.json": '{"name": "react"}',
        "go.mod": "// a comment\nmodule example.com/demo/v2 // ours\n\ngo 1.24\n",
        "sdk/go/go.mod": 'module "example.com/demo/sdk/go"\n',
        "Cargo.toml": '[workspace]\nmembers = ["core"]\n',
        "core/Cargo.toml": '[package]\nname = "demo_core"\n[[bin]]\nname = "dc"\n',
        "xtask/Cargo.toml": '[package]\nname = "xtask"\npublish = false\n',
        "pyproject.toml": '[project.scripts]\ndemo = "demo:main"\n'
                          '[project.gui-scripts]\ndemo-gui = "demo:gui"\n'
                          '[tool.poetry.scripts]\ndp = "demo:main"\n',
        "old/setup.py": 'setup(url="https://x.dev", '
                        'entry_points={"console_scripts": ["ds=demo.cli:main"]})\n',
        "cfg/setup.cfg": "[metadata]\nname = demo\n[options.entry_points]\nconsole_scripts =\n"
                         "    d.cfg = demo.cli:main\n",
        "lib/setup.py": "x = demo.cli:main\n",
    })
    assert published(tmp_path) == Published(
        {"@demo/a": ("dm",), "@demo/b": ("b",)},
        {"example.com/demo/v2": ".", "example.com/demo/sdk/go": "sdk/go"},
        {"demo-core": ("demo_core", "dc")},
        {"own", "dm", "b", "demo_core", "dc", "xtask", "demo", "demo-gui", "dp", "ds", "d.cfg"},
        maybe_more=True)


def test_files_that_are_not_what_they_should_be(tmp_path) -> None:
    _write(tmp_path, {
        "a/package.json": "[" * 100_000, "b/package.json": "[]", "c/package.json": '{"name": 1}',
        "a/Cargo.toml": "package = 1", "b/Cargo.toml": "x", "a/pyproject.toml": "project = 1\ntool = 1",
        "b/pyproject.toml": "[project]\nscripts = 1\n[tool]\npoetry = 1",
        "c/Cargo.toml": "bin = 1\\n[package]\\n",
        "a/go.mod": "", "d/go.mod/x": ""})
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / "package.json").symlink_to("/dev/zero")
    (tmp_path / "b" / "go.mod").write_bytes(b"\xff\xfe")
    assert published(tmp_path) == Published(maybe_more=True)
    assert read_settings(tmp_path / "none.toml") == {}


@pytest.mark.parametrize(("files", "nothing"), [
    ({"package.json": '{"name": "demo", "private": true}'}, True),
    ({"package.json": '{"scripts": {}}'}, True),  # npm publishes nothing without a name
    ({"package.json": '{"name": "demo"}'}, False),
    ({"package.json": '{"private": true}', "packages/a/package.json": '{"name": "@demo/a"}'}, False),
    ({"package.json": '{"private": true}', "go.mod": "module example.com/demo\n"}, False),
    ({"package.json": '{"private": true}', "Cargo.toml": '[package]\nname = "demo"\n'}, False),
    ({"package.json": '{"private": true}', "sdk/setup.py": ""}, False),
])
def test_a_repo_that_is_only_an_app_publishes_nothing(tmp_path, files, nothing) -> None:
    _write(tmp_path, files)
    assert published(tmp_path).nothing is nothing


def test_a_repo_with_huge_settings_takes_no_time(tmp_path, monkeypatch) -> None:
    go = "module example.com/{}\n"
    _write(tmp_path, {
        "Cargo.toml": f"a = [{'1,' * 200_000}]\n[package]\nname = 'x'\n", "a/go.mod": go.format("a"),
        "b/go.mod": go.format("b") + "/" * 200_000, "c/go.mod": go.format("c") + "/" * 200_000})
    assert read_settings(tmp_path / "Cargo.toml") == {}
    assert published(tmp_path) == Published({}, {f"example.com/{x}": x for x in "abc"})
    monkeypatch.setattr("unrot.published._MOST_BYTES", 300_000)
    assert [*published(tmp_path).go] == ["example.com/a", "example.com/b"]
    monkeypatch.setattr("unrot.published._MOST_FILES", 2)  # the first is Cargo.toml
    assert [*published(tmp_path).go] == ["example.com/a"]
