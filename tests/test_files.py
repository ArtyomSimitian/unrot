"""What the AI check may see: every test here is a way private data could get out."""

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from unrot import checkout, files
from unrot.checkout import from_local
from unrot.files import ProjectFiles, holds_secrets, private_values, redact
from unrot.second_look import _blank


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


def test_what_git_has_encrypted_stays_private(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / ".gitattributes").write_text(
        "[attr]hidden filter=git-crypt-team\nsrc/*.yml hidden\nsrc/ü* filter=crypt\n*.bin filter=lfs\n")
    for name in ("src/a.yml", "src/ü b.txt", "src/c.bin"):
        track(repo, name, "hunter2\n")
    for _ in range(2):
        assert ProjectFiles(repo).names == ["README.md", "src/c.bin", "src/cli.py"]
        assert ProjectFiles(repo / "src").names == ["c.bin", "cli.py"]
        assert ProjectFiles(repo / "src").text("a.yml") is None
        git(repo, "config", "filter.git-crypt-team.smudge", '"git-crypt" smudge --key-name=team')
    ask = checkout._run_git

    def fails(path: Path, *args: str, **more: Any) -> subprocess.CompletedProcess[bytes]:
        return ask(path, *(("check-attr", "--no-such") if args[0] == "check-attr" else args), **more)
    monkeypatch.setattr(checkout, "_run_git", fails)
    assert ProjectFiles(repo).names == []
    assert "git names none here" in ProjectFiles(repo).list()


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
    "secrets.enc.yaml", "wp-config.php", "prod.env.bak", "dev.env.old", "credentials.csv", "auth.json",
    ".codex/auth.json",
    ".s3cfg", "rclone.conf", ".config/gh/hosts.yml", ".azure/accessTokens.json", "application-secrets.yml",
    "my-secrets.yaml", "id_rsa.txt", "server.key.txt",
    ".gnupg/trustdb.gpg", ".kube/config", ".envrc", ".dev.vars", ".netrc", "_netrc", ".pgpass", ".pypirc",
    ".git-credentials", ".htpasswd", ".dockercfg", ".vault-token", "kubeconfig", "secring.gpg",
    ".terraformrc", ".yarnrc.yml", ".m2/settings.xml", "app/local_settings.py", "a.p12", "a.pfx", "a.jks",
    "a.keystore", "a.kdbx", "a.ppk"])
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
    "server.pem.sample", ".docker/Dockerfile", "tokens.json", "id_token.py", "auth.py",
    "locales/en/auth.json",
    ".github/workflows/scan-secrets.yml", "hosts.yml", ".azure/pipelines/build.yml", "nosecrets.txt"])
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


AWS = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYFAKEFAKE12"
BASIC = "eC1hY2Nlc3MtdG9rZW46ZmFrZQ=="


@pytest.mark.parametrize("text, secret", [
    (f"aws_secret_access_key = {AWS}", AWS), (f'"SecretAccessKey": "{AWS}"', AWS),
    (f"export AWS_SECRET_ACCESS_KEY={AWS}", AWS), (f"aws configure set aws_secret_access_key {AWS}", AWS),
    (f"Authorization: Basic {BASIC}", BASIC), (f"extraheader = AUTHORIZATION: basic {BASIC}", BASIC),
    (f'("Authorization", "Basic {BASIC}")', BASIC), ("AUTHORIZATION: BEARER " + "aB3d" * 10, "aB3d"),
    ("AccountName=x;AccountKey=" + "aB3d" * 21 + "ab==;Endpoint=y", "aB3d"),
    ("ya29.a0" + "aB3d" * 8, "aB3d"), ("1//0g" + "aB3d" * 8, "aB3d"),
    ("//r.example/:_authToken=not-a-real-token-1", "real-token"),
    ('"//r.example/:_authToken": "p%w!d:aB3d,x"', "aB3d"),
    ("https://" + "0123456789abcdef" * 2 + "@github.com/x", "0123"),
    ("postgres://u:p4ss@w0rd@db/x", "w0rd"), ("postgres://u:p4ss/w0rd@db/x", "w0rd"),
    ("postgres://u:p4ss/w0@rd@db/x", "rd")])
def test_keys_told_by_the_name_in_front(text: str, secret: str) -> None:
    assert secret not in redact(text)


@pytest.mark.parametrize("text", [
    "http://localhost:80/a@b", "git@github.com:me/x", "https://{user}:{pw}@host", "http://host:port/a@b",
    "http://[::1]:80/a@b", "https://cdn.example.com:x/react@18", "https://my-organisation-name@dev.azure.com/x",
    "https://$TOKEN@github.com/x", "https://${USER}:${PASS}@host/x", "https://example.com/1//0/a@b",
    "http://a:b,http://c/d@e"])
def test_addresses_stay(text: str) -> None:
    assert redact(text) == text


@pytest.mark.parametrize("value", [
    "os.environ['AWS_SECRET_ACCESS_KEY']", 'os.environ.get("A_LONG_NAME_OF_A_VARIABLE")',
    "${AWS_SECRET_ACCESS_KEY}", "$AWS_SECRET_ACCESS_KEY", "<your-key>", "process.env.SOME_TOKEN",
    '"${{ secrets.SOME_TOKEN }}"', "getTheTokenFromTheKeychain()", "%(key)s"])
@pytest.mark.parametrize("name", [
    "aws_secret_access_key = ", "AccountKey=", "//r.example/:_authToken=", "Authorization: Basic ",
    "Authorization: Bearer "])
def test_code_and_placeholders_stay(name: str, value: str) -> None:
    assert redact(name + value) == name + value


@pytest.mark.parametrize("text", [
    "Authorization: Basic authentication", "Basic internationalization", "the bearer of this",
    "secret access key of your account", "the _authToken setting"])
def test_ordinary_words_stay(text: str) -> None:
    assert redact(text) == text


@pytest.mark.parametrize("piece", [
    "a", " ", "://a:", "://a:b/c", "://a:b@", "://a1", "a1.", "bearer ",
    "authorization: basic a", "_authToken=a", "secret_access_key ", "AccountKey=aB3d", "ya29.", "1//0a"])
def test_a_hostile_text_takes_no_time(piece: str) -> None:
    text = "x://a:b/" + piece * (1_000_000 // len(piece))
    start = time.process_time()
    redact(text)
    assert time.process_time() - start < 5


def test_no_pattern_that_python_3_11_2_gets_wrong() -> None:
    # Up to 3.11.4, `(?:a|b)*+` may end too early, and so blank too little. CI has only a later one.
    for module in Path(files.__file__).parent.glob("*.py"):
        code = re.sub(r"(?m)^\s*#.*", "", module.read_text(encoding="utf-8"))
        assert not re.search(r"(?<!\\)\)(?:[*+]|\{+[\d,]+\}+)\+", code), module.name


def test_values_of_settings(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "DB_PASSWORD=correcthorsebatterystaple\nPIN_TOKEN=4929123412341234\nC=tab-secret-9\t# note\n"
        "REALM=correcthorse\nID=4929123412341235\nPG_PASSWORD=postgres\nPW_KEY=short\n")
    assert private_values(tmp_path) == ["correcthorsebatterystaple", "4929123412341234", "tab-secret-9"]


def test_values_of_settings_beside_the_folder(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    for name in (".env", "dev.env", "notes.txt"):
        (tmp_path / name).write_text(f"KEY=from-{name}-1\n")
    beside = [tmp_path / name for name in (".", ".env", "notes.txt", "gone/.env")]
    assert private_values(tmp_path / "app", beside) == ["from-.env-1"]


@pytest.mark.parametrize("line", [
    "TOKENIZER=sentencepiece", "KEYCLOAK_REALM=companyname", "KEYBOARD=nordiclayout",
    "DB_PASSWORD=wordpress"])
def test_words_that_are_no_secret(tmp_path: Path, line: str) -> None:
    (tmp_path / ".env").write_text(line)
    assert private_values(tmp_path) == []


@pytest.mark.parametrize("name", [
    "PASSWORD", "DB_PASSWORD", "PGPASSWORD", "db.password", "API_KEY", "APIKEY", "SMTP_PASS", "TOKEN_OLD"])
def test_a_password_of_letters(tmp_path: Path, name: str) -> None:
    (tmp_path / ".env").write_text(f"{name}=correcthorsebattery")
    assert private_values(tmp_path) == ["correcthorsebattery"]


@pytest.mark.parametrize("layout", [
    "AWS Secret Access Key [None]: {}", "aws-secret-access-key: {}", "<SecretAccessKey>{}</SecretAccessKey>",
    "--secret-access-key {}", "| AWS_SECRET_ACCESS_KEY | {} |", "`AWS_SECRET_ACCESS_KEY`: `{}`",
    "os.environ['AWS_SECRET_ACCESS_KEY'] = '{}'", "Authorization: Bearer {}(expired)"])
def test_more_layouts(layout: str) -> None:
    assert "aB3d" not in redact(layout.format("aB3d" * 10))


def test_a_private_field_in_code_stays() -> None:
    code = "private _authToken: string | null = null;\nthis._authToken = response.token\n"
    assert redact(code) == code


@pytest.mark.parametrize(("line", "printed"), [
    (r'K="abc\"defghijkl"', ['abc"defghijkl', r'abc\"defghijkl']),
    (r"K='abc\'defghijkl' # x", ["abc'defghijkl"]),
    (r'K="C:\new\\\"dir"', [r'C:\new\"dir', 'C:\new\\"dir']), ('K="not-closed-1', ["not-closed-1"]),
    ('export K="first-line-1\nsecond-line-2"\nL=third-line-3',
     ["first-line-1\nsecond-line-2", "| first-line-1\n| second-line-2", "third-line-3"]),
    ('K="open-1\nL="third-line-3"', ["third-line-3"]), (r'K="line-one\nline-two"', ["line-one\n  line-two"]),
    ("# K=an-old-one", ["an-old-one"]), ("  ## export K='an-old-one' # x", ["an-old-one"]),
    ("K=before-1; export K", ["before-1"]), ("K=`in-ticks-1`", ["in-ticks-1"]),
    ("\ufeffK=after-a-mark", ["after-a-mark"]), ("K= \nL=third-line-3", ["third-line-3"])])
def test_a_value_in_all_its_forms(tmp_path: Path, line: str, printed: list[str]) -> None:
    (tmp_path / ".env").write_text(line, encoding="utf-8")
    values = private_values(tmp_path)
    assert values
    for text in printed:
        for value in values:
            text = text.replace(value, "")
        assert not re.search(r"\w", text)


@pytest.mark.parametrize(("line", "values"), [
    ("export A=x B=secret-value-1", ["x B=secret-value-1", "secret-value-1"]),
    ("A= B=secret-value-1 # c", ["B=secret-value-1", "secret-value-1"]),
    ("A=long-first-1; export B='two words'", ["long-first-1", "two words"]),
    ("set -a; A=secret-value-1", ["secret-value-1"]), ('declare -x A="secret-value-1"', ["secret-value-1"]),
    ("A: secret-value-1", ["secret-value-1"])])
def test_more_settings_and_other_ways_to_write_one(tmp_path: Path, line: str, values: list[str]) -> None:
    (tmp_path / ".env").write_text(line)
    assert {*values} <= set(private_values(tmp_path) or [])


@pytest.mark.parametrize(("line", "value"), [
    ('A={"a": 1, "token": "secret-value-1"}', "secret-value-1"),
    ("""A='[{"b":\n{"token": "correcthorse", "mode": "production"}}]'""", "correcthorse"),
    (r'A="{\"a\": \"secret-value-1\"}"', "secret-value-1")])
def test_a_value_inside_json(tmp_path: Path, line: str, value: str) -> None:
    (tmp_path / ".env").write_text(line)
    found = private_values(tmp_path) or []
    assert value in found and "production" not in found


@pytest.mark.parametrize("line", [
    "# Note: something here", "# Usage: A=x B=other-words", "A=1 # B=other-words", "A=[not-json-at-all]",
    "A=1 or B=other-words"])
def test_what_only_looks_like_one_more_value(tmp_path: Path, line: str) -> None:
    (tmp_path / ".env").write_text(line)
    assert not {"something here", "other-words", "not-json-at-all"} & set(private_values(tmp_path) or [])


def test_a_value_that_is_printed_between_quotes(tmp_path: Path) -> None:
    value = r"""it's-"a\1`$x"""
    (tmp_path / ".env").write_text(f"K={value}\n")
    ask = subprocess.run(["bash", "-c", "export -p | grep ' K='; set | grep ^K=; set -x; : \"$K\""],
                         capture_output=True, text=True, check=True, env={**os.environ, "K": value})
    yaml = value.replace("'", "''")
    printed = [json.dumps(value), f"'{yaml}'", repr({"K": value}), *(ask.stdout + ask.stderr).splitlines()]
    assert len(printed) == 6
    for text in printed:
        assert not re.search("it|a|x", _blank(text, private_values(tmp_path) or []).replace(files.REMOVED, "")
                             .replace("declare -x", ""))


@pytest.mark.parametrize(("env", "printed"), [
    ("# Database ================", "================== 5 passed =================="),
    ("# API_KEY = required", "error: the following arguments are required: name"),
    ("# TOKEN=optional", "[optional]"), ("# see docs: a = some words here", "some words here")])
def test_a_comment_in_the_settings_blanks_no_ordinary_output(tmp_path: Path, env: str, printed: str) -> None:
    (tmp_path / ".env").write_text(f"{env}\n")
    assert _blank(printed * 5, private_values(tmp_path) or []) == printed * 5


def test_a_value_that_is_cut_off_or_encoded(tmp_path) -> None:
    (tmp_path / ".env").write_text("DB_PASSWORD=grün/horse+battery-staple\n")
    values = private_values(tmp_path) or []
    for text in ("gr\\u00fcn/horse+battery-staple", "gr%C3%BCn%2Fhorse%2Bbattery-staple",
                 "gr%C3%BCn/horse%2Bbattery-staple", "grün/horse+battery-st"):
        assert _blank(f"a {text}... b", values) == f"a {files.REMOVED}... b"
    # Another one that begins like it.
    assert _blank("grün/horse+battery-other", values) == "grün/horse+battery-other"
    assert _blank("grün/horse", values) == "grün/horse"  # it could be anything


def test_a_key_in_the_settings_hides_no_other(tmp_path: Path) -> None:
    first, last = "-----BEGIN PRIVATE KEY-----", "-----END PRIVATE KEY-----"
    (tmp_path / ".env").write_text(f'KEY="{first}\n{BODY}\n{last}"\n')
    values = private_values(tmp_path)
    assert values == [f"{first}\n{BODY}\n{last}", BODY]
    # Of the others, only their first line says that they are keys.
    assert "MIIE" not in _blank(f'KEY="{first}\n{BODY}\n{last}"\n{first}\n{BODY[:-1]}c\n{last}', values)


def test_quotes_that_never_close_take_no_time(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("""A="\\\nA='\\"x\n""" * 100_000)
    start = time.process_time()
    private_values(tmp_path)
    # About 2 on a fast machine and 5 on GitHub's; minutes if each line looks through the rest.
    assert time.process_time() - start < 15


@pytest.mark.parametrize("text", [
    "A=1 " * 250_000, 'A="1";' * 150_000, "A= " * 300_000, "A=" + "[" * 500_000 + "]" * 500_000])
def test_a_long_line_of_settings_takes_no_time(tmp_path: Path, text: str) -> None:
    (tmp_path / ".env").write_text(text)
    start = time.process_time()
    private_values(tmp_path)
    assert time.process_time() - start < 5


def test_too_many_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for n in range(2100):
        (tmp_path / f"{n}").mkdir()
        (tmp_path / f"{n}" / ".env").write_text(f"A=value-{n:04}\n")
    monkeypatch.setattr(files, "MAX_VALUES", 2100)
    assert len(private_values(tmp_path) or []) == 2100
    (tmp_path / "node_modules" / "x").mkdir(parents=True)  # doesn't count
    monkeypatch.setattr(files, "MAX_FOLDERS", 2101)  # with the top one
    assert private_values(tmp_path) is not None
    monkeypatch.setattr(files, "MAX_FOLDERS", 2100)
    assert private_values(tmp_path) is None


def test_too_many_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("".join(f"A=value-{n:04}\n" for n in range(files.MAX_VALUES)))
    values = private_values(tmp_path)
    assert values is not None and len(values) == files.MAX_VALUES
    (tmp_path / "b.env").write_text("A=one-more-value\n")
    assert private_values(tmp_path) is None
    (tmp_path / "b.env").unlink()
    monkeypatch.setattr(files, "MAX_SETTINGS", 1000)
    assert private_values(tmp_path) is None


@pytest.mark.parametrize("before", ["", "\\n", "x_", "%3D", "token="])
def test_tokens_are_taken_out(before: str) -> None:
    assert "a" * 9 not in redact(f"{before}ghp_{'a' * 36}")


@pytest.mark.parametrize("token", [
    "sk-ant-api03-" + "a" * 40, "sk_live_" + "a" * 24, "hf_" + "a" * 34, "AKIA" + "A" * 16,
    "\\nsk-" + "a" * 40])
def test_other_tokens(token: str) -> None:
    assert redact(f"k = '{token}'").replace("\\n", "") == "k = '[key removed by unrot]'"


# In two parts: GitHub refuses a push with what looks like a key.
@pytest.mark.parametrize(("start", "rest"), [
    ("gsk_", "aB3d" * 13), ("nvapi-", "aB3d" * 16), ("xai-", "aB3d" * 20), ("pplx-", "aB3d" * 12),
    ("lsv2_pt_", "a1b2" * 8 + "_" + "a1b2c3d4e5"), ("tvly-dev-", "aB3d" * 8), ("shpat_", "a1b2" * 8),
    ("dckr_oat_", "aB3d" * 7), ("gldt-", "aB3d" * 5), ("glcbt-", "64_" + "aB3d" * 5),
    ("sb_secret_", "aB3d" * 8), ("sbp_", "a1b2" * 10), ("lin_api_", "aB3d" * 10), ("figd_", "aB3d" * 10),
    ("ntn_", "1234" * 3 + "aB3d" * 9), ("rubygems_", "a1b2" * 12), ("sntryu_", "a1b2" * 16),
    ("PMAK-", "a1b2" * 6 + "-" + "a1b2" * 8 + "ff"), ("dp.st.", "dev." + "aB3d" * 11),
    ("atlasv1.", "aB3d" * 16), ("r8_", "aB3d" * 9 + "x"), ("dapi", "a1b2" * 8), ("hvs.", "aB3d" * 24),
    ("discord.com/api/webhooks/", "123456789/" + "aB3d" * 17),
    ("github_pat_", "aB3d" * 20), ("glpat-", "aB3d" * 5), ("glrt-", "aB3d" * 5), ("xoxb-", "1234-aB3d" * 3),
    ("xapp-", "1-aB3d" * 3), ("AIza", "aB3d" * 8 + "xyz"), ("pypi-", "aB3d" * 15), ("npm_", "aB3d" * 9),
    ("whsec_", "aB3d" * 8), ("dop_v1_", "a1b2" * 16), ("AGE-SECRET-" + "KEY-1", "Q2W3" * 14),
    ("SG.", "aB3d" * 5 + "." + "aB3d" * 10), ("GOCSPX-", "aB3d" * 7), ("ASIA", "Q2W3" * 4),
    ("hooks.slack.com/services/", "T0000/B0000/" + "aB3d" * 6)])
def test_keys_of_more_services(start: str, rest: str) -> None:
    assert redact(f"TOKEN={start}{rest} # x") == "TOKEN=[key removed by unrot] # x"
    assert redact(f"'\\n{start}{rest}'") == "'\\n[key removed by unrot]'"


@pytest.mark.parametrize("text", [
    "export GROQ_API_KEY=gsk_your_key_here", "NVIDIA_API_KEY=nvapi-...", "pip install xai-sdk pplx-embed",
    "hvs.secrets_engine_of_the_cluster.read()", "hvs.CAESI...", "from dapi import dapi_client_for_the_tests",
    "class r8_unorm_texture_with_a_very_long_name_of_its_own: ...", "ntn_page_id_of_the_table_that_you_share",
    "https://discord.com/api/webhooks/<id>/<token>", "dp.st.width.of.the.inner.box.of.this.widget.in.pixels",
    "gldt-token-name", "sb_secret_<your-key>", "shpat_xxx"])
def test_names_that_begin_like_a_key_stay(text: str) -> None:
    assert redact(text) == text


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


def test_the_repo_can_not_have_git_fetch_from_a_program(repo: Path, tmp_path: Path) -> None:
    # A partial clone gets what it lacks from its remote, and `ext::` is a remote that is a command.
    (repo / ".gitattributes").write_text("*.key filter=x\n")
    git(repo, "add", ".")
    blob = subprocess.run(["git", "-C", str(repo), "rev-parse", ":.gitattributes"], check=True,
                          capture_output=True, text=True).stdout.strip()
    (repo / ".gitattributes").unlink()
    (repo / ".git" / "objects" / blob[:2] / blob[2:]).unlink()
    for name, value in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "far"),
                        ("remote.far.url", f"ext::sh -c touch% {tmp_path}/ran"),
                        ("remote.far.promisor", "true"), ("protocol.ext.allow", "always")):
        git(repo, "config", name, value)
    from_local(repo)
    ProjectFiles(repo)
    assert not (tmp_path / "ran").exists()
