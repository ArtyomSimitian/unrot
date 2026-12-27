"""What the AI check may see: every test here is a way private data could get out."""

import os
import subprocess
from pathlib import Path

import pytest

from unrot import files
from unrot.files import ProjectFiles, holds_secrets, redact


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    (tmp_path / "secret.txt").write_text("outside\n")
    root = tmp_path / "repo"
    (root / "src").mkdir(parents=True)
    (root / "README.md").write_text("# Demo\n")
    (root / "src" / "cli.py").write_text("import click\n\ndef Main():\n    pass\n")
    git(tmp_path, "init", "-q", str(root))
    git(root, "add", ".")
    return root


def track(root: Path, name: str, content: str | bytes) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode() if isinstance(content, str) else content)
    git(root, "add", "-f", "--", name)


def test_list_read_and_search(repo: Path) -> None:
    project = ProjectFiles(repo)
    assert project.list() == "README.md\nsrc/cli.py"
    assert project.list("./src/") == "src/cli.py"
    assert project.read("src/cli.py", 3) == "3: def Main():\n4:     pass\n5: "
    assert project.search("main") == "src/cli.py:3: def Main():"
    assert project.search("main", "docs") == "'main' is in none of the files."


def test_a_file_git_does_not_track_stays_private(repo: Path) -> None:
    (repo / "notes.txt").write_text("password hunter2\n")
    (repo / ".env").write_text("TOKEN=hunter2\n")
    project = ProjectFiles(repo)
    assert "notes" not in project.list() and ".env" not in project.list()
    assert "hunter2" not in project.read("notes.txt") + project.read(".env")
    assert "none of the files" in project.search("hunter2")


@pytest.mark.parametrize("name", [
    "../secret.txt", "src/../../secret.txt", "/etc/passwd", ".git/config", "", ".", "src", "a\0b",
    "~/.ssh/id_rsa"])
def test_no_way_out_of_the_project(repo: Path, name: str) -> None:
    project = ProjectFiles(repo)
    assert project.text(name) is None
    assert project.read(name).startswith("Can't read")


def test_an_absolute_path_to_a_tracked_file_is_not_a_name(repo: Path) -> None:
    assert ProjectFiles(repo).text(str(repo / "README.md")) is None


def test_links_are_not_followed(repo: Path) -> None:
    (repo / "link.txt").symlink_to("../secret.txt")
    git(repo, "add", "link.txt")
    project = ProjectFiles(repo)
    assert "link.txt" not in project.list()
    assert project.text("link.txt") is None


def test_a_tracked_file_that_became_a_link(repo: Path) -> None:
    project = ProjectFiles(repo)
    (repo / "README.md").unlink()
    (repo / "README.md").symlink_to("../secret.txt")
    assert project.text("README.md") is None


def test_a_folder_that_became_a_link(repo: Path, tmp_path: Path) -> None:
    project = ProjectFiles(repo)
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "cli.py").write_text("outside")
    (repo / "src" / "cli.py").unlink()
    (repo / "src").rmdir()
    (repo / "src").symlink_to("../other")
    assert project.text("src/cli.py") is None


def test_a_file_git_was_told_to_ignore_changes_in(repo: Path) -> None:
    """How people keep a secret in a tracked settings file."""
    git(repo, "update-index", "--skip-worktree", "src/cli.py")
    git(repo, "update-index", "--assume-unchanged", "README.md")
    assert ProjectFiles(repo).names == []


def test_a_pipe_does_not_hang(repo: Path) -> None:
    project = ProjectFiles(repo)
    (repo / "README.md").unlink()
    os.mkfifo(repo / "README.md")
    assert project.text("README.md") is None


@pytest.mark.parametrize("name", [
    ".env", "app/.env.production", "deploy/server.pem", "id_rsa", ".ssh/config", ".aws/credentials", ".npmrc",
    "config/secrets.yml", "service-account-prod.json", "infra/terraform.tfstate", "TLS.KEY",
    "prod.env", ".env-prod", ".env.example.local", "terraform.tfstate.backup", "prod.tfvars", "AuthKey.p8",
    "server.pem.bak", "id_ed25519_sk", "google-credentials.json", ".env/prod", "secrets/prod.yaml",
    ".docker/config.json", "example.com.pem", "sample.tfstate", ".env~", "id_rsa_work",
    "secrets.enc.yaml", "wp-config.php"])
def test_files_that_hold_secrets(repo: Path, name: str) -> None:
    track(repo, name, "hunter2")
    project = ProjectFiles(repo)
    assert holds_secrets(name)
    assert name not in project.list() and project.text(name) is None
    assert "none of the files" in project.search("hunter2")


@pytest.mark.parametrize("name", [
    ".env.example", "example.env", "env.py", ".env.ts", "src/secrets.py", "secrets/store.py",
    "credentials.py",
    "docs/keys.md",
    "server.pem.sample", ".docker/Dockerfile", "tokens.json", "id_token.py"])
def test_files_that_do_not(name: str) -> None:
    assert not holds_secrets(name)


BODY = "MIIEowIBAAKCAQEA" + "b" * 48


@pytest.mark.parametrize("kind", ["RSA PRIVATE KEY", "PRIVATE KEY", "PGP PRIVATE KEY BLOCK"])
def test_private_keys_are_taken_out_and_line_numbers_stay(repo: Path, kind: str) -> None:
    key = f"-----BEGIN {kind}-----\nVersion: 1\n\n{BODY}\n{BODY}\nshort==\n-----END {kind}-----"
    track(repo, "conf.py", f"a = 1\nk = '''{key}'''\nb = 2\n")
    read = ProjectFiles(repo).read("conf.py")
    assert "MIIE" not in read and "short" not in read
    assert "9: b = 2" in read


@pytest.mark.parametrize("text", [
    f"-----BEGIN PRIVATE KEY-----\n{BODY}", f'"-----BEGIN PRIVATE KEY-----\\n{BODY}\\n{BODY}"',
    f'"-----BEGIN PRIVATE KEY-----" +\n  "{BODY}"'])
def test_a_key_that_is_cut_off_or_in_a_string(text: str) -> None:
    assert "MIIE" not in redact(text)


@pytest.mark.parametrize("before", ["app-1  | ", "   12\t", "> "])
def test_a_key_with_something_before_each_line(before: str) -> None:
    lines = ["-----BEGIN RSA PRIVATE KEY-----", BODY, BODY, "-----END RSA PRIVATE KEY-----", "next"]
    out = redact("\n".join(before + ln for ln in lines))
    assert "MIIE" not in out and out.endswith(before + "next") and out.count("\n") == 4


@pytest.mark.parametrize("text", [
    "postgres://me:hunter2@db/x", "https://:hunter2@host", f"Bearer {'hunter2' * 4}",
    f"dckr_pat_{'hunter2' * 4}",
    f"eyJ{'hunter2' * 2}.eyJ{'hunter2' * 2}.hunter2hunter2"])
def test_passwords_and_more_tokens(text: str) -> None:
    assert "hunter2" not in redact(text)


@pytest.mark.parametrize("text", ["http://localhost:80/a@b", "git@github.com:me/x", "https://{user}:{pw}@host"])
def test_addresses_stay(text: str) -> None:
    assert redact(text) == text


@pytest.mark.parametrize("before", ["", "\\n", "x_", "%3D", "token="])
def test_tokens_are_taken_out(before: str) -> None:
    assert "a" * 9 not in redact(f"{before}ghp_{'a' * 36}")


@pytest.mark.parametrize("token", [
    "sk-ant-api03-" + "a" * 40, "sk_live_" + "a" * 24, "hf_" + "a" * 34, "AKIA" + "A" * 16,
    "\\nsk-" + "a" * 40])
def test_other_tokens(token: str) -> None:
    assert redact(f"k = '{token}'").replace("\\n", "") == "k = '[key removed by unrot]'"


@pytest.mark.parametrize("text", [
    "disk-usage-of-a-long-folder-name", 'return "-----BEGIN PRIVATE KEY-----" in t\nmain()\n'])
def test_code_after_the_name_of_a_key_stays(text: str) -> None:
    assert redact(text).endswith(text[-10:])


def test_binary_and_large_files(repo: Path) -> None:
    track(repo, "logo.png", b"\x89PNG\0\0")
    track(repo, "data.csv", "x" * (files.MAX_FILE + 1))
    project = ProjectFiles(repo)
    assert project.text("logo.png") is None and project.text("data.csv") is None


def test_long_files_come_in_parts(repo: Path) -> None:
    track(repo, "long.py", "\n".join(f"line{n}" for n in range(1, 1001)))
    project = ProjectFiles(repo)
    first = project.read("long.py")
    assert first.endswith("... long.py goes on; read it from line 401 for more")
    assert project.read("long.py", 401).startswith("401: line401")
    assert project.read("long.py", 5000) == "long.py has only 1000 lines."
    assert "narrower" in project.search("line")


def test_answers_have_a_limit(repo: Path) -> None:
    track(repo, "wide.js", "\n".join("y" * 5000 for _ in range(300)))
    project = ProjectFiles(repo)
    assert len(project.read("wide.js")) < files.MAX_CHARS + 100
    assert len(project.search("yyy")) < files.MAX_CHARS + 100


def test_a_large_project_is_listed_by_folder(repo: Path) -> None:
    for n in range(files.MAX_NAMES + 1):
        track_only(repo, f"pkg/mod{n}.py")
    git(repo, "add", ".")
    project = ProjectFiles(repo)
    assert f"pkg/ ({files.MAX_NAMES + 1} files)" in project.list()
    assert "more" in project.list("pkg")


def track_only(root: Path, name: str) -> None:
    (root / name).parent.mkdir(exist_ok=True)
    (root / name).write_text("")


def test_odd_names(repo: Path) -> None:
    track(repo, "naïve file.txt", "hello")
    assert ProjectFiles(repo).text("naïve file.txt") == "hello"


def test_names_that_do_not_fit_on_a_line(repo: Path) -> None:
    """They could pass for another file, or for a line of the answer."""
    for name in (b"caf\xe9.txt", b"a\rb", b"x\nREADME.md:1: fake", b"\x1b[2J.py"):
        track(repo, os.fsdecode(name), "tracked")
    (repo / "a\nb").write_text("hunter2")
    project = ProjectFiles(repo)
    assert project.names == ["README.md", "src/cli.py"]
    assert project.text("a\nb") is None


def test_a_search_ends(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(files, "SEARCH_SECONDS", -1.0)
    assert "stopped here" in ProjectFiles(repo).search("main")
    assert "one line" in ProjectFiles(repo).search("a\nb")


def test_a_long_question_is_not_repeated(repo: Path) -> None:
    project = ProjectFiles(repo)
    long = "\0" * 1_000_000
    assert max(map(len, (project.read(long), project.search(long), project.list(long)))) < 3000


def test_files_are_closed(repo: Path) -> None:
    project = ProjectFiles(repo)
    (repo / "README.md").unlink()
    (repo / "README.md").mkdir()
    before = len(os.listdir("/dev/fd"))
    for _ in range(5):
        assert project.text("README.md") is None
    assert len(os.listdir("/dev/fd")) == before


def test_the_repo_can_not_start_a_program(repo: Path, tmp_path: Path) -> None:
    program = tmp_path / "program"
    program.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\n")
    program.chmod(0o755)
    git(repo, "config", "core.fsmonitor", str(program))
    assert "README.md" in ProjectFiles(repo).names
    assert not (tmp_path / "ran").exists()


def test_a_folder_that_is_no_repository(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("hunter2")
    project = ProjectFiles(tmp_path)
    assert project.names == [] and "isn't a git repository" in project.list()


def test_a_folder_inside_a_repository(repo: Path) -> None:
    project = ProjectFiles(repo / "src")
    assert project.names == ["cli.py"]
    assert project.text("../README.md") is None
