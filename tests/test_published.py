"""The packages that a repo publishes."""

from pathlib import Path

import pytest

from tests.timing import cpu_limit
from unrot.published import Published, _in_workspace, built_here, published, read_settings, with_neighbours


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


def test_the_extras_of_each_python_project(tmp_path) -> None:
    _write(tmp_path, {
        "pyproject.toml": "[project.optional-dependencies]\ncli = []\n[dependency-groups]\ngui = []\n",
        "a/pyproject.toml": "[tool.poetry.extras]\nGui_X = []\n",
        "a/b/setup.cfg": "[options.extras_require]\nweb =\n    x>=1\n[tool]\ny = 1\n",
        "c/setup.py": 'setup(extras_require={"dev": ["x"]})', "d/setup.py": 'setup(package_data={"x": []})',
        "e/pyproject.toml": "[project]\noptional-dependencies = 1\n", "f/x.txt": ""})
    (tmp_path / "sub").mkdir()  # git leaves it empty
    assert published(tmp_path).python == {
        ".": {"cli"}, "a": {"Gui_X"}, "a/b": {"web"}, "c": {"dev"}, "d": set(), "e": set(), "sub": set()}


def test_what_each_project_calls_its_scripts_and_extras(tmp_path) -> None:
    _write(tmp_path, {
        "package.json": '{"scripts": 1}', "web/package.json": '{"scripts": {"dev": "vite"}}',
        "web/pyproject.toml": "[project.optional-dependencies]\ncli = []\n[dependency-groups]\ngui = []\n",
        "api/pyproject.toml": "dependency-groups = 1\n", "old/setup.py": ""})
    assert published(tmp_path).has == {".": set(), "web": {"dev", "cli", "gui"}, "api": set()}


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


def test_what_the_neighbours_of_a_folder_publish(tmp_path) -> None:
    _write(tmp_path, {
        "package.json": '{"private": true, "workspaces": ["*", "!old"]}',
        "app/package.json": '{"name": "@demo/app", "bin": {"app": "x.js"}}',
        "old/package.json": '{"name": "old"}',
        "site/package.json": '{"name": "site", "private": true}',
        "demos/package.json": '{"name": "a-demo"}',
        "core/package.json": '{"name": "@demo/core", "bin": {"core": "x.js"}}',
        "go/go.mod": "module example.com/demo/go\n",
        "rs/Cargo.toml": '[package]\nname = "demo-rs"\n'})

    def around(folder: str) -> Published:
        return with_neighbours(published(tmp_path / folder), tmp_path / folder, tmp_path)
    ours = around("app")
    assert set(ours.node) == {"@demo/app", "@demo/core", "old", "a-demo"} and set(ours.programs) == {"app"}
    # `go get` and `cargo add` of a neighbour are for the folder's own go.mod or Cargo.toml.
    assert not ours.go and not ours.rust
    # So is `npm install`, for one that npm doesn't link, or that nobody installs.
    for folder in ("old", "site", "demos", "go", "rs"):
        assert around(folder) == published(tmp_path / folder)


def test_the_crates_beside_a_library(tmp_path) -> None:
    _write(tmp_path, {
        "Cargo.toml": '[package]\nname = "demo"\n[workspace]\nmembers = ["*"]\n', "src/lib.rs": "",
        "derive/Cargo.toml": '[package]\nname = "demo-derive"\n', "derive/src/lib.rs": "",
        "cli/Cargo.toml": '[package]\nname = "demo-cli"\n', "cli/src/main.rs": "",
        "own/Cargo.toml": '[package]\nname = "own"\npublish = false\n', "own/src/lib.rs": "",
        "examples/a/Cargo.toml": '[package]\nname = "a"\n', "examples/a/src/lib.rs": ""})

    def around(folder: str) -> set[str]:
        return {*with_neighbours(published(tmp_path / folder), tmp_path / folder, tmp_path).rust}
    assert around("derive") == {"demo", "demo-derive", "demo-cli", "a"}
    # There `cargo add demo` is for the folder's own program.
    assert around("cli") == {"demo-cli"} and not around("own") and around("examples/a") == {"a"}
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "demo"\n')  # no workspace: from crates.io
    assert around("derive") == {"demo-derive"}


@pytest.mark.parametrize(("workspaces", "inside"), [
    (["packages/*"], True), ({"packages": ["packages/*"]}, True), (["./packages/app/"], True), (["**"], True),
    (["packages/**"], True), (["**/app"], True), (["packages/**/app/**"], True),
    (["packages/*", "!**/app"], False),
    (["*"], False), (["packages"], False), (["packages/app/*"], False), (["packages/a"], False), ([1], False),
    ([], False), ("packages/*", False), (None, False), (["**/" * 5000 + "x"], False),
])
def test_which_folders_a_workspace_has(workspaces: object, inside: bool) -> None:
    assert _in_workspace(Path("packages/app"), {"workspaces": workspaces}) is inside


@pytest.mark.parametrize(("name", "text"), [
    ("demo", "#!/bin/sh\n"), ("bin/demo.sh", ""), ("src/demo.c", ""), ("cmd/demo/main.go", ""),
    ("demo.in", ""), ("Makefile", "BIN = $(BUILD)/demo\n"), ("Makefile", "demo: main.c\n\t$(CC) -o $@ $<\n"),
    ("Makefile", "CC ?= gcc\nTARGET := demo\n"), ("Makefile", "BIN=build/demo\r\n"),
    ("Makefile", "install: all\n\tinstall -Dm755 build/demo $(DESTDIR)$(PREFIX)/bin/demo\n"),
    ("Makefile", "install:\n\t@cp main.py $(BINDIR)/demo\n"),
    ("Makefile", "install:\n\tmkdir -p $(BINDIR) && install main.sh $(BINDIR)/demo; echo done\n"),
    ("Makefile", "all:\n\t$(CC) main.c -o demo\n"),
    ("Makefile", "all:\n\tgo build -o $(OUT)/demo ./cmd\n"), ("Makefile.am", "bin_PROGRAMS = demo\n"),
    ("src/CMakeLists.txt", "add_executable(demo main.cpp)\n"), ("meson.build", "executable('demo', 'x.c')\n"),
    ("install.sh", "sudo ln -sf \"$PWD/main.sh\" /usr/local/bin/demo\n")])
def test_a_program_that_the_repo_builds(tmp_path: Path, name: str, text: str) -> None:
    file = tmp_path / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    built = built_here(tmp_path)
    assert built("demo")
    assert not built("dem") and not built("demo2") and not built("de.o")


@pytest.mark.parametrize(("name", "text"), [
    ("demo.toml", ""), ("demo.md", "TARGET = demo"), ("demo/x.c", ""),
    ("vendor/demo.c", ""), (".github/demo", ""),
    ("internal/demo.go", ""), ("scripts/demo.sh", ""), ("src/demo.py", ""),
    ("Makefile", "install:\n\tcp x.conf /etc/demo/conf.d/\n"),
    ("Makefile", "TOOLS = demo\nPACKAGES = demo\n"), ("Makefile", "all: demo\n"),
    ("Makefile", "deps:\n\tcurl -L -o demo https://x.dev/demo\n"), ("Makefile", "demo: build\n\tdemo\n"),
    ("Makefile", "run:\n\tdemo serve\n"), ("Makefile", "# demo needs gcc\n"),
    ("Makefile", "install:\n\tcp demo.conf /etc/\n"), ("Makefile", "DEMO = other\nTARGET = demo-cli\n")])
def test_a_name_alone_makes_no_program_of_the_repos(tmp_path: Path, name: str, text: str) -> None:
    file = tmp_path / name
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text)
    assert not built_here(tmp_path)("demo")


def test_long_lines_in_a_makefile_take_no_time(tmp_path: Path) -> None:
    for i, part in enumerate((" ", "\t@-", " -o a", "cp ", ";cp ", "&&cp a\n", "TARGET=a/", "project(")):
        (tmp_path / str(i)).mkdir()
        line = part.rstrip("\n") * (290 // len(part)) + "\n"
        (tmp_path / str(i) / "Makefile").write_text(line * (120_000 // len(line)))
    with cpu_limit(2):
        assert not built_here(tmp_path)("demo")


def test_no_link_is_followed_to_what_a_repo_builds(tmp_path: Path) -> None:
    (tmp_path / "Makefile").symlink_to("/dev/zero")
    assert not built_here(tmp_path)("demo")
