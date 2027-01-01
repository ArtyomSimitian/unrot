"""Output checks (design doc 3.4), without Docker."""

from __future__ import annotations

import pytest

from tests.timing import cpu_limit
from unrot.check import (NEAR_LINES, compare, compare_help, fails_as_shown, is_installer, normalize,
                         only_asks_help)
from unrot.parser import parse
from unrot.planner import prepare_all


def _shown(*lines: str) -> list[tuple[int, str]]:
    return [(10 + i, line) for i, line in enumerate(lines)]


# -- masking -------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("requests 2.31.0", "requests 2.32.3"),
        ("Python 3.12.1", "Python 3.13.0rc1"),
        ("tool v1.2", "tool v10.20.30"),
        ("pkg-2.0.0-beta.1 installed", "pkg-3.1.4 installed"),
        ("Saved to /home/alice/project/out.txt", "Saved to /tmp/unrot-x/out.txt"),
        ("cd ~/src/demo", "cd ~/work/demo"),
        ("commit 3f2a9c1", "commit 0b7e44d1aa"),
        ("id 123e4567-e89b-12d3-a456-426614174000", "id 00000000-0000-4000-8000-0000000000ab"),
        ("built 2024-01-02T03:04:05Z", "built 2026-12-21 19:40"),
        ("Sun Dec 21 19:40:00 UTC 2026", "Mon Jan  5 08:01:02 UTC 2026"),
        ("at 12:30", "at 9:05:59"),
        ("Sun Dec 21 19:40:00 UTC 2024", "Mon Jan  5 08:01:02 UTC 2026"),
        ("Sun Dec 21 07:40:00 PM PST 2024", "Mon Jan  5 08:01:02 AM +03 2026"),
        ("done in 0.12s", "done in 3 ms"),
        ("took 1m2s", "took 45s"),
        ("added 3 packages in 2 seconds", "added 3 packages in 10s"),
        ("download (62 kB)", "download (1.2 MB)"),
        ("a   b\t c  ", "a b c"),
        ("PATH=/usr/bin:/bin", "PATH=/home/me/bin:/usr/local/bin:/bin"),
        ("5.6 kb of 12 mb", "7.1 kb of 9.5 mb"),
        ("Today is 3 March 2024.", "Today is 27 December 2026."), ("due 1st May", "due 22nd Aug"),
        ("Sunday, 27 Dec 2026", "Monday, December 28, 2026"), ("since May 2024", "since December 2026"),
        ("2026-12-27 (Sunday)", "2026-12-28 (Monday)"), ("Sunday 1/2/2026", "Friday 2/2/2026"),
        ("The year is 2024", "The year is 2026"),
        ("(c) 2024 Demo", "(c) 2026 Demo"), ("Copyright (c) 2024 Demo", "Copyright (c) 2026 Demo"),
        ("Copyright 2024", "Copyright 2026"), ("\u00a92024 Demo", "\u00a92026 Demo"),
        ("Year: 2024", "Year: 2026"),
    ],
)
def test_masked_lines_compare_equal(a: str, b: str) -> None:
    assert normalize(a) == normalize(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("Hello, world!", "Hello, World!"),
        ("2", "3"),  # plain numbers are real output
        ("12345678", "87654321"),  # all digits: not a hex id
        ("defaced", "effaced"),  # all letters: a word, not a hex id
        ("see https://example.com/docs", "see https://example.com/blog"),  # URL paths stay
        ("passed", "failed"),
        # A number like a year, but of something, or in something else.
        ("2024 rows", "2026 rows"), ("n=2024", "n=2026"), ("$2024", "$2026"),
        ("id-2024", "id-2026"), ("1999", "1998"), ("3 marbles", "4 marbles"), ("5 Junk", "6 Junk"),
        ("Total: 2015", "Total: 2031"), ("2024", "2026"), ("(2024)", "(2026)"),
        ("Monday is the weekday", "Tuesday is the weekday"), ("Today is Sunday", "Today is Friday"),
    ],
)
def test_real_differences_stay(a: str, b: str) -> None:
    assert normalize(a) != normalize(b)


# -- compare -------------------------------------------------------------


def test_shown_lines_must_appear_in_order() -> None:
    out = "warning: something\nhello\nprogress\nworld\n"
    assert compare(_shown("hello", "world"), out) is None
    m = compare(_shown("world", "hello"), out)
    assert m is not None and m.readme_line == 11 and m.shown == "hello"


def test_extra_real_lines_and_blank_lines_are_fine() -> None:
    assert compare(_shown("", "a", "", "b"), "x\n\na\ny\n\nb\nz\n") is None


def test_wildcards_and_comments_skip() -> None:
    assert compare(_shown("start", "...", "…", "[...]", "end"), "start\nlots\nend\n") is None


@pytest.mark.parametrize(("shown", "real", "same"), [
    ("Loaded 3 files: a.txt, b.txt, ...", "Loaded 3 files: a.txt, b.txt, c.txt", True),
    ('{"name": "demo", ...}', '{"name": "demo", "size": 3}', True),
    ('{"a": 1, …, "z": 2}', '{"a": 1, "b": 5, "c": 6, "z": 2}', True),
    ("[1, ..., 5, ..., 9]", "[1, 2, 5, 6, 9]", True),
    ("Once upon a time ...", "Once upon a time there was a file", True),
    ("Loading files ...", "Loading files ...", True),
    ("Loaded 3 files: a.txt, b.txt, ...", "Loaded 2 files: a.txt, c.txt", False),
    ('{"name": "demo", ...}', '{"name": "demo", "size": 3', False),
    ("[1, ..., 5, ..., 9]", "[1, 2, 6, 9]", False),
    ('{"a": 1, ...}', '{"a": 1}', False),
    ("a, ..., b, c", "a, b, c", False),
    ("Loading files ...", "Loading files failed: no such folder", False),
    # A program's own, not the README's.
    ("Loading...", "Loading it in the end", False),
    ("collecting ... 3 items", "collecting all 3 items", False),
])
def test_what_a_shown_line_leaves_out(shown: str, real: str, same: bool) -> None:
    assert (compare(_shown("first", shown, "last"), f"first\nmore\n{real}\nlast\n") is None) is same


def test_a_long_line_with_parts_left_out_is_quick() -> None:
    with cpu_limit(2):
        compare(_shown("a, ...," * 2_000 + "b"), ("a, " * 20_000 + "\n") * 5)


def test_progress_bars_are_not_required() -> None:
    shown = _shown(
        "Downloading requests-2.31.0-py3-none-any.whl (62 kB)",
        "   ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━ 62.6/62.6 kB 1.2 MB/s eta 0:00:00",
        "100%|██████████| 10/10 [00:01<00:00]",
        "done",
    )
    out = "Downloading requests-2.32.3-py3-none-any.whl (64 kB)\ndone\n"
    assert compare(shown, out) is None


def test_carriage_return_redraws_and_escapes() -> None:
    out = "working 10%\rworking 100%\r\n\x1b[32mok\x1b[0m\n"
    assert compare(_shown("working 100%", "ok"), out) is None


def test_escape_after_a_carriage_return_keeps_the_line() -> None:
    assert compare(_shown("hello world"), "hello world\r\x1b[0m\n") is None
    assert compare(_shown("hello world"), "hello world\r\x1b[K\r\n") is None
    # `tput sgr0` resets the charset too, with a 3-byte escape
    assert compare(_shown("ok"), "\x1b[32mok\x1b(B\x1b[m\n") is None


@pytest.mark.parametrize("line", [
    "| CPU | 95% | OK |",
    "95%| OK",
    "beta eta theta",
    "eta = 0.1",  # a learning rate
    "eta: 0.3",
    "[     ]",
    "[-----]",
    "Counting objects in the room",
    "remote: Create a pull request",
    "Total 7 files",
])
def test_table_cells_and_words_are_not_progress(line: str) -> None:
    m = compare(_shown(line), "something else\n")
    assert m is not None and m.shown == line


@pytest.mark.parametrize("line", [
    "100%|##########| 10/10 [00:01<00:00]",  # tqdm --ascii
    "  0%|          | 0/10 [00:00<?, ?it/s]",
    "[=====>    ] 12.5MB/40MB",
    "[#####     ]",
    "file.zip  45 12.3M 1.2MB/s eta 3s",
    "62.6 kB 1.2 MB/s eta 0:00:00",
    "0.0 kB ? eta -:--:--",
    "ETA: 00:12",
    "45%",
    "remote: Counting objects: 7, done.",
    "remote: Compressing objects: 100% (5/5), done.",
    "remote: Total 7 (delta 0), reused 0 (delta 0), pack-reused 7",
    "Receiving objects: 100% (7/7), 1.5 KiB | 1.5 MiB/s, done.",
    "Resolving deltas:  42% (8/19)",
    "Updating files: 100% (1200/1200), done.",
])
def test_progress_forms_are_not_required(line: str) -> None:
    assert compare(_shown(line), "something else\n") is None


def test_what_man_says_without_its_pages_is_not_compared() -> None:
    out = ("This system has been minimized by removing packages and content that are\n"
           "not required on a system that users do not log into.\n")
    assert compare(_shown("LS(1)   User Commands   LS(1)"), f"a\n{out}") is None
    assert compare(_shown("LS(1)   User Commands   LS(1)"), "No manual entry for ls\n") is not None


# -- truncated output: only the end of it was kept -------------------------

CUT = "[... output truncated ...]\nalf a line\n"


def test_shown_lines_that_scrolled_off_are_skipped() -> None:
    assert compare(_shown("start", "1", "end"), CUT + "8\n9\nend\n", truncated=True) is None


def test_mismatch_in_the_kept_output_still_fails() -> None:
    m = compare(_shown("start", "a", "b", "end"), CUT + "a\nB\nend\n", truncated=True)
    assert m is not None and (m.readme_line, m.shown, m.near) == (12, "b", ("B", "end"))
    m = compare(_shown("a", "end: ok"), CUT + "a\nend: broken\n", truncated=True)
    assert m is not None and m.shown == "end: ok"


def test_truncated_output_with_nothing_to_go_by_passes() -> None:
    assert compare(_shown("start"), CUT + "9\n", truncated=True) is None


def test_scrolled_off_line_that_comes_back_later() -> None:
    # "ok" scrolled off, and shows up again after "b" and "c".
    assert compare(_shown("ok", "b", "c"), CUT + "b\nc\nok\n", truncated=True) is None
    # Of two shown "ok" lines, one scrolled off.
    assert compare(_shown("ok", "ok", "done"), CUT + "ok\ndone\n", truncated=True) is None


def test_cut_line_is_not_compared() -> None:
    # "alf a line" is the end of a longer line.
    assert compare(_shown("alf a line", "b"), CUT + "9\n", truncated=True) is None


def test_marker_printed_by_the_block_changes_nothing() -> None:
    assert compare(_shown("start"), CUT + "end\n") is not None


def test_mismatch_shows_nearby_real_lines() -> None:
    out = "".join(f"line {i}\n" for i in range(20))
    m = compare(_shown("line 2", "nope"), out)
    assert m is not None
    assert m.readme_line == 11 and m.shown == "nope"
    assert m.near == tuple(f"line {i}" for i in range(3, 3 + NEAR_LINES))
    diff = m.diff()
    assert diff[0].startswith("- nope") and "README line 11" in diff[0]
    assert diff[1:] == [f"+ line {i}" for i in range(3, 3 + NEAR_LINES)]


def test_mismatch_at_the_end_of_output() -> None:
    m = compare(_shown("a", "b"), "a\n")
    assert m is not None and m.near == () and m.diff()[-1] == "+ (no more output)"


def test_diff_lines_are_bounded() -> None:
    m = compare(_shown("y" * 1000), "x" * 1000 + "\n")
    assert m is not None
    assert all(len(line) < 260 for line in m.diff())


def test_nothing_shown_is_nothing_to_check() -> None:
    assert compare([], "anything\n") is None
    assert compare(_shown("", "  "), "") is None


# -- installers ----------------------------------------------------------


@pytest.mark.parametrize(
    "cmd",
    [
        "pip install requests",
        "pip3 install -U black",
        "python -m pip install -e .",
        "python3.12 -m pip install x",
        "sudo apt-get install -y curl",
        "npm install",
        "npm i -g pnpm",
        "yarn add react",
        "cargo install ripgrep",
        "go install example.com/x@latest",
        "uv sync",
        "uv pip install x",
        "poetry install",
        "pipenv install x",
        "pdm add x",
        "vlt install x",
        "cd app && npm ci",
        "PIP_NO_CACHE=1 pip install x",
    ],
)
def test_installers(cmd: str) -> None:
    assert is_installer(cmd)


@pytest.mark.parametrize("cmd", ["python app.py", "npm test", "npm run build", "go build ./...", "pip list",
                                 "echo pip install x", "cargo run", "pdm run x", "pipenv shell"])
def test_not_installers(cmd: str) -> None:
    assert not is_installer(cmd)


# -- what the planner hands over ----------------------------------------------


def _steps(md: str):
    return prepare_all(parse(md), md)


def test_prompt_block_output_is_expected() -> None:
    md = "```console\n$ echo hi\nhi\n$ echo a; echo b\na\nb\n```\n"
    [s] = _steps(md)
    assert s.expected == ((3, "hi"), (5, "a"), (6, "b"))


def test_prompt_block_skips_installer_output_and_comments() -> None:
    md = (
        "```console\n"
        "$ pip install requests\n"
        "Collecting requests\n"
        "Successfully installed requests-2.31.0 urllib3-2.0.7\n"
        "$ python -c 'print(1)'\n"
        "# prints one\n"
        "1\n"
        "```\n"
    )
    [s] = _steps(md)
    assert s.expected == ((7, "1"),)


def test_output_fence_after_a_block() -> None:
    md = "```bash\necho hi\n```\n\nOutput:\n\n```\nhi\n```\n"
    steps = _steps(md)
    assert steps[0].expected == ((8, "hi"),)
    assert steps[1].script is None and steps[1].skip_reason == "output shown for line 2"


@pytest.mark.parametrize("lead", ["", "You should see:\n\n", "**Output:**\n\n", "***Output:***\n\n",
                                  "You should\nsee:\n\n"])
@pytest.mark.parametrize("lang", ["", "text", "output", "console", "shellsession", "sh-session"])
def test_output_fence_forms(lead: str, lang: str) -> None:
    md = f"```sh\necho hi\n```\n\n{lead}```{lang}\nhi\n```\n"
    first = _steps(md)[0]
    assert [t for _, t in first.expected] == ["hi"]


@pytest.mark.parametrize(
    "between",
    [
        "Now build the docs, which takes a while and needs network access:\n\n" * 2,  # too much prose
        "## Usage\n\n",  # another section
        "- a list item\n\n",
        "Then run this.\n\n",  # no colon: not a lead-in
        "## Configuration:\n\n",
        "Configuration:\n---\n\n",
        "---\n\nExample config:\n\n",
        "* * *\n\nExample config:\n\n",
        "<hr>\n\nExample config:\n\n",
        "- Create .env:\n\n",
        "2. Create .env:\n\n",
        "> Example:\n\n",
        "</details>\n\nNext:\n\n",
        "That's it.\n\nExample config:\n\n",  # two paragraphs
        "| a | b:\n\n",
    ],
)
def test_not_an_output_fence(between: str) -> None:
    md = f"```sh\necho hi\n```\n\n{between}```\nhi\n```\n"
    steps = _steps(md)
    assert steps[0].expected == ()
    assert steps[1].skip_reason == "no language tag, not commands"


TREE = "out/\n├── a.md    The entry point\n└── scripts/  Added by --index\n    ├── b.db\n    └── c.py\n"


def test_a_drawing_of_folders_is_not_output() -> None:
    steps = _steps(f"```sh\ndemo create\n```\n\n```text\n{TREE}```\n")
    assert steps[0].expected == () and "a drawing of folders" in (steps[1].skip_reason or "")
    # Unless the README says that it is, or the command draws one.
    for before, between in (("demo show", "Output:\n\n"), ("tree out", "")):
        steps = _steps(f"```sh\n{before}\n```\n\n{between}```text\n{TREE}```\n")
        assert len(steps[0].expected) == 5, before
    table = "┌──────┐\n│ name │\n├──────┤\n│ demo │\n└──────┘\n"
    assert _steps(f"```sh\ndemo ls\n```\n\n```text\n{table}```\n")[0].expected


def test_fence_in_the_next_list_item_is_not_output() -> None:
    steps = _steps("1. ```sh\n   echo hi\n   ```\n2. ```\n   make\n   ```\n")
    assert steps[0].expected == ()
    # In the same item it is.
    steps = _steps("1. Run:\n\n   ```sh\n   echo hi\n   ```\n\n   ```\n   hi\n   ```\n")
    assert [t for _, t in steps[0].expected] == ["hi"]


def test_code_fences_are_not_output() -> None:
    for md in ("```sh\necho hi\n```\n\n```python\nprint(1)\n```\n",
               "```sh\necho hi\n```\n\n```console\n$ echo again\nagain\n```\n"):
        assert _steps(md)[0].expected == ()


def test_block_with_its_own_output_keeps_it() -> None:
    md = "```console\n$ echo hi\nhi\n```\n\n```\nsomething else\n```\n"
    steps = _steps(md)
    assert steps[0].expected == ((3, "hi"),)
    assert steps[1].skip_reason == "no language tag, not commands"


def test_installer_block_output_fence_is_not_compared() -> None:
    md = "```sh\nnpm install\n```\n\n```\nadded 57 packages in 3s\n```\n"
    steps = _steps(md)
    assert steps[0].expected == ()
    assert steps[1].skip_reason == "output shown for line 2 (installer output, not compared)"


def test_output_fence_after_an_install_is_that_of_the_last_command() -> None:
    def shown(commands: str) -> int:
        return len(_steps(f"```sh\n{commands}\n```\n\n```\ndemo 1\ndone\n```\n")[0].expected)
    assert shown("pip install demo\ndemo run") == shown("pip install demo\ndemo run \\\n  --all\n# done") == 2
    # What the install prints, or how many tests there are by now.
    for commands in ("demo run\npip install demo", "pip install demo && demo run", "pip install -e .\npytest",
                     "npm install\nnpm test", "pip install demo"):
        assert shown(commands) == 0, commands
    assert shown("pytest") == 2


def test_realistic_pip_install_snippet_passes() -> None:
    # False-positive guard: a README's pip output from years ago vs today's.
    md = (
        "```console\n"
        "$ python -m pip install requests\n"
        "Collecting requests\n"
        "  Downloading requests-2.28.1-py3-none-any.whl (62 kB)\n"
        "     |████████████████████████████████| 62 kB 1.1 MB/s\n"
        "Installing collected packages: urllib3, idna, charset-normalizer, certifi, requests\n"
        "Successfully installed certifi-2022.9.24 charset-normalizer-2.1.1 idna-3.4 requests-2.28.1\n"
        "$ python -c 'import requests; print(requests.__version__)'\n"
        "2.28.1\n"
        "```\n"
    )
    [s] = _steps(md)
    real = (
        "Collecting requests\n  Downloading requests-2.32.3-py3-none-any.whl.metadata (4.6 kB)\n"
        "Successfully installed certifi-2026.1.1 requests-2.32.3 urllib3-2.6.0\n2.32.3\n"
    )
    assert compare(s.expected, real) is None


def test_progress_lines_with_an_eta() -> None:
    for text in ("eta 0:00:12", "eta -:--:--", "ETA: 3s", "eta  =  5 m", "eta:0:12", "eta0:12"):
        assert compare(((1, text),), "x\n") is None, text
    assert compare(((1, "eta: 0.1"),), "x\n") is not None


def test_a_long_shown_line_is_quick() -> None:
    with cpu_limit(2):
        compare_help(((1, "usage: x"), (2, "  --a")), "usage: x\n\n -a" + " " * 30_000 + "-b\n")
        compare(((1, "eta" + " " * 30_000 + "x"),), "x\n")


def test_a_long_line_of_times_or_numbers_is_quick() -> None:
    with cpu_limit(1):
        normalize("11hr11.1" * 15_000)
        for text in ("1" * 100_000, "111%|##|111" * 10_000):
            compare(((1, text),), "x\n")


HELP = """usage: demo [-h] [-m DEPTH] [--sort {name,size}] [path]

options:
  -h, --help            show this help message and exit
  -m DEPTH, --min DEPTH
                        only from this depth on
"""


@pytest.mark.parametrize(("real", "missing"), [
    # Sorted, wrapped and worded in another way, or by another library.
    (HELP.replace("name,size", "size,name").replace("only from", "start at"), None),
    ("Usage: demo [OPTIONS]\n\n  -m, --min INTEGER\n  --sort [name|size]\n  --help  Shows this.", None),
    (HELP.replace("--min", "--least").replace("-m ", "-l "), 1),
    (HELP.replace("name,size", "name"), 1),
])
def test_a_help_text_is_compared_by_its_options(real: str, missing: int | None) -> None:
    shown = tuple(enumerate(HELP.split("\n"), 1))
    assert compare(shown, real) is not None
    found = compare_help(shown, real)
    assert (found and found.readme_line) == missing


FINDS = ("a.md:3 no space after the #", "1 problem in 1 file")


@pytest.mark.parametrize(("shown", "real"), [
    (FINDS, "demolint 1.2\n" + "\n".join(FINDS)),
    (("Usage: demo FILE", "", "Error: No such option '--all'."),
     "Usage: demo FILE\n\nError: No such option '--all'."),
    (("demo: 1:16: not a valid operator",), "\x1b[31mdemo: 1:16: not a valid operator\x1b[0m"),
    (("✖ README.md is out of date",), "✖ README.md is out of date"),
    # shfmt's: no word of an error, but the place.
    (("<standard input>:1:8: reached `!` without matching `[` with `]`",),
     "<standard input>:1:8: reached `!` without matching `[` with `]`"),
])
def test_a_failure_that_the_readme_shows(shown: tuple[str, ...], real: str) -> None:
    assert fails_as_shown(_shown(*shown), [], f"{real}\n")


@pytest.mark.parametrize(("shown", "real"), [
    # It ends without a word of what went wrong.
    (("Loading a.toml", "Starting"), "Loading a.toml\nStarting"),
    (("Checked bad.md, errors.md: 0 errors",), "Checked bad.md, errors.md: 0 errors"),
    (("Config file not found, using the defaults", "Loading"),
     "Config file not found, using the defaults\nLoading"),
    (("12 links, 3 not checked", "Done"), "12 links, 3 not checked\nDone"),
    # Words that any failure may have.
    (("Error",), "Error"),
    (("Something went wrong!", "exit status 1"), "Something went wrong!\nexit status 1"),
    # Something else went wrong, before or after it.
    (FINDS, "\n".join(["demolint: cannot read rules.toml", *FINDS])),
    (FINDS, "\n".join([*FINDS, "Traceback (most recent call last):", "KeyError: 'x'"])),
    (FINDS, "\n".join([*FINDS, "Bye"])),
    # Not all of it is there, or none.
    (FINDS, FINDS[1]), (FINDS, ""), (("...",), "Error: bad link"), (("Error: bad link",), "Error: bad links"),
])
def test_a_failure_that_is_not_the_one_shown(shown: tuple[str, ...], real: str) -> None:
    assert not fails_as_shown(_shown(*shown), [], f"{real}\n")


def test_the_commands_in_a_help_text() -> None:
    shown = ((1, "Usage: demo COMMAND"), (2, "  add   Add one"), (3, "  list  List them all"))
    for real in ("  list  Show all\n  add   Put one in", "│ list    Show all │\n│ add     One │",
                 "  add, a\n  list (ls)  All", "  {add,list}"):
        assert compare_help(shown, f"usage: demo COMMAND\n{real}\n") is None, real
    # A word of a sentence is no command.
    for real in ("  add   Add to a list", "  add   Add one\n\nThen list them.\n  list them all"):
        found = compare_help(shown, f"usage: demo COMMAND\n{real}\n")
        assert found and found.readme_line == 3, real
    # Nor is an option: "--all is gone".
    listed = ((1, "usage: demo [-h]"), (2, "  --all  All of them"))
    for real, gone in (("  --any  Some; --all is gone", True), ("  --any\n         Was --all.", True),
                       ("Try demo --all.", True), ("│ *  --any  --all  -a  INTEGER  How many │", False),
                       ("  -a, --all [no|yes]  All", False)):
        assert (compare_help(listed, f"usage: demo [-h]\n\n{real}\n") is not None) is gone, real
    assert compare_help(listed, "usage: demo [-h]\n            path --all ALL\n") is None
    # Nothing to go by, or no help text: every line counts.
    assert compare_help(((1, "Shows things"),), "Lists things\n") is not None
    assert compare_help(((1, "  size  used"),), "  size  free\n") is not None
    # Not under another case.
    assert compare_help(((1, "usage: demo [-V]"),), "usage: demo [-v]\n") is not None


def test_a_help_text_whose_usage_has_no_colon() -> None:
    shown = tuple(_shown("  Usage", "    $ demo [<name> ...]", "", "  Options", "    --force, -f  Force it"))
    real = "Demo 2\n\n  Usage\n    $ demo [<name>]\n\n  Options\n    {}   Force all of them\n"
    assert compare_help(shown, real.format("--force -f")) is None
    found = compare_help(shown, real.format("--all -a"))
    assert found and found.shown == "--force, -f  Force it"
    # A word at the start of a sentence is none.
    assert compare_help(((1, "Usage of memory"), (2, "  -f  3 MB")), "Usage of memory\n  -f  4\n") is not None


def test_what_only_asks_for_help() -> None:
    assert all(map(only_asks_help, ("pip install demo\ncd app\ndemo --help  # all of it\n", "demo run -h",
                                    "demo help run")))
    assert not any(map(only_asks_help, ("demo --help\ndemo run", "pip install demo", "demo -host x", "",
                                        "psql -h localhost", "demo run -h 0.0.0.0", "demo ask help")))
