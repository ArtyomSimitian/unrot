"""Verdict reasons: SSH remotes, missing tools, the README's verdict."""

import pytest

from unrot.verdict import COULDNT_VERIFY, installs, is_ssh_git, missing_tool, readme_verdict


@pytest.mark.parametrize("command", [
    "git clone git@github.com:example/x.git",
    "git clone --depth 1 git@gitlab.com:org/repo.git dest",
    "cd src && git -C . clone ssh://git@github.com/example/x.git",
    "git submodule add git@github.com:org/lib.git lib",
    "git fetch git+ssh://host/repo main",
    "/usr/bin/git pull me@host.example:repo.git",
    "git clone 'git@github.com:example/x.git'  # comment",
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
    "scp git@host:file .",
    "git clone 'unclosed",
])
def test_not_ssh_git_commands(command: str) -> None:
    assert not is_ssh_git(command)


def test_words_not_commands() -> None:
    # A known limit: words are matched, not parsed commands, so an `echo` of
    # an SSH clone counts too. It only matters if that line is the one failing.
    assert is_ssh_git("echo git clone git@github.com:x/y")


def test_missing_tool_prefers_the_failing_line() -> None:
    out = (
        "/tmp/unrot/block_1_ab.sh: line 1: foo: command not found\n"
        "/tmp/unrot/block_1_ab.sh: line 3: uv: command not found\n"
    )
    assert missing_tool(out, 3) == "uv"
    assert missing_tool(out, 2) == "foo"
    assert missing_tool(out, None) == "foo"
    assert missing_tool("sh: 1: poetry: not found\n", None) == "poetry"
    assert missing_tool("ls: cannot access 'x': No such file or directory\n", 1) is None
    # Only bash's own message counts, not a line that merely says it.
    assert missing_tool("hint: uv: command not found? see docs\n", None) is None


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
])
def test_installs(tool: str, text: str) -> None:
    assert installs(tool, text)


@pytest.mark.parametrize(("tool", "text"), [
    ("uv", "pip install uvicorn"),
    ("uv", "uv sync"),
    ("poetry", "poetry install"),
    ("pnpm", "pnpm install"),
    ("uv", ""),
])
def test_does_not_install(tool: str, text: str) -> None:
    assert not installs(tool, text)


def test_readme_verdict() -> None:
    assert readme_verdict(["pass", "fail", COULDNT_VERIFY]) == "fail"
    assert readme_verdict(["pass", COULDNT_VERIFY, "not reached"]) == COULDNT_VERIFY
    assert readme_verdict(["pass", "skipped"]) == "pass"
