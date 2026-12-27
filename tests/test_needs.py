"""What a failed command's error says it needs (docs/design.md, section 4)."""

from functools import partial
import pytest

from tests.test_checkout import _make_repo
from tests.timing import cpu_limit
from unrot import report
from unrot.cli import EXIT_FAIL, EXIT_PASS, main
from unrot.needs import missing_need
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.runner import BlockResult

# These are about the other rules: every failure counts here.
_strict = partial(report.build, strict=True)

TRACE = 'Traceback (most recent call last):\n  File "a.py", line 1\n    raise X("no API key found")\n'
# subprocess, for a command that isn't there.
RAN = ('Traceback (most recent call last):\n  File "/usr/lib/python3.12/subprocess.py", line 1955, in '
       '_execute_child\n    raise child_exception_type(errno_num, err_msg, err_filename)\n')


def _need(output: str) -> str | None:
    return missing_need(report.screen_lines(output))


@pytest.mark.parametrize(("need", "output"), [
    # Printed by the real programs in the base image.
    ("secret", TRACE + "openai.OpenAIError: Missing credentials. Please pass an `api_key`, "
               "`workload_identity`, `admin_api_key`, "
               "or set the `OPENAI_API_KEY` or `OPENAI_ADMIN_KEY` environment variable."),
    ("secret", TRACE + 'TypeError: "Could not resolve authentication method. Expected one of api_key, '
               'auth_token, or credentials to be set."'),
    ("secret", TRACE + "botocore.exceptions.NoCredentialsError: Unable to locate credentials"),
    ("secret", TRACE + "google.auth.exceptions.DefaultCredentialsError: Your default credentials were not "
               "found. To set up Application Default Credentials, see https://x for more information."),
    ("secret", TRACE + "KeyError: 'OPENAI_API_KEY'"),
    ("secret", TRACE + "cohere.core.api_error.ApiError: headers: None, status_code: None, body: The "
               "client must be instantiated be either passing in token or setting CO_API_KEY"),
    ("secret", "Option A: Environment variable\n  export KAGGLE_API_TOKEN=xxxx  # from the settings page"),
    ("secret", "\x1b[1m\x1b[31mError: Not logged in. Run `hf auth login` first.\x1b[0m"),
    ("display", TRACE + "_tkinter.TclError: no display name and no $DISPLAY environment variable"),
    ("prompt", TRACE + "EOFError:\nEOF when reading a line"),
    ("prompt", "✗ no terminal available; use --yes"),
    ("prompt", TRACE + "PermissionError: [Errno 1] Operation not permitted"),
    ("prompt", "error: readline: No such device or address (os error 6)"),
    ("secret", "Error: No Demo instance configured. Run 'demo init' or 'demo login' first."),
    ("display", 'qt.qpa.plugin: Could not load the Qt platform plugin "xcb" in "" even though it was found.'),
    ("prompt", "Name: " + TRACE + "EOFError: EOF when reading a line"),
    ("prompt", TRACE + "termios.error: (25, 'Inappropriate ioctl for device')"),
    ("prompt", "(Y/n)\n\nError [ERR_USE_AFTER_CLOSE]: readline was closed"),
    ("prompt", "Choose --client a or b in non-interactive sessions"),
    ("GPU", "ops.h:6:10: fatal error: vector_types.h: No such file or directory"),
    ("prompt", "go [y/N]: " + TRACE + "click.exceptions.Abort"),
    ("prompt", "Name: Aborted!"),
    ("prompt", "After this operation, 1140 kB of additional disk space will be used.\n"
               "Do you want to continue? [Y/n] Abort."),
    ("prompt", "If you enter '.', the field will be left blank.\n-----\n"
               "Country Name (2 letter code) [AU]:Error making certificate request"),
    # Known messages of other tools.
    ("secret", "Error: ANTHROPIC_API_KEY environment variable is not set"),
    ("secret", "ERROR: please export HF_TOKEN first"),
    ("secret", "Error: No API key provided."),
    ("secret", TRACE + "litellm.AuthenticationError: AuthenticationError: OpenAIException"),
    ("secret", TRACE + "pydantic_core.ValidationError: 1 validation error for Settings\nopenai_api_key\n"
               "  Field required [type=missing, input_value={}, input_type=dict]"),
    ("GPU", TRACE + "RuntimeError: Found no NVIDIA driver on your system."),
    ("GPU", TRACE + "AssertionError: Torch not compiled with CUDA enabled"),
    ("GPU", TRACE + "ImportError: libcuda.so.1: cannot open shared object file: No such file or directory"),
    ("GPU", "  Traceback (most recent call last):\n      OSError: CUDA_HOME environment variable is not set."
            "\n  [end of output]\nerror: metadata-generation-failed"),
    ("GPU", "Error: this model requires a GPU"),
    ("GPU", "src/cpp/cuda.hpp:14:10: fatal error: cuda.h: No such file or directory\n"
            "ERROR: Failed building wheel for foo"),
    ("display", "qt.qpa.xcb: could not connect to display\nAborted (core dumped)"),
    ("secret", "Usage: tool [OPTIONS]\n\nError: Missing option '--token' (env var: 'API_TOKEN')."),
    ("rate limit", "curl: (22) The requested URL returned error: 429 Too Many Requests"),
    ("rate limit", "fatal: unable to access 'https://github.com/a/b/': "
                   "The requested URL returned error: 429"),
    ("rate limit", "ERROR: HTTP error 429 while getting https://files.pythonhosted.org/x.whl"),
    ("rate limit", '{"message":"API rate limit exceeded for 1.2.3.4."}'),
    ("out of disk space", "dd: error writing '/dev/shm/x': No space left on device\n"
                          "65+0 records in\n64+0 records out"),
    ("out of disk space", TRACE + "OSError: [Errno 28] No space left on device: '/tmp/x'"),
    ("out of disk space", "ERROR: Could not install packages due to an OSError: "
                          "[Errno 28] No space left on device"),
    ("out of disk space", "npm error nospc ENOSPC: no space left on device, write"),
    ("out of disk space", "Error: ENOSPC: no space left on device, open '/tmp/x'"),
    ("out of disk space", "error: could not write output: No space left on device (os error 28)"),
    ("out of disk space", "/tmp/unrot/block_1_ab.sh: line 1: echo: write error: No space left on device"),
    ("out of disk space", "dpkg: error processing archive x.deb (--unpack):\n cannot copy extracted data for "
                          "'./x' to '/x.dpkg-new': failed to write (No space left on device)"),
    ("out of disk space", "E: You don't have enough free space in /var/cache/apt/archives/."),
    # From the study's first full run.
    ("another product", "Error: 'claude' not found in PATH.\nInstall Claude Code: https://docs.anthropic.com/x"),
    ("another product", "`claude` not found on PATH. Install it with: curl -fsSL https://claude.ai/x | bash"),
    ("another product", RAN + "FileNotFoundError: [Errno 2] No such file or directory: 'claude'"),
    ("needs Docker", RAN + "FileNotFoundError: [Errno 2] No such file or directory: 'docker'"),
    ("needs Docker", "docker executable not found. Is Docker installed?"),
    ("needs Docker", "Error: Docker daemon is not running. Please start Docker."),
    ("needs Docker", "[WARN] Docker daemon is not running\n[INFO] Starting Docker daemon...\n"
                     "[ERROR] Could not start Docker daemon.\n[ERROR] Please start Docker manually."),
    ("needs Docker", "Source ref: main\nError: docker is required but was not found"),
    ("needs Docker", "error: DocsGPT runs on Docker. Install it (https://docs.docker.com/engine/) first."),
    ("needs Docker", "\u2570\u2500\u256f\nDockerException: Error while fetching server API version: "
                     "('Connection \naborted.', FileNotFoundError(2, 'No such file or directory'))"),
    ("systemd", "System has not been booted with systemd as init system (PID 1). Can't operate.\n"
                "Failed to connect to bus: Host is down"),
    ("root", "E: Could not open lock file /var/lib/dpkg/lock-frontend - open (13: Permission denied)\n"
             "E: Unable to acquire the dpkg frontend lock (/var/lib/dpkg/lock-frontend), are you root?"),
    ("root", "Reading package lists...\n"
             "E: List directory /var/lib/apt/lists/partial is missing. - Acquire (13: Permission denied)"),
    ("root", "[ERROR] This script must be run as root"),
    ("another Python version", "⚠️ No executable for the provided Python version '3.11' found in PATH. Check\n"
     "    that the provided version is on your PATH or the file path is valid."),
    ("folder already there", "Cloning into 'ccxt'...\n"
                             "fatal: destination path 'ccxt' already exists and is not an empty directory."),
    ("GPU", "Error: No supported GPU found"),
    ("prompt", "sh: 537: cannot open /dev/tty: No such device or address"),
    ("prompt", "/tmp/x: line 36: /dev/tty: No such device or address\n"
               "[ERROR] Interactive input requires a terminal. Re-run with --yes."),
    ("prompt", "error: Unable to run interactively. Run with -y to accept defaults"),
    ("prompt", "Non-interactive environment detected.\nPlease edit config.yaml directly.\n"
               "make: *** [Makefile:75: setup] Error 1"),
    ("prompt", "AIHawk needs a terminal to show its screen: run this in a terminal window."),
    ("prompt", "Warning: Input is not a terminal (fd=0).\nAborted!"),
])
def test_an_error_that_names_the_need(need: str, output: str) -> None:
    assert _need(output + "\n") == need


@pytest.mark.parametrize("output", [
    "",
    # The README's mistakes, or the project's.
    TRACE + "ModuleNotFoundError: No module named 'token'",
    TRACE + "ImportError: cannot import name 'AuthenticationError' from 'openai'",
    TRACE + "NameError: name 'OPENAI_API_KEY' is not defined",
    TRACE + "KeyError: 'token'",
    TRACE + "AttributeError: 'Settings' object has no attribute 'api_key'",
    TRACE + "TypeError: Client.__init__() got an unexpected keyword argument 'api_key'",
    TRACE + "TypeError: Client.__init__() missing 1 required positional argument: 'api_key'",
    TRACE + "ImportError: libGL.so.1: cannot open shared object file: No such file or directory",
    TRACE + "EOFError: Ran out of input",
    TRACE + "django.core.exceptions.ImproperlyConfigured: The SECRET_KEY setting must not be empty.",
    "Usage: tool [OPTIONS]\nError: Missing option '--api-key'.",
    "tool: error: the following arguments are required: --api-key",
    "Usage: tool [OPTIONS] TOKEN\n\nError: Missing argument 'TOKEN'.",
    "\u2502 Missing argument 'TOKEN'.   \u2502",
    "Error: Missing API key argument",
    "Error: this package requires CUDA toolkit 12",
    "/r/app.js:1\nask(API_KEY);\n    ^\n\nReferenceError: API_KEY is not defined\n    at Object.<anonymous>",
    "Offline mode: no API key required.\ncat: fixtures.db: No such file or directory",
    "Works without an API key needed\ncat: fixtures.db: No such file or directory",
    "OPENAI_API_KEY is not required offline\ncat: fixtures.db: No such file or directory",
    "HF_TOKEN not needed\ncat: fixtures.db: No such file or directory",
    # Only the last traceback is why it failed.
    TRACE + "KeyError: 'OPENAI_API_KEY'\nretrying\n" + TRACE + "ZeroDivisionError: division by zero",
    "tool: error: unrecognized arguments: --api-key x",
    "Error: No such option: --token",
    "Error: POSTGRES_PASSWORD is not set",
    "Error: config.toml not found\nAborted!",
    "make: *** [Makefile:3: test] Aborted",
    "fatal: could not read Username for 'https://github.com': No such device or address",
    "psql: error: connection to server failed: Connection refused",
    "ERROR: Could not find a version that satisfies the requirement gpu-tool==9",
    "E: Unable to locate package jq",
    "curl: (22) The requested URL returned error: 404",
    # It only talks about a full disk.
    "If you see: No space left on device, run docker system prune.\nError: no such file",
    "Checks for 'No space left on device' errors\nError: no such file",
    "Error: ENOSPC: System limit for number of file watchers reached, watch '/r'",
    # A product or Docker is only mentioned, or is not what is missing.
    "Error: 'claude-helper' not found in PATH.",
    TRACE + "FileNotFoundError: [Errno 2] No such file or directory: 'claude.json'",
    TRACE + "FileNotFoundError: [Errno 2] No such file or directory: 'ffmpeg'",
    "Tip: docker compose up works too.\nError: no such file: data.csv",
    "WARNING: Docker is not installed\nError: no such file: data.csv",
    "mkdir: cannot create directory '/opt/x': Permission denied",
    "PermissionError: [Errno 13] Permission denied: '/data'",
    "cp: cannot stat 'x': No such file or directory",
    # The need was only a warning, and something else went wrong.
    "WARNING: HF_TOKEN is not set\nError: no such file: data.csv",
    "No GPU found, using CPU\nError: no such file: data.csv",
    "No GPU detected.\n" + TRACE + "FileNotFoundError: data.csv",
    "Error: OPENAI_API_KEY is not set\n" + "line\n" * 20 + "Error: no such file",
    "SKIPPED [2] tests/test_a.py: OPENAI_API_KEY not set\nFAILED tests/test_b.py::test_x - assert 1 == 2",
    "FAILED tests/a.py::test_x - KeyError: 'OPENAI_API_KEY'\nFAILED tests/b.py::test_y - assert 1 == 2",
    # Only named in passing: a file with a tool's name, a tip, a program that does without.
    TRACE + "FileNotFoundError: [Errno 2] No such file or directory: 'docker'",
    "Hint: if Docker is not installed, see the docs\nerror: no such file: data.csv",
    "Docker not found, running locally\nerror: no such file: data.csv",
    "Docker not installed: using the local sandbox instead\nerror: no such file: data.csv",
    "Non-interactive environment detected, using defaults\nERROR: no such file: data.csv",
    # A library is missing, on a desktop too.
    "This application failed to start because no Qt platform plugin could be initialized. "
    "Reinstalling the application may fix this problem.\nx.sh: line 1:   129 Aborted   labelme",
])
def test_an_error_that_stays_a_failure(output: str) -> None:
    assert _need(output + "\n") is None


def test_an_exception_for_a_rate_limit() -> None:
    from unrot.needs import missing_need
    assert missing_need(["openai.RateLimitError: Error code: 429 - quota"]) == "rate limit"
    assert missing_need(["ValueError: no RateLimitError: here"]) is None


def test_tests_that_all_need_the_same_thing() -> None:
    line = "FAILED tests/a.py::test_{} - KeyError: 'OPENAI_API_KEY'\n"
    assert _need(line.format(1) + line.format(2) + "2 failed, 3 passed in 1s\n") == "secret"
    gpu = "FAILED tests/a.py::test_3 - RuntimeError: Found no NVIDIA driver on your system.\n"
    assert _need(line.format(1) + gpu) is None


def _block(md: str, result: BlockResult) -> report.BlockReport:
    return _strict("README.md", prepare_all(parse(md), md), {0: result}, markdown=md).blocks[0]


NO_KEY = "Error: OPENAI_API_KEY is not set\n"


def test_report() -> None:
    b = _block("```sh\ndemo ask\n```\n", BlockResult(1, NO_KEY, 1, 0.1))
    assert (b.status, b.reason, b.detail, b.line, b.exit_code) == (
        "couldn't-verify", "secret", "secret (exit 1 at line 2)", 2, 1)


def test_a_server_that_needs_a_key() -> None:
    md = "```sh\ndemo serve --port 8000\n```\n"
    b = _block(md, BlockResult(1, NO_KEY, None, 0.1, server_error="exited with 1 before listening"))
    assert (b.status, b.reason) == ("couldn't-verify", "secret")
    assert b.detail == "secret (server exited with 1 before listening (line 2))"


@pytest.mark.parametrize("result", [
    BlockResult(None, NO_KEY, None, 9, timed_out=True),
    BlockResult(1, NO_KEY, None, 0.1, shell_exited=True),
    BlockResult(127, NO_KEY + "/tmp/unrot/block_1_ab.sh: line 1: demo: command not found\n", 1, 0.1),
])
def test_other_failures_are_not_excused(result: BlockResult) -> None:
    assert _block("```sh\ndemo ask\n```\n", result).status == "fail"


@pytest.mark.parametrize("output", [
    ": No space left on device: '" * 30_000,
    "A_" * 500_000, "no " * 300_000, "API_KEY " * 100_000, "x\n" * 500_000, "? " * 300_000 + "Abort",
    "FAILED a::b - " + "KEY_" * 200_000, "no api " * 200_000, "_ " * 500_000 + "x\nFAILED a::b",
    "___ a ___\nE  x\n" * 100_000 + "FAILED a::b",
    ("=" * 70 + "\nERROR: a (b)\n") * 50_000 + "FAILED (errors=1)",
    "Traceback (most recent call last):\n" * 20_000])
def test_long_output_is_quick(output: str) -> None:
    with cpu_limit(2):
        missing_need(output.split("\n"))


@pytest.mark.docker
def test_run_goes_on_after_a_missing_key(tmp_path, base_image, capsys) -> None:
    repo = _make_repo(tmp_path)
    (repo / "README.md").write_text(
        "```sh\npython3 -c 'import os; os.environ[\"DEMO_API_KEY\"]'\n```\n\n"  # 2
        "```sh\necho fine\n```\n\n"                                            # 6
        "```sh\npython3 -c 'input(\"Name: \") or exit(1)'\n```\n")               # 10
    assert main(["run", "--strict", str(repo)]) == EXIT_PASS
    out = capsys.readouterr().out
    assert "needs an API key or password (exit 1 at line 2)" in out and "1 pass, 2 couldn't-verify" in out
    assert "asks a question (exit 1 at line 10)" in out
    (repo / "README.md").write_text("```sh\npython3 -c 'import demo_api_key'\n```\n")
    assert main(["run", "--strict", str(repo)]) == EXIT_FAIL


def _pytest(*tests: tuple[str, str, str], summary: str) -> str:
    """pytest's output for failed tests, as (section title, lines, FAILED line)."""
    frames = "\n    def f():\n>       g()\n\ntest_a.py:4:\n" + "_ " * 40 + "_\n\n"
    sections = "".join(f"{title}\n{frames}{error}\n\na.py:3: X\n" for title, error, _ in tests)
    lines = "".join(f"{line}\n" for _, _, line in tests)
    return f"=== FAILURES ===\n{sections}=== short test summary info ===\n{lines}{summary}"


KEY = "E       KeyError: 'OPENAI_API_KEY'"
LONG = "test_" + "the_client_answers_" * 5
CUT = f"FAILED a.py::{LONG}"


@pytest.mark.parametrize(("need", "tests"), [
    # As pytest prints them 80 columns wide: the reason is cut, or left out.
    ("secret", [(f"_ {LONG} _", KEY, CUT)]),
    ("secret", [("___ test_x ___", KEY, "FAILED a.py::test_x - KeyError: 'OPENAI_A...")]),
    ("secret", [(f"_ {LONG} _", KEY, CUT), ("___ ERROR at setup of test_c ___", KEY,
                                            "ERROR a.py::test_c - KeyError: 'OPENAI_API_KEY'")]),
    ("secret", [("___ test_x ___", "E   pydantic_core.ValidationError: 1 error for S\nE   api_key\n"
                                   "E     Field required [type=missing]", "FAILED a.py::test_x - pyd...")]),
    (None, [(f"_ {LONG} _", KEY, CUT), ("___ test_y ___", "E       assert 1 == 2", "FAILED a.py::test_y")]),
    (None, [("___ test_x ___", "E       KeyError: 'OPENAI_API_KEY'\n\nDuring handling ...:\n\n"
                               "E       ValueError: bad", "FAILED a.py::test_x - Val...")]),
    (None, [(f"_ {LONG} _", KEY, CUT + "\n" + CUT)]),  # a failure with no section
    (None, [("___ test_x ___", KEY, "FAILED a.py::test_x - KeyError: 'OPENAI_A...\nERROR tests/b.py")]),
    (None, [("not a title", KEY, CUT)]),  # --tb=line
    ("secret", [("not a title", KEY, "FAILED a.py::test_x - Exception: OPENAI_API_KEY is not set, ple...")]),
    (None, [("___ test_x ___", "no error lines", "FAILED a.py::test_x - Key...")]),
])
def test_a_pytest_summary_cut_to_the_width(need: str | None, tests: list[tuple[str, str, str]]) -> None:
    assert _need(_pytest(*tests, summary=f"{len(tests)} failed in 0.1s\n")) == need


def test_pytest_cov_adds_no_test() -> None:
    long = "test_a_name_that_is_long_enough_to_push_the_reason_out_of_the_summary_line_of_pytest"
    out = (f"=== FAILURES ===\n____ {long} ____\n\nE   KeyError: 'OPENAI_API_KEY'\n\n"
           "____ coverage: platform linux, python 3.12.13-final-0 ____\n\n"
           f"=== short test summary info ===\nFAILED test_a.py::{long}\n1 failed in 0.1s\n")
    assert _need(out) == "secret"


def _unittest(*errors: str, summary: str, kind: str = "ERROR") -> str:
    return "EE\n" + "".join(f"{'=' * 70}\n{kind}: test_{i} (test_a.T.test_{i})\n{'-' * 70}\n{TRACE}{e}\n\n"
                            for i, e in enumerate(errors)) + f"{'-' * 70}\nRan 5 tests in 0.1s\n\n{summary}\n"


def test_every_unittest_failure_must_need_the_same_thing() -> None:
    key = "KeyError: 'OPENAI_API_KEY'"
    assert _need(_unittest(key, key, summary="FAILED (errors=2, skipped=1, expected failures=1)")) == "secret"
    assert _need(_unittest("AttributeError: 'str' object has no attribute 'x'", key,
                           summary="FAILED (errors=2)")) is None
    # Not all of them are in the output that was kept.
    assert _need(_unittest(key, summary="FAILED (failures=1, errors=1)")) is None
    assert _need(_unittest(key, summary="FAILED (errors=1, unexpected successes=1)")) is None
    assert _need(_unittest(key, summary="")) is None
    # A log line that only looks like a title.
    assert _need(f"ERROR: request (id 3)\n{TRACE}{key}\n") == "secret"


@pytest.mark.parametrize("output", [
    "No TTY detected, using plain output\ndemo: error: unrecognized arguments: run",
    "no terminal found\ndemo: error: unrecognized arguments: run", "Error: no route configured for /login",
])
def test_no_need_for_a_person(output: str) -> None:
    assert missing_need(output.split("\n")) is None
