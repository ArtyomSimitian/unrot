"""Install alternatives and install commands in prose (docs/design.md, 3.2)."""

import json
import pytest

from tests.test_checkout import _make_repo
from tests.timing import cpu_limit
from unrot.cli import EXIT_PASS, main
from unrot.installs import (Install, _words, block_for_contributors, example_for_users, for_a_project_of,
                           gets_go_program,
                            leaves_its_work,
                            for_contributors, installs_into_active, own_programs, parse_install)
from unrot.parser import inline_code, parse
from unrot.planner import Step, notes, prepare_all
from unrot.published import Published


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
    assert "lines 4-5 left out (alternative to line 2)" in step.reason


def test_later_option_runs_where_the_block_needs_it() -> None:
    steps = _steps(_sh("brew install foo\nfoo backup", "pip install foo"))
    assert steps[0].script == "pip install foo\nfoo backup\n"
    assert steps[0].line_map == (7, 3)
    assert steps[0].left_out == ((2, "alternative to line 7, which runs here"),)
    assert steps[1].script == "pip install foo\n"


@pytest.mark.parametrize(("between", "before", "moved"), [
    ("", "", True), ("", "sudo apt update", True), ("", "git clone https://x.dev/a\ncd a", True),
    ("curl https://x.dev/i.sh | sh", "", True),
    ("", "echo 'deb https://x.dev /' | sudo tee /etc/apt/sources.list.d/x.list\nsudo apt update", False),
    ("", "sudo add-apt-repository -y ppa:me/foo", False), ("", "sudo add-apt-repository -y universe", True),
    ("", "curl https://x.dev/repo | sudo -E bash -", False),
    ("", "wget https://x.dev/repo.deb\nsudo dpkg -i repo.deb", False),
    ("sudo add-apt-repository ppa:me/foo", "sudo apt update", False),
])
def test_an_apt_install_stays_below_what_adds_its_repository(between: str, before: str, moved: bool) -> None:
    last = f"{before}\nsudo apt install foo".strip()
    steps = _steps(_sh("brew install foo\nfoo backup", *filter(None, [between]), last))
    assert (steps[0].script == "sudo apt install foo\nfoo backup\n") is moved
    assert steps[-1].script == f"{last}\n"


@pytest.mark.parametrize(("above", "install", "runs"), [
    ("To install a specific version:", "pip install foo==VERSION", False),
    # It may not exist, or a later step may need it.
    ("To install a specific version:", "pip install foo==1.2", True),
    ("To use an older version of the models:", "pip install foo==1.2", True),
    ("Install a specific version:", "pip install 'foo[x]==1.2'", True),  # with an extra it is something else
    ("Or, if you need an older version of it, run", "pip install foo==x.y.z", False),
    ("It is on PyPI. You can also install a specific version:", "uv pip install foo==1.2", False),
    ("### Installing older versions", "pip install foo==old_version", False),
    ("To install a specific version:", "pip install foo", True), ("Then:", "pip install foo==1.2", True),
    ("To install a specific version:", "pip install foo==1.2\nfoo init", True),
    ("To install a specific version of bar:", "pip install bar==1.2", True),
    ("You need to install a specific version of foo:", "pip install foo==1.2", True),
    ("The examples need an older version:", "pip install foo==1.2", True),
    ("Install a specific version of foo for the examples:", "pip install foo==1.2", True),
    ("To install the exact version that we use:", "pip install foo==1.2", True),
])
def test_another_version_of_what_is_installed(above: str, install: str, runs: bool) -> None:
    md = "# T\n\n## Install\n\n" + _sh("pip install foo") + f"\n{above}\n\n" + _sh(install, "foo --go")
    assert _runs(md) == [True, runs, True]
    only = f"# T\n\n## Install\n\n{above}\n\n" + _sh(install)
    assert [st.skip_reason for st in _steps(only)] == [None]  # the only way
    assert _runs(only) == ["VERSION" not in install]  # which the reader fills in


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


def test_smithery_is_an_alternative() -> None:
    smithery = "npx -y @smithery/cli@latest install me/demo-mcp --client claude"
    pip = "pip install demo_mcp\n"
    assert _scripts("## Install\n\n" + _sh(f"{pip}\n# Or\n{smithery}")) == [f"{pip}\n# Or\n"]
    assert _scripts("## Install\n\n" + _sh(smithery, pip.strip())) == [None, pip]
    assert _scripts("## Install\n\n" + _sh(smithery)) == [f"{smithery}\n"]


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


def test_upgrading_an_install_that_was_left_out() -> None:
    md = "# T\n\n## Install\n\n" + _sh("pip install foo\nuv tool install foo") + "\n## Upgrading\n\n"
    upgrade = "uv tool upgrade foo\nX=1\nsystemctl --user restart foo\nfoo --version"
    assert _reasons(md + _sh(upgrade))[1] == "alternative to line 6"
    # Anything else in the block may matter to the reader who used pip, too.
    assert _reasons(md + _sh(upgrade + "\nfoo migrate"))[1] == "run"
    assert _reasons(md + _sh("uvx foo@latest --version"))[1] == "alternative to line 6"
    assert _reasons(md + _sh("uv cache clean foo"))[1] == "alternative to line 6"
    assert _reasons(md + _sh("npm update bar"))[1] == "run"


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


def test_a_system_package_is_not_the_python_library_of_that_name() -> None:
    # apt's graphviz is the program that pip's needs.
    md = "# T\n\n## Install\n\n" + _sh("sudo apt install graphviz", "brew install graphviz",
                                      "pip install graphviz", "conda install graphviz")
    assert _reasons(md) == ["run", "other OS", "run", "alternative to line 6"]
    script = "# T\n\n" + _sh("curl -fsSL https://ollama.com/install.sh | sh", "pip install ollama")
    assert _reasons(script) == ["run", "run"]
    # In the README of that package itself it is the same thing, and so is a second program.
    assert _reasons(md.replace("# T", "# Graphviz"))[2] == "alternative to line 6"
    assert _reasons(_sh("sudo apt install foo", "uv tool install foo"))[1] == "alternative to line 2"
    # Only pip's is what a new virtualenv repeats.
    again = _sh("sudo apt install foo", "python3 -m venv .venv\npip install foo")
    assert _reasons(again) == ["run", "run"]


def test_a_tool_that_only_another_os_installs_does_not_count() -> None:
    assert _reasons(_sh("brew install pipx\npipx install foo", "pip install foo")) == ["other OS", "run"]
    assert _reasons(_sh("brew install pipx", "pipx install foo", "pip install foo")) == [
        "other OS", "alternative to line 10", "run"]


def test_pip_and_uv_from_the_same_folder_are_alternatives() -> None:
    assert _reasons(_sh("pip install -e .", "uv pip install -e .")) == ["run", "alternative to line 2"]
    assert _reasons(_sh("uv pip install -e .", "pip install -e .")) == ["alternative to line 6", "run"]
    assert _reasons(_sh("pip install -e .", "python setup.py develop")) == ["run", "run"]  # one way


@pytest.mark.parametrize("docker", ["docker run -d -p 6379:6379 redis", "docker run -itd redis:7",
                                    "docker run --name r -p 6379:6379 redis",
                                    "docker pull redis\ndocker run -d redis"])
def test_a_service_in_docker_is_not_an_alternative_to_its_client(docker: str) -> None:
    top = "# T\n\n## Install\n\n"
    assert _reasons(top + _sh("pip install redis", docker)) == ["run", "couldn't-verify"]
    assert _reasons(top + _sh(docker, "pip install redis")) == ["couldn't-verify", "run"]
    own = top.replace("T", "Redis", 1)
    assert _reasons(own + _sh("pip install redis", docker))[1] == "alternative to line 6"


def test_the_option_that_is_kept_is_one_for_this_os() -> None:
    first, second = _steps(_sh("# Windows\nnpm install -g foo", "# Linux\npip install foo"))
    assert (first.reason, second.script) == ("other OS", "# Linux\npip install foo\n")
    # Not even if ours needs a tool that the image lacks.
    steps = _steps(_sh("# Windows\npip install foo", "# Linux\nsnap install foo"))
    assert [s.action for s in steps] == ["skip", "run"]


@pytest.mark.parametrize("use", ["source env/bin/activate\nfoo", "env/bin/foo --help", "cd ./env\nls"])
def test_an_environment_that_is_used_later_is_still_made(use: str) -> None:
    venv = "python3 -m venv env\nsource env/bin/activate\n"
    assert _reasons(_sh("pip install foo", venv + "pip install foo", use))[1] == "run"
    assert _reasons(_sh("pip install foo", venv + "pip install foo", "foo"))[1] == "alternative to line 2"
    source = _sh("pip install foo", CLONE + venv + "pip install .", use)
    assert _reasons(source)[1] == "run"


def test_what_the_left_out_option_wrote_is_still_there() -> None:
    [_, step, _] = _steps(_sh("pip install foo", "mkdir -p demo\ncd demo\necho 'x = 1' > a.py\nuv add foo",
                              "python a.py"))
    assert step.script == "mkdir -p demo\ncd demo\necho 'x = 1' > a.py\n"
    [_, step, _] = _steps(_sh("pip install foo", "mkdir data\nuv add foo", "ls data/"))
    assert step.script == "mkdir data\n"
    steps = _steps(_sh("pip install foo", "mkdir data\necho hi\nuv add foo", "foo"))
    assert steps[1].reason == "alternative to line 2"


def test_every_later_option_a_block_needs_runs_there() -> None:
    first, _ = _steps(_sh("pipx install foo\npipx install bar\nfoo\nbar", "pip install foo\npip install bar"))
    assert first.script == "pip install foo\npip install bar\nfoo\nbar\n"
    assert first.line_map == (9, 10, 4, 5)
    assert first.left_out == ((2, "alternative to line 9, which runs here"),
                              (3, "alternative to line 10, which runs here"))
    first, _ = _steps(_sh("uv add foo bar\nfoo", "pip install foo\npip install bar"))
    assert first.script == "pip install foo\npip install bar\nfoo\n"
    # One command for both runs once.
    first, _ = _steps(_sh("pipx install foo\npipx install bar\nfoo", "pip install foo bar"))
    assert first.script == "pip install foo bar\nfoo\n"


@pytest.mark.parametrize("use", ["foo hi", "python -c 'import foo'", "python -m foo", "sudo foo"])
def test_a_later_option_runs_before_the_block_that_uses_it(use: str) -> None:
    steps = _steps(_sh("pipx install foo", "uv add foo", use, "pip install foo"))
    assert [s.script for s in steps] == ["pip install foo\n", None, f"{use}\n", "pip install foo\n"]
    assert steps[0].line_map == (14,)
    assert steps[0].left_out == ((2, "alternative to line 14, which runs here"),)


@pytest.mark.parametrize("between", ["ls", "echo 'alias foo=\"uvx foo\"' >> ~/.bashrc", "uv run foo",
                                     "# macOS\nfoo"])
def test_a_later_option_stays_where_it_is_if_nothing_needs_it(between: str) -> None:
    steps = _steps(_sh("pipx install foo", between, "pip install foo"))
    assert steps[0].script is None and steps[0].reason.startswith("alternative to line 1")


def test_a_later_option_does_not_run_under_a_label_for_another_os() -> None:
    steps = _steps(_sh("# macOS\nbrew install foo", "foo", "pip install foo"))
    assert [s.reason for s in steps][0] == "other OS"


def test_the_line_named_instead_is_one_that_runs() -> None:
    # The last block doesn't only change the install left out: uv is there by then.
    steps = _steps(_sh("uv pip install 'git+https://github.com/a/foo'", "pip install uv",
                       "uv pip install foo"))
    assert [s.action for s in steps] == ["skip", "run", "run"]
    # Docker's block is left out in turn.
    md = "# T\n\n## Install\n\n" + _sh("pip install 'foo[x]'", "docker run org/foo", "conda install foo")
    assert _reasons(md)[1:] == ["alternative to line 6"] * 2


def test_from_the_same_folder_in_the_install_sections() -> None:
    install = "pip install -r requirements.txt"
    md = "# T\n\n## Install\n\n### A\n\n" + _sh(install) + "### B\n\n" + _sh(f"uv {install}")
    assert _reasons(md) == ["run", "alternative to line 8"]
    # Elsewhere it may be another folder.
    assert _reasons(md.replace("## Install", "## Examples")) == ["run", "run"]
    assert _reasons(md.replace("## Install", "## Development")) == ["run", "run"]


def test_uv_and_pip_sections_with_a_virtualenv() -> None:
    md = ("# T\n\n## Install\n\n### With uv\n\n"
          + _sh("uv venv\nsource .venv/bin/activate\nuv pip install -e .")
          + "\n### With pip\n\n" + _sh("python -m venv .venv\nsource .venv/bin/activate\npip install -e ."))
    assert _reasons(md) == ["alternative to line 18", "run"]


def test_a_virtualenv_that_is_not_made_is_not_entered() -> None:
    md = _sh("cp .env.example .env\nuv venv\nsource .venv/bin/activate\nuv pip install foo",
             "pip install foo")
    assert _steps(md)[0].script == "cp .env.example .env\npip install foo\n"


def test_an_installation_section_is_no_title() -> None:
    md = ("## Installation\n\n### Using uv\n\n" + _sh("uv add foo")
          + "### Using pip\n\n" + _sh("pip install foo"))
    assert _reasons(md) == ["alternative to line 11", "run"]


def test_a_system_package_that_cannot_run_is_an_alternative() -> None:
    assert _reasons(_sh("pip install foo", "sudo snap install foo")) == ["run", "alternative to line 2"]
    assert _reasons(_sh("sudo snap install foo", "pip install foo")) == ["alternative to line 6", "run"]


@pytest.mark.parametrize(("block", "script"), [
    ("npm install\n# or\nyarn install", "npm install\n# or\n"),
    ("yarn\n# or\nnpm ci", "# or\nnpm ci\n"),
    ("npm run dev\n# or\nyarn dev\n# or\npnpm dev\n# or\nbun run dev", "npm run dev\n# or\n# or\n# or\n"),
    ("cd app && npm install\ncd app && pnpm i", "cd app && npm install\ncd app && pnpm i\n"),
    ("npm install\nyarn build", "npm install\nyarn build\n"),
    ("npm install -g yarn\nyarn install\nnpm install", "npm install -g yarn\nyarn install\nnpm install\n"),
])
def test_the_same_npm_script_with_another_tool(block: str, script: str) -> None:
    [s] = _steps(_sh(block))
    assert s.script == script and s.background is ("dev" in block)


@pytest.mark.parametrize(("block", "left"), [
    ("pip install x\n\n# OR for you only\npip install --user x\nx a", [5]),
    ("pip install x\n# or\npip3 install x\n# or\npip install -U x", [4, 6]),
    ("pip install x\n# or with it\npip install 'x[a]'", []), ("pip install x\n# then\npip install -U x", []),
    ("pip install x\n# or from here\npip install -e .", []), ("pip install x  # or\npip install -U x", []),
    # Each of these can fail by itself.
    ("pip install x\n# or a fixed version\npip install x==9.9", []),
    ("pip install x\n# or\npip install -i https://x.org/simple x", []),
    ("npm install x\n# or globally\nnpm install -g x", [])])
def test_the_same_install_again_below_or(block: str, left: list[int]) -> None:
    [s] = _steps(_sh(block))
    assert s.left_out == tuple((line, "alternative to line 2") for line in left)


def test_the_same_npm_script_in_sections_of_their_own() -> None:
    md = "# T\n\n## Install\n\n### npm\n\n" + _sh("npm install") + "### yarn\n\n" + _sh("yarn install")
    assert _reasons(md) == ["run", "alternative to line 8"]
    assert _reasons(md.replace("## Install", "## Examples")) == ["run", "run"]


def test_docker_that_the_readme_installs_is_not_left_out() -> None:
    md = "# Foo\n\n" + _sh("sudo apt install docker", "pip install foo", "docker build .")
    assert _reasons(md) == ["run", "run", "couldn't-verify"]


def test_a_new_environment_for_more_than_the_install() -> None:
    again = "python3 -m venv .venv\npip install foo\n"
    assert _reasons(_sh("pip install foo", again + "make check")) == ["run", "run"]
    assert _reasons(_sh("pip install foo", again + "echo X=1 > .env")) == ["run", "run"]


def test_sudo_with_an_option() -> None:
    assert _reasons(_sh("sudo -H pip install foo", "conda install foo"))[1] == "alternative to line 2"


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
    "# Foo\n\nInstall `pip install foo[all]`: foo[all] foo[all] foo[all] foo[all].\n",
    "# Foo\n\nRun `pip install foo`.\n\n```sh\ndocker compose -f x.yml up\n```\n",
    "# Foo\n\nRun `pip install foo`.\n\n```sh\nuv sync\n```\n",
    # The project itself is for another OS.
    "# Foo\n\nA small menu bar app that shows things on macOS.\n\nRun `pip install foo`.\n",
])
def test_no_prose_install(md: str) -> None:
    assert not any(s.in_prose for s in _steps(md))


@pytest.mark.parametrize("md", [
    # The title isn't the package's name, and a block of code installs nothing of ours.
    "# My Tool\n\nRun `pip install demo`.\n\n```sh\ndemo run\n```\n",
    "# My Tool\n\n| with | run |\n| --- | --- |\n| pip | `pip install demo` |\n\n```sh\ndemo run\n```\n",
    "# Demo\n\nRun `pip install demo`.\n\n## Testing\n\n```sh\npip install -e '.[test]'\n```\n",
    "# My Tool\n\n## Installation\n> pip install demo\n\n## Use\n\n```sh\ndemo run\n```\n",
    # What `uvx` runs isn't there for the next command.
    "# Demo\n\n```sh\nuvx --from demo x init\n```\n\nOr `pip install demo`:\n\n```sh\nx run\n```\n",
])
def test_the_repos_own_package_in_prose(md: str) -> None:
    steps = prepare_all(parse(md), md, own={"demo"})
    assert [s.script for s in steps if s.in_prose] == ["pip install demo\n"]


@pytest.mark.parametrize("above", [
    "Not on PyPI yet. Once it is published:\n\n> pip install demo", "Do not run this:\n\n> pip install demo",
    "## Roadmap\n\n- pip install demo", "## Installation\n\n- pip install demo",
    "## Installation\n\nThe old way:\n\n> pip install demo", "## Installation\n\n> $ pip install demo",
    "## Installation\n\n> pip install demo\n\nThis doesn't work yet.",
    "## Installation on Windows\n\n> pip install demo",
    "## Roadmap\n\n### Installation\n\n> pip install demo",
    "## Installation\n\n> pip install demo\n\n## Other ways\n\nOr run pip install git+https://x.org/demo",
])
def test_a_quoted_install_that_a_reader_may_not_run(above: str) -> None:
    md = f"# Demo\n\n{above}\n\n## Use\n\n```sh\ndemo run\n```\n"
    assert [s.script for s in prepare_all(parse(md), md, own={"demo"})] == ["demo run\n"]


@pytest.mark.parametrize("says", [
    "Demo isn't on PyPI yet, so {} won't work: clone the repo.", "{} doesn\u2019t work yet.",
    "Do not run {}, which would be somebody else's project.", "Please don't use {}.", "{} (coming soon)",
    "Coming soon: {}.", "{} will be available once 1.0 is out.", "Get it with {} after publication.",
    "Once it's published, you can install it with {}.", "After the first release: {}", "Once it is: {}",
    "{} gives you another project.", "{} installs an unrelated package.", "~~{}~~", "{} no longer works.",
    "Clone it, *not* {}.", "{} (not published yet)", "{} will work once it is on PyPI.",
    "Once demo is released: {}", "Don't run {} yet.", "{} isn't available yet, so clone the repo.",
    "You can't use {} yet.", "Not published yet: {}",
])
def test_no_prose_install_if_its_own_sentence_says_not_to(says: str) -> None:
    md = f"# Demo\n\n{says.format('`pip install demo`')}\n\n{_sh('python demo.py')}"
    assert _scripts(md) == ["python demo.py\n"]
    # Said of something else, in a sentence of its own.
    assert _scripts(f"{md}\nInstall it with `pip install demo` instead.\n")[-1] == "pip install demo\n"


@pytest.mark.parametrize("says", [
    "We do not have a .exe but we have pip: {}", "Demo is not a framework. Install it with {}.",
    "If you don't have it yet: {}", "Conda isn't supported, use {}.", "{} doesn't work on Python 2.",
    "{} won't work without a compiler.", "{} won't work until you have Rust.", "{} doesn't work yet on ARM.",
    "Demo isn't on npm: {}", "The latest version isn't on PyPI yet: {} gets 1.2.",
    "{} is not enough: get a key.",
    "Don't forget to run {}.", "Why not try {}?", "Without it you do not get far: {}", "Not sure? {}",
    "Do not run {} with sudo.", "{} gets you demo; do so when a new version is released.",
    "After each release, run {}.", "After downloading the release, run {}.", "Until 2.0 is released: {}",
    "Once Python is installed, {}", "Use {}, not `pip install demos`.", "{} will work once you have Rust.",
    "Do not run {} as root. Run {} as yourself.",
    # Said in the sentence before, or of something else.
    "A Homebrew formula is coming soon. {} works today.", "Conda: coming soon. {}", "Homebrew is planned; {}",
    "Conda coming soon, {} works today.", "The conda package is not available yet, {}",
    "The conda package isn't published: {}", "~~`conda install demo`~~ {}", "{}, conda package coming soon",
    "{} (not available through conda)", "{} is not supported by conda.", "{}, coming soon to conda",
    "After the stable release, the API is frozen: {}", "When the package is published, CI tags it. {}",
    "{} installs a different package than `demos`.", "{} once conda is out",
    # It may not be the best way, but it works.
    "Instead of {} you can also clone the repo.", "Clone it instead of using {}.", "We do not recommend {}.",
    "With Docker you don't need to run {}.", "Do not just {}, read on.", "To avoid {}, use Docker.",
    "{} doesn't work? Open an issue.", "{} does not work with Python 3.15 yet.",
    "If you don't have Rust, {} won't work.",
])
def test_a_prose_install_that_only_looks_doubtful(says: str) -> None:
    md = f"# Demo\n\n{says.format(*['`pip install demo`'] * 2)}\n\n{_sh('python demo.py')}"
    assert _scripts(md) == ["pip install demo\n", "python demo.py\n"]


@pytest.mark.parametrize("says", [
    "Demo is not on PyPI, so install it from GitHub: `pip install git+https://github.com/x/demo`",
    "Demo isn't on PyPI yet, but on our own index: `pip install demo --extra-index-url https://x.dev/simple`",
    "It's not on PyPI yet, only on TestPyPI: `pip install -i https://test.pypi.org/simple/ demo`",
    "Demo isn't on PyPI: `uv tool install demo --from git+https://github.com/x/demo`",
    "Demo is not on crates.io yet: `cargo install --git https://github.com/x/demo`",
    "The plugin isn't on PyPI, `pip install demo` has it.",
    "What isn't on PyPI is bundled, so `pip install demo` just works."])
def test_what_is_not_on_an_index_may_come_from_elsewhere(says: str) -> None:
    assert len(_steps(f"# Demo\n\n{says}\n")) == 1


@pytest.mark.parametrize("says", [
    "{}do not run `pip install demo`", "`pip install demo`{} once it is out", "`pip install demo` won't {}",
    "{}` `` ```", "once it {}is `pip install demo`"])
def test_a_long_sentence_around_an_install_is_read_fast(says: str) -> None:
    for fill in ("not ", "once it ", "` ", "yet ", "*_"):
        with cpu_limit(5):
            _steps(f"# Demo\n\n{says.format(fill * 20_000)}\n")


@pytest.mark.parametrize("md", [
    "# My Tool\n\nRun `pip install demo`.\n\n```sh\npip install demo\n```\n",
    "# Demo\n\nOr `pip install demo`.\n\n```sh\nuvx demo run\n```\n",
    "# Demo\n\nOr `pip install demo`.\n\n## Installation\n\n```sh\npip install -e '.[test]'\n```\n",
])
def test_no_second_install_from_prose(md: str) -> None:
    assert not any(s.in_prose for s in prepare_all(parse(md), md, own={"demo"}))


@pytest.mark.parametrize("block", [
    "```python\nagent.run('pick it up now')\nkeep going up the hill\n```\n",
    "```js\n// Keep in sync, then install\nkeep(in, sync )\nkeep in sync always\n```\n"])
def test_words_in_code_are_not_an_install(block: str) -> None:
    assert _scripts(f"# Foo\n\nRun `pip install foo`.\n\n{block}")[0] == "pip install foo\n"


def test_which_prose_install() -> None:
    # A name the README uses often, and a tool the image has before one it lacks.
    assert _scripts("# Tool\n\nRun `pip install qqq`.\n\nqqq qqq qqq qqq\n") == ["pip install qqq\n"]
    assert _scripts("# Foo\n\nInstall foo by `conda install foo` or `pip install foo`.\n") == [
        "pip install foo\n"]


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
        "# T\n\n" + "\\`` a` b ` " * n,
        "# T\n\n" + "".join("`" * (i % 80 + 1) + "a " for i in range(3 * n)),
        _sh(*["uv sync", "pip install -e ."] * (n // 10)),
        _sh("pip install foo", *[f"git clone https://github.com/a/b{i}\ncd b{i} && uv pip install foo"
                                 for i in range(n // 2)]),
        _sh(*["cd a\nconda env create", "pip install -r requirements.txt"] * (n // 10)),
        _sh("git clone git@github.com:a/b\n" * n + "cd b", "git clone https://github.com/a/b\n" * n),
        "".join(f"### Option {i}\n\n" + _sh("conda create -n a", "conda run ls") for i in range(n // 5))
        + "### Option 0: venv\n\n" + _sh("python -m venv a"),
        "".join(f"- [a{i}](https://a.b) `pip install c{i}`\n" for i in range(n)),
        _sh("".join(f"conda install a{i}\npip install a{i}[x]\n" for i in range(n))),
    ):
        with cpu_limit(10, md[:80]):
            _steps(md)


def test_many_options_take_linear_time() -> None:
    n = 5000
    for md in (
        _sh("pip install foo", "curl https://x.org/foo/install.sh | sh\n" * n),
        "# T\n\n" + ("`pip install " + " ".join(f"a{i}" for i in range(500)) + "` ") * 60,
        _sh("".join(f"pipx install a{i}\n" for i in range(n)) + "x",
            "".join(f"pip install a{i}\n" for i in range(n))),
        _sh(*[f"mkdir a{i}\nconda install x\ncd b{i}" for i in range(n // 5)], "import " * n,
            "pip install x"),
    ):
        with cpu_limit(15, md[:80]):
            _steps(md)


def test_a_folder_that_is_only_entered_later_is_still_made() -> None:
    steps = _steps(_sh("mkdir app\nuv add foo", "cd app\nls", "pip install foo"))
    assert steps[0].script is not None and steps[0].script.startswith("mkdir app\n")


def test_a_later_install_over_several_lines_moves_whole() -> None:
    [first, *_] = _steps(_sh("uv add foo\nfoo go", "pip install \\\n  foo"))
    assert first.script == "pip install \\\n  foo\nfoo go\n"


@pytest.mark.parametrize("md", [
    _sh("cd server\nnpm install", "cd client\nyarn install\nyarn build"),
    "### API\n\n" + _sh("cd api\nnpm install\nnpm start")
    + "### Web\n\n" + _sh("cd web\npnpm install\npnpm start"),
    _sh("cd server\nnpm install", "cd ../web\nyarn install"),
    _sh("cd server\nnpm install\nnpm test\ncd ../web\nyarn install\nyarn test"),
    _sh("cd scripts\nnpm install\ncd ..\nyarn install"),
    _sh("yarn install") + "### Docs\n\n" + _sh("cd docs\nnpm install"),
    _sh("(cd docs && npm install)\nyarn install"),
    _sh("npm -v\nyarn -v"),
    _sh("cd api && npm ci && cd ..\ncd web && pnpm install && cd ..\ncd docs && yarn && cd .."),
    _sh("npm install", "cd client && yarn install && cd .."),
    _sh("cd frontend && yarn install\nnpm install"),
    _sh("pushd server\nnpm install\npopd\npushd client\nyarn install\npopd"),
    _sh("cd core && pip install -e . && cd ..\ncd plugin && uv pip install -e . && cd .."),
    _sh("cd core\npip install -r requirements.txt", "cd ../worker\nuv pip install -r requirements.txt"),
    "### Server\n\n" + _sh("cd server\nuv pip install -e .")
    + "### Client\n\n" + _sh("cd ../client\npip install -e ."),
    _sh("cd server\nuv pip install -e .\ncd ../client\npip install -e ."),
])
@pytest.mark.parametrize("title", ["# T", "# client", ""])
def test_another_folder_is_no_alternative(md: str, title: str) -> None:
    before = _sh("npm install -g yarn pnpm", "pip install uv")
    for s in _steps(f"{title}\n\n## Installation\n\n{before}{md}")[2:]:
        assert s.script == s.block.text.rstrip("\n") + "\n" and not s.left_out


@pytest.mark.parametrize(("first", "second"), [
    ("cd app\nnpm install", "cd app\nyarn install"),
    ("git clone https://github.com/a/demo\ncd demo\nnpm install",
     "git clone https://github.com/a/demo\ncd demo\nyarn install"),
    ("git clone https://github.com/a/demo\ncd demo\nnpm install", "yarn install"),
])
def test_the_same_folder_is_an_alternative(first: str, second: str) -> None:
    *_, s = _steps("## Installation\n\n### npm\n\n" + _sh(first) + "### yarn\n\n" + _sh(second))
    assert s.script is None or "yarn" not in s.script


def test_a_page_about_getting_started_has_sections_of_its_own() -> None:
    md = ("# Quickstart\n\n## Create a project\n\n" + _sh("mkdir demo && cd demo\nuv init\nuv add foo")
          + "## With pip\n\n" + _sh("pip install foo"))
    assert _reasons(md) == ["run", "run"]


def test_an_image_pulled_for_compose_is_a_service() -> None:
    md = "## Install\n\n" + _sh("docker pull redis\ndocker compose up -d", "pip install redis fastapi")
    assert _steps(md)[0].reason == "needs Docker at line 4"


@pytest.mark.parametrize("second", [
    "cd foo\npip install -e .", "cd foo && pip install -e .", "cd foo-cli\npip install .",
    "gh repo clone o/foo\ncd foo\npip install -e .", "cd path/to/foo\npip install -e .",
    "tar xzf foo-1.0.tar.gz\ncd foo-1.0\npip install .",
])
def test_the_repo_under_another_folder_name_is_an_alternative(second: str) -> None:
    md = "# Foo\n\n## Installation\n\n" + _sh("pip install foo") + "Or clone it:\n\n" + _sh(second)
    assert "pip install" not in (_steps(md)[1].script or "")


def test_a_cd_in_another_block_does_not_part_alternatives() -> None:
    md = "# Foo\n\n## Installation\n\n" + _sh("pip install -e .", "cd docs\nmake html", "uv pip install -e .")
    assert _reasons(md) == ["run", "run", "alternative to line 6"]


@pytest.mark.parametrize("folder", ["foo", "$REPO", "../foo"])
def test_requirements_in_the_repo_by_its_name(folder: str) -> None:
    md = "# Foo\n\n## Installation\n\n" + _sh("pip install -r requirements.txt",
                                                f"cd {folder}\nuv pip install -r requirements.txt")
    assert "uv pip" not in (_steps(md)[1].script or "")


@pytest.mark.parametrize("md", [
    # A second copy, which needs an install of its own.
    _sh("git clone https://github.com/o/foo.git\ncd foo\nnpm install",
        "git clone https://github.com/o/foo.git\ncd foo\nyarn install\nyarn build"),
    _sh("npm run bench\nyarn bench"),
    _sh("npm install", "rm -rf node_modules\nyarn install"),
])
def test_a_tool_that_the_readme_installs_runs_too(md: str) -> None:
    before = _sh("npm install -g yarn")
    assert all(not s.left_out for s in _steps(f"# Foo\n\n## Install\n\n{before}{md}"))


@pytest.mark.parametrize(("title", "blocks"), [
    ("Foo", ["git clone https://github.com/x/dino\ncd dino\npip install -r requirements.txt\ncd ..",
             "git clone https://github.com/o/foo\ncd foo\nuv pip install -r requirements.txt"]),
    ("Chat server and client", ["cd server\nuv pip install -r requirements.txt",
                                "cd client\npip install -r requirements.txt"]),
    ("Foo SDK", ["uv pip install -e .", "cd sdk\npip install -e ."]),
    ("Foo", ["cd api/python\nuv pip install -e .", "cd sdk/python\npip install -e ."]),
    ("Foo", ["cd server", "uv pip install -e .", "cd ../worker", "pip install -e ."]),
])
def test_installs_of_several_folders_all_run(title: str, blocks: list[str]) -> None:
    steps = _steps(f"# {title}\n\n## Installation\n\n" + _sh("pip install uv", *blocks))
    assert [s.script for s in steps[1:]] == [b + "\n" for b in blocks]


@pytest.mark.parametrize("folder", ["cd backend", "git clone https://github.com/o/foo.git\ncd foo/backend"])
def test_a_cd_in_a_block_of_its_own_holds_until_the_next(folder: str) -> None:
    install = "pip install -r requirements.txt"
    md = "# Foo\n\n## Installation\n\n" + _sh(folder, install, f"uv {install}")
    assert _steps(md)[2].script is None


@pytest.mark.parametrize("blocks", [
    ["git clone https://github.com/o/demo.git\ncd demo\npip install -r requirements.txt"],
    ["git clone https://github.com/o/demo.git\ncd demo", "pip install -r requirements.txt"],
])
def test_a_later_clone_of_something_else_does_not_hide_the_repo(blocks: list[str]) -> None:
    md = ("# Deep Audio Synthesis\n\n## Installation\n\n" + _sh(*blocks, "uv pip install -r requirements.txt")
          + "## Data\n\n" + _sh("git clone https://github.com/o/data.git"))
    assert _steps(md)[len(blocks)].script is None


R = "pip install -r requirements.txt"
ENV = "```ini\nKEY=1\n```\n\n"


@pytest.mark.parametrize("before", [
    _sh(R, "cd frontend", "npm install"),
    _sh(R, "cd docs", "make html"),
    _sh("cd backend", R) + ENV,
    _sh(f"cd backend\n{R}") + ENV,
    _sh("cd backend") + ENV + _sh(R),
    _sh(f"git clone https://github.com/o/demo\ncd demo\n{R}", "git clone https://github.com/o/data"),
])
def test_an_install_with_a_missing_tool_is_another_way_to_do_the_last(before: str) -> None:
    md = "# Deep Audio\n\n## Installation\n\n" + before + "Or:\n\n" + _sh(f"uv {R}")
    steps = _steps(md)
    assert steps[-1].script is None and "alternative" in steps[-1].reason
    assert R in "".join(s.script or "" for s in steps)
    # With the other sections about installing it is the same.
    steps = _steps(md + "## Development\n\n" + _sh('pip install -e ".[dev]"'))
    assert "uv" not in "".join(s.script or "" for s in steps)


def test_a_missing_tool_in_another_folder_is_still_an_install() -> None:
    md = "# T\n\n## Installation\n\n" + _sh(f"cd server\n{R}", "cd ../client", f"uv {R}")
    assert _steps(md)[2].script == f"uv {R}\n"


def test_an_install_in_a_subfolder_runs_when_its_tool_is_there() -> None:
    md = ("# T\n\n## Installation\n\n" + _sh(R, f"uv {R}") + "### Worker\n\n"
          + _sh(f"pip install uv\ncd worker\nuv {R}"))
    assert _steps(md)[2].script == f"pip install uv\ncd worker\nuv {R}\n"


def test_the_way_with_a_missing_tool_comes_first() -> None:
    md = "# T\n\n## Installation\n\n" + _sh("cd backend", f"uv {R}", R, f"cd ../frontend\n{R}")
    assert [s.script for s in _steps(md)] == ["cd backend\n", None, f"{R}\n", f"cd ../frontend\n{R}\n"]


def test_a_missing_tool_in_a_folder_of_the_repo_is_not_hidden() -> None:
    md = "# T\n\n## Installation\n\n" + _sh(R) + "### Backend\n\n" + _sh(f"cd Backend\nuv {R}")
    assert prepare_all(parse(md), md, {"Backend"}.__contains__)[1].script == f"cd Backend\nuv {R}\n"
    # Else it is what the reader called the clone.
    assert prepare_all(parse(md), md, set().__contains__)[1].script is None


@pytest.mark.parametrize("before", [
    "cd backend\npython -m venv venv\nsource venv/bin/activate",
    "git clone https://github.com/x/demo.git\ncd demo/backend",
    "git clone https://github.com/x/demo.git\ncd demo\ncd backend",
])
def test_the_folder_an_earlier_block_went_into(before: str) -> None:
    # pip runs in backend/, where the first block left the shell: uv is the other way to do it.
    md = ("# Deep Audio\n\n## Installation\n\n" + _sh(before) + _sh("pip install -r requirements.txt")
          + "Or with uv:\n\n" + _sh("cd backend\nuv pip install -r requirements.txt"))
    assert [s.script is None for s in prepare_all(parse(md), md, {"backend"}.__contains__)] == [
        False, False, True]


# -- the audit before week 4 -------------------------------------------------------

_CLONE = "git clone https://github.com/x/foo.git\ncd foo"
_LIST = "## Installation\n\n"


@pytest.mark.parametrize("pip", [
    "pip install -e .", "pip install -e '.[dev]'", "pip install -r requirements.txt"])
@pytest.mark.parametrize("tool", [
    "uv sync", "uv sync --all-extras", "poetry install", "poetry install --with dev", "pdm install",
    "pdm sync", "pipenv install", "pipenv install --dev", "pixi install", "rye sync",
    "conda env create -f environment.yml\nconda activate foo", "mamba env create",
])
def test_a_projects_own_tool_is_another_way(pip: str, tool: str) -> None:
    steps = _steps(_LIST + _sh(_CLONE, pip) + "Or:\n\n" + _sh(tool))
    assert [s.script for s in steps] == [_CLONE + "\n", pip + "\n", None]
    assert (steps[2].reason or "").startswith("alternative to line")


@pytest.mark.parametrize("tool", ["uv sync", "poetry install", "pdm install", "pipenv install"])
def test_the_tool_may_come_first(tool: str) -> None:
    pip = "pip install -r requirements.txt"
    assert _scripts(_LIST + _sh(_CLONE, tool) + "Or:\n\n" + _sh(pip)) == [_CLONE + "\n", None, pip + "\n"]
    # All that needs the tool goes with it.
    name = tool.split()[0]
    assert _scripts(_LIST + _sh(f"{tool}\n{name} run foo", f"{name} shell") + "Or:\n\n" + _sh(pip)) == (
        [None, None, pip + "\n"])


@pytest.mark.parametrize("tool", ["uv sync", "pdm install", "pipenv install", "pixi install", "rye sync"])
def test_only_one_of_two_ways_changes_the_shell(tool: str) -> None:
    name = tool.split()[0]
    venv = "python3 -m venv .venv\nsource .venv/bin/activate\n"
    for start in ("", venv, _CLONE + "\n"):
        pip = start + "pip install -e '.[dev]'"
        ours, theirs = f"### With {name}", f"### With pip\n\n{_sh(pip)}"
        assert _scripts(f"{_LIST}{ours} (recommended)\n\n{_sh(tool)}{theirs}") == [None, pip + "\n"]
        # A later `uv sync` would take pytest out of the .venv again.
        assert _scripts(f"{_LIST}{theirs}{ours}\n\n{_sh(tool)}") == [pip + "\n", None]
    pip = "cd api\npip install -r requirements.txt"
    md = f"{_LIST}With {name}:\n\n" + _sh("cd api\n" + tool) + "With pip:\n\n" + _sh(pip)
    assert [s.script for s in prepare_all(parse(md), md, {"api"}.__contains__)] == [None, pip + "\n"]


def test_a_tool_that_is_installed_runs() -> None:
    pip = "Or with pip:\n\n" + _sh("pip install -r requirements.txt")
    for how in ("pip install poetry", "sudo apt install python3-poetry", "asdf plugin add poetry",
                "mise use poetry"):
        assert None not in _scripts(_LIST + _sh(how, "poetry install") + pip), how
    assert None not in _scripts(_LIST + _sh("pip install uv && uv sync") + pip)
    assert None not in _scripts(_LIST + _sh("bash Miniconda3-latest.sh -b", "conda env create") + pip)
    # Nor is it left out if a later block needs what it makes.
    md = _LIST + _sh("uv sync") + pip + "## Use\n\n" + _sh("source .venv/bin/activate")
    assert _scripts(md)[0] == "uv sync\n"
    assert _scripts(_LIST + _sh("uv sync", "source .venv/bin/activate") + pip)[:2] == [None, None]


def test_a_step_of_its_own_is_no_other_way() -> None:
    uv, pip = "uv sync", "pip install -r requirements.txt"
    conda = "conda env create -f environment.yml"

    def kept(md: str) -> bool:
        return None not in _scripts(_LIST + md)
    assert kept(_sh(uv) + "Then the tools:\n\n" + _sh(pip)) and kept(_sh(pip, uv))
    assert kept(_sh("cd docs\n" + pip) + "Then:\n\n" + _sh(uv))
    assert kept(_sh(uv) + "Otherwise you may see errors, so run:\n\n" + _sh(pip))
    assert kept(_sh(uv) + "Or-tools is needed too:\n\n" + _sh(pip))
    assert kept(_sh(uv) + "Or, if you have a GPU, also run:\n\n" + _sh(pip))
    assert kept("### 1. Create the conda environment\n\n" + _sh(conda) + "### 2. Use pip\n\n" + _sh(pip))
    assert kept(_sh(pip) + "Or for the baselines:\n\n" + _sh("conda env create -f baselines/environment.yml"))
    assert kept(_sh("pip install foo", "git clone https://github.com/x/foo\ncd foo/examples/chat\nuv sync"))
    assert kept(_sh("pip install foo", "git clone https://github.com/y/tts\ncd tts\nuv sync"))
    # Labels and headings say so, too, and so do comments.
    assert _scripts(_LIST + "With uv:\n\n" + _sh(uv) + "With pip:\n\n" + _sh(pip)) == [None, pip + "\n"]
    assert _scripts(_LIST + "### uv\n\n" + _sh(uv) + "### pip\n\n" + _sh(pip)) == [None, pip + "\n"]
    assert _scripts(_LIST + _sh(uv) + "#### pip\n\n" + _sh(pip)) == [None, pip + "\n"]
    assert _scripts(_LIST + _sh(pip) + "### Using `uv`\n\n" + _sh(uv)) == [pip + "\n", None]
    assert kept(_sh(conda) + "#### pip\n\n" + _sh(pip)) and kept(_sh(pip) + "### uv workspaces\n\n" + _sh(uv))
    assert _scripts(_LIST + _sh(f"{pip}\n# or with uv\n{uv}")) == [pip + "\n# or with uv\n"]


def test_an_install_after_leaving_a_folder_is_for_the_root() -> None:
    md = _LIST + _sh("cd api\nuv pip install -e .\ncd ..", "pip install -e .")
    assert [s.script for s in prepare_all(parse(md), md, {"api"}.__contains__)] == [
        "cd api\nuv pip install -e .\ncd ..\n", "pip install -e .\n"]


def test_the_only_way_runs_and_fails_for_real() -> None:
    assert _scripts(_LIST + _sh("uv sync", "uv run foo")) == ["uv sync\n", "uv run foo\n"]
    # A contributor's step is not one of the ways to install.
    md = _LIST + _sh("pip install -e .") + "## Development\n\n" + _sh("uv sync")
    assert _scripts(md) == ["pip install -e .\n", "uv sync\n"]
    # Nor is one for another package or project.
    for other in ("pipenv install requests", "uv sync --directory docs", "poetry install -C docs"):
        assert _scripts(_LIST + _sh("pip install -e .", other))[1] == other + "\n"


def test_conda_is_as_often_the_step_before_pip() -> None:
    conda, pip = "conda env create -f environment.yml\nconda activate foo", "pip install -e ."
    assert _scripts(_LIST + _sh(conda, pip)) == [conda + "\n", pip + "\n"]
    assert _scripts(_LIST + _sh(conda + "\n" + pip)) == [conda + "\n" + pip + "\n"]
    other = [None, pip + "\n"]
    assert _scripts(_LIST + _sh(conda) + "Or with pip:\n\n" + _sh(pip)) == other
    assert _scripts(_LIST + "### Conda\n\n" + _sh(conda) + "### Using pip\n\n" + _sh(pip)) == other
    # A whole way of its own, next to the package.
    md = _LIST + _sh("pip install foo", f"{_CLONE}\n{conda}\n{pip}")
    assert _scripts(md) == ["pip install foo\n", None]


def test_from_source_with_the_projects_tool() -> None:
    md = _LIST + _sh("pip install foo", f"{_CLONE}\nuv sync\nuv run foo")
    assert _scripts(md) == ["pip install foo\n", None]
    # The clone stays if the other ways need it.
    assert _scripts(_LIST + _sh(f"{_CLONE}\nuv sync") + "Or:\n\n" + _sh("pip install -e .")) == [
        _CLONE + "\npip install -e .\n", "pip install -e .\n"]


def test_each_folder_is_a_project_of_its_own() -> None:
    def scripts(md: str) -> list[str | None]:
        return [s.script for s in prepare_all(parse(md), md, {"web", "api"}.__contains__)]
    assert scripts(_LIST + _sh("cd api\npip install -e .", "cd ../web\nuv sync")) == [
        "cd api\npip install -e .\n", "cd ../web\nuv sync\n"]
    # The `cd` stays if the way that runs is in a later block.
    assert scripts(_LIST + _sh("cd api\nuv sync") + "or\n\n" + _sh("pip install -e .")) == [
        "cd api\npip install -e .\n", "pip install -e .\n"]
    md = _LIST + _sh("cd api\nuv sync") + "or\n\n" + _sh("cd api\npip install -e .")
    assert scripts(md) == [None, "cd api\npip install -e .\n"]
    # A bare `cd` goes back.
    assert scripts(_LIST + _sh("cd api\npip install -e .\ncd\npip install -e .", "uv pip install -e .")) == [
        "cd api\npip install -e .\ncd\npip install -e .\n", None]


def test_a_tool_installed_later_was_not_there_before() -> None:
    md = _LIST + _sh("npm install") + "or\n\n" + _sh("yarn install")
    later = "## Contributing\n\n" + _sh("npm install -g yarn", "yarn test")
    assert _scripts(md + later) == ["npm install\n", None, "npm install -g yarn\n", "yarn test\n"]
    md = "# Foo\n\n" + _LIST + _sh("pip install foo", "docker build .")
    assert _scripts(md + "## Hosting\n\n" + _sh("sudo apt install docker"))[1] is None


def test_a_name_with_its_url() -> None:
    for word in ("foo@git+https://github.com/o/bar.git", "foo[x]@https://e.org/a.zip", "foo @ git+https://h/o/bar"):
        install = parse_install(("pip", "install", word))
        assert install is not None and {p.split("[")[0] for p in install.packages} == {"foo"}, word
    install = parse_install(("pip", "install", "git+ssh://git@github.com/o/bar.git"))
    assert install is not None and install.packages == {"bar"}


@pytest.mark.parametrize(("block", "runs"), [
    ("```\nfoo/\n├── setup.py\n└── install\n```\n", True),
    ("```\nfoo/\n  setup.py\n```\n", True),
    ("```yaml\n- run: pip install foo\n```\n", True),
    ("```dockerfile\nRUN pip install foo\n```\n", True),
    ("```python\nx = 'install'  # pip install foo\n```\n", True),
    ("### macOS\n\n```sh\nbrew install foo\n```\n", True),
    ("```python\n!pip install foo\n```\n", False),
    ("```python\npip install foo\n```\n", True),  # runs itself
    ("```\n$ make install\n```\n", False),
    ("```sh\npython setup.py install\n```\n", False),
])
def test_what_shows_how_to_install(block: str, runs: bool) -> None:
    md = "# Foo\n\nInstall Foo with `pip install foo`.\n\n" + block + "\n## Usage\n\n" + _sh("foo --help")
    assert ("pip install foo\n" in _scripts(md)) is runs


@pytest.mark.parametrize(("heading", "runs"), [
    ("Installation (macOS and Linux)", True), ("WSL", True), ("Windows (WSL)", True), ("Install", True),
    ("macOS", False), ("Install on Windows", False), ("Arch Linux", False), ("Fedora", False),
])
def test_prose_under_a_heading_for_an_os(heading: str, runs: bool) -> None:
    md = f"# Foo\n\n## {heading}\n\nInstall Foo with `pip install foo`.\n\n## Usage\n\n" + _sh("foo --help")
    assert ("pip install foo\n" in _scripts(md)) is runs


def test_the_title_is_the_first_heading() -> None:
    md = ("Needs `python`.\n\n# Foo\n\nThe helper bar-kit, `pip install bar-kit`: " + "bar-kit " * 9
          + "\n\n`pip install foo`\n\n" + _sh("foo --help"))
    assert _scripts(md)[0] == "pip install foo\n"


@pytest.mark.parametrize("project", ["cd foo\nuv sync", "cd foo && uv sync"])
def test_the_way_into_the_clone_stays(project: str) -> None:
    clone, pip = "git clone https://github.com/x/foo.git", "pip install -r requirements.txt"

    def run(md: str) -> list[str]:
        """The folder each `pip install` runs in, after the clone."""
        at, seen = "~", []
        for line in "".join(s or "" for s in _scripts(_LIST + md)).splitlines():
            at = "~" if line == clone else line[3:] if line.startswith("cd ") else at
            seen += [at] if line == pip else []
        return seen
    for md in (_sh(clone, project) + "Or with pip:\n\n" + _sh(pip),
               _sh(f"{clone}\n{project}") + "Or with pip:\n\n" + _sh(pip),
               _sh(clone, project) + "Or with pip:\n\n" + _sh(f"cd foo\n{pip}"),
               "### uv\n\n" + _sh(f"{clone}\n{project}") + "### pip\n\n" + _sh(f"{clone}\ncd foo\n{pip}")):
        found = run(md)
        assert found and set(found) == {"foo"}, _scripts(_LIST + md)


@pytest.mark.parametrize("clone", [
    "git clone https://github.com/x/foo.git && cd foo && pip install .",
    "git clone https://github.com/x/foo.git && cd foo\npip install .",
    "git clone https://github.com/x/foo.git\ncd foo && uv sync",
])
def test_a_clone_that_is_left_out_takes_its_cd_with_it(clone: str) -> None:
    named = "pip install foo\n"
    assert _scripts(_LIST + _sh("pip install foo", clone)) == [named, None]
    if "uv sync" in clone:
        assert _scripts(_LIST + _sh(clone, "pip install foo")) == [None, named]


def test_the_clone_stays_for_a_requirements_file() -> None:
    clone, pip = f"{_CLONE}\n", "pip install -r requirements.txt"
    for tool in ("uv sync", "uv pip install -e ."):
        assert _scripts(_LIST + _sh("pip install foo", _CLONE, tool) + "or\n\n" + _sh(pip))[1] == clone
    again = "git clone https://github.com/x/foo.git\ncd foo && " + pip
    md = _LIST + _sh(f"{_CLONE}\nuv sync") + "or\n\n" + _sh(again)
    assert _scripts(md) == [None, f"{again}\n"]
    apart = _sh("pip install foo", "git clone https://github.com/x/foo.git", "cd foo\nuv sync")
    assert _scripts(_LIST + apart + "or\n\n" + _sh(pip))[2] == "cd foo\n"


# -- ways to make a virtual environment ------------------------------------------

_VENV = "python -m venv .venv\nsource .venv/bin/activate"
_UV_VENV = "uv venv --python=3.12 .venv\nsource .venv/bin/activate\n# NOTE: use 'uv pip install' in it"
_CONDA = "conda create -n demo python=3.12\nconda activate demo"


def test_one_of_several_ways_to_make_an_environment() -> None:
    # markitdown
    first, uv, conda, install = _steps(_sh(_VENV, _UV_VENV, _CONDA, "pip install demo"))
    assert first.script and install.script and not uv.script and not conda.script
    assert uv.skip_reason == conda.skip_reason == "alternative to line 2"
    # The one that can run, wherever it is; and the first if none can.
    assert [bool(s) for s in _scripts(_sh(_CONDA, _VENV))] == [False, True]
    assert [bool(s) for s in _scripts(_sh(_CONDA, _UV_VENV))] == [True, False]
    assert [bool(s) for s in _scripts(_sh("pip install uv", _CONDA, _UV_VENV))] == [True, False, True]


@pytest.mark.parametrize("blocks", [
    (_VENV, "python -m venv other"),  # two environments
    (_VENV, "pip install demo", _CONDA),  # not one after the other
    (_VENV, "conda create -n demo python=3.12 numpy"),  # it installs something
    (_VENV, "conda create -n demo python=3.12\npip install demo"),
    ("python -m venv a", "uv venv b", "ls b/bin"),  # a later block needs it
])
def test_environments_that_are_not_alternatives(blocks: tuple[str, ...]) -> None:
    assert all(_scripts(_sh(*blocks)))


def test_environments_in_two_sections() -> None:
    assert all(_scripts(f"# A\n\n## Use\n\n{_sh(_VENV)}\n## Develop\n\n{_sh(_UV_VENV)}"))


# -- which of two ways ------------------------------------------------------------

_INSTALL = "# Foo\n\n## Installation\n\n"  # its first block is on line 6


def _runs(md: str) -> list[bool]:
    return [s is not None for s in _scripts(md)]


def test_a_dependency_from_git_is_not_the_readmes_own_package() -> None:
    git, own = "pip install git+https://github.com/x/{}", "pip install -e ."
    assert _runs(_INSTALL + _sh(git.format("bar"), own)) == [True, True]
    assert _runs(_INSTALL + _sh("pip install bar", git.format("bar"), own)) == [True, False, True]
    assert _runs(_INSTALL + _sh(git.format("foo"), own)) == [True, False]


def test_pipenv_is_an_installer() -> None:
    block = "pip install foo\n# or\npipenv install foo\npipenv run foo"
    assert _scripts(_sh(block)) == ["pip install foo\n# or\n"]
    file = "install -r requirements.txt"
    assert _runs(_sh(f"pip {file}", f"pipenv {file}")) == [True, False]
    # With pipenv, `pipenv run` needs it.
    assert all(_runs(_sh("pip install pipenv foo", "pipenv install foo", "pipenv run foo")))


@pytest.mark.parametrize(("url", "other_way"), [
    ("https://foo.org/wizard/setup.sh", False),
    ("https://foo.org/install.sh", True),
    ("https://foo.org/get-cli", True),
    ("https://get.foo.io", True),
    ("https://foo.org/v1.2/linux/foo-install.sh", True),
    ("https://raw.githubusercontent.com/org/foo/main/install.sh", True),
])
def test_what_an_install_script_installs(url: str, other_way: bool) -> None:
    assert _runs(_INSTALL + _sh(f"curl -fsSL {url} | sh", "pip install foo")) == [True, not other_way]


@pytest.mark.parametrize(("script", "active"), [
    ("conda install x", True), ("pip install y && mamba install -c conda-forge x", True),
    ("conda create -n a\nconda install x", True), ("conda install -n base x", False),
    ("conda install --name=a x", False), ("conda activate a\nconda install x", False),
    ("source activate a\nconda install x", False), ("source .venv/bin/activate\nconda install x", False),
    ("conda update conda", False), ("micromamba install x", False), ("echo conda install x", False)])
def test_what_conda_installs_into_the_active_environment(script: str, active: bool) -> None:
    assert installs_into_active(script) is active


def test_conda_has_no_extras() -> None:
    pip = "pip install foo[torch]"
    assert _runs(_sh(pip, "conda install -c conda-forge foo")) == [True, False]
    assert _runs(_sh("conda install foo bar", pip)) == [True, True]
    assert _runs(_sh(pip, "pip install conda", "conda install foo")) == [True, True, True]


def test_the_folder_of_a_project_that_is_not_made() -> None:
    assert _runs(_sh("uv init app && cd app\nuv add foo", "pip install foo")) == [False, True]
    # This one is there already, for the next command.
    first = _scripts(_sh("uv sync && cd web\nuv add foo\nnpm install", "pip install foo"))[0]
    assert first is not None and "cd web" in first


def test_using_a_tool_does_not_install_it() -> None:
    uv = "uv run ./a.py\nuv sync"
    pip = "\n### With pip\n\n" + _sh("pip install -r requirements.txt")
    assert _runs(f"{_INSTALL}### With uv\n\n{_sh(uv)}{pip}") == [False, True]
    assert _runs(f"{_INSTALL}### With uv\n\n{_sh('mise use uv', uv)}{pip}") == [True, True, True]


def test_get_started_is_about_installing() -> None:
    title = "## Get Started\n\n### Downloads\n\n"
    assert _runs(title + _sh("uvx foo", "pip install foo")) == [False, True]


def test_an_entry_in_a_list_of_projects_is_no_install() -> None:
    entry = "- [Bar](https://bar.io) - charts for bar (`pip install bar`)\n"
    others = "".join(f"- [P{i}](https://p{i}.io) - a tool\n" for i in range(30))
    assert _steps(f"# Awesome charts\n\n{others}{entry}") == []
    # The project's own link, where the title is a logo.
    assert _scripts(f"![logo](a.png)\n\n{entry}") == ["pip install bar\n"]


def test_a_javascript_and_a_python_library() -> None:
    assert _runs(_INSTALL + _sh("npm install bar", "pip install bar")) == [True, True]
    assert _runs(_INSTALL + _sh("npm install -g bar", "pip install bar")) == [True, False]
    assert _runs(_INSTALL + _sh("npm install bar", "pip install bar", "uv add bar")) == [True, True, False]
    # A tool that isn't there gives way, also to the other language's.
    for first, other in ("pip install bar", "pnpm add bar"), ("npm install bar", "uv add bar"), (
            "npm install bar", "poetry add bar"):
        assert _runs(_INSTALL + _sh(first, other)) == [True, False]
        assert _runs(_INSTALL + _sh(other, first)) == [False, True]
    ways = _sh("yarn add bar", "pip install bar", "npm install bar", "uv add bar")
    assert _reasons(_INSTALL + ways) == ["alternative to line 14", "run", "run", "alternative to line 10"]


@pytest.mark.parametrize("ways", [
    ("pnpm add -g bar", "pip install bar"), ("yarn global add bar", "pip install bar"),
    ("bun add -g bar", "pip install bar"), ("uvx bar", "pnpm add bar", "pip install bar"),
    ("brew install bar", "yarn add bar", "pip install bar"),
])
def test_one_program_by_a_javascript_and_a_python_tool(ways: tuple[str, ...]) -> None:
    assert _runs(_INSTALL + _sh(*ways)) == [False] * (len(ways) - 1) + [True]


_UV = "curl -LsSf https://astral.sh/uv/install.sh | sh\n"


@pytest.mark.parametrize("way", ["sudo apt install foo", "pip install pipx\npipx install foo",
                                 f"{_UV}uv tool install foo"])
def test_a_program_does_not_bring_the_python_module(way: str) -> None:
    for use in "python -m foo", "python -c 'import foo'":
        assert _runs(_INSTALL + _sh(way, "pip install foo", use)) == [True, True, True]
        assert _scripts(_INSTALL + _sh(f"{way}\npip install foo", use))[0] == f"{way}\npip install foo\n"
        # Needed only above it, where it isn't there yet.
        assert _runs(_INSTALL + _sh(way, use, "pip install foo", "foo")) == [True, True, False, True]
    assert _runs(_INSTALL + _sh(way, "pip install foo", "foo\npython -m bar")) == [True, False, True]


@pytest.mark.parametrize(("command", "packages"), [
    ("uv add --group dev foo", {"foo"}), ("uv add --optional gui foo", {"foo"}),
    ("uv add --package web foo", {"foo"}), ("uv tool install --python-platform linux foo", {"foo"}),
    ("uv pip install --python-version 3.12 foo", {"foo"}), ("pdm add -dG test foo", {"foo"}),
    ("pip install --upgrade-strategy eager -C a=b foo", {"foo"}), ("pip --python x install foo", {"foo"}),
    # Another thing than foo alone.
    ("uv add foo --extra b --extra a", {"foo[a,b]"}), ("uv add 'foo[c]' --extra a", {"foo[a,c]"}),
    ("pip install -e . --group dev", {".", "-r dev"}), ("pip install --group dev", {"-r dev"}),
    ("uv pip install -r pyproject.toml --extra dev", {"-r pyproject.toml", "-r dev"}),
    # No value: `uv add --no-binary`, `poetry add --optional`.
    ("uv add --no-binary foo", {"foo"}), ("poetry add --optional foo", {"foo"}),
])
def test_an_options_value_is_no_package(command: str, packages: set[str]) -> None:
    [words] = _words(command)
    found = parse_install(words)
    assert found is not None and set(found.packages) == packages


def test_an_install_into_a_group_is_another_way() -> None:
    for way in "uv add --group dev foo", "pdm add -dG test foo", "poetry add --group dev foo":
        assert _reasons(_INSTALL + _sh("pip install foo", way)) == ["run", "alternative to line 6"]
    assert _runs(_INSTALL + _sh("pip install foo", "uv add foo --extra gui")) == [True, True]
    assert _runs(_INSTALL + _sh("pip install foo", "pip install -e . --group dev")) == [True, True]


def test_uvx_with_a_program_of_another_name_is_a_step_of_its_own() -> None:
    # It may make what a later step needs, and foo may have no such program.
    for way in "uvx --from foo foo-init docs", "uvx --from foo fo", "uvx -p 3.12 --from 'foo[cli]' fo":
        assert _runs(_INSTALL + _sh("pip install foo", way)) == [True, True]
        assert _scripts(_INSTALL + _sh(f"pip install foo\n{way}")) == [f"pip install foo\n{way}\n"]


_SSH, _HTTPS = "git clone git@github.com:me/foo.git", "git clone https://github.com/me/foo"


def test_a_clone_over_ssh_or_https() -> None:
    both = [f"{_SSH}\ncd foo", f"{_HTTPS}\ncd foo"]
    assert _reasons(_INSTALL + _sh(*both)) == ["alternative to line 11", "run"]
    assert _reasons(_INSTALL + _sh(_HTTPS, _SSH)) == ["run", "alternative to line 6"]
    assert _scripts(_sh(f"{_SSH}\n# or\n{_HTTPS}\ncd foo")) == [f"# or\n{_HTTPS}\ncd foo\n"]
    pip = "pip install git+{}github.com/me/bar.git"
    assert _runs(_sh(pip.format("ssh://git@"), pip.format("https://"))) == [False, True]
    # With a way from PyPI, both go.
    assert _reasons(_INSTALL + _sh("pip install foo", *(f"{b}\npip install ." for b in both))) == [
        "run", "alternative to line 6", "alternative to line 6"]


@pytest.mark.parametrize("blocks", [
    (_SSH, "git clone https://github.com/me/other"),
    (_SSH + " mine", _HTTPS),
    (_SSH + "\ncd foo\nmake", _HTTPS),  # it does more
])
def test_clones_that_are_not_the_same(blocks: tuple[str, ...]) -> None:
    assert all(_runs(_sh(*blocks)))


@pytest.mark.parametrize("tool", ["pipx install .", "uv tool install ."])
def test_the_project_as_a_command_of_its_own(tool: str) -> None:
    title = "# Logo\n\n## Install\n\n"
    assert _runs(title + _sh("pip install .", tool)) == [True, False]
    assert _runs(title + _sh(f"{tool}\npip install .")) == [True]
    # With pipx, a later section may still need the library.
    later = _sh("pip install pipx", "pipx install .") + "\n### Library\n\n" + _sh("pip install -e .")
    assert _runs(title + later) == [True, True, True]


@pytest.mark.parametrize("url", ["install.sh?channel=beta", "linux-amd64/install.sh", "stable/x86_64/get.sh"])
def test_a_script_named_by_its_host(url: str) -> None:
    md = _INSTALL + _sh(f"curl -fsSL https://foo.dev/{url} | sh", "pip install foo")
    assert _runs(md) == [True, False]


def test_npm_global_is_a_program() -> None:
    assert _runs(_INSTALL + _sh("npm install --location=global demo", "pip install demo")) == [True, False]


def _two_ways(first: str, second: str, conda: list[str], venv: list[str]) -> list[bool]:
    return _runs(f"{_INSTALL}### {first}\n\n{_sh(*conda)}\n### {second}\n\n{_sh(*venv)}")


@pytest.mark.parametrize(("first", "second"), [
    ("Option A: conda", "Option B: venv"), ("Method 1", "Method 2 (recommended)"),
    ("Linux (Using Anaconda)", "Linux (Using Python Venv)"), ("With conda", "With pip")])
def test_environments_under_headings_of_their_own(first: str, second: str) -> None:
    assert _two_ways(first, second, [_CONDA], [_VENV]) == [False, True]
    pip, venv = "\npip install .", f"{_VENV}\npip install ."
    assert _two_ways(first, second, [_CONDA + pip], [venv]) == [False, True]
    conda = ["conda env create -f environment.yaml\nconda activate demo" + pip,
             "conda activate demo\npython a.py"]
    run = "source .venv/bin/activate\npython a.py"
    assert _two_ways(first, second, conda, [venv, run]) == [False, False, True, True]
    # Nothing else runs a.py: it waits for conda, or goes on in the other environment.
    assert _two_ways(first, second, conda, [venv]) == [False, True, True]
    assert _two_ways(first, second, [venv], conda) == [True, False, True]


@pytest.mark.parametrize(("first", "second", "conda", "venv"), [
    ("Training (conda)", "Serving (venv)", [_CONDA], [_VENV]),  # two projects
    ("1. Conda", "2. Venv", [_CONDA], [_VENV]),  # two steps
    ("Option A: conda", "Option B: venv", [_CONDA + "\npip install .[gpu]"], [_VENV + "\npip install ."]),
    ("Option A: conda", "Option B: venv", ["cd a\n" + _CONDA], ["cd b\n" + _VENV]),
    ("Option A: conda", "Option B: uv", [_CONDA], [_UV_VENV]),  # neither is there
    ("Option A: conda", "Option B: venv", ["bash Miniconda3-latest-Linux-x86_64.sh -b", _CONDA], [_VENV]),
])
def test_headings_that_are_not_two_ways(first: str, second: str, conda: list[str], venv: list[str]) -> None:
    assert all(_two_ways(first, second, conda, venv))


@pytest.mark.parametrize(("headings", "expected"), [
    (("Robot Development Kit", "Installation"), False),
    (("Foo: A Development Workflow", "Usage"), False),
    (("Foo", "Source Deployment (macOS / Linux / Windows Developers)"), False),
    (("Robot Development Kit", "Development"), True),
    (("Contributing", "Setup"), True),
    (("Setting up the development environment",), True),
    (("How to develop", "Setup"), True),
    (("Running AI agents: a development framework",), False),
    (("🛠️ Development",), True),
    (("Foo", "For developers"), True), (("Development commands", "Run it"), True),
    (("Foo Contributions Analysis", "Usage"), False),
    (("Contributions are welcome",), True), (("Contributions from the community",), True),
    (("Foo", "Entwicklung"), True), (("Foo", "3. 開發"), True), (("Foo", "Entwicklung von Apps"), False),
    (("Foo", "AI-Assisted Game Development", "Skills"), False), (("Foo", "Custom Plugin Development"), False),
    (("Foo", "Developer Kits"), False), (("Foo", "Totals per developer"), False),
    (("Foo", "App development", "Development"), True), (("Foo", "Frontend Development"), True),
    (("Foo", "Testing"), False),
    (("Foo", "Write your first test case"), False),
    (("Foo", "OpenAPI Client Regeneration", "Usage"), True), (("Foo", "Regenerating the bindings"), True),
    (("Foo", "Regenerating"), True), (("Foo", "Regenerate a video"), False),
    (("Foo", "Code generation"), False),
    (("Foo", "Generate a client"), False),
])
def test_sections_for_contributors(headings: tuple[str, ...], expected: bool) -> None:
    assert for_contributors(headings) is expected


@pytest.mark.parametrize(("above", "code", "expected"), [
    ("## Installation\n\nFor development from source:", "uv sync", True),
    ("## Installation\n\n**For contributors** (adds the linters):", "pip install -e .[dev]", True),
    ("## Installation\n\nIt works.\nTo develop Demo, install it from source:", "uv sync", True),
    ("## Installation\n\nFor a development environment, we use uv. Clone the repo:", "uv sync", True),
    ("## Installation\n\nTo contribute, see below. Install it:", "uv sync", False),
    ("## Installation\n\nFor development versions:", "pip install --pre demo", False),
    ("## Installation\n\nTo develop your app:", "demo dev", False),
    ("## Testing", "uv sync\nuv run pytest -q", True),
    ("## Test coverage", "tox", True),
    ("## Test", "virtualenv env\npip install -e .[dev]", True),
    ("## Testing", "demo test site.yml", False),  # what the project does
    ("## Usage", "pytest --demo", False),
    ("## Usage\n\nRun the tests:", "pip install -r requirements-test.txt\npytest -q", True),
    ("## Usage", "# Run tests\n$ python -m pytest tests/", True),
    ("## Usage", "python -m pytest tests/\nruff check .", True),
    ("## Usage", "uv run --extra test --frozen pytest -q --cov=demo", True),
    ("## Testing & Coverage", "pytest", True),
    ("## Checks", ".venv/bin/python -m unittest discover -s tests -q", True),
    ("## Usage\n\nTo work on the SDK itself, install it from the repo:", "pip install -e sdk", True),
    ("## Usage\n\nTo work on your site:", "demo serve", False),
    ("## Build Debian Package", "python setup.py bdist_deb", True),
    ("## Usage\n\nTo work on your code:", "demo serve", False),
    ("## Usage\n\nTo work on an existing codebase, run:", "demo init", False),
    ("## Build package maps", "demo build", False),
    ("## Usage\n\nRun tests against your site:", "pytest --demo", False),
    ("## Usage\n\nRun your tests:", "pytest --demo", False),
    ("## Usage\n\nRun the tests:", "demo serve &\npytest", False),
    ("## Release", "git tag v0.1.1\ngit push origin v0.1.1", True),
    ("## Stable release", "git checkout stable", False),
    ("## Publish your post", "git add .\ngit commit -m x\ngit push", False),
    ("## Publish a package with Demo", "uv build\nuv publish", False),
    ("## Package Upload", "pip install build twine\npython -m build\ntwine upload dist/*", True),
    ("## Releasing to PyPI", "rm -rf dist/ build/", True),
    ("## Latest release", "pip install demo", False),
    ("## Publishing a page", "demo publish", False),
    ("## Usage", "twine upload dist/*", False),
    ("## Usage\n\nRun the test suite against your server:", "pytest --url x", False),
    ("## Usage\n\nRun the tests in parallel:", "pytest -n 4", False),
    ("## Usage\n\nInstall it and run the tests:", "cd demo && ./install.sh && demo init\npytest", False),
    ("## Usage\n\nRun the tests:", "pip install demo pytest\npytest --pyargs demo", False),
    ("## Usage\n\nRun the tests:", "pip install -e '.[dev]' && pytest", True),
    ("## Create a release", "git tag v1.0.0\npython -m demo_notes", False),
    ("## Latest release", "pip install demo-build", False),
    ("## Install from a release", "pip install --no-build-isolation demo", False),
    ("## Speed\n\nTo run the benchmark in a checkout after `make sync`:", "uv run python bench/a.py", True),
    ("## Speed\n\nTo run the app from a checkout:", "uv run python app.py", False),
    ("### On Linux:", "pip install -e .[docs]\npython setup.py build_sphinx", True),
    ("## Quickstart", "pip install -e .\nmake -C docs html\ndemo run", False),
    ("## Usage", "sphinx-build docs out", False), ("## Usage", "make html", False),
    ("## Docs", "cd docs && make html", True), ("## Usage", "demo run   # great for contributors", False),
    ("## Usage\n\nYou can run the tests from a checkout, but to start the app:", "demo run", False),
    ("## Usage\n\nTo run the tests in a fresh checkout of your project:", "demo test", False),
    ("## Speed\n\nTo run the benchmark in a checkout after `make sync` (with\n3.14t):", "uv run a.py", True),
    ("### Code Formatting", "black demo tests", True), ("### Type checking", "uv run mypy demo", True),
    ("## Testing", "make test   # 269 unit tests\nmake ci-check", True),
    ("## The CLI", "make release-minor\nmake release-major", True),
    ("## Build from source", "make release", False),
    ("## Working on it", "just sync\njust check", True), ("## Usage", "make test", False),
    ("## Speed", "cargo bench   # yourself", True), ("## Testing", "demo test", False),
    ("## Usage\n\nFor local repository development, install it from the root:",
     "pip install -e a/demo", True),
    ("### Code style", "demo check .", False), ("## Usage", "ruff check .", False),
    ("## Installation", "poetry install --with kg   # tools, for contributors", True),
    ("## Entwicklung", "uv sync", True), ("### 1. Desarrollo", "uv sync", True), ("## 開發", "uv sync", True),
    ("## Entwicklung von Apps", "demo init", False),
    ("## Tests", "cd demo\npython tests/run.py --all", True), ("## 测试", "pytest tests/", True),
    ("## Usage", "python tests/run.py", False),
    ("## Benchmarks", "python bench/speed.py", True), ("## Benchmarks", "demo bench", False),
    ("## Benchmarks", "git checkout main && pnpm run bench\npnpm run bench:compare", True),
    ("## Running the benchmarks", "python scripts/benchmark.py --quick", True),
    ("## Benchmarks", 'pnpm run bench -- --grep "a|b"', True),
    ("## Benchmarks", "demo 'a|bench/b.py'", False),
    ("## Install\n\n(optional) To run unit tests:", "cd $GOPATH/src/demo\ngo test", True),
    ("## Install\n\n(optional) To run benchmarks (it takes minutes):", 'go test -bench=".*"', True),
    ("## Install\n\n(optional) To run the tests (to check your setup):", "npm test", False),
    ("## Install\n\n(optional) To run the tests to make sure it works:", "npm test", False),
    ("## Usage\n\nRun the tests:", "npm test", False), ("## Usage\n\nRun your tests:", "npm test", False),
    ("## Usage\n\nRun the tests to make sure it works:", "make test", False),
    ("## Usage\n\nRun a smoke test:", "make smoke-test", False), ("## Install", "npm test", False),
    ("## Usage\n\nTo run tests on your app:", "npm test", False),
    ("## Build\n\nTo run the tests, from `./build` run", "ctest -C Release --verbose", True),
    ("## Build\n\nTo run the tests, from your app run", "ctest", False),
    ("## Usage\n\nTo run the tests of your app:", "npm test", False),
    ("## Benchmarks", "python benches/bench_x.py", True), ("## Benchmarks", "python speed.py", False),
    ("## Benchmarks", "python bench/a/b.py", True), ("## Benchmarks", "python workbench/a.py", False),
    ("## Usage", "python benchmark.py", False), ("## Tests", "python benchmark.py", False),
    ("## Release", "bump2version patch", True), ("## Release", "demo publish", False),
    ("## Releases", "wget https://x.org/releases/download/v1/demo.tar.gz\ntar xf demo.tar.gz", False),
    ("## Releases", "uv tool install acme", False), ("## Release", "docker pull x/demo", False),
    ("## Releases", "npm install -g acme", False), ("## Upload", "acme --texxt hi", False),
    ("## Upload", "python -m demo upload a.txt", False), ("## Release", "gh release create v1", True),
    ("## Release", "git commit -m 'Release 1.2'", True), ("## Publishing", "./scripts/publish.sh", True),
    ("## Publishing", "export TWINE_USERNAME=__token__", True), ("## Release", "make release", True),
    ("## Release", "pip install acme", False), ("## Publishing", "curl https://x.org/install.sh | sh", False),
    ("## Usage", "python -m build\ntwine upload dist/*", True),
    ("## Benchmarks", "python benchmark.py", True),
    ("## Benchmarks\n\nIf you want to try it yourself, install it and run:", "python benchmark.py", False),
    ("## Usage\n\nTo run tests:", "make check", True), ("## Usage\n\nTo run tests:", "demo check", False),
    ("## Usage\n\nTo build the docs:", "make -C docs html", True),
    ("## Usage\n\nTo build the docs of your app:", "demo docs", False),
    ("## Install\n\nTo install Demo for contributing, follow these steps:", "uv sync", True),
    ("## Install\n\nTo install Demo for your app:", "pip install acme", False),
    ("## Adding fixtures", "python -m pip install -e . -r test_requirements.txt\ndemo-record", True),
    ("## Adding fixtures", "pip install -r requirements.txt\ndemo-record", False),
    ("## Building", "pip install -r tools/requirements-dev.txt\nnpm ci\nnpm run test:python", True),
    ("## Pytest", "pip install -e .\npip install -r requirements-test.txt", True),
    ("## Building", "pip install -r requirements-dev.txt\ndemo serve", False),
    ("", "pip install -r requirements-dev.txt", False),
    *((f"## {h}", "pip install -r requirements-dev.txt", False)
      for h in ("How to use", "Tutorial", "Instalación", "安装")),
    ("## Installation", "pip install -r requirements-dev.txt", False),
    ("## Documentation", "cd docs\nnpm install\nnpm run dev", True),
    ("## Documentation", "sphinx-build docs out/html\nxdg-open out/html/index.html", True),
    ("## Usage\n\nShow the docs:", "pip install mkdocs 'x[python]'\nmkdocs serve   # here", True),
    ("## Usage\n\nBuild your docs:", "mkdocs build", False), ("## Usage", "cd docs", False),
    ("## Usage", "pip install demo\nmkdocs build", False), ("## Usage", "demo docs", False),
    ("## Usage", "black src/ tests/   # format\nuv run mypy src\npytest tests/", True),
    ("## Usage", "ruff check src\ndemo", False), ("## Usage\n\nLint your code:", "ruff check src", False),
    ("## Code style", "pip install pre-commit\npre-commit install", True),
    ("## Usage", "pre-commit install", False),
    ("## Making a release\n\n### Steps", "towncrier build", True),
    ("## Install with Poetry (for maintainers)", "poetry shell", True),
    ("## Making a release", "demo release", False),
    ("## Usage", "git tag v1.2.0\ngit push origin v1.2.0", True),
    ("## Usage\n\nTag your release:", "git tag v1.2.0\ngit push origin v1.2.0", False),
    ("## Dev setup", "uv sync", True), ("## Desarrollo y compilación local", "pip install -e .", True),
    ("## Работа над исходным кодом", "pipenv install", True),
    ("## Usage\n\nTo work on the code in a folder, run:", "python x.py", False),
    ("## Start a dev environment", "acme up", False),
    ("## Getting Started for Developers", "make hooks", True),
    ("## Install\n\nTo work on the code, use a clone:", "uv sync", True),
    # What was released is for users, and so is a start for those who write programs.
    ("## Development", "pip install demo", False), ("## Development", "pip install demo[dev]", True),
    ("## Development", "pip install demo\npytest", True), ("## Development", "pip install acme", True),
    ("## Quickstart & Developer Setup", "demo run", False), ("## Python Developers", "demo run", False),
    ("## Developer Experience", "demo run", False), ("## Developer Quickstart", "demo run", True),
])
def test_blocks_for_contributors(above: str, code: str, expected: bool) -> None:
    [block] = parse(f"# Demo\n\n{above}\n\n{_sh(code)}")
    assert block_for_contributors(block) is expected


@pytest.mark.parametrize(("title", "code", "expected"), [
    ("# Demo for MkDocs\n\n", "mkdocs serve", False), ("# Demo Lint\n\n", "ruff check src", False),
    # Without a title: only what the project has a task for.
    ("", "mkdocs serve", False), ("", "make docs-serve", True),
    ("# Publishing a New Release\n\n", "python x.py", True),
])
def test_a_tool_for_docs_or_checks_shows_them_to_its_users(title: str, code: str, expected: bool) -> None:
    [block] = parse(f"{title}## Documentation\n\n{_sh(code)}")
    assert block_for_contributors(block) is expected


@pytest.mark.parametrize(("above", "expected"), [
    ("## Usage", True), ("## Development", False), ("## Quick Start\n\n### For Python Developers", True),
    ("## Contributing\n\n### Quick Start", False), ("## Quickstart for contributors", False),
])
def test_examples_for_users(above: str, expected: bool) -> None:
    [block] = parse(f"# Demo\n\n{above}\n\n```python\nimport demo\n```\n")
    assert example_for_users(block) is expected


def test_a_plugin_for_a_test_tool_runs_tests_for_its_users() -> None:
    code = _sh("pytest --par 4")
    for title, expected in (("pytest-par", False), ("Demo", True)):
        *_, block = parse(f"# {title}\n\n## Usage\n\nRun the tests:\n\n{code}")
        assert block_for_contributors(block) is expected
    [block] = parse(f"# Run tests with Demo\n\nLike this:\n\n{code}")
    assert not block_for_contributors(block)


def test_many_clones_or_options_are_read_fast() -> None:
    clones = "git clone https://x.org/demo && cd demo\n" * 30
    lints = "mypy " + " ".join(f"--an-option-{i}" for i in range(40))
    for heading, code, found in (
            ("Tests", clones, True), ("Tests", f"{clones}make", False),
            ("Usage", f"{lints} src tests --strict", True), ("Usage", f"{lints} src x", False)):
        with cpu_limit(1, code[-20:]):
            assert block_for_contributors(parse(f"# Demo\n\n## {heading}\n\n{_sh(code)}")[0]) is found


def test_what_releases_a_project_is_read_fast() -> None:
    with cpu_limit(10):
        for text in ("rm -rf build && " * 6000 + "x\nfoo", "python -m build" + " " * 90_000 + "\nx",
                     "pip install " + "build " * 16_000 + "\nx", "git push " * 11_000,
                     "pip install " + "dev" * 30_000, "pip install " + "test-" * 20_000):
            for above in ("## Release", "## Usage\n\nRun the tests:"):
                block_for_contributors(parse(f"# Demo\n\n{above}\n\n{_sh(text)}")[0])
        block_for_contributors(parse("# Demo\n\n## Benchmarks\n\n" + _sh("python " + "bench/" * 20_000))[0])


def test_a_title_about_development_is_no_section() -> None:
    md = ("# Robot Development Kit\n\n## Install\n\n### Users\n\n" + _sh("pip install .")
          + "\n### Tools\n\n" + _sh("uv tool install ."))
    assert _runs(md) == [True, False]


@pytest.mark.parametrize(("script", "left"), [
    ("# With uv:\nuv pip install my-demo\n\n# Or with pip:\npip install my-demo\n\n"
     "# Or from source:\nuv pip install -e .", [1, 7]),
    ("uvx --with 'demo[all]' demo  # run directly\npip install 'demo[one]'  # or install", [0]),
    ("pip install demo-sdk  # the library\npipx install demo  # or just the command (also: uvx demo)", [1]),
    ("pip install demo\npipx install tool", []),
    ("pip install demo\nuv add tool  # or: pip install tool", []),
])
def test_installs_joined_by_or(script: str, left: list[int]) -> None:
    [step] = _steps("# X\n\n## Installation\n\n" + _sh(script))
    lines = script.split("\n")
    assert step.script is not None
    assert [n for n, line in enumerate(lines) if line and line[0] != "#" and line not in step.script] == left


def test_or_written_as_a_heading() -> None:
    md = "# X\n\n## Install\n\n" + _sh("pip install demo") + "\n# or\n\n" + _sh("pipx install demo")
    assert _runs(md + "\n## Usage\n\n" + _sh("demo --version")) == [True, False, True]
    assert parse(md)[1].headings == ("X", "Install")


@pytest.mark.parametrize(("between", "second", "expected"), [
    ("From a source checkout:", "uv sync --all-extras", [True, False]),
    ("Or work from a clone of this repo:", "uv sync", [True, False]),
    ("Set up the example project:", "uv sync", [True, True]),
    ("Or from a clone:", "uv sync\nmake assets", [True, True]),
])
def test_a_checkout_is_another_way_to_install(between: str, second: str, expected: list[bool]) -> None:
    md = f"# X\n\n## Install\n\n{_sh('pip install my-demo')}\n{between}\n\n{_sh(second)}"
    assert _runs(md) == expected


@pytest.mark.parametrize(("script", "left"), [
    ("uv run demo\n\n# Or on its own\ndemo", [3]), ("demo go -x\n# or\nuvx demo go -x", [2]),
    ("demo go\n# or\nuv run demo stop", []), ("demo go\n# then\nuv run demo go", []),
    ("demo go\n# or\ndemo go", []), ("demo go\n# or\npipx run demo go\n# or\nuv run demo go", [2, 4]),
    ("uv add demo\n# or\npip install demo\n\nuv run demo go\n# or\ndemo go", [0, 4]),
])
def test_the_same_command_with_and_without_a_runner(script: str, left: list[int]) -> None:
    [step] = _steps("# X\n\n## Install\n\n" + _sh(script))
    start = step.block.start_line
    assert [line - start for line, _ in step.left_out] == left


@pytest.mark.parametrize(("pip", "conda", "package", "runs"), [
    ("**With `pip`:**", "**With `conda`:**", "demo-x", [True, False]),
    ("Via pip:", "Via conda + [forge](https://x.org):", "demo.py", [True, False]),
    ("Via PyPI:", "From conda-forge:", "demo-x\nconda install demo-all", [True, False]),
    ("With pip:", "With conda:", "demo-extra", [True, True]),
    ("With pip:", "With conda:", "demo-x other", [True, True]),
    ("With pip:", "With conda:", "demo-x\nconda install other", [True, True]),
    ("With pip:", "With conda:", "cudatoolkit", [True, True]),
    ("With pip:", "Then add this:", "demo-x", [True, True]),
    ("First:", "With conda:", "demo-x", [True, True]),
])
def test_conda_has_another_name_for_it(pip: str, conda: str, package: str, runs: list[bool]) -> None:
    ways = f"{pip}\n\n{_sh('pip install demo[x]')}\n{conda}\n\n{_sh('conda install ' + package)}"
    assert _runs(f"# X\n\n## Install\n\n{ways}") == runs
    assert _runs(f"# X\n\n## Install\n\n{_sh('brew install conda')}\n{ways}") == [False, *runs]


@pytest.mark.parametrize(("script", "more", "runs"), [
    ("conda config --add channels conda-forge", "", False),
    ("conda search demo\nmamba repoquery depends demo", "", False),
    ("conda config --add channels conda-forge", "conda create -n x", True),
    ("conda config --add channels conda-forge", "conda install other", True),
    ("conda config --add channels conda-forge\ndemo go", "", True),
])
def test_what_sets_conda_up_for_an_install_left_out(script: str, more: str, runs: bool) -> None:
    md = (f"# X\n\n## Install\n\n{_sh('pip install demo')}\n### Conda\n\n{_sh(script)}\nThen:\n\n"
          f"{_sh('conda install demo')}\n{_sh(more or 'demo')}")
    assert _runs(md) == [True, runs, False, True]
    assert _runs(f"# X\n\n## Install\n\n{_sh(script)}\n{_sh('conda install demo')}") == [True, True]


_DEMO = "git clone https://github.com/x/demo\ncd demo\n"


@pytest.mark.parametrize(("first", "lead_in", "second", "later", "runs"), [
    ("uv sync", "Alternatively, with pip:", "pip install -e .[dev]", "uv run pytest", False),
    ("pip install -e .", "Or with uv:", "uv sync", "pytest", False),
    ("uv sync", "Alternatively, with pip:", "pip install -e .[dev]", "pytest", True),
    ("uv sync", "Or with pip:", "pip install -e .[dev]", "uv run pytest\npytest", True),
    ("uv sync", "Or with pip:", "pip install -e .[dev]", "uv run pytest\npython -m tests", True),
    ("uv sync", "Or with pip:", "pip install -e .[dev]", "uv run pytest\nA=1 python3 x.py", True),
    ("uv sync", "Or with pip:", "pip install -e .[dev]", "uv run pytest\ndm go", True),
    ("uv sync", "Or with pip:", "pip install -e .[dev]", "uv run dm go\npython -m pip install x", False),
    ("pip install -e .", "Or with uv:", "uv sync", "dm go", False),
    ("uv sync", "Then:", "pip install -e .[dev]", "uv run pytest", True),
    ("uv sync", "Or with pip:", "pip install -e .\nmake all", "uv run pytest", True),
])
def test_a_second_clone_after_or(first: str, lead_in: str, second: str, later: str, runs: bool) -> None:
    md = (f"# X\n\n## Development\n\n{_sh(_DEMO + first)}\n{lead_in}\n\n{_sh(_DEMO + second)}\n"
          f"## Tests\n\n{_sh(later)}")
    steps = prepare_all(parse(md), md, programs=["dm"])
    assert [s.script is not None for s in steps] == [True, runs, True]


@pytest.mark.parametrize("heading", ["Running the tests", "🚦 Run unit tests and lint", "Tests"])
@pytest.mark.parametrize(("code", "expected"), [
    ("pytest -q", True), ("make test", True),
    ("git clone --recursive https://github.com/x/demo\ncd demo", True),
    ("demo run --headless", False), ("git clone https://github.com/x/demo\ndemo run", False),
])
def test_a_section_about_tests_may_show_the_project(heading: str, code: str, expected: bool) -> None:
    [block] = parse(f"# Demo\n\n## {heading}\n\n{_sh(code)}")
    assert block_for_contributors(block) is expected


def test_a_checkout_that_a_later_step_runs_in_is_kept() -> None:
    md = f"# X\n\n## Install\n\n{_sh('pip install my-demo')}\nFrom source:\n\n{_sh('poetry install')}"
    assert _runs(md) == [True, False]
    assert _runs(f"{md}\nThen:\n\n{_sh('poetry run python examples/a.py')}") == [True, True, True]


def test_a_pytest_plugin_has_its_readers_run_pytest() -> None:
    for title, expected in (("pytest plugin for Demo", False), ("Demo", True)):
        [block] = parse(f"# {title}\n\n## Usage\n\n```sh\npytest tests/integration --keep\n```\n")
        assert block_for_contributors(block) is expected


@pytest.mark.parametrize(("above", "code", "runs"), [
    ("| JavaScript | `npm install demo` |\n| Python | `pip install demo` |", "demo run", "pip install demo"),
    ("| Install with uv: `uv tool install demo` | cell |", "demo install x", "uv tool install demo"),
    ("| Conda | `conda install demo` |", "demo run", None),
    ("| Extra | `pip install other` |", "demo run", None),
    ("| Python | `pip install demo` |", "npm install demo", None),
    ("| Python 2.7 | `pip install 'demo==0.7'` |\n| Python 3.10+ | `pip install demo` |", "demo",
     "pip install demo"),
    ("| Windows | `pip install demo` |", "demo", None), ("| GPU | `pip install dem` |", "demo", None),
    ("| Pip | coming soon: `pip install demo` |", "demo", None),
])
def test_an_install_that_only_a_table_has(above: str, code: str, runs: str | None) -> None:
    md = f"# Demo\n\n| a | b |\n|---|---|\n{above}\n\n{_sh(code)}"
    found = [(s.script or "").strip() for s in _steps(md) if s.in_prose]
    assert found == ([runs] if runs else [])


def test_an_install_in_a_sentence_beside_a_container() -> None:
    blocks = _sh("demo run") + "\n" + _sh("docker run --rm me/demo")
    md = f"# Demo\n\nInstall it via pip: `pip install demo`\n\n{blocks}"
    assert [s.block.start_line for s in _steps(md) if s.in_prose] == [3]


def test_an_install_in_prose_beside_one_for_contributors() -> None:
    md = ("# Data Tool\n\nInstall: `uv tool install datatool`\n\n## Usage\n\n```sh\ndatatool run\n```\n\n"
          "## Development\n\n```sh\nuv sync\n```\n")
    assert [s.block.start_line for s in prepare_all(parse(md), md) if s.action == "run"][0] == 3
    users = md.replace("## Development", "## From source")
    assert [s.block.start_line for s in prepare_all(parse(users), users) if s.action == "run"][0] == 8


@pytest.mark.parametrize(("says", "code", "runs"), [
    ("Install: `pip install demo`", "sudo apt install ffmpeg", "pip install demo"),
    ("Install: `pip install demo`", "pip install pytest", "pip install demo"),
    ("Install: `pip install demo`", "uv run pre-commit install", "pip install demo"),
    ("1. `$ pip install demo --upgrade`", "playwright install chromium", "pip install demo --upgrade"),
    ("- a) `pipx install demo`\n- b) `pip3 install demo`", "brew install x", "pip3 install demo"),
    ("Install with `pip install demo[a]` or `pip install demo[b]`", "demo run", "pip install demo[a]"),
    ("## Installing\n\npython -m pip install demo\n\n### From QA\n\npip install -i https://x.org/s demo",
     "pre-commit install", "python -m pip install demo"),
    # One that may be the project itself.
    ("Install: `pip install demo`", "sudo apt install python3-demo", None),
    ("Install: `pip install demo`", "pip install -r requirements.txt", None),
    ("Install: `pip install demo`", "pip install other && make install", None),
    ("Install: `pip install demo`", "curl -fsSL https://x.org/install.sh | sh", None),
    # Not for every reader.
    ("If it is missing, run `pip install demo`", "pip install pytest", None),
    ("Existing `pip install demo` setups keep working", "pip install pytest", None),
    ("Do not use `pip install demo`", "pip install pytest", None),
    ("For developers: `pip install demo`", "pip install pytest", None),
    ("On Windows: `pip install demo`", "pip install pytest", None),
    ("The window needs `pip install demo[a]`", "pip install pytest", None),
    ("Install: `pip install demo-extras`", "pip install pytest", None),
    ("## Roadmap\n\npip install demo", "pip install pytest", None),
    ("- [ ] publish, so that `pip install demo` works", "pip install pytest", None),
    ("It will be installable through `pip install demo`", "pip install pytest", None),
    ("`pip install demo` doesn\u2019t work yet", "pip install pytest", None),
    ("Install: `pip install demo`. It doesn\u2019t work yet.", "pip install pytest", None),
    ("This is not on PyPI yet.\n\n`pip install demo`", "pip install pytest", None),
    ("Please avoid `pip install demo`", "pip install pytest", None),
    ("It used to be on PyPI as `pip install demo`", "pip install pytest", None),
    ("`pip install demo` gives you another project", "pip install pytest", None),
    ("~~`pip install demo`~~", "pip install pytest", None),
    ("## Changelog\n\n- `pip install demo`", "pip install pytest", None),
    ("## Changelog\n\n- 1.2: `pip install demo` works again", "pip install pytest", None),
    ("## FAQ\n\n**Why does `pip install demo` fail?**", "pip install pytest", None),
    ("## Troubleshooting\n\nInstall it with `pip install demo`", "pip install pytest", None),
    ("## Development\n\nInstall it with `pip install demo`", "pip install pytest", None),
    ("## HTTP\n\nInstall with `pip install demo[http]`", "pip install pytest", None),
    ("Install with `pip install demo[dev]`", "pip install pytest", None),
    ("Install: `pip install -i https://x.org/s demo`", "pip install pytest", None),
    # The first of these is how a reader starts, whatever comes after it.
    ("## Setup\n\n1. Install with pip `pip install demo`\n2. Do x", "pip install pytest", "pip install demo"),
    ("| | |\n|---|---|\n| PyPI | `pip install demo` |", "sudo apt install x", "pip install demo"),
    ("`pip install demo` should work for most users.", "poetry install --with tests", "pip install demo"),
    ("## Installing\n\npip install demo\n\nThis doesn't work yet.", "pip install pytest", None),
])
def test_the_projects_own_install_beside_others(says: str, code: str, runs: str | None) -> None:
    md = f"# My Tool\n\n{says}\n\n## Usage\n\n{_sh(code)}"
    found = [(s.script or "").strip() for s in prepare_all(parse(md), md, own={"demo"}) if s.in_prose]
    assert found == ([runs] if runs else [])


def test_the_projects_own_install_beside_one_for_its_tests() -> None:
    test = _sh("pip install -e '.[test]'")
    for heading, runs in (("Install test dependencies", True), ("Install", False)):
        md = f"# My Tool\n\n## Installation\n\nInstall with `pip install demo`\n\n### {heading}\n\n{test}"
        assert any(s.in_prose for s in prepare_all(parse(md), md, own={"demo"})) == runs


@pytest.mark.parametrize(("first", "second", "kept"), [
    ("pip install requests\npython3 demo.py", "pipx install demo\ndemo", True),
    ("pip install requests\npython3 demo.py", "uv tool install demo\ndemo", True),
    # For a project of the reader's, or with a tool that isn't here.
    ("pip install requests\npython3 demo.py", "poetry add demo", False),
    ("pip install requests\npython3 demo.py", "pdm add demo", False),
    ("pip install requests\npython3 demo.py", "conda install demo", False),
    ("pip install demo", "pipx install demo\ndemo", False),
    ("pip install -r requirements.txt", "pipx install demo\ndemo", False),
])
def test_or_the_project_itself(first: str, second: str, kept: bool) -> None:
    md = f"# My Tool\n\n## Quick start\n\n{_sh(first)}\nOr install it from PyPI:\n\n{_sh(second)}"
    step = prepare_all(parse(md), md, own={"demo"})[1]
    assert (second.split("\n")[0] in (step.script or "")) == kept


@pytest.mark.parametrize(("heading", "code", "left_out"), [
    ("Setuptools", "python setup.py install --user", True), ("Setuptools", "pip install .", True),
    ("Setuptools", "demo setup", False),
    ("pip", "easy_install demo", True), ("pip", "easy_install dmeo", False),
])
def test_old_ways_to_install(heading: str, code: str, left_out: bool) -> None:
    pip = _sh("pip install demo")
    md = f"# Demo\n\n## Installation\n\n### pip\n\n{pip}\n### {heading}\n\nOr\n\n{_sh(code)}"
    assert _steps(md)[1].skip_reason == ("alternative to line 8" if left_out else None)


@pytest.mark.parametrize(("info", "code", "runs"), [
    ("python", "pip install demo", True), ("text", "pipx install demo\n# or\npip install demo", True),
    ("commandline", "python -m pip install 'demo[x]'", True),
    ("bash=", "demo", True), ("bash=1", "demo", True),
    ("python", "pip install demo\nimport demo", False), ("python", "import demo", False),
    ("text", "uv sync", False), ("yaml", "pip install demo", False), ("text", "", False),
])
def test_an_install_is_shell_whatever_its_fence_says(info: str, code: str, runs: bool) -> None:
    [step] = _steps(f"```{info}\n{code}\n```\n")
    assert (step.script is not None) is runs


def test_or_between_two_commands_is_no_command() -> None:
    [step] = _steps(_sh("demo a\nOR\ndemo b\n或者\ndemo c\nor x"))
    assert step.script == "demo a\n# OR\ndemo b\n# 或者\ndemo c\nor x\n"
    [step] = _steps(_sh("demo a\n\nor from a clone:\n\ndemo b\n// or with c\ndemo c"))
    assert step.script == "demo a\n\n# or from a clone:\n\ndemo b\n# // or with c\ndemo c\n"
    for text in ('demo "a = 1\nor b:\n// c" --csv\n', "cat <<X\nor b:\n// c\nX\n",
                 'demo "a = 1\nOR\nb = 2" --csv\n', "cat <<X\na\nOR\nX\n", "demo a \\\nor\n"):
        [step] = _steps(_sh(text.rstrip("\n")))
        assert step.script == text


_OURS = Published({"@demo/sdk": ("dm",), "create-demo": ()},
                  {"example.com/demo/v3": ".", "example.com/demo/sdk": "sdk"}, {"demo-rs": ("demo-rs", "dr")})


@pytest.mark.parametrize(("script", "found"), [
    ("npm install --save-dev @Demo/sdk@12 react", ("npm", False)),
    ("yarn add demo", ("npm", False)),
    ("npm install react\nbun add @demo/sdk", ("npm", False)),
    ("npm install react", None),
    ("npm install", None),
    ("npm install -g @demo/sdk", None),
    ("pnpm add -g @demo/sdk", None),
    ("npm install -w web @demo/sdk", None),
    ("mkdir x && cd x\nnpm install @demo/sdk", None),
    ("git clone https://example.com/demo\nnpm install @demo/sdk", None),
    ("npm init -y\nnpm install @demo/sdk", None),
    ("npx @demo/sdk@latest build", ("npm", True)),
    ("npx demo", None),  # another's, for all its package.json says
    ("pnpm dlx @demo/sdk", ("npm", True)),
    ("npm create demo@latest my-app", ("npm", True)),
    ("npm create vite", None),
    ("go get -u example.com/demo", ("go", False)),
    ("go get example.com/demo/v3@v3.1.0", ("go", False)),
    ("go get example.com/demo/sdk/...", ("go", False)),
    ("go get example.com/demo/cmd/dm", None),  # how to install it, once
    ("go get -tool example.com/demo/cmd/dm", ("go", False)),
    ("go get example.com/demonstration", None),
    ("go mod init x\ngo get example.com/demo", None),
    ("cargo add tokio demo_rs", ("cargo", False)),
    ("cargo add demo-rs --package web", None),
    ("cargo add tokio", None),
])
def test_what_adds_the_package_to_a_project(script: str, found: tuple[str, bool] | None) -> None:
    assert for_a_project_of(script, _OURS, {"demo"}, lambda folder: "cmd" in folder) == found


def test_a_repo_may_build_the_package_that_it_publishes() -> None:
    script = "npm install -D demo"
    assert for_a_project_of(script, Published(), {"demo"}, lambda folder: False) == ("npm", False)


def test_the_commands_of_what_the_repo_publishes() -> None:
    assert own_programs("npm i -g @demo/sdk\ncargo install demo-rs", _OURS) == {"dm", "demo-rs", "dr"}
    for path, name in ("cmd/dmo", {"dmo"}), ("cmd/dmo/v3", {"dmo"}), ("", set()):
        assert own_programs(f"go install example.com/{'demo/v3/' if name else 'x/'}{path}@v1", _OURS) == name
    for way in "pnpm add -g @demo/sdk", "yarn global add @demo/sdk":
        assert own_programs(way, _OURS) == {"dm"}
    assert own_programs("npm i @demo/sdk\npip install demo-rs\ngo install ./cmd/dmo", _OURS) == set()


@pytest.mark.parametrize(("script", "found"), [
    ("go get github.com/acme/demo/cmd/demo", True), ("go install -v github.com/acme/demo/cmd/demo", True),
    ("go get -u github.com/acme/demo/cmd/demo\ngo get github.com/acme/demo/cmd/x", True),
    ("go install github.com/acme/demo/cmd/demo@latest", False), ("go install ./cmd/demo", False),
    ("go get github.com/acme/demo", False), ("go get github.com/acme/demo/cmd/demo && make", False),
    ("go install github.com/other/cmd/demo", False), ("go install", False), ("# nothing", False)])
def test_getting_a_go_program_without_a_version(script: str, found: bool) -> None:
    ours = Published(go={"github.com/acme/demo": "."})
    assert gets_go_program(script, ours, lambda folder: "cmd" in folder) is found


@pytest.mark.parametrize(("title", "way"), [
    ("Instalación", "O con uv:"), ("Instalação", "Ou com uv:"), ("Installation", "Ou avec uv :"),
    ("Installation", "Oder mit uv:"), ("Installazione", "Oppure con uv:"), ("Установка", "Или через uv:"),
    ("安装", "或者使用 uv:"), ("インストール", "または uv:"), ("설치", "또는 uv:"),
])
def test_another_way_in_another_language(title: str, way: str) -> None:
    md = f"# Foo\n\n## {title}\n\n" + _sh("pip install -r requirements.txt") + f"{way}\n\n" + _sh("uv sync")
    assert _runs(md) == [True, False]
    # The next step, not another way.
    assert _runs(md.replace(way, "2. uv:")) == [True, True]


def test_contributors_in_another_language_need_both() -> None:
    md = "# Foo\n\n## Instalación para desarrollo\n\n" + _sh("pip install -r requirements.txt", "uv sync")
    assert _runs(md) == [True, True]


@pytest.mark.parametrize("ways", [
    ("npx cowsay hello", "pnpm dlx cowsay hello", "bunx cowsay hello", "yarn dlx cowsay hello"),
    ("npx -y demo@latest init", "bunx --bun demo@latest init", "pnpm dlx demo init"),
    ("npm create vite@latest my-app -- --template vanilla", "yarn create vite my-app --template vanilla",
     "pnpm create vite my-app --template vanilla"),
    ("npx create-foo@latest", "pnpm create foo@latest"),
    ("npm create vite@latest", "deno init --npm vite", "deno create npm:vite"),
    ("npm create vite@latest my-app -- --template vue", "deno init --npm vite my-app --template vue",
     "deno create npm:vite -- my-app --template vue"),
])
def test_the_same_program_by_each_package_manager(ways: tuple[str, ...]) -> None:
    assert _reasons(_INSTALL + _sh(*ways)) == ["run"] + ["alternative to line 6"] * (len(ways) - 1)


@pytest.mark.parametrize("both", [
    ("npx foo init", "pnpm dlx bar init"),  # two programs
    ("npx foo init", "pnpm dlx foo build"),  # two steps
    ("npm install", "pnpm exec foo init"),
    ("npm create vite my-app", "npx vite my-app"),
    ("npm create vite", "deno init vite"),  # deno's own, in a folder of that name
    ("npm create vite", "deno create vite"), ("npm create vite", "deno create jsr:vite"),
    ("npm create vite my-app", "deno create npm:vite my-app"),  # deno refuses that
])
def test_other_programs_by_another_package_manager(both: tuple[str, ...]) -> None:
    assert _runs(_INSTALL + _sh(*both)) == [True, True]


def test_a_clone_with_githubs_own_program() -> None:
    clone = "gh repo clone me/foo\ncd foo"
    assert _reasons(_INSTALL + _sh(f"{_HTTPS}\ncd foo", clone)) == ["run", "alternative to line 6"]
    assert _runs(_INSTALL + _sh(clone)) == [True]  # the only way
    assert _runs(_INSTALL + _sh(f"{_HTTPS}\ncd foo", clone.replace("me/foo", "me/other"))) == [True, True]


@pytest.mark.parametrize(("first", "second"), [
    ("npm install -g cowsay", "deno install -g npm:cowsay"),
    ("npm install -g cowsay", "mise use -g npm:cowsay"),
    ("npm install -g cowsay", "volta install cowsay"), ("cargo install hexyl", "cargo binstall hexyl"),
    ("npm install @a/b", "deno add npm:@a/b@1"), ("npm install @a/b", "vlt install @a/b@1"),
])
def test_other_tools_that_install_the_same(first: str, second: str) -> None:
    assert _reasons(_INSTALL + _sh(first, second)) == ["run", "alternative to line 6"]
    # Something else, which the README needs too.
    other = second.replace("cowsay", "x").replace("hexyl", "x").replace("a/b", "a/x")
    assert _runs(_INSTALL + _sh(first, other)) == [True, True]


def test_steps_with_these_tools_that_are_no_other_way() -> None:
    for both in (("npm install", "bower install"),
                 ("curl https://mise.run | sh\nmise use node@20", "npm install"),
                 ("cargo install cargo-binstall\ncargo binstall hexyl", "hexyl --version")):
        assert _runs(_INSTALL + _sh(*both)) == [True, True]


@pytest.mark.parametrize(("get", "use"), [
    ("npm install -g @jdxcode/mise", "mise use -g npm:cowsay"),
    ("npm install -g deno", "deno install -g npm:cowsay"),
])
def test_a_tool_whose_programs_are_not_on_the_path_gives_way(get: str, use: str) -> None:
    both = _INSTALL + _sh(f"{get}\n{use}", "npm install -g cowsay")
    first, second = _scripts(both)
    assert use not in str(first) and second == "npm install -g cowsay\n"
    assert _scripts(_INSTALL + _sh(f"{get}\n{use}")) == [f"{get}\n{use}\n"]  # the only way


def test_mise_gives_way_to_a_tool_that_is_not_there_either() -> None:
    both = "mise use -g pipx:pycowsay", "pipx install pycowsay"
    assert _runs(_INSTALL + _sh(*both)) == [False, True]
    assert _runs(_INSTALL + _sh(*reversed(both))) == [True, False]


def test_a_virtual_environment_that_is_made_after_all_is_activated() -> None:
    steps = _steps(_sh("# uv\nuv venv\nsource .venv/bin/activate\nuv pip install foo\n"
                       "# pip\npython -m venv .venv\nsource .venv/bin/activate\npip install foo",
                       ".venv/bin/foo run"))
    assert steps[0].script == ("# uv\n# pip\npython -m venv .venv\nsource .venv/bin/activate\n"
                               "pip install foo\n")


@pytest.mark.parametrize(("blocks", "script"), [
    (["sudo apt-get update\nsudo apt-get install -y libfoo-dev\nexport A=1\npip install foo"],
     "sudo apt-get install -y libfoo-dev\nexport A=1\npip install foo\n"),
    (["sudo apt update && sudo apt install libfoo-dev", "pip install foo"],
     "sudo apt update && sudo apt install libfoo-dev\npip install foo\n"),
    (["go install github.com/me/foo@latest\nexport PATH=$PATH:$(go env GOPATH)/bin\nexport B=1"],
     "go install github.com/me/foo@latest\nexport PATH=$PATH:$(go env GOPATH)/bin\nexport B=1\n"),
    # Not what is for something else.
    (["sudo apt install libfoo-dev\nmake", "echo hi\npip install -U pip\npip install foo\nfoo x\nexport A=1"],
     "pip install foo\n"),
    (["# macOS\nbrew install libfoo\n# Linux\nsudo apt install libfoo-dev\n\npip install foo"],
     "sudo apt install libfoo-dev\npip install foo\n"),
    (["sudo add-apt-repository ppa:me/foo\nsudo apt install libfoo-dev\npip install foo"], None),
    (["wget https://foo.dev/x.deb\nsudo apt install ./x.deb\npip install foo"], "pip install foo\n"),
    # `foo backup` would wait for the reader's key, too.
    (["export FOO_DIR=/path/to/foo\nexport A=1\npip install foo\nexport FOO_API_KEY=your-key"],
     "export A=1\npip install foo\n"),
])
def test_a_later_option_brings_what_it_needs(blocks: list[str], script: str | None) -> None:
    md = _sh("conda install foo\nfoo backup", *blocks)
    step = _steps(md)[0]
    assert step.script == f"{script or ''}foo backup\n"
    line = next(n for n, text in enumerate(md.split("\n"), 1) if text.startswith(("pip install foo", "go i")))
    assert step.left_out == ((2, f"alternative to line {line}" + ", which runs here" * bool(script)),)


def test_what_two_later_options_need_runs_once() -> None:
    first, _ = _steps(_sh("pipx install foo\npipx install bar\nfoo\nbar",
                          "export A=1\npip install foo\nexport B=1\npip install bar"))
    assert first.script == "export A=1\npip install foo\nexport B=1\npip install bar\nfoo\nbar\n"
    assert first.left_out == ((2, "alternative to line 10, which runs here"),
                              (3, "alternative to line 12, which runs here"))


@pytest.mark.parametrize(("program", "use", "runs"), [
    ("npm install -g foo-bar", "python -c 'from foo_bar import x'", True),
    ("cargo install foo-bar", "python3 -m foo_bar", True),
    ("npm install -g foo-bar", "foo-bar", False),
    ("go install github.com/x/foo-bar@latest", "python -c 'import json'", False),
])
def test_a_program_is_no_way_to_get_a_module(program: str, use: str, runs: bool) -> None:
    md = f"# X\n\n## Install\n\n### CLI\n\n{_sh(program)}### Python\n\n{_sh('pip install foo-bar', use)}"
    assert _runs(md) == [True, runs, True]


def test_a_deactivate_goes_with_the_environment() -> None:
    venv = "python -m venv env\nsource env/bin/activate\npip install foo"
    md = _sh("pip install foo", venv, "foo\ndeactivate", "deactivate")
    assert [s.script for s in _steps(md)] == ["pip install foo\n", None, "foo\n", None]
    assert _steps(_sh("uv venv\n. .venv/bin/activate\nuv pip install foo", "pip install foo", "deactivate")
                  )[2].skip_reason == "alternative to line 8"
    assert _steps(_sh(venv, "deactivate"))[1].script == "deactivate\n"
    # There is another one, from before.
    two = _sh(f"{venv}\nfoo", "uv venv\nsource .venv/bin/activate\nuv pip install foo", "deactivate")
    assert [bool(s.skip_reason) for s in _steps(two)] == [False, True, False]


@pytest.mark.parametrize(("first", "second", "runs"), [
    ("uv sync", "pip install -e .", [False, True]), ("pip install -e .", "uv sync", [True, False]),
    ("conda env create -f x.yml\nconda activate foo", "pip install -r requirements.txt", [False, True]),
    # What else it does stays, and so does its clone.
    ("cp .env.example .env\nuv pip install -e .", "pip install -e .", [True, True]),
    ("pip install -e .\ncd ..", "uv sync", [True, True]),
])
def test_a_clone_goes_with_its_install(first: str, second: str, runs: list[bool]) -> None:
    clone = "git clone https://github.com/x/foo\ncd foo\n"
    ways = [f"### {'uv' if 'uv ' in w else w.split()[0]}\n\n{_sh(clone + w)}" for w in (first, second)]
    assert _runs("# foo\n\n## Install\n\n" + "".join(ways)) == runs


def test_one_of_two_clones_stays() -> None:
    clone = "git clone https://github.com/x/foo\ncd foo\n"
    md = _sh(f"{clone}uv sync") + "Or with pip:\n\n" + _sh(f"{clone}pip install -e .", "uv run foo x")
    assert [s.script for s in _steps(md)] == [clone, None, "uv run foo x\n"]


@pytest.mark.parametrize(("above", "code", "expected"), [
    ("## Install", "make html\nmake upload   # opens it", False),
    ("## Install", "# Build, and publish to TestPyPI\nmake build\nmake upload", True),
    ("## Install", "# Upload to PyPI\nmake upload\ndemo run", False),
    ("### Building Documentation Locally", "pip install -r docs/requirements.txt\njust docs-all", True),
    ("### Building Documentation Locally", "demo build", False),
    ("### Building your documentation", "just all", False),
    ("## Install\n\nDevelopment, from `python/` in the repository:", "uv sync", True),
    ("## Install\n\nDevelopment builds of it:", "pip install acme", False),
])
def test_tasks_that_say_they_are_for_contributors(above: str, code: str, expected: bool) -> None:
    [block] = parse(f"# Demo\n\n{above}\n\n{_sh(code)}")
    assert block_for_contributors(block) is expected


@pytest.mark.parametrize(("above", "left", "expected"), [
    ("## Install", "pytest -q", True), ("## Install", "make test", True), ("## Install", "tox", True),
    ("## Install", "python -m build", False), ("## Install", "uv run pytest \\\n  -p x tests/", True),
    ("## Install", "ruff check .\nmypy src\npytest", True), ("## Notes", "bash tests/demo.sh", True),
    ("## Install\n\nYou can run the tests, too.", "pytest", True),
    # Something for users comes after it, or it is theirs.
    ("## Install", "pytest\ndemo run", False), ("## Install", "demo test", False),
    ("## Install", "make", False),
    ("## Install", "make install", False), ("## Usage", "python tests/demo.py", False),
    ("## Quickstart", "make test", False), ("## Install\n\nRun your tests with it:", "pytest", False),
    # Whoever has just installed it is to see whether it works.
    ("## Verify the install", "pytest", False), ("## Install", "pytest   # make sure it works", False),
    ("## Install\n\nCheck that it works:", "make test", False),
])
def test_what_is_left_of_a_block_is_work_on_the_project(above: str, left: str, expected: bool) -> None:
    [block] = parse(f"# Demo\n\n{above}\n\n{_sh('git clone https://github.com/x/demo' + chr(10) + left)}")
    assert leaves_its_work(block, left, {"demo"}) is expected
    assert not leaves_its_work(block, left, {"pytest-demo"})  # its readers run tests, too
    [block] = parse(f"# Demo: coverage for tests\n\n{above}\n\n{_sh(left)}")
    assert not leaves_its_work(block, left, {"demo"})


def test_a_linter_alone_may_be_on_the_readers_code() -> None:
    [block] = parse(f"# Demo\n\n## Usage\n\n{_sh('pip install demo' + chr(10) + 'mypy .')}")
    assert not leaves_its_work(block, "mypy .", {"demo"})
    [block] = parse(f"# Demo\n\n## Install\n\n{_sh('pip install -e .' + chr(10) + 'python -m build')}")
    assert leaves_its_work(block, "python -m build", {"demo"})
