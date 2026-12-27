"""The packages that a repo publishes."""

from pathlib import Path

from unrot.published import Published, published, read_settings


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)


def test_the_packages_of_each_language(tmp_path) -> None:
    _write(tmp_path, {
        "package.json": '{"name": "@demo/repo", "private": true}',
        "packages/a/package.json": '{"name": "@Demo/a", "bin": {"dm": "x.js"}}',
        "packages/b/package.json": '{"name": "@demo/b", "bin": "x.js"}',
        "node_modules/react/package.json": '{"name": "react"}',
        "go.mod": "// a comment\nmodule example.com/demo/v2 // ours\n\ngo 1.24\n",
        "sdk/go/go.mod": 'module "example.com/demo/sdk/go"\n',
        "Cargo.toml": '[workspace]\nmembers = ["core"]\n',
        "core/Cargo.toml": '[package]\nname = "demo_core"\n[[bin]]\nname = "dc"\n',
        "xtask/Cargo.toml": '[package]\nname = "xtask"\npublish = false\n',
    })
    assert published(tmp_path) == Published(
        {"@demo/a": ("dm",), "@demo/b": ("b",)},
        {"example.com/demo/v2": ".", "example.com/demo/sdk/go": "sdk/go"},
        {"demo-core": ("demo_core", "dc")})


def test_files_that_are_not_what_they_should_be(tmp_path) -> None:
    _write(tmp_path, {
        "a/package.json": "[" * 100_000, "b/package.json": "[]", "c/package.json": '{"name": 1}',
        "a/Cargo.toml": "package = 1", "b/Cargo.toml": "x", "c/Cargo.toml": "bin = 1\\n[package]\\n",
        "a/go.mod": "", "d/go.mod/x": ""})
    (tmp_path / "e").mkdir()
    (tmp_path / "e" / "package.json").symlink_to("/dev/zero")
    (tmp_path / "b" / "go.mod").write_bytes(b"\xff\xfe")
    assert published(tmp_path) == Published()
    assert read_settings(tmp_path / "none.toml") == {}
