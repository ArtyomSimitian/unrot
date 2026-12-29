"""What unrot does so that its shell is like a reader's terminal, without Docker."""

import os
import subprocess
from pathlib import Path

import pytest

from unrot.runner import (_NEW_IN_TERMINAL, _OPEN_BASHRC, _READS, MAX_OUTPUT, _as_in_a_terminal, _reread,
                          _scripts_run, asks_again, came_to, ends_itself, questions, took_no)

DEBIAN = """# ~/.bashrc

# If not running interactively, don't do anything
case $- in
    *i*) ;;
      *) return;;
esac
"""
ROOT = """# ~/.bashrc

[ -z "$PS1" ] && return
"""


def _bash(home: Path, script: str) -> str:
    r = subprocess.run(["bash", "--norc", "-c", script], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                       capture_output=True, text=True, check=False)
    return r.stdout + r.stderr


@pytest.mark.parametrize("guard", [DEBIAN, ROOT])
def test_only_unrots_shell_gets_past_the_guard(tmp_path: Path, guard: str) -> None:
    rc = tmp_path / ".bashrc"
    rc.write_text(guard + "echo read\n")
    assert _bash(tmp_path, "__unrot_terminal=,i; source ~/.bashrc") == ""
    assert _bash(tmp_path, _OPEN_BASHRC) == ""
    ours = "readonly __unrot_terminal=,i\n"
    assert _bash(tmp_path, f"{ours}source ~/.bashrc") == "read\n"
    # A script that sources it gets nothing, as at the reader's.
    assert _bash(tmp_path, "source ~/.bashrc") == _bash(tmp_path, f"{ours}bash -c 'source ~/.bashrc'") == ""
    before = rc.read_text()
    _bash(tmp_path, _OPEN_BASHRC)
    assert rc.read_text() == before


@pytest.mark.parametrize("other", [
    "case $- in\n    *i*) ;;\n      *) return;;\n    esac\nA=1\n",  # at the start of the file, and indented
    "\ncase $- in\n    *i*) ;;\n      *) return;;\n  esac\necho a\ncase $1 in\n  a) ;;\nesac\n",
    "\ncase $- in\n    *i*) ;;\n      *) exit;;\nesac\n", "\n[ -z \"$PS1\" ] && return 1\n", "alias a=b", "",
])
def test_another_bashrc_stays_as_it_is(tmp_path: Path, other: str) -> None:
    (tmp_path / ".bashrc").write_text(other)
    assert _bash(tmp_path, _OPEN_BASHRC) == "" and (tmp_path / ".bashrc").read_text() == other


def test_a_home_without_a_bashrc(tmp_path: Path) -> None:
    assert _bash(tmp_path, _OPEN_BASHRC) == "" and not list(tmp_path.iterdir())


@pytest.mark.parametrize("script", [
    "source ~/.bashrc", ". ~/.profile", 'echo a >> ~/.bashrc && source "$HOME/.bashrc" && nvm install 22',
    "exec $SHELL", 'exec "$SHELL"', "exec bash -l  # a new shell", "exec -l $SHELL", "exec /bin/bash --login",
    "if a; then source ~/.bashrc; fi", "f() {\n  exec bash\n}", "a && \\\n  source ~/.bashrc",
])
def test_commands_for_somebody_at_a_terminal(script: str) -> None:
    there, replaced = _as_in_a_terminal(script)
    assert len(replaced) == 1 and there.count("\n") == script.count("\n")
    assert there.replace(replaced[0][1], replaced[0][0]) == script
    assert subprocess.run(["bash", "-n", "-c", there], capture_output=True, check=False).returncode == 0


@pytest.mark.parametrize("script", [
    "cat > start.sh <<'EOF'\nexport A=1\nexec bash\nEOF", "echo 'a\nexec bash\n'", "# source ~/.bashrc",
    "echo hi  # then; exec bash", "echo and then exec bash", "echo \\\nexec bash", "(source ~/.bashrc)",
    'echo "a; exec bash"', "exec zsh", "exec bash run.sh", "exec bash -c x", "source ~/.zshrc", "exec 3>&1",
])
def test_other_commands_stay_as_they_are(script: str) -> None:
    assert _as_in_a_terminal(script) == (script, [])


def test_startup_files_are_read_as_at_a_terminal(tmp_path: Path) -> None:
    rc = tmp_path / ".bashrc"
    rc.write_text("echo $missing read\n[ -d /nope ] && A=1\n")

    def run(script: str) -> str:
        return _bash(tmp_path, f"trap 'echo failed' ERR; {_as_in_a_terminal(script)[0]}\necho $? on $-")
    # That its last line says no is no failure, nor is a variable that isn't there.
    assert run("source ~/.bashrc") == "read\n0 on hBc\n"
    assert run("set -eu\nsource ~/.bashrc") == "read\n0 on ehuBc\n"
    assert run("exec $SHELL") == "read\n0 on hBc\n"
    assert run("exec bash -l") == "0 on hBc\n"  # there is no ~/.profile
    (tmp_path / ".profile").write_text("echo profile\n")
    assert run("exec bash -l") == "profile\n0 on hBc\n"
    (tmp_path / ".bash_profile").write_text("echo first\n")
    assert run("exec bash -l") == "first\n0 on hBc\n"
    rc.unlink()
    said = run("source ~/.bashrc")
    assert "No such file" in said and "failed" in said


def test_a_tool_that_a_new_terminal_has(tmp_path: Path) -> None:
    rc, first, last = tmp_path / ".bashrc", tmp_path / "block_1", tmp_path / "block_2"
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "demo").write_text("#!/bin/sh\necho works\n")
    (tmp_path / "bin" / "demo").chmod(0o755)
    adds = f"{DEBIAN}export PATH=~/bin:$PATH FOO=theirs; cd /\n[ -d /nope ] && A=1\n"

    def written(file: Path, at: int, text: str = "") -> None:
        file.write_text(text)
        os.utime(file, (at, at))

    def has(tool: str = "demo") -> str:
        return _bash(tmp_path, f"set -- {first} {last} {tool}\n{_NEW_IN_TERMINAL}")
    written(first, 10)
    written(last, 30)
    written(rc, 20, adds)
    assert _bash(tmp_path, _OPEN_BASHRC) == ""
    os.utime(rc, (20, 20))
    assert has() == ".bashrc\n" and has("other") == has("ls") == ""
    # Before a step below "Open a new terminal": all that the blocks so far wrote, but nothing older.
    assert _bash(tmp_path, f"set -- {first} '' ''\n{_NEW_IN_TERMINAL}") == ".bashrc\n"
    assert _bash(tmp_path, f"set -- {last} '' ''\n{_NEW_IN_TERMINAL}") == "\n"
    # Not one that the image had, or that the step itself wrote: whoever pastes that gets the error, too.
    os.utime(rc, (5, 5))
    assert has() == ""
    os.utime(rc, (40, 40))
    assert has() == ""
    os.utime(rc, (5, 5))
    written(tmp_path / ".zshrc", 20, adds)
    assert has() == ""
    written(tmp_path / ".profile", 20, "demo2() { :; }\n")
    assert has("demo2") == ".profile\n" and has() == ""
    written(tmp_path / ".bash_profile", 5)  # bash reads only this one, then
    assert has("demo2") == ""
    written(rc, 20, "exec sleep 0\ndemo() { :; }\n")
    assert has() == ""
    # The folder, the variables and the environment that is active stay.
    rc.write_text("export PATH=~/bin:$PATH FOO=theirs NEW=1; cd /\n")
    (tmp_path / "work").mkdir()
    assert _bash(tmp_path, "cd ~/work; export FOO=mine VIRTUAL_ENV=~/venv PATH=~/venv/bin:$PATH\nset -u\n"
                 f"{_reread(['.bashrc'])}\ndemo; echo $FOO $NEW $PWD ${{PATH%%:*}} $-") == (
        f"works\nmine 1 {tmp_path}/work {tmp_path}/venv/bin huBc\n")
    assert _bash(tmp_path, f"{_reread(['.bashrc'])}\necho $PATH") == f"{tmp_path}/bin:/usr/bin:/bin\n"


def _said(round_: str) -> bytes:
    return (round_ * (2 * MAX_OUTPUT // len(round_))).encode()[-MAX_OUTPUT:]


@pytest.mark.parametrize("round_", [
    "Please answer yes or no.\n", "Continue? [y/n] ", "1) install\n2) quit\nInvalid option. Try again.\n",
    "\x1b[31mInvalid input\x1b[0m\n",
])
def test_a_question_over_and_over(round_: str) -> None:
    assert asks_again(_said(round_))
    assert not asks_again(_said(round_)[:-9000])  # not that often yet
    assert not asks_again(b"Working\n" + _said(round_)[8:])  # only a part of it


@pytest.mark.parametrize("said", [
    _said("Waiting for the database ...\n"), _said("."), _said("y\n"), _said("Invalid option: --fast\n"),
    "".join(f"Please enter {n}\n" for n in range(9999)).encode()[-MAX_OUTPUT:], b"",
])
def test_other_output_that_repeats(said: bytes) -> None:
    assert not asks_again(said)


def test_scripts_with_a_question() -> None:
    assert _scripts_run("cd a && ./install.sh -y | tee log; bash -x tools/setup.sh b; sudo sh ./x.sh") == [
        "./install.sh", "tools/setup.sh", "./x.sh"]
    assert _scripts_run("bash -c './x.sh'; install.sh; echo ./a.sh; python x.py; bash") == []
    for line in ('read -p "Go on? " x', "  read -rp 'Name: ' NAME", 'if read -n 1 -r -p "a" b; then'):
        assert len(questions(f"set -e\n{line}\n")) == 1 and _READS.search(line), line
    for line in ("while read -r line; do", "# read -p 'a' b", 'thread -p 80', "mkdir -p a"):
        assert not questions(line), line
    assert _READS.search("select x in a b; do") and not _READS.search("# read x\nreadlink a")


def test_the_words_of_a_question() -> None:
    source = """read -p "Go on, \\"$USER\\"? [y/N] " x
read -rp 'It'"'"'s? ' y\nread -p Name: z
read -p $'Which\\none? ' a\nread -p "$ask" b\nread -n 1 -p "Two
lines? " c\n"""
    assert questions(source) == ['Go on, \\"$USER\\"? [y/N] ', "It", "Name:", "Which\\none? ", "$ask",
                                 "Two\nlines? "]


def test_whether_a_script_came_to_its_question() -> None:
    assert came_to(["Use $dir or ${other}? [y/N] "], "a\r\nUse /tmp or /b? \x1b[1m[y/N] \r\n")
    assert came_to(["No", "Go on? "], "Go on? \r\n")
    assert not came_to(["Drop all data? "], "started\r\n")
    assert not came_to(["$ask", "$1: ", "x"], "$ask $1: x\r\n")  # nothing to tell it by


@pytest.mark.parametrize(("source", "ends"), [
    ("if a; then\n  cp b c\n  echo 'Fill it in.'\n  exit 1\nfi\nread -p 'Go? ' x", True),
    ("[ -f c ] || { echo 'Fill it in.'; exit 1; }\nread -p 'Go? ' x", True),
    ("echo 'Fill it in.'\ncp b c\n\nexit 1", True),
    ("if a; then\n  echo 'Fill it in.'\nfi\nread -p 'Go? ' x\nexit 1", False),
    ("echo 'Fill it in.'\nread -p 'Go? ' x\nexit 1", False),
    ("echo 'Fill it in.'\ncp a b || { echo no; exit 1; }\nread -p 'Go? ' x", False),
    ("echo 'Something else.'\nexit 1", False),
])
def test_a_script_that_says_that_it_ends(source: str, ends: bool) -> None:
    assert ends_itself(source, "Hi\nFill it in.\n") is ends
    assert not ends_itself(source, "\n")


def test_a_script_that_takes_silence_for_a_no() -> None:
    assert took_no("read -p 'Get it? [y/N] ' x", "")
    assert took_no("echo -n 'Get it? [y/N] '; read x", "Get it? [y/N] skipped\n")
    assert not took_no("read -p 'Get it? [Y/n] ' x", "")
    assert not took_no("echo 'Say [y/N]'", "Say [y/N]\n")
