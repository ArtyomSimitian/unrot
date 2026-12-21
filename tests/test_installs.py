"""Install alternatives and install commands in prose (docs/design.md, 3.2)."""

import json
import time

import pytest

from tests.test_checkout import _make_repo
from unrot.cli import EXIT_PASS, main
from unrot.installs import Install, _words, parse_install
from unrot.parser import inline_code, parse
from unrot.planner import Step, notes, prepare_all


def _steps(md: str) -> list[Step]:
    return prepare_all(parse(md), md)


def _scripts(md: str) -> list[str | None]:
    return [s.script for s in _steps(md)]


def _sh(*blocks: str) -> str:
    """Line n of the README is a block's content: 2, 6, 10, ... for one-liners."""
    return "\n".join(f"```sh\n{b}\n```\n" for b in blocks)


@pytest.mark.parametrize(("command", "tool", "packages"), [
    ("pip install Foo_Bar", "pip", {"foo-bar"}),
    ("sudo python3.12 -m pip install -U -i https://x.y/simple a 'b[Z,y]>=1'", "pip", {"a", "b[y,z]"}),
    ("pip install -r requirements.txt", "pip", {"-r requirements.txt"}),
    ("pip install -e .[dev]", "pip", {".[dev]"}),
    ("pip install git+https://github.com/google/yapf.git@main", "pip", {"yapf"}),
    ("pip install git+https://github.com/a/b#egg=c", "pip", {"c"}),
    ("uv add foo", "uv", {"foo"}),
    ("uv tool install foo@latest", "uv", {"foo"}),
    ("uvx --with x foo serve", "uv", {"foo"}),
    ("pipx run foo --help", "pipx", {"foo"}),
    ("conda install -n base conda-forge::foo", "conda", {"foo"}),
    ("mamba install -c conda-forge foo", "mamba", {"foo"}),
    ("brew install org/tap/foo", "brew", {"foo"}),
    ("npm i -g @scope/foo@2", "npm", {"@scope/foo"}),
    ("cargo install --git https://github.com/a/foo", "cargo", {"foo"}),
    ("go install github.com/a/b/cmd/foo@latest", "go", {"foo"}),
    ("docker run -d -p 80:80 --name y ghcr.io/org/foo:latest serve", "docker", {"foo"}),
    ("apt-get install -y foo", "apt", {"foo"}),
    ("sudo pacman -S foo", "pacman", {"foo"}),
])
def test_parse_install(command: str, tool: str, packages: set[str]) -> None:
    [words] = _words(command)
    found = parse_install(words)
    assert found is not None
    assert (found.tool, set(found.packages)) == (tool, packages)


@pytest.mark.parametrize("command", [
    "pip install", "pip install $PKG", "pip install <name>", "pip list", "npm run dev", "cd foo", "uv sync"])
def test_not_an_install_we_can_name(command: str) -> None:
    assert parse_install(tuple(command.split())) is None


def test_piped_script_names_what_its_url_names() -> None:
    [words] = _words("curl -LsSf https://astral.sh/uv/install.sh | sudo sh -s -- -y")
    found = parse_install(words)
    assert isinstance(found, Install) and found.tool == "script" and "uv" in found.packages


# -- alternatives ----------------------------------------------------------------


def test_second_installer_is_skipped() -> None:
    steps = _steps(_sh("pip install optuna", "conda install -c conda-forge optuna", "optuna --version"))
    assert [s.action for s in steps] == ["run", "skip", "run"]
    assert steps[1].skip_reason == "alternative to line 2"


def test_first_option_the_image_can_run_wins() -> None:
    steps = _steps(_sh("uv add fastapi-mcp", "brew install fastapi_mcp", "pip install fastapi-mcp"))
    assert [s.skip_reason for s in steps] == ["alternative to line 10", "other OS", None]


def test_no_option_can_run_so_the_first_stays() -> None:
    steps = _steps(_sh("conda install foo", "mamba install foo"))
    assert [s.skip_reason for s in steps] == [None, "alternative to line 2"]


def test_a_tool_the_readme_installs_counts() -> None:
    md = _sh("curl -LsSf https://astral.sh/uv/install.sh | sh", "uv tool install foo", "pip install foo")
    assert [s.skip_reason for s in _steps(md)] == [None, None, "alternative to line 6"]


def test_install_script_is_an_option_too() -> None:
    md = _sh("curl -fsSL https://raw.githubusercontent.com/org/foo/main/install.sh | bash",
             "snap install foo")
    assert _steps(md)[1].skip_reason == "alternative to line 2"


def test_other_os_and_docker_options() -> None:
    # Only brew and uv: neither can run, and uv at least is for this OS.
    assert [s.reason for s in _steps(_sh("brew install foo", "uv tool install foo"))] == [
        "other OS", "shell block (sh)"]
    # Docker as a second way isn't a step that can't be verified; as the only way it is.
    md = "## Install\n\n" + _sh("pip install foo", "docker run org/foo")
    assert [s.action for s in _steps(md)] == ["run", "skip"]
    assert [s.action for s in _steps("## Install\n\n" + _sh("docker run org/foo"))] == ["couldn't-verify"]


def test_a_forced_block_is_never_left_out() -> None:
    md = _sh("pip install foo") + "\n<!-- unrot: run -->\n" + _sh("conda install foo")
    assert [s.action for s in _steps(md)] == ["run", "run"]


def test_lines_inside_one_block() -> None:
    [step] = _steps(_sh("pip install foo\n# or\nuv add foo\nuv run foo\nfoo --help"))
    assert step.script == "pip install foo\n# or\nfoo --help\n"
    assert step.line_map == (2, 3, 6)
    assert step.left_out == ((4, "alternative to line 2"), (5, "alternative to line 2"))
    assert "line 4 left out (alternative to line 2)" in step.reason


def test_later_option_runs_where_the_block_needs_it() -> None:
    steps = _steps(_sh("brew install foo\nfoo backup", "pip install foo"))
    assert steps[0].script == "pip install foo\nfoo backup\n"
    assert steps[0].line_map == (7, 3)
    assert steps[0].left_out == ((2, "alternative to line 7, which runs here"),)
    assert steps[1].script == "pip install foo\n"


def test_output_of_a_command_left_out_goes_with_it() -> None:
    [step] = _steps("```console\n$ pip install foo\n$ foo\nhi\n$ uv add foo\n$ uv run foo\nbye\n```\n")
    assert step.script == "pip install foo\nfoo\n"
    assert step.expected == ((4, "hi"),)


def test_server_line_moves_with_the_script() -> None:
    [step] = _steps(_sh("pip install foo\nconda install foo\nuvicorn foo:app"))
    assert step.script == "pip install foo\nuvicorn foo:app\n"
    assert step.server_line == 1


CLONE = "git clone https://github.com/org/foo.git\ncd foo\n"


@pytest.mark.parametrize("source", [
    "pip install git+https://github.com/org/foo",
    "pip install -U -e 'git+https://github.com/org/foo#egg=foo&subdirectory=x'",
    CLONE + "pip install .",
    CLONE + "pip install -r requirements.txt\npip install -e .",
    CLONE + "python setup.py install",
    "conda create -n foo\nconda activate foo\n" + CLONE + "pip install -e .",
])
def test_the_package_from_source_is_an_alternative(source: str) -> None:
    assert _steps(_sh("pip install foo", source))[1].skip_reason == "alternative to line 2"
    steps = _steps(_sh(source, "pip install foo"))
    assert [s.action for s in steps] == ["run", "skip"]


def test_only_the_same_extras_are_an_alternative() -> None:
    steps = _steps(_sh("pip install 'foo[gpu]'", CLONE + "pip install -e '.[gpu]'",
                       CLONE + "pip install '.[dev]'"))
    assert [s.skip_reason for s in steps] == [None, "alternative to line 2", None]


def test_a_local_install_is_the_readmes_own_package() -> None:
    title = "# Foo: does things\n\n## Installation\n\n"
    steps = _steps(title + _sh("pip install foo", "python setup.py install", "pip install -e ."))
    assert [s.action for s in steps] == ["run", "skip", "skip"]
    # In its own block, the clone goes too; a package that isn't this project doesn't count.
    steps = _steps(title + _sh("pip install foo", "git clone https://github.com/org/foo", "pip install ."))
    assert [s.action for s in steps] == ["run", "skip", "skip"]
    steps = _steps(title + _sh("pip install torch", "pip install ."))
    assert [s.action for s in steps] == ["run", "run"]


@pytest.mark.parametrize("md", [
    "# T\n\n## Install\n\n" + _sh("pip install foo") + "\n## Contributing\n\n"
    + _sh(CLONE + "pip install -e ."),
    "# T\n\n## Install\n\n" + _sh("pip install foo") + "\n### Development setup\n\n"
    + _sh(CLONE + "pip install ."),
    _sh("pip install foo") + "\nTo contribute:\n\n" + _sh(CLONE + "pip install -e ."),
    _sh("pip install foo", CLONE + "pip install .", "cd foo/examples\npython a.py"),  # needs the clone
    _sh("pip install foo", CLONE + "pip install -e .\nmake test"),  # does more
])
def test_a_clone_with_another_purpose_still_runs(md: str) -> None:
    assert _steps(md)[1].action == "run"


@pytest.mark.parametrize("second", [
    "pip install foo", "conda install bar", "uv add 'foo[dev]'", "pip install foo-plugin"])
def test_not_alternatives(second: str) -> None:
    assert _steps(_sh("pip install foo", second))[1].skip_reason is None


def _reasons(md: str) -> list[str]:
    return [s.reason if s.action == "skip" else s.action for s in _steps(md)]


@pytest.mark.parametrize("docker", [
    "docker build -t anything .",
    "docker run -it -v $(pwd):/data ghcr.io/org/mytool:1.0 --help",  # my-tool, written without the dash
    "docker pull org/my_tool\ndocker run org/my_tool",
    "git clone https://github.com/a/my-tool\ncd my-tool\ndocker build -t x .\nalias x='docker run x'",
])
def test_docker_is_an_alternative_once_the_project_is_installed(docker: str) -> None:
    top, installed = "# My Tool\n\n## Install\n\n", _sh("pip install my-tool")
    assert _reasons(top + installed + _sh(docker))[1] == "alternative to line 6"
    # Nothing is installed yet, or it isn't about installing.
    assert _reasons(top + _sh(docker))[0] == "couldn't-verify"
    assert _reasons(top + installed + "\n## Usage\n\n" + _sh(docker))[1] == "couldn't-verify"


@pytest.mark.parametrize("docker", ["docker run -d postgres", "docker run my-tool && ./check.sh", "docker ps",
                                    "docker compose up"])
def test_docker_for_something_else_is_not_an_alternative(docker: str) -> None:
    md = "# My Tool\n\n## Install\n\n" + _sh("pip install my-tool", docker)
    assert _reasons(md)[1] == "couldn't-verify"


def test_from_source_over_several_blocks() -> None:
    md = ("# Foo\n\n## Install\n\n" + _sh("pip install foo") + "### From source\n\n#### Get it\n\n"
          + _sh("git clone https://github.com/a/foo") + "#### Install it\n\n"
          + _sh("pip install -r requirements.txt\npip install ."))
    assert _reasons(md) == ["run", "alternative to line 6", "alternative to line 6"]
    # A later step needs the clone.
    assert _reasons(md + "## Use\n\n" + _sh("cd foo\nls"))[1] == "run"


@pytest.mark.parametrize("again", [
    "sudo apt-get install python3 python3-pip\npip3 install foo",
    "python3 -m venv .venv\nsource .venv/bin/activate\npip install foo",
])
def test_the_same_install_in_a_new_environment(again: str) -> None:
    assert _reasons(_sh("pip install foo", again)) == ["run", "alternative to line 2"]
    assert _reasons(_sh(again, "pip install foo")) == ["run", "run"]
    assert _reasons(_sh("pip install foo", f"{again} bar")) == ["run", "run"]
    # The first way can't run, so this one is the one that does.
    first, second = _reasons(_sh("poetry add foo", again))
    assert first.startswith("alternative to line ") and second == "run"


def test_changing_an_install_that_was_left_out() -> None:
    md = _sh("pip install foo", "pipx install foo", "pipx inject foo bar", "pipx upgrade foo",
             "pipx install bar")
    assert _reasons(md) == ["run", *["alternative to line 2"] * 3, "run"]


def test_an_install_section_inside_another_one() -> None:
    md = "# T\n\n## Usage\n\n### Installation\n\n" + _sh("pip install foo", "uvx foo")
    assert _reasons(md) == ["run", "alternative to line 8"]
    assert _reasons(md.replace("Usage", "Contributing")) == ["run", "run"]


def test_only_within_one_part_of_the_readme() -> None:
    md = "# T\n\n## Install\n\n" + _sh("pip install foo") + "\n## Hacking\n\n" + _sh("conda install foo")
    assert _steps(md)[1].skip_reason is None
    md = md.replace("## Install", "## Quick start").replace("## Hacking", "## Installation")
    assert _steps(md)[1].skip_reason == "alternative to line 6"


def test_running_a_package_is_an_alternative_only_where_the_readme_installs() -> None:
    usage = "# T\n\n## Usage\n\n" + _sh("uvx foo serve", "pip install foo")
    assert _steps(usage)[0].skip_reason is None
    install = usage.replace("Usage", "Install")
    assert _steps(install)[0].skip_reason == "alternative to line 10"


# -- installs in prose -------------------------------------------------------------


def test_inline_code_lines_and_headings() -> None:
    md = "# T\n\nfirst `a`\nthen `b\nc` and ``d`` `e`\n\n- item\n  `f`\n\n<!-- `no` -->\n\n    `no`\n"
    assert [(c.text, c.line) for c in inline_code(md)] == [
        ("a", 3), ("b c", 4), ("d", 5), ("e", 5), ("f", 8)]
    assert inline_code(md)[0].headings == ("T",)


def test_prose_install_runs_before_the_next_block() -> None:
    md = "# Black\n\n_Black_ can be installed by running\n`pip install black`.\n\n" + _sh("black --version")
    steps = _steps(md)
    assert [(s.script, s.line_map, s.in_prose, s.block.index) for s in steps] == [
        ("pip install black\n", (4,), True, 1), ("black --version\n", (7,), False, 0)]
    assert steps[0].reason == "install command in prose"
    assert notes(steps) == [
        "not copy-pasteable: the install command on line 4 is in prose, not in a code block"]


def test_prose_install_without_code_blocks() -> None:
    assert _scripts("# Foo\n\nRun `pip install foo`.\n") == ["pip install foo\n"]


def test_the_projects_own_package_comes_first() -> None:
    md = "# Silero VAD\n\nNeeds soundfile: `pip install soundfile`.\n\nUse `pip install silero-vad`.\n"
    assert _scripts(md) == ["pip install silero-vad\n"]


@pytest.mark.parametrize("md", [
    "# Foo\n\nRun `pip install foo`.\n\n```sh\npip install foo\n```\n",
    "# Foo\n\nRun `pip install foo`.\n\n    $ make install\n",
    "# Foo\n\nRun `pip install foo[dev]` or `pip install -e .`.\n",
    "# Foo\n\n<!-- `pip install foo` -->\n",
    "# Foo\n\n## Windows\n\nInstall foo: `pip install foo`.\n",
    "# Foo\n\nInstall foo: `brew install foo`.\n",
    "# Foo\n\nIf it is slow, `pip install speedups`.\n",
    "# Foo\n\nRun `pip install <foo>`.\n",
])
def test_no_prose_install(md: str) -> None:
    assert not any(s.in_prose for s in _steps(md))


def test_plan_shows_it(tmp_path, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text("# Foo\n\nRun `pip install foo`.\n\n" + _sh("foo"))
    assert main(["plan", str(repo)]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "README.md:3  -     run     install command in prose" in out
    assert "Note: not copy-pasteable: the install command on line 3" in out
    assert main(["plan", str(repo), "--json"]) == EXIT_PASS
    plan = json.loads(capsys.readouterr().out)
    assert [(b["index"], b["start_line"], b["in_prose"]) for b in plan["blocks"]] == [
        (1, 3, True), (0, 6, False)]
    assert len(plan["notes"]) == 1


@pytest.mark.docker
@pytest.mark.network
def test_prose_install_runs_and_is_noted(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text(
        "# Six\n\nInstall it with `pip install six`.\n\n" + _sh("python -c 'import six'"))
    assert main(["run", str(repo), "--image", base_image, "--json"]) == EXIT_PASS
    result = json.loads(capsys.readouterr().out)
    assert [(b["start_line"], b["in_prose"], b["status"]) for b in result["blocks"]] == [
        (3, True, "pass"), (6, False, "pass")]
    assert "not copy-pasteable" in result["notes"][0]
    assert main(["run", str(repo), "--image", base_image]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "(install command in prose)" in out
    assert "README: pass\nNote: not copy-pasteable" in out


def test_hostile_readmes_take_linear_time() -> None:
    n = 5000
    started = time.monotonic()
    for md in (
        _sh("uv add x\n" * n + "pip install x"),
        _sh("".join(f"pipx install a{i}\npoetry add a{i}\n" for i in range(n))),
        _sh("pip install " + "a-" * 100_000),
        _sh(*[f"git clone https://github.com/a/b{i}\ncd b{i}\npip install ." for i in range(n // 5)]),
        "# T\n\n" + "`pip install foo` " * n,
        _sh("".join(f"pip install a{i}\n" for i in range(n)), *["docker run a1\ndocker build ."] * (n // 5)),
        _sh(*[f"git clone https://github.com/a/b{i}" for i in range(n // 5)]),
        _sh("docker run -v " + "$(" * 1900, "docker run " + "a-" * 1900),
        "# T\n\n" + "`a ``b " * n,
    ):
        _steps(md)
    assert time.monotonic() - started < 10
