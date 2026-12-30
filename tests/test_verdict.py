"""Verdict reasons: SSH remotes, missing tools, the README's verdict."""

import pytest

from tests.timing import cpu_limit
from unrot.check import is_installer
from unrot.verdict import (COULDNT_VERIFY, before_tool, command_at, installs, installs_repo, is_ssh_git,
                           missing_tool, readme_verdict, ssh_key_missing, uses_repo)


@pytest.mark.parametrize("command", [
    "git clone git@github.com:example/x.git",
    "git clone --depth 1 git@gitlab.com:org/repo.git dest",
    "cd src && git -C . clone ssh://git@github.com/example/x.git",
    "git submodule add git@github.com:org/lib.git lib",
    "git fetch git+ssh://host/repo main",
    "/usr/bin/git pull me@host.example:repo.git",
    "git clone 'git@github.com:example/x.git'  # comment",
    "cd foo;git clone git@github.com:org/repo.git",  # operators need no spaces
    "(git clone git@github.com:org/repo.git)&&cd repo",
    "git clone 2>&1 git@github.com:org/repo.git",
])
def test_ssh_git_commands(command: str) -> None:
    assert is_ssh_git(command)


@pytest.mark.parametrize("command", [
    "git clone https://github.com/example/x.git",
    "git clone https://user@github.com/example/x.git",  # userinfo over https
    "git commit -m 'git@github.com:x'",  # not a remote command
    "git status",
    "git pull",  # the remote may be SSH, but nothing on the line says so
    "ssh git@github.com",
    "git clone ./local && echo git@host:x",
    "git clone ./local; scp git@host:file .",
    "git clone ./local|tee git@host:x",
    "scp git@host:file .",
    "git clone 'unclosed",
])
def test_not_ssh_git_commands(command: str) -> None:
    assert not is_ssh_git(command)


def test_words_not_commands() -> None:
    # A known limit: words are matched, not parsed commands, so an `echo` of
    # an SSH clone counts too. It only matters if that line is the one failing.
    assert is_ssh_git("echo git clone git@github.com:x/y")


DENIED = "git@github.com: Permission denied (publickey).\nfatal: Could not read from remote repository.\n"


@pytest.mark.parametrize(("command", "output"), [
    ("git clone git@github.com:org/repo.git", DENIED),
    ("git clone git@github.com:org/repo.git", "Host key verification failed.\nfatal: Could not read from "
                                              "remote repository.\n"),
    ("git clone ssh://git@host/repo", "ssh: connect to host host port 22: Connection refused\n"),
    ("git clone git@host:repo", "Connection closed by 1.2.3.4 port 22\n"
                                "fatal: Could not read from remote repository.\n"),
    ("git submodule update --init", "Cloning into '/x/lib'...\n" + DENIED),  # the URL is in .gitmodules
    ("git fetch upstream", "me@host: Permission denied (gssapi-with-mic,publickey).\n"),
])
def test_ssh_key_missing(command: str, output: str) -> None:
    assert ssh_key_missing(command, output)


@pytest.mark.parametrize(("command", "output"), [
    ("cd missing && git clone git@github.com:org/repo.git", "cd: missing: No such file or directory\n"),
    ("git clone --bad-flag git@github.com:org/repo.git", "error: unknown option `bad-flag'\n"),
    ("git clone git@github.com:org/repo.git", "fatal: destination path 'repo' already exists\n"),
    ("git clone git@github.com:org/repo.git", "git: command not found\n"),
    ("git clone ./missing", "fatal: Could not read from remote repository.\n"),
    ("make", DENIED),
])
def test_other_failures_are_not_a_missing_ssh_key(command: str, output: str) -> None:
    assert not ssh_key_missing(command, output)


def test_command_at_joins_continuation_lines() -> None:
    lines = ["echo a", "git clone \\", "  git@github.com:org/repo.git", "echo b", "cd x &&", "make", ""]
    joined = (1, "git clone    git@github.com:org/repo.git")
    assert command_at(lines, 2) == command_at(lines, 3) == joined
    assert command_at(lines, 1) == (0, "echo a")
    assert command_at(lines, None) == command_at(lines, 99) == (4, "cd x && make")
    assert command_at([""], None) == (0, "")


def test_missing_tool_is_the_failing_lines() -> None:
    out = (
        "/tmp/unrot/block_1_ab.sh: line 1: foo: command not found\n"
        "/tmp/unrot/block_1_ab.sh: line 3: uv: command not found\n"
    )
    assert missing_tool(out, 3, 127) == "uv"
    assert missing_tool(out, 1, 1) == "foo"
    # Line 2 failed for its own reason: the others handled theirs.
    assert missing_tool(out, 2, 1) is None
    assert missing_tool("/tmp/unrot/block_1.sh: line 2: --name: command not found\n", 2, 127) is None
    assert missing_tool(out, 2, 127) is None
    # No line known: 127 means the last command wasn't found.
    assert missing_tool(out, None, 127) == "uv"
    assert missing_tool(out, None, 1) is None
    assert missing_tool("ls: cannot access 'x': No such file or directory\n", 1, 2) is None
    # Only a shell's own message counts, not a line that merely says it.
    assert missing_tool("hint: uv: command not found? see docs\n", None, 127) is None
    assert missing_tool("hint: uv: command not found\n", None, 127) is None


@pytest.mark.parametrize("output", [
    "sh: 1: uv: not found\n",
    "/bin/sh: 1: uv: not found\n",
    "/bin/sh: 1: uv: not found\r\n",
    "bash: uv: command not found\n",
    "bash: line 1: uv: command not found\n",  # bash -c: not a line of the block
    "./setup.sh: line 9: uv: command not found",
    "/usr/bin/env: 'uv': No such file or directory\n",
    "/usr/bin/env: \u2018uv\u2019: No such file or directory\n",  # in a UTF-8 locale
])
def test_missing_tool_named_by_something_else(output: str) -> None:
    assert missing_tool("ok\n" + output, 2, 127) == "uv"
    assert missing_tool(output, 2, 1) is None  # then it isn't why line 2 failed


def test_a_web_page_piped_into_the_shell_is_no_tool() -> None:
    assert missing_tool("sh: 1: Redirecting...: not found\n", 1, 127) is None


def test_missing_tool_under_sudo() -> None:
    # sudo exits 1, so the message has to be the end of the story.
    assert missing_tool("hi\nsudo: docker: command not found\n", 2, 1) == "docker"
    assert missing_tool("sudo: docker: command not found\n1 test failed\n", 2, 1) is None


def test_missing_tool_survives_a_made_up_line_number() -> None:
    assert missing_tool(f"x: line {'9' * 5000}: uv: command not found\n", 1, 127) is None


@pytest.mark.parametrize(("tool", "text"), [
    ("uv", "pip install uv"),
    ("uv", "curl -LsSf https://astral.sh/uv/install.sh | sh"),
    ("uv", "Install it with `pipx install uv`."),
    ("poetry", "curl -sSL https://install.python-poetry.org | python3 -"),
    ("poetry", "python3 -m pip install --user poetry"),
    ("pnpm", "npm i -g pnpm"),
    ("pnpm", "corepack enable"),
    ("just", "cargo install just"),
    ("jq", "sudo apt-get install -y jq"),
    ("cargo", "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"),
    ("deno", "curl -fsSL https://deno.land/install.sh | sh"),
    ("mytool", "curl -fsSL https://example.com/mytool/install.sh | bash"),
    ("mytool", "curl -fsSL https://example.com/install-mytool.sh -o - | sudo sh"),
    ("uv", "pip install -U pip && pip install uv && uv sync"),
    ("uv", "# pip install uv, if you don't have it"),
    ("uvx", "pipx install uv"),
    ("cargo", "brew install rustup"),
    ("cargo", "Get Rust from https://rustup.rs."),
    ("jq", "apt-get install -y \\\n  curl \\\n  jq"),
    ("pre-commit", "First, install [pre-commit](https://pre-commit.com)."),
])
def test_installs(tool: str, text: str) -> None:
    assert installs(tool, text)


@pytest.mark.parametrize(("tool", "text"), [
    ("uv", "pip install uvicorn"),
    ("uv", "uv sync"),
    ("poetry", "poetry install"),
    ("pnpm", "pnpm install"),
    ("uv", ""),
    ("uv", "pip install demo  # or use uv"),
    ("uv", "pip install demo && uv sync"),
    ("uv", "Run `pip install demo`, then `uv sync`."),
    ("uv", "curl https://x.org/uv.md; curl https://x.org/other.sh | sh"),
    ("cargo", "Requires rustup."),
    ("cargo", "cargo install cargo-watch"),
    ("conda", "pip install anaconda-client"),
])
def test_does_not_install(tool: str, text: str) -> None:
    assert not installs(tool, text)


@pytest.mark.parametrize("text", [
    "pip install " * 20000,
    "install " * 20000,
    "pip install uvicorn " * 20000,
    "https://" + "a" * 200000,
    "https://a " * 20000,
    "https://uv | sh" + " | sh" * 20000,
    "pip" + " " * 200000,
    "x" + " " * 200000 + "uv",
    "uv; " * 20000,
    "| " * 100000 + "uv",
])
def test_installs_takes_linear_time(text: str) -> None:
    # A README can be 5 MiB, and this runs on the host, outside any timeout.
    with cpu_limit(3):  # loose, for slow CI; the old regexes took far longer
        for tool in ("foo", "uv", "uvx", "cargo", "pre-commit"):
            installs(tool, text)


def test_before_tool() -> None:
    assert before_tool("pip install uv && uv sync", "uv") == "pip install uv &&"
    assert before_tool("npm install -g npm", "npm") == ""
    assert before_tool("cd x; sudo uv sync", "uv") == "cd x;"
    assert before_tool("echo $(uv --version)", "uv") == "echo $(uv --version)"


def test_readme_verdict() -> None:
    assert readme_verdict(["pass", "fail", COULDNT_VERIFY]) == "fail"
    assert readme_verdict(["pass", COULDNT_VERIFY, "not reached"]) == COULDNT_VERIFY
    assert readme_verdict(["pass", "skipped"]) == "pass"


@pytest.mark.parametrize(("output", "tool"), [
    ("uv sync\n/bin/sh: 1: uv: not found\nmake: *** [Makefile:2: dev] Error 127\n", "uv"),
    ("uv sync\nmake: uv: No such file or directory\nmake: *** [Makefile:2: dev] Error 127\n", "uv"),
    ("make[1]: poetry: No such file or directory\nmake[1]: *** [Makefile:9: x] Error 127\n"
     "make: *** [Makefile:2: dev] Error 2\n", "poetry"),
    ("/bin/sh: 1: uv: not found\nmake: *** [Makefile:2: dev] Error 1\n", None),  # it failed on something else
    ("cat: uv: No such file or directory\nmake: *** [Makefile:2: dev] Error 1\n", None),
])
def test_missing_tool_inside_make(output: str, tool: str | None) -> None:
    assert missing_tool(output, 1, 2) == tool


@pytest.mark.parametrize("output", [
    # An earlier message is about something else: here .venv/bin/python is what is missing.
    "make: docker: No such file or directory\n.venv/bin/python -m pytest\n"
    "make: .venv/bin/python: No such file or directory\nmake: *** [Makefile:5: t] Error 127\n",
    "make: foo: No such file or directory\nmake: *** [Makefile:5: t] Error 127\npython: can't open 'x'\n",
])
def test_make_failing_on_something_else(output: str) -> None:
    assert missing_tool(output, 1, 2) is None


def test_make_output_is_read_in_linear_time() -> None:
    with cpu_limit(2):
        error = "make: *** [Makefile:2: a] Error 127\n"
        for rest in ("make: " * 9000 + "end", "make: x\r\n" * 6000 + "end", " \n" * 20000 + "x"):
            assert missing_tool(error + rest, 1, 2) is None


@pytest.mark.parametrize(("text", "tool", "found"), [
    ("pip3.12 install uv", "uv", True), ("python3.12 -m pip install uv", "uv", True),
    ("micromamba install uv", "uv", True), ("uv add ruff", "ruff", True), ("winget install uv", "uv", True),
    ("scoop install uv", "uv", True), ("choco install uv", "uv", True), ("sudo pacman -S uv", "uv", True),
    ("After pip install foo, use uv", "uv", False), ("Run pip install foo. Then uv sync", "uv", False),
    ("pip install foo.bar uv", "uv", True),
])
def test_more_ways_to_install_a_tool(text: str, tool: str, found: bool) -> None:
    assert installs(tool, text) is found


@pytest.mark.parametrize(("command", "installer"), [
    ("uv tool install x", True), ("conda create -n x python", True), ("yarn global add x", True),
    ("conda env create -f e.yml", True), ("mamba create -n x", True), ("npm create vite", False),
    ("uv run x", False),
])
def test_installers(command: str, installer: bool) -> None:
    assert is_installer(command) is installer


def test_what_runs_before_a_tool_with_a_variable() -> None:
    assert before_tool("pip install x && FOO=1 uv sync && pip install uv", "uv") == "pip install x &&"


@pytest.mark.parametrize(("text", "tool"), [
    ("curl -fsSL https://bun.sh/install | bash", "bunx"), ("npm i -g bun", "bunx"),
    ("bash Miniconda3-latest-Linux-x86_64.sh -b", "conda"),
    ("bash Miniforge3-$(uname)-$(uname -m).sh", "mamba"),
    ("brew install miniconda", "conda"),
])
def test_other_ways_to_get_bunx_and_conda(text: str, tool: str) -> None:
    assert installs(tool, text)


@pytest.mark.parametrize(("text", "found"), [
    ("pip install .", True), ("pip install -e .", True), ('uv pip install -e ".[dev,test]"  # x', True),
    ("pipx install ./ && x", True), ("npm install -g .", True),
    ("pip install x", False), ("pip install -r requirements.txt", False), ("pip install ./sub", False),
    ("Run pip install x.", False), ("cp a .", False),
])
def test_installs_the_repo_itself(text: str, found: bool) -> None:
    assert installs_repo(text) is found


def test_many_open_brackets_are_no_folder() -> None:
    with cpu_limit(1):
        assert not installs_repo("pip install" + " .[ x" * 30_000)
    assert installs_repo("pip install x[ .[a,b]")


def test_git_lfs_is_a_tool_of_its_own() -> None:
    error = "git: 'lfs' is not a git command. See 'git --help'.\n"
    assert missing_tool(error, 1, 1) == "git-lfs"
    assert missing_tool(error + "\nThe most similar command is\n\tlog\n", 1, 1) == "git-lfs"
    assert missing_tool(error + "boom\n", 2, 1) is None  # an earlier line, handled


def test_who_works_in_the_repo() -> None:
    assert uses_repo("git clone https://x.dev/demo") and uses_repo("git clone URL --bare\n\npip install -e .")
    assert not uses_repo("As in `git clone URL --bare`.")  # it has no files to work with
    with cpu_limit(2):
        assert not uses_repo("git clone x --bare " * 40_000)
