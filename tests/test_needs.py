"""What a failed command's error says it needs (docs/design.md, section 4)."""

import re
from functools import partial

import pytest

from tests.test_checkout import _make_repo
from tests.timing import cpu_limit
from unrot import report
from unrot.cli import EXIT_FAIL, EXIT_PASS, main
from unrot.needs import (absent_server, by_hand, doesnt_answer, ended_as_asked, enter_is_no,
                         error_lines,
                         file_not_found, for_windows,
                         lacks_config, lacks_program, lacks_same_file, made_above, may_have_made,
                         missing_need, named_setting, needs_first_shell, not_set_up, only_given, own_output,
                         readers_file,
                         refuses_key,
                         stand_in, starts_own_project, stays, unset_setting, waits_for)
from unrot.parser import parse
from unrot.planner import prepare_all
from unrot.runner import BlockResult

# These are about the other rules: every failure counts here.
_strict = partial(report.build, strict=True)

TRACE = 'Traceback (most recent call last):\n  File "a.py", line 1\n    raise X("no API key found")\n'
# subprocess, for a command that isn't there.
RAN = ('Traceback (most recent call last):\n  File "/usr/lib/python3.12/subprocess.py", line 1955, in '
       '_execute_child\n    raise child_exception_type(errno_num, err_msg, err_filename)\n')


RETRY = "WARNING: Retrying (Retry(total=0, connect=None)) after connection broken by '"
NO_X = "ERROR: No matching distribution found for x"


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
    ("prompt", TRACE + "_curses.error: nocbreak() returned ERR"),
    (None, TRACE + "_curses.error: addwstr() returned ERR"),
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
    ("display", TRACE + "ImportError: libgtk-3.so.0: cannot open shared object file: "
                        "No such file or directory"),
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
    ("prompt", "Name: Error: EOF when reading a line"),
    ("prompt", "error: (25, 'Inappropriate ioctl for device')"),
    ("prompt", "Error: demo chat requires an interactive terminal."),
    ("display", "Error: $DISPLAY is not set"),
    ("display", TRACE + "KeyError: 'DISPLAY'"),
    ("secret", "Error: DEMO_CLIENT_ID is not set"),
    ("secret", "Error: demo needs an API key."),
    ("secret", "Error: No credentials found. Set them first."),
    ("secret", "Error: Unable to authenticate to the server"),
    ("secret", "Session expired. Run `demo login` first."),
    ("needs your device", "Error: could not open port /dev/ttyUSB0: No such file or directory"),
    ("needs your device", "[ERROR] Cannot open /dev/video0"),
    ("needs your Git repository", "Error: Not a git repository"),
    ("needs your Git repository",
     "An error has occurred: FatalError: git failed. "
     "Is it installed, and are you in a Git repository directory?"),
    ("prompt", "Choose an option [1/2] (2): Error: EOF when reading a line"),
    ("prompt", "\u256d\u2500 Error \u2500\u256e\n\u2502 EOF when reading a line \u2502\n\u2570\u2500"),
    ("prompt", TRACE + '  File "/usr/lib/python3.12/getpass.py", line 148, in _raw_input\n'
               "    raise EOFError\nEOFError"),
    ("prompt", "An unexpected error occurred:\nEOFError"),
    ("needs your Git repository", "Error: not a git repository\nRun `git init` first."),
    ("systemd", "Error: `systemctl --user` failed: Failed to connect to bus: No medium found"),
    ("root", "Error: Root privileges required for raw socket access"),
    ("display", TRACE + "KeyError: 'DISPLAY'"),
    ("display", TRACE + "x.BackendUnavailable: No X display: $DISPLAY is not set"),
    ("secret", "Error: API token is required. Pass --token or set DEMO_API_TOKEN."),
    ("secret", "No provider API keys set. Pick one."),
    ("secret", TRACE + "ValueError: EIA API key required for prices."),
    ("secret", TRACE + "x.OauthError: No client_id. Pass it or set a DEMO_CLIENT_ID environment variable."),
    ("secret", "Configuration error: DEMO_APP_KEY is required but not set."),
    ("secret", "Required variables not configured: ANTHROPIC_API_KEY\nRun: cp .env.example .env"),
    ("secret", "Demo requires env vars: E2B_API_KEY"),
    ("secret", "Error: Azure is not configured. Set AZURE_API_KEY and AZURE_ENDPOINT environment variables."),
    ("secret", "Unable to authenticate.\nIf you are on a machine with a browser, run `demo login`."),
    ("secret", "Error: No active profile. Use 'demo login' or 'demo profile add' to set one up."),
    ("secret", "error: no stored credential. Run `demo connect` and wait for approval."),
    ("secret", TRACE + "Exception: Please configure AWS CLI credentials first."),
    ("needs your device",
     "Error: [Errno 2] could not open port /dev/ttyUSB0: [Errno 2] No such file or directory"),
    ("needs your device", "chmod: cannot access '/dev/ttyACM0': No such file or directory"),
    ("needs your device", "demo: no device found"),
    ("needs your device",
     TRACE + "redis.exceptions.ConnectionError: Error 111 connecting to 192.168.1.20:6379."),
    ("needs your device", "could not connect to 10.2.1.60:502"),
    ("needs your project", "go: go.mod file not found in current directory or any parent directory.\n"
                         "\t'go get' is no longer supported outside a module."),
    ("needs your project", "      Adding demo (local) to dependencies\n"
                         "error: cannot add `demo` as a dependency to itself"),
    ("needs your project", "error: `cargo add` could not determine which package to modify. Use x"),
    # A well-known address that isn't found: pip, an older one, uv, npm, cargo, Go, wget, apt, pip's git.
    ("no network", f"{RETRY}NameResolutionError(\"HTTPSConnection(host='pypi.org', port=443): Failed to "
                   f"resolve 'pypi.org' ([Errno -3] Temporary failure in name resolution)\")': "
                   f"/simple/x/\n{NO_X}"),
    ("no network", f"{RETRY}NewConnectionError('<pip._vendor.urllib3.connection.HTTPSConnection object at "
                   "0x7f>: Failed to establish a new connection: [Errno -3] Temporary failure in name "
                   f"resolution')': /simple/x/\n{NO_X}"),
    ("no network", "error: Request failed after 3 retries in 9.9s\n  cause: Failed to fetch: "
                   "https://pypi.org/simple/x/\n  cause: client error (Connect)\n  cause: dns error\n"
                   "  cause: failed to lookup address information: Temporary failure in name resolution"),
    ("no network", "npm error code EAI_AGAIN\nnpm error request to https://registry.npmjs.org/x failed, "
                   "reason: getaddrinfo EAI_AGAIN registry.npmjs.org"),
    ("no network", "error: download of config.json failed\n\nCaused by:\n  [6] Could not resolve hostname "
                   "(Could not resolve host: index.crates.io)"),
    ("no network", 'go: x: Get "https://proxy.golang.org/x": dial tcp: lookup proxy.golang.org on '
                   "10.0.0.1:53: no such host"),
    ("no network", "npm warn old\nnpm error network request to https://registry.npmjs.org/x failed, "
                   "reason: getaddrinfo ENOTFOUND registry.npmjs.org\nnpm error A complete log is in: x"),
    ("no network", "requests.exceptions.ConnectionError: HTTPSConnectionPool(host='huggingface.co', "
                   "port=443): Max retries exceeded with url: /x (Caused by NewConnectionError('<x>: Can't "
                   "establish a new connection: [Errno -3] Temporary failure in name resolution'))"),
    ("no network", "curl: (6) Could not resolve host: astral.sh\nx.sh: line 5: uv: command not found"),
    ("no network", "curl: (6) Could not resolve host: astral.sh\n[ERROR] Failed to find 'uv'. Restart."),
    ("no network", "wget: unable to resolve host address \u2018github.com\u2019"),
    ("no network", "W: Failed to fetch http://archive.ubuntu.com/ubuntu/dists/noble/InRelease  Temporary "
                   "failure resolving 'archive.ubuntu.com'\nE: Unable to locate package x"),
    ("no network", "  fatal: unable to access 'https://github.com/a/b/': Could not resolve host: github.com\n"
                   "  note: This error originates from a subprocess, and is likely not a problem with pip.\n"
                   "ERROR: Failed to build 'git+https://github.com/a/b'"),
    ("secret", "Error: no authentication found. Run `demo login`"),
    ("secret", "\u2717 not authenticated"),
    ("secret", TRACE + "pydantic_core.ValidationError: 1 validation error for Settings\nclient_id\n"
               "  Field required [type=missing, input_value={}, input_type=dict]"),
    ("secret", "Missing required configuration: host, password"),
    ("secret", "config error: Missing required configuration: base url, password.\nSet them via flags"),
    ("secret", "Set one of these: DEMO_API_KEY, OTHER_API_KEY"),
    ("prompt", "1. here\n2. there\nProvider [1]:"), ("prompt", "Provider [1]:\nAborted!"),
    ("prompt", "  [1] a (x)\n  [2] b\nWhich? (numbers, or\n'all') [1]: \nAborted - nothing written."),
    ("prompt", "Choose setup [local, cloud] (local): Setup cancelled."),
    ("prompt", "Choose setup [local/cloud] (local): aborted"),
    ("placeholder", "curl: (6) Could not resolve host: git.example.com"),
    ("placeholder", "Failed to connect to Demo at demo.example.com:8080"),
    ("placeholder", "failed to connect to https://demo.example.com"),
    ("placeholder", "curl: (6) Could not resolve host: demo.invalid"),
    ("placeholder", "ConnectError: could not reach https://demo.example"),
    ("placeholder", "Config error: folder does not exist: /path/to/your/videos"),
    ("placeholder", "x.sh: line 1: your/app/bin/demo: No such file or directory"),
    ("placeholder", "ValueError: not an address: 0xYourWallet"),
    ("placeholder", "error: expected a version\n    demo==X.Y.Zrc1\n         ^"),
    ("prompt", "thread 'main' panicked at x.rs:1\nfailed to initialize terminal: Os { code: 6 }"),


    ("prompt", "Tip: run `gh auth login` or set GITHUB_TOKEN to go faster.\n"
               "[X_TTY] Interactive prompt required but stdin is not a TTY. Use -y."),
    ("prompt", "Error: `demo init` asks for the rest, and this shell has no terminal to prompt in."),
    ("prompt", "Enter password for your new key:\nERROR: inappropriate ioctl for device"),
    ("another product", "Error: keyring_backend is fail_keyring_backend"),
    ("another product", TRACE + "keyring.errors.NoKeyringError: No recommended backend was available. "
                        "Install a recommended 3rd party backend package; or, install keyrings.alt"),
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
    "fatal: not a git repository (or any of the parent directories): .git",  # no `git init` above
    "Error: Cannot open /dev/shm/demo",
    "Error: file x not found\nwarning: prompt skipped, stdin is not a tty",
    "Reading the flags of a.img\nchattr: Inappropriate ioctl for device",
    "'demo' was not found on PATH. Install it and run `demo login`.",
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
    "Error: APP_KEY is not set",
    "could not connect to 127.0.0.1:502",
    "could not connect to 100.2.1.60:502",
    "[warn] watchdog: Failed to connect to bus: No medium found\nError: no such file: data.csv",
    "go: go.mod file not found in current directory or any parent directory; see 'go help modules'",
    "chmod: cannot access '/dev/null/x': Not a directory",
    "could not connect to 172.17.0.2:502",  # another container
    "Failed to connect to database at localhost, see docs.example.com",
    "Error: no device found in demo.toml",
    "Error: no device named 'kitchen' found",
    # No question that nobody answered: another process ended.
    'Traceback (most recent call last):\n  File "/usr/lib/python3.12/multiprocessing/connection.py", line 399'
    ", in _recv\n    raise EOFError\nEOFError",
    TRACE + '  File "/usr/lib/python3.12/gzip.py", line 541, in read\n    raise EOFError\nEOFError',
    # The command is wrong, or something else is.
    "Error: No such command 'run'.\nTo begin, run: `demo login`",
    "Error: No such option: --port\nRun: `demo login` to begin",
    "error: unrecognized subcommand 'run'\nSet DEMO_API_KEY first.",
    "Error: cannot reach localhost. Set DEMO_TOKEN if the server asks for one.",
    "Failed to connect to bus: No medium found\nError: no such file: data.csv",
    # Only the last traceback is why it failed.
    TRACE + "KeyError: 'OPENAI_API_KEY'\nretrying\n" + TRACE + "ZeroDivisionError: division by zero",
    "tool: error: unrecognized arguments: --api-key x",
    "Error: No such option: --token",
    "Error: POSTGRES_PASSWORD is not set",
    "Error: config.toml not found\nAborted!",
    "make: *** [Makefile:3: test] Aborted",
    "fatal: could not read Username for 'https://github.com': No such device or address",
    "psql: error: connection to server failed: Connection refused",
    # An address that isn't well known may be mistyped, or gone.
    "curl: (6) Could not resolve host: gihtub.com",
    "curl: (6) Could not resolve host: pypi.org.example.dev",
    "curl: (6) Could not resolve host: my-pypi.org",
    f"{RETRY}NameResolutionError(\"HTTPSConnection(host='pypi.demo.dev', port=443): Failed to resolve "
    f"'pypi.demo.dev' ([Errno -2] Name or service not known)\")': /simple/x/\n{NO_X}",
    "  cause: Failed to fetch: https://pypi.demo.dev/simple/x/\n  cause: failed to lookup address "
    "information: Name or service not known",
    # Nor is the address of a mirror, if the page asked of it is a well-known one's.
    "fatal: unable to access 'https://demo.dev/https://github.com/a/b/': Could not resolve host: demo.dev",
    "npm error request to https://demo.dev/github.com/x failed, reason: getaddrinfo ENOTFOUND demo.dev",
    "error: Failed to fetch: `https://demo.dev/https://github.com/a.whl`\n  cause: dns error\n"
    "  cause: failed to lookup address information: Name or service not known",
    "curl: (6) Could not resolve host: demo.dev\nsee https://github.com",
    "Looking in indexes: https://pipy.org/simple\n"
    f"{RETRY}NewConnectionError('<pip._vendor.urllib3.connection.HTTPSConnection object at 0x7f>: [Errno -3] "
    f"Temporary failure in name resolution')': /simple/x/\n{NO_X}",
    # Not why it failed.
    'npm warn audit: getaddrinfo ENOTFOUND registry.npmjs.org\nnpm error Missing script: "start"',
    'npm error code ENOTFOUND: getaddrinfo ENOTFOUND registry.npmjs.org\nnpm error Missing script: "start"',
    "can't check for updates: Could not resolve host: github.com\nx.sh: line 5: tool: command not found",
    "curl: (6) Could not resolve host: demo.dev\nx.sh: line 5: tool: command not found",
    "curl: (6) Could not resolve host: github.com\nfatal: unable to auto-detect email address (got 'x')",
    "can't check for updates: Could not resolve host: github.com\nerror: unknown command 'srve'",
    f"{RETRY}NameResolutionError(\"Failed to resolve 'pypi.org' ([Errno -3])\")': /simple/x/\n"
    "Successfully installed x-1\nTraceback (most recent call last):\n  File \"a.py\", line 1, in <module>\n"
    "ModuleNotFoundError: No module named 'x'",
    # It was found, but not the package.
    f"Looking in indexes: https://pypi.org/simple\n{NO_X}",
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
    "Registry not authenticated, using the public one\nerror: no such file: data.csv",
    "Missing required configuration: host, port",
    "Checks (3):", "Results [demo]:", "src/x.py [12]:", "Errors [1]:",  # no questions
    "Could not resolve host: api.testing.dev",
    TRACE + "ImportError: cannot import name 'x'\nSync (demo): aborted",
    TRACE + "ImportError: cannot import name 'x'\n1. a\n2. b\nPending jobs [2]:",
    "error: no such option --x\n1. a\n2. b\nPending jobs [2]:", "1. a\n2. b\nPending jobs [3]:",
    "1. a\n2. b jobs [2]:",
    "Migration (0001_initial): aborted", "Syncing [a, b] (c): aborted", "Provider [1]:",
    'Could not resolve "./button.test"', 'Could not resolve "./settings.example"',
    "error: unable to resolve reference app.settings.example",
    "Missing required configuration: port, token_ttl, password hashing scheme",
    "Missing required configuration: max-token",
    "error: no such file: src/yourself/a.csv", "saved to /path/to/x\nerror: odd value",
])
def test_an_error_that_stays_a_failure(output: str) -> None:
    assert _need(output + "\n") is None


@pytest.mark.parametrize(("command", "path"), [
    ("cd my-app", "my-app"), ("cd existing-project && x", "existing-project"),
    ("demo check chapters/one.md", "chapters/one.md"), ("demo check ./site/", "./site/"),
    ("cd demo", None),  # may be a folder that the project renamed
    ("demo run examples/a.yaml", None), ("demo run examples/a.md", None), ("demo run ./src", None),
    # Settings, code, and what an earlier step should have written may be the project's own.
    ("demo run flows/a.yaml", None), ("demo run a.json", None), ("demo run app.py", None),
    ("demo run a.lua", None), ("demo run a.zig", None), ("demo run prompts/a.md", None),
    ("demo run flows/one/a.md", None), ("uv run demo build talk.md", "talk.md"),
    ("uvx --from x==1 demo build talk.md", "talk.md"), ("demo run --in model.onnx", "model.onnx"),
    ("demo run /media/disk/films", "/media/disk/films"), ("demo run /opt/films", None),
    ("demo run /home/ubuntu/x/films", None),  # ours
    ("demo build -o site/one", None), ("cat chapters/one.md", None), ("demo init chapters/one.md", None),
    ("demo show IMAGE", "IMAGE"), ("demo show CAT_LIST", "CAT_LIST"),
    # These may be meant as they are.
    *((f"demo show {name}", None) for name in (
        "README", "BUILD", "NOTICE", "COPYING", "HEAD", "DEBUG", "AAPL")),
    ("python -m demo /dev/ttyUSB0", "/dev/ttyUSB0"), ("demo read /dev/demo", None),
])
def test_a_path_that_only_the_reader_has(command: str, path: str | None) -> None:
    name = command.split(" && ")[0].split()[-1].removeprefix("./").rstrip("/")
    for says in ("No such file or directory", "No such folder", "Not a directory"):
        assert readers_file(command, [f"Error: {says}: '{name}'"]) == path


@pytest.mark.parametrize(("command", "in_repo", "found"), [
    ("demo import trace.json", False, True), ("demo migrate old.sql", False, True),
    # After a `git clone` they are as likely the project's.
    ("demo import trace.json", True, False), ("psql -f init.sql", True, False),
    ("demo import config.json", False, False), ("demo import my_settings.json", False, False),
    ("demo import flows/trace.json", False, False), ("python load.py trace.json", False, False),
    ("demo copy data/in.jsonl", False, True), ("demo copy data/in.jsonl", True, False),
    ("demo copy data/sample.csv", False, False), ("demo copy data/in", False, False),
    ("demo copy examples/in.csv", False, False),
    ("demo build --logo brand/logo.png", False, False), ("demo plot -o plots/a.png", False, False),
    ("demo build --logo examples/logo.png", False, False), ("demo show x.fits", True, True),
])
def test_data_that_only_the_reader_has(command: str, in_repo: bool, found: bool) -> None:
    path = command.split()[-1]
    says = [f"error: file '{path}' does not exist"]
    assert readers_file(command, says, in_repo) == (path if found else None)


@pytest.mark.parametrize(("path", "found"), [
    ("plan.xlsx", True), ("./my_site", True), ("my_site", False), ("a.kt", False), ("./docs", False)])
def test_an_error_that_does_not_say_that_it_is_a_file(path: str, found: bool) -> None:
    says = [f"demo: error: {path} does not exist"]
    assert readers_file(f"demo show {path}", says, False) == (path if found else None)


@pytest.mark.parametrize(("command", "path"), [
    ('curl -F "file=@report.pdf" localhost:80', "report.pdf"),
    ("curl -F file=@./report.pdf;type=x localhost:80", "report.pdf"),
    ("curl -F file=@setup.py localhost:80", None), ("curl -F file=@examples/a.pdf localhost:80", None),
    ("demo -F file=@report.pdf", None),
])
def test_a_file_to_upload_that_the_error_does_not_name(command: str, path: str | None) -> None:
    error = "curl: (26) Failed to open/read local data from file/application"
    assert readers_file(command, [error]) == path
    assert readers_file(command, ["curl: (7) Failed to connect", "a.txt not found"]) is None


@pytest.mark.parametrize(("command", "says", "path"), [
    ("demo --add ~/plugins", "demo: error: /home/ubuntu/plugins", "~/plugins"),
    ("demo --root main=~/dev", "demo: root 'main' is not a directory: /home/ubuntu/dev", "~/dev"),
    ("demo scan ~/code", "Cannot scan: not an accessible folder: /home/ubuntu/code.", "~/code"),
    # It may be the program that can't make it, or something else that went wrong.
    ("demo new ~/code", "Error: already there: /home/ubuntu/code", None),
    ("demo new ~/code", "Error: a project exists at /home/ubuntu/code", None),
    ("demo new ~/code", "Error: cannot write to /home/ubuntu/code", None),
    ("demo x -o ~/code", "Error: invalid folder: /home/ubuntu/code", None),
    ("demo scan ~/code", "Scanning /home/ubuntu/code", None),
    ("demo scan ~/code", "Error: no parser for /home/ubuntu/code/x", None),
    # The README gives the program a word that it doesn't take.
    ("demo scan ~/code", "Error: unexpected argument, not a name: /home/ubuntu/code", None),
    ("demo ~/code", "Error: unknown command: /home/ubuntu/code", None),
    ("demo ~/code", "Error: not a recognized word, unrecognized: /home/ubuntu/code", None),
    ("demo scan ~/code", "Error: no such option: scan /home/ubuntu/code", None),
    ("demo scan --all ~/code", "Error: --all is not supported for /home/ubuntu/code", None),
    ("demo scan --all ~/code", "Error: unsupported: /home/ubuntu/code", None),
])
def test_a_place_in_the_readers_home_folder(command: str, says: str, path: str | None) -> None:
    assert readers_file(command, ["demo 1.0", says]) == path


@pytest.mark.parametrize(("command", "in_repo", "found"), [
    ("demo -w script.sh", True, True), ("demo check snippet.cpp", True, True),
    ("demo parse intent.py", False, True), ("demo parse intent.py", True, False),
    ("demo run script.sh", False, False), ("demo check src/intent.py", False, False),
    ("demo check test_intent.py", False, False), ("bash script.sh", False, False),
    ("demo generate intent.py", False, False),
])
def test_code_that_a_tool_is_to_work_on(command: str, in_repo: bool, found: bool) -> None:
    path = command.split()[-1]
    assert readers_file(command, [f"lstat {path}: no such file or directory"], in_repo) == (
        path if found else None)


@pytest.mark.parametrize(("command", "path"), [
    ('DEMO_HOME="$HOME/notes" uvx demo', "~/notes"), ("demo $HOME/notes", "~/notes"),
    ("DEMO_HOME=notes demo", None), ("DEMO_HOME=$HOME/.demo demo", None),
])
def test_a_place_in_the_readers_home_folder_by_its_variable(command: str, path: str | None) -> None:
    name = "notes" if path or "/" not in command else ".demo"
    assert readers_file(command, [f"demo: not a directory: /home/ubuntu/{name}"]) == path


@pytest.mark.parametrize(("command", "readme", "found"), [
    ("demo lint jobs.yaml", "", True), ("demo lint jobs.yaml", "$ demo draw -f jobs.yaml -o a.md", True),
    ("demo lint jobs.yaml", "Then `demo draw --in=jobs.yaml` shows it.", True),
    ("demo lint jobs.yaml", "demo lint --strict jobs.yaml", True),
    ("demo lint jobs.yaml", "demo draw \\\n  --file jobs.yaml", True),
    ("demo generate jobs.yaml", "", True), ("demo generate talk.xyz", "`talk.xyz`:", False),
    ("demo scan ./photos", "", True), ("demo scan photos/", "", True), ("demo diff @before.jwt", "", True),
    # The README tells of it, has a step that makes it, or gives it to something else.
    ("demo lint jobs.yaml", "See `jobs.yaml` for a start.", False),
    ("demo lint jobs.yaml", "It has a jobs.yaml.", False),
    ("demo lint jobs.yaml", "`demo draw x.yaml` reads jobs.yaml", False),
    ("demo lint jobs.yaml", "demo make jobs.yaml", False),
    ("demo lint jobs.yaml", "demo init jobs.yaml", False),
    ("demo lint jobs.yaml", "demo x -o jobs.yaml", False),
    ("demo lint jobs.yaml", "demo draw in.csv jobs.yaml", False),
    ("demo lint jobs.yaml", "curl -O https://x.dev/jobs.yaml", False),
    ("demo lint jobs.yaml", "demo draw jobs.yaml  # jobs.yaml has it all", False),
    ("demo scan ./photos", "photos/  # some to start with", False),
    # The project may have it.
    ("demo run jobs.yaml", "", False), ("demo lint config.yaml", "", False),
    ("demo lint ci-config.yaml", "", False),
    ("demo lint pyproject.toml", "", False), ("demo lint sample_jobs.yaml", "", False),
    ("demo lint examples/jobs.yaml", "", False), ("demo scan ./tests", "", False),
    ("demo lint a/b/jobs.yaml", "", False), ("demo lint jobs.py", "", False), ("demo scan photos", "", False),
    ("cat jobs.yaml", "", False), ("pip install -r jobs.txt", "", False),
    ("python lint.py jobs.yaml", "", False), ("demo lint -o jobs.yaml", "", False),
])
def test_a_file_that_the_readme_only_gives_to_a_tool(command: str, readme: str, found: bool) -> None:
    path = command.split()[-1].removeprefix("@")
    text = f"# Demo\n\n```sh\n{command}\n```\n{readme}\n"
    says = [f"Error: '{path}': No such file or directory"]
    assert only_given(command, says, text) == (path if found else None)
    assert only_given(command, [f"Error: {path} is odd"], text) is None


@pytest.mark.parametrize(("before", "command", "may"), [
    ("git clone https://x.dev/demo", "demo lint jobs.yaml", True), ("mkdir photos", "demo scan ./pics", True),
    ("demo init", "demo lint flow.yaml", True), ("$ demo init shop", "demo lint shop.yaml", True),
    ("demo db init", "uvx demo db show state.json", True), ("demo export -o a.yml", "demo lint b.yaml", True),
    ("demo scan --out ./sites", "demo check ./site", True), ("demo scan > a.yml", "demo lint b.yaml", True),
    ("", "demo lint jobs.yaml", False), ("pip install demo", "demo lint jobs.yaml", False),
    ("demo draw a.yaml", "demo lint jobs.yaml", False), ("demo --version", "demo lint jobs.yaml", False),
    ("other init", "demo lint jobs.yaml", False), ("git status", "demo lint jobs.yaml", False),
    # A place in the home folder isn't in a clone that is somewhere else.
    ("git clone https://x.dev/demo", "demo check ~/notes", False), ("mkdir x", "demo check ~/notes", False),
    ("git clone https://x.dev/demo ~/demo-src", "demo check ~/demo_src", True),
    ("git clone https://x.dev/demo $HOME/demo-src", "demo check ~/demo_src", True),
    ("cd ~\ngit clone https://x.dev/demo", "demo check ~/demos", True),
    ("demo init", "demo check ~/notes", True), ("demo init", "demo check ~/notes/talk.md", False),
])
def test_what_an_earlier_step_may_have_made_by_another_name(before: str, command: str, may: bool) -> None:
    assert may_have_made(command.split()[-1], command, before) is may


@pytest.mark.parametrize(("commands", "made"), [
    ("demo new talk", True), ("demo add --name=talk", True), ("demo new talks", False), ("demo setup", False),
])
def test_code_that_a_command_above_names(commands: str, made: bool) -> None:
    assert made_above("talk.go", commands, "") is made
    assert not made_above("talk.md", commands, "")


@pytest.mark.parametrize(("command", "error", "word"), [
    ("demo list DATABASE", "Invalid value for 'database': file 'DATABASE' does not exist.", "DATABASE"),
    ("demo COMMAND --help", "Error: No such command 'COMMAND'.", "COMMAND"),
    ("demo help TYPE  # its keys", "error: unknown step type 'TYPE'", "TYPE"),
    ("demo task done TASK-ID", "Error: Item 'TASK-ID' not found.", "TASK-ID"),
    ("disk-tool list DISK", "Invalid value: DISK does not exist", "DISK"),
    ("python dump.py", "FileNotFoundError: [Errno 2] No such file or directory: 'PATH_TO_FILE'",
     "PATH_TO_FILE"),
    # Meant as it is, and the README's mistake.
    ("demo quote AAPL", "Error: symbol 'AAPL' not found.", None),
    ("demo --format JSON x", "Error: unknown format JSON (choose from json, csv)", None),
    ("demo show TASK-ALPHA", "Error: task 'TASK-ALPHA' not found", None),
    ("demo load DEMO", "demo: error: preset DEMO not found", None),
    ("demo run", "Error: variable PATH_TO_MODEL not found in the settings", None),
    ("demo run", "KeyError: YOUR_FOLDER not found", None),
    ("demo show NIGHT", "Unknown theme NIGHT, not in: night, day", None),
    ('demo query "TABLE"', "Error: no such table: TABLE", None),
    ("demo list DATABASE", "Error: the database is locked", None),
])
def test_a_word_that_stands_for_the_readers_own(command: str, error: str, word: str | None) -> None:
    assert stand_in(command, ["Usage: demo [OPTIONS]", error]) == word


@pytest.mark.parametrize(("above", "before", "error", "path"), [
    ("Run `demo-login`. It will generate a `demo.ini` here.", "", "Could not find configuration file.",
     "demo.ini"),
    ("Create `~/.config/demo.yaml`.", "", "Configuration file does not exist: /home/ubuntu/.config/demo.yaml",
     "~/.config/demo.yaml"),
    ("```yaml\n# .demo.yml\njobs: []\n```", "pip install demo",
     "Config not found! Looked in /home/ubuntu/demo", ".demo.yml"),
    # Another file, one that a command was to make, and a README that doesn't tell of any.
    ("Create `demo.yaml`.", "", "Configuration file not found: /etc/demo/other.toml", None),
    ("Create `demo.yaml`.", "", "SSH config file not found: /home/ubuntu/.ssh/demo/config", None),
    ("This creates a `demo.yaml`:", "demo init", "Error: config file not found", None),
    ("Create `demo.yaml`:", "cp demo.example demo.yaml", "Error: config file not found", None),
    ("The settings are in `demo.yaml`.", "", "Error: config file not found", None),
    ("Create `demo.yaml`.", "", "Error: the config file has no jobs", None),
    ("First, you need to create a `demo.yaml`.", "", "Error: config file not found", "demo.yaml"),
    ("If you have none, please create a `demo.yaml`.", "", "Error: config file not found", "demo.yaml"),
    ("Create `demo.yaml` with `demo-login`.", "", "Error: config file not found", "demo.yaml"),
    # A program should have made it, or nobody has to.
    ("Demo creates a `demo.yaml` on its first run.", "", "Error: config file not found", None),
    ("`demo-gui` creates a `demo.yaml` on its first run.", "", "Error: config file not found", None),
    ("It will create a `demo.yaml`.", "", "Error: config file not found", None),
    ("Run `demo check`. It will create a `demo.yaml`.", "", "Error: config file not found", None),
    ("`demo-login --all` creates a `demo.yaml`.", "demo-login", "Error: config file not found", None),
    ("Create `demo.yaml` with `demo-login`.", "demo-login", "Error: config file not found", None),
    ("Run `demo-login`.\n\nDemo creates a `demo.yaml`.", "", "Error: config file not found", None),
    ("There is no need to create a `demo.yaml`.", "", "Error: config file not found", None),
    ("You don't have to create a `demo.yaml`.", "", "Error: config file not found", None),
    ("Create a project from `demo.yaml`.", "", "Error: config file not found", None),
    ("Create a project. Its settings are in `demo.yaml`.", "", "Error: config file not found", None),
])
def test_settings_that_the_reader_was_told_to_make(above: str, before: str, error: str,
                                                   path: str | None) -> None:
    assert lacks_config("demo check --all", ["demo 1.0", error], above, before) == path


def test_settings_that_the_command_names() -> None:
    error = ["Error: config file not found: demo.yaml"]
    assert lacks_config("demo check --file demo.yaml", error, "Create `demo.yaml`.", "") is None


@pytest.mark.parametrize(("command", "error", "before", "found"), [
    ("uv init", "error: Cannot initialize a project in `/x` because `pyproject.toml` already exists", "",
     True),
    ("uv init --app", "error: pyproject.toml already exists", "pip install demo", True),
    ("uv init", "error: no name given", "", False),
    ("uv sync", "error: pyproject.toml already exists", "", False),
    # The project's own should cope with it.
    ("demo init", "error: demo.yaml already exists (use --force)", "pip install demo", False),
    ("demo init", "The following paths are ignored by one of your .gitignore files:", "", False),
    ("uv init", "The following paths are ignored by one of your .gitignore files:", "", False),
    # The README's own order, or its own folder
    ("uv init", "error: pyproject.toml already exists", "uv init x", False),
    ("uv init", "error: pyproject.toml already exists", "touch pyproject.toml", False),
    ("uv init", "error: pyproject.toml already exists", "git clone https://x.org/demo\ncd demo", False),
])
def test_a_new_project_inside_the_projects_own_copy(command: str, error: str, before: str,
                                                    found: bool) -> None:
    assert starts_own_project(command, [error], before) is found


@pytest.mark.parametrize(("error", "readme", "found"), [
    ("ModuleNotFoundError: No module named 'pythoncom'", "Requires Windows and Excel.", True),
    ("Some have no matching distributions available for your environment:\n    pywin32",
     "It installs `pywin32` and only works on Windows.", True),
    ("ModuleNotFoundError: No module named 'winreg'", "Mostly for Windows.", False),
    ("ModuleNotFoundError: No module named 'winreg'", "Requires Windows or macOS.", False),
    ("ModuleNotFoundError: No module named 'demo'", "Requires Windows.", False),
    # Something else went wrong, or the README says it of something else or no more.
    ("warning: No module named 'win32api', no tray icon\ndemo: error: unrecognized arguments: --fast",
     "The tray icon is Windows-only.", False),
    ("ERROR: No matching distribution found for pywin32", "The tray icon is Windows-only.", False),
    ("ERROR: No matching distribution found for pywin32",
     "The tray icon is Windows-only.\nIt uses `pywin32`.", False),
    ("ERROR: No matching distribution found for pywin32", "`pywinpty` is Windows-only.", False),
    ("ERROR: No matching distribution found for pywin32", "The `x` extra (`pywin32`) is Windows-only.", True),
    ("ModuleNotFoundError: No module named 'winreg'", "Demo is not Windows-only: it runs on Linux.", False),
    ("ModuleNotFoundError: No module named 'winreg'", "Demo isn't a Windows-only tool.", False),
    ("ModuleNotFoundError: No module named 'winreg'", "Demo is no longer Windows-only.", False),
    ("ModuleNotFoundError: No module named 'winreg'", "It does not run on Linux. Windows only!", True),
])
def test_what_only_windows_has(error: str, readme: str, found: bool) -> None:
    assert for_windows(error.split("\n"), readme) is found


@pytest.mark.parametrize(("prose", "made"), [
    ("Save this as `talk.dat`:", False), ("Save the following in a file `talk.dat`:", False),
    ("Create the model `talk.dat` with `demo x`:", True), ("Save the results as `talk.dat`:", True),
    ("Then it will save it as `talk.dat`.", True),
    ("It saves the talk as `talk.dat`.", True), ("This creates `talk.dat`:", True),
])
def test_a_file_that_the_reader_is_told_to_save(prose: str, made: bool) -> None:
    assert made_above("talk.dat", "demo x", prose) is made


@pytest.mark.parametrize(("command", "above", "found"), [
    ("chmod +x demo-linux-x64", "Download it from the releases page.", True),
    ("tar -xzf ./demo-1.2-linux-amd64.tar.gz", "Get the latest release:", True),
    ("chmod +x demo-linux-x64", "Then run it:", False),
    ("chmod +x demo-linux-x64", "Build a release:", False),
    ("chmod +x demo", "Download it from the releases page.", False),
    ("chmod +x install-linux.sh", "Download it from the releases page.", False),
])
def test_a_release_file_to_download_by_hand(command: str, above: str, found: bool) -> None:
    name = command.split()[-1].removeprefix("./")
    assert by_hand(command, [f"x: cannot access '{name}': No such file or directory"], above) == (
        name if found else None)
    assert by_hand(command, ["x: permission denied"], above) is None
    # A command got it, so one of the two names may be wrong.
    for gets in ("curl -LO https://x.org/releases/download/v1/demo_linux_x64", "gh release download v1",
                 "curl -LO https://x.org/dl/demo-linux-amd64",
                 "wget \\\n  https://x.org/releases/latest/download/demo"):
        assert by_hand(command, [f"x: '{name}': No such file or directory"], above, gets) is None


def test_a_long_word_is_no_release_file() -> None:
    gone, word = ["x: No such file or directory"], "a_linux" * 4000 + "!"
    with cpu_limit(0.5):
        assert by_hand(f"chmod +x {word}", gone, "Download it") is None


REFUSED = "curl: (7) Failed to connect to localhost port 8000 after 0 ms: Couldn't connect to server"


@pytest.mark.parametrize(("undone", "command", "output", "waits"), [
    ("demo setup", "demo send hi", "demo is not configured. Run: demo setup", True),
    ("demo init <key>", "demo ls", 'Set it up by running "demo init <key>" and try again', True),
    ("demo index <dir>", "demo ask x", "No index. Run `demo index` first.", True),
    ("demo init <key>", "demo ls", "Run `demo init --help` for more.", False),
    ("demo init <key>", "demo init --force", "Run `demo init` first", False),
    ("demo setup", "demo ls", "Next: run demo setup\nFetch failed: timeout", False),
    ("demo setup", "demo ls", "[INFO] make sure to run demo setup\nno such column: x", False),
    ("demo setup", "demo ls", "error: x is odd; inspect with: demo setup", False),
    ("docker compose build", "demo doctor", "Run docker compose run demo doctor", False),
    ("demo scan ~/x.csv -o r.csv", "demo draw --rules r.csv", "File 'r.csv' does not exist.", True),
    # Both only read it, so it may be the README's mistake.
    ("demo scan a.csv --key <key>", "demo draw a.csv", "File 'a.csv' does not exist.", False),
    ("demo add night ~/x.png", "demo use night", "Unknown theme: 'night'", True),
    ("demo add night ~/x.png", "demo use night", "night: the file is odd", False),
    ("demo add night ~/x.png", "demo night", "Unknown command 'night'", False),
    ("tool add demo -- x", "demo check", "demo: folder ~/x does not exist", False),
    ("demo migrate app_x --key <key>", "cd app_x", "bash: cd: app_x: No such file or directory", False),
    ("docker compose up -d", "curl localhost:8000/health", REFUSED, True),
    ("docker run -p 8000:80 x", "curl localhost:8000", REFUSED, True),
    ("docker run -p 9000:80 x", "curl localhost:8000", REFUSED, False),
    ("docker run -p 9000:8000 x", "curl localhost:8000", REFUSED, False),  # 8000 only inside it
    ("docker run -d x", "curl localhost:8000", REFUSED, False),
    ("docker compose up -d db", "curl localhost:8000", REFUSED, False),
    ("demo serve --key <key>", "curl localhost:8000", REFUSED, True),
    ("demo scan <dir>", "curl localhost:8000", REFUSED, False),
    ("npm run start:dev", "curl localhost:8000", REFUSED, True),
    ("docker compose up -d", "demo run", f"{TRACE}ConnectionError: Error 111 at localhost:6379", True),
    # A comment, and "set up", start nothing.
    ("demo login --key <key>  # sign up first", "curl localhost:8000", REFUSED, False),
    ("demo set up", "curl localhost:8000", REFUSED, False),
    ("demo add server <url>", "curl localhost:8000", REFUSED, False),
    # Its own server crashed.
    ("docker compose up -d", "curl localhost:8000", f"{TRACE}KeyError: 'listen'\n{REFUSED}", False),
    ("docker compose up -d", "demo serve & sleep 3; curl localhost:8000", REFUSED, False),
    ("docker compose up -d", "demo-server & sleep 3; curl localhost:8000", REFUSED, False),
    ("docker compose up -d", "demo serve | tee log", REFUSED, True),  # it needs the database itself
    # Both only read it.
    ("demo upload website --key <key>", "demo build website", "website: No such file or directory", False),
    ("demo create-app site <key>", "demo build site", "No such folder: site", True),
    ("docker run --name cache x", "demo clear cache", "Error: cache not found", True),
    ("demo init --output ./app", "python app/x.py", "can't open file './app/x.py': No such file", True),
    ("demo init --output ./app", "python application/x.py", "can't open file 'application/x.py'", False),
    ("demo init --output ./", "python /srv/x.py", "can't open file '/srv/x.py': No such file", False),
    ("demo build <x> -o ./site", "demo check site/", "Path 'site' does not exist.", True),
    ("demo reindex <x>", "demo show", "no a.db: run `reindex` first, or name one", True),
    ("demo reindex <x>", "other show", "no a.db: run `reindex` first, or name one", False),
    ("demo reindex <x>", "demo show", "it failed; to run `reindex` again is no use", False),
    # The installer's own notice.
    ("pip install <x>", "demo run", "[notice] To update, run: pip install --upgrade pip\n3 failed", False),
    ("npm install <x>", "demo run", "npm notice To update run: npm install -g npm@11\n3 failed", False),
])
def test_what_a_step_left_undone_would_have_made(undone: str, command: str, output: str, waits: bool) -> None:
    assert waits_for(undone, command, output.split("\n"), False) is waits
    if output == REFUSED:  # the README's own server runs, so this may be a wrong port
        assert not waits_for(undone, command, [output], True)


@pytest.mark.parametrize(("undone", "command", "stands_for", "same"), [
    ("demo show scan.vcf", "demo draw --in=./scan.vcf", False, True),
    ("demo show scan.vcf", "demo draw scan.vcf", True, False),  # a step for another reason: see above
    ("demo show /path/to/scan.vcf", "demo draw scan.vcf", True, True),
    ("demo show path/to/your/app/meta.json", "demo draw meta.json", True, True),
    ("demo show /path/to/scan.nii.gz", "demo draw scan.nii.gz", True, True),
    ("demo show /path/to/scan.vcf", "demo draw scan.vcf", False, False),
    ("demo show /path/to/other.vcf", "demo draw scan.vcf", True, False),
    # The project may have them.
    ("demo show main.py", "demo draw main.py", False, False),
    ("demo show config.yaml", "demo draw config.yaml", False, False),
])
def test_a_file_that_a_step_left_undone_was_given_too(
        undone: str, command: str, stands_for: bool, same: bool) -> None:
    name = command.split()[-1].rpartition("=")[2].removeprefix("./")
    assert lacks_same_file(undone, command, [f"Error: {name}: No such file"], stands_for) is same
    assert not lacks_same_file(undone, command, [f"Error: {name} is odd"], stands_for)
    assert not lacks_same_file(undone, command, ["Error: b.txt: No such file"], stands_for)


@pytest.mark.parametrize("word", ["/path/to/" + "a-" * 20_000, "path/to" + "/path" * 20_000,
                                  "/path/to/" + "a." * 20_000 + "-"])
def test_a_long_word_stands_for_no_file(word: str) -> None:
    with cpu_limit(0.5):
        assert not lacks_same_file(f"demo x {word}", "demo y a.vcf", ["a.vcf not found"], True)


@pytest.mark.parametrize(("undone", "command", "output", "waits"), [
    ("demo login <key>", "demo send", "Error: No saved connection. Log in first.", True),
    ("demo-connect <key>", "demo send", "No saved connection. Run: demo-connect <key>", True),
    ("demo init <key>", "demo-server", "Main config file not found", True),
    ("demo init <key>", "demo send", "demo is not set up yet", True),
    ("demo index <file>", "demo send", "Error: No index found", True),
    ("demo run <key>", "demo stop", "No daemon PID file found", True),
    ("demo login <key>", "demo send", TRACE + "RuntimeError: session not found", True),
    ("demo run --at 9:00", "demo stop", "No demo run is active.", True),
    ("demo run --at 9:00", "demo stop", "Error: no run command given", False),
    ("demo login <key>", "demo stop", "No demo run is active.", False),
    ("other login <key>", "demo send", "Error: No saved connection. Log in first.", False),
    # Another command would have made it, which the README may leave out.
    ("demo login <key>", "demo find cat", "Error: No index found", False),
    ("demo login <key>", "demo send", "Error: demo is not configured", False),
    ("demo login <key>", "demo stop", "Error: no running daemon", False),
    ("demo ask <key>", "demo send", "Error: Main config file not found", False),
    ("demo --scan <file>", "demo --list", "No demo servers configured", False),
    ("demo init <key>", "demo send", "Error: demo is not configured. Run `demo setup` first.", False),
    ("demo init <key>", "demo send", "Run demo setup.\nError: no config found", False),
    ("npm run <x>", "npm stop", "Error: no daemon found", False),
    ("git config a <you>", "git-demo go", "Error: config file not found", False),
    ("demo init <key>", "demo send", "Error: plugin redis is not configured", False),
    ("demo index <file>", "demo send", "Error: no index.html in site", False),
    ("demo init <key>", "demo send", "Error: no config option called colour", False),
    # What the command names may be the README's mistake.
    ("demo init <key>", "demo --config night send", "Error: config not found: night", False),
    ("demo init <key>", "demo send", "WARNING: no config found, using defaults", False),
    ("demo init <key>", "demo send", "Error: No config found\nError: odd", False),
    ("demo init <key>", "demo send", "Error: page not found", False),
])
def test_what_a_program_keeps_for_itself(undone: str, command: str, output: str, waits: bool) -> None:
    assert not_set_up(undone, command, output.split("\n")) is waits


@pytest.mark.parametrize(("undone", "output", "ran", "waits"), [
    ("export DEMO_URL=<url>", "Error: DEMO_URL is not set", "demo run", True),
    ("export DEMO_ID=1 DEMO_URL=...", TRACE + "ValueError: DEMO_ID is required", "demo run", True),
    ("# export DEMO_URL=...\ndemo run <x>", "Error: DEMO_URL is not set", "demo run", False),
    ("demo login <key>", "Error: DEMO_URL is not set", "demo run", False),  # nothing sets it
    ("export DEMO_URL=<url>", "Error: OTHER_URL is not set", "demo run", False),
    ("export DEMO_URL=<url> DEMO_ID=1", "Error: set DEMO_URL and DEMO_ID (or DEMO_FILE)", "demo run", True),
    ("export DEMO_URL=<url> DEMO_ID=1", "No model:\n  export DEMO_URL=a DEMO_ID=b\nSee docs", "demo", True),
    ("export DEMO_URL=<url>", "Error: set DEMO_URL and DEMO_ID", "demo run", False),
    ("export DEMO_URL=<url> DEMO_ID=1", "Error: set DEMO_URL and DEMO_ID", "export DEMO_ID=1", False),
    ("export DEMO_TOKEN=...", "Token for Demo portal is required", "demo run", True),
    ("export DEMO_TOKEN=...", "Error: DEMO token missing", "demo run", True),
    # Another token, or the README has the wrong name.
    *(("export DEMO_TOKEN=...", says, "demo run", False) for says in (
        "Error: token missing", "Error: CSRF token missing", "GitHub token not found",
        "Error: end token not found")),
    ("export GITHUB_TOKEN=...", "GitHub token not found", "demo run", True),
    ("export DEMOO_TOKEN=...", "Error: demo token missing", "demo run", False),
    ("export DEMO_TOKEN=...", "Token for Demo portal is required", "export DEMO_TOKEN=x", False),
    ("export DEMO_URL=...", "Token for Demo portal is required", "demo run", False),
    ("export DEMO_TOKEN=...", "Error: unexpected token, a name is required", "demo run", False),
    ('git config user.email "you@x.org"', "fatal: unable to auto-detect email address (got 'x@y.(none)')",
     "git init", True),
    ('git config --global user.name "Your Name"',
     "fatal: unable to auto-detect email address (got 'x@y.(none)')", "git init", False),
    ("git config user.name", "fatal: not a git repository", "git init", False),
    ("git init", "fatal: unable to auto-detect email address (got 'x@y.(none)')", "git init", False),
    ("export DEMO_URL=<url>", "Error: DEMO_HOST is not set (DEMO_URL was renamed)", "demo run", False),
    ("export DEMO_URL=<url>", "Error: DEMO_HOST is missing\n  export DEMO_URL=x\nSee docs", "demo", False),
    ("export DEMO_URL=<url>", "Error: bad flag --x\nset DEMO_URL to change the server\nexit", "demo", False),
    ("export DEMO_KEY=<key>", "Error: DEMO_API_KEY is not set", "demo run", False),
    # Set in another way, which didn't work.
    *(("export DEMO_URL=<url>", "Error: DEMO_URL is not set", ran, False) for ran in (
        "demo config set DEMO_URL x", "echo 'DEMO_URL = x' > .env", "DEMO_URL: x", "export DEMO_URL=x")),
    ("export DEMO_URL=<url>", "WARNING: DEMO_URL is not set", "demo run", False),
    ("export DEMO_URL=<url>", "Error: DEMO_URL is not set\nError: odd", "demo run", False),
    ("export DEMO_URL=<url>", "Error: cannot reach DEMO_URL", "demo run", False),
])
def test_a_setting_that_a_step_left_undone_makes(undone: str, output: str, ran: str, waits: bool) -> None:
    assert unset_setting(undone, output.split("\n"), ran) is waits


TABLE = "| Name | |\n|---|---|\n| `DEMO_URL` | {} |\n"
DEFAULTS = "| Name | Default |\n|---|---|\n| `DEMO_URL` | {} |\n"


@pytest.mark.parametrize(("output", "readme", "ran", "name"), [
    ("Error: DEMO_URL is not set", TABLE.format("Your server"), "demo run", "DEMO_URL"),
    (TRACE + "ValueError: DEMO_URL is required", TABLE.format("yes | Your server"), "demo run", "DEMO_URL"),
    # It says itself that it does without, or only speaks of it.
    ("Error: DEMO_URL is not set", TABLE.format("Your server (optional)"), "demo run", None),
    ("Error: DEMO_URL is not set", TABLE.format("No | Your server"), "demo run", None),
    ("Error: DEMO_URL is not set", "`demo init` writes `DEMO_URL`.", "demo run", None),
    ("Error: DEMO_URL is not set", TABLE.format("Your server"), "export DEMO_URL=x", None),
    ("Error: DEMO_HOST is not set", TABLE.format("Your server"), "demo run", None),
    ("DEMO_URL is not set\nError: odd", TABLE.format("Your server"), "demo run", None),
    # What the README says it is without it.
    ("Error: DEMO_URL is not set", TABLE.format("Defaults to this machine"), "demo run", None),
    ("Error: DEMO_URL is not set", DEFAULTS.format("`http://localhost`"), "demo run", None),
    ("Error: DEMO_URL is not set", DEFAULTS.format("(none)"), "demo run", "DEMO_URL"),
])
def test_a_setting_that_the_readme_lists(output: str, readme: str, ran: str, name: str | None) -> None:
    assert named_setting(output.split("\n"), readme, ran) == name


def test_many_blank_lines_before_are_read_fast() -> None:
    with cpu_limit(1):
        assert not needs_first_shell("demo", " \n" * 75_000 + "demo x")
        assert needs_first_shell("greet", " \n" * 75_000 + "greet () { echo; }")
        assert needs_first_shell("demo", " \n" * 75_000 + "  exec bash")


def test_a_long_row_is_read_fast() -> None:
    with cpu_limit(2):
        assert named_setting(["Error: DEMO_URL is not set"], TABLE.format("|" * 200_000), "") == "DEMO_URL"


@pytest.mark.parametrize(("command", "output", "commands", "name"), [
    ("demo ask", "Error: connect ECONNREFUSED 127.0.0.1:11434", "demo ask", "Ollama"),
    ("demo --port 5901", "Error: Connection refused", "demo --port 5901", "VNC"),
    ("demo ask", "Error: connect ECONNREFUSED 127.0.0.1:11434", "ollama serve\ndemo ask", None),
    ("demo ask", "Error: connect ECONNREFUSED 127.0.0.1:6379", "docker compose up -d", None),
    ("demo ask", "Error: connect ECONNREFUSED 127.0.0.1:8000", "demo ask", None),  # may be its own
    # The README has a way to start it, which didn't.
    *(("demo ask", "Error: connect ECONNREFUSED 127.0.0.1:6379", starts, None) for starts in (
        "docker run -d \\\n  -p 6379:6379 cache", "make services", "demo up", "./scripts/start-db.sh",
        "sudo service redis start", "redis-server --daemonize yes")),
    ("demo ask", "Error: connect ECONNREFUSED 127.0.0.1:27017", "mongod --dbpath x &", None),
    ("demo ask", "Error: connect ECONNREFUSED 127.0.0.1:6379", "redis-cli ping\nalembic upgrade", "Redis"),
    ("demo ask", "Error: connect ECONNREFUSED ::1:3306", "demo ask", "MySQL"),
    ("demo ask", "Error: connect ECONNREFUSED 2001:db8::1:3306", "demo ask", None),
    ("demo ask", "Error: connect ECONNREFUSED 10.0.0.1:6379", "demo ask", None),
    ("demo ask", "Error: no answer in localhost:6379", "demo ask", None),
])
def test_a_server_that_the_readme_does_not_start(
        command: str, output: str, commands: str, name: str | None) -> None:
    assert absent_server(command, [output], commands) == name


def test_what_a_nodejs_program_threw_above_its_stack() -> None:
    def died(frames: int, after: str = "") -> list[str]:
        stack = "\n".join(f"    at step (/home/ubuntu/demo/index.js:{n}:23)" for n in range(frames))
        return (f"Starting...\n/home/ubuntu/demo/promise.js:242\n  throw it;\n  ^\n\n"
                f"Error: connect ECONNREFUSED 127.0.0.1:3306\nwith a second line\n{stack} {{\n"
                f"  code: 'ECONNREFUSED'\n}}\n\nNode.js v26.15.1\n{after}").split("\n")

    for frames in (1, 9, 13):
        for after in ("", "npm error code 1"):
            lines = error_lines(died(frames, after))
            assert lines.count("Error: connect ECONNREFUSED 127.0.0.1:3306") == 1, frames
            assert lines.count("with a second line") == 1
            assert absent_server("npm run db", died(frames, after), "npm run db") == "MySQL"
    assert error_lines(died(13))[:2] == ["Error: connect ECONNREFUSED 127.0.0.1:3306", "with a second line"]
    # Nothing but a stack, no stack at all, or a version that a program only mentions.
    assert len(error_lines(["    at x (y.js:1:1)"] * 30 + ["", "Node.js v26.15.1"])) == 15
    assert error_lines(["Node.js v26.15.1"]) == ["Node.js v26.15.1"] and error_lines([]) == []
    assert error_lines(["a", "", "Node.js v26.15.1", "b"]) == ["a", "Node.js v26.15.1", "b"]
    assert "Starting..." not in error_lines(died(13))


@pytest.mark.parametrize(("output", "program"), [
    ("Error: Failed to connect to Blender: Connection refused", "Blender"),
    ("Error: Cannot reach Blender at 127.0.0.1:80", "Blender"), ("Error: Blender is unreachable", "Blender"),
    ("Error: Failed to connect to server: Connection refused", None),
    ("Error: Failed to connect to Blender plugin: odd", None),
    ("WARNING: Blender is unreachable\nError: odd", None),
])
def test_a_program_that_does_not_answer(output: str, program: str | None) -> None:
    assert doesnt_answer(output.split("\n")) == program


@pytest.mark.parametrize(("command", "output", "path"), [
    ("go run ./cmd/demo", "stat /home/ubuntu/demo/cmd/demo: directory not found", None),
    ("go build -o demo ./cmd/demo", "stat /home/ubuntu/demo/cmd/demo: directory not found", None),
    ("go run ./cmd/demo talk.md", "open talk.md: no such file or directory", "talk.md"),
    ("go run -race ./cmd/demo ./site", "open site: no such file or directory", "./site"),
    ("go run main.go check ./site", "open site: no such file or directory", "./site"),
])
def test_a_program_that_go_runs_is_the_projects_own(command: str, output: str, path: str | None) -> None:
    assert readers_file(command, [output]) == path


@pytest.mark.parametrize(("above", "path"), [
    ("Put this in `cmd/app/main.go`:\n\n```go\npackage main\n```\n", "cmd/app"),
    ("```go\npackage demo\n```\n", None), ("This is the package main of all.\n", None), ("", None),
])
def test_a_go_program_that_the_readme_has_the_reader_write(above: str, path: str | None) -> None:
    gone = ["stat /home/ubuntu/demo/cmd/app: directory not found"]
    assert readers_file("go run ./cmd/app", gone, above=above) == path
    assert readers_file("go run ./cmd/app", ["cmd/app/main.go:3:1: syntax error"], above=above) is None


@pytest.mark.parametrize(("program", "output"), [
    ("tmux", "Checking prerequisites...\nERROR: tmux is required but not installed. Aborting."),
    ("tmux", "tmux is not installed, or not on the PATH."),
    ("cloc", "demo: cloc is not installed or not on PATH. demo needs cloc 2.06 or later"),
    ("glab", "demo: error: The glab CLI is not on PATH. Install it from https://gitlab.com/x."),
    ("Deno", TRACE + "RuntimeError: Deno is required but not found on PATH."),
    ("Nim", "\u274c Error: Nim compiler not found in PATH."),
    ("hmmsearch", TRACE + "ValueError: 'hmmsearch' NOT found in your PATH, Please install it."),
    ("adb", "error: adb not found. Install Android SDK Platform-Tools and add it to PATH"),
    ("Codex", "Error: Codex CLI was not found; install it, then rerun this command."),
    ("sbatch", RAN + "FileNotFoundError: [Errno 2] No such file or directory: 'sbatch'"),
    ("PostgreSQL", 'connection to server at "localhost" (127.0.0.1), port 5432 failed: Connection refused\n'
                   "\tIs the server running on that host and accepting TCP/IP connections?"),
    (None, TRACE + "FileNotFoundError: [Errno 2] No such file or directory: 'sbatch'"),  # a file
    (None, RAN + "FileNotFoundError: [Errno 2] No such file or directory: './build/demo'"),
    (None, "Package is not installed. Expected to find\n  /x/demo"),
    (None, "UI dependencies not installed"),
    ("docker", "error: docker is not installed"),
    (None, "Error: fastapi is not installed"),  # may be a package that its own install left out
    (None, "Error: plugin not found. Install it first"),
    (None, "Package 'fastjet' is not installed. Run: demo install fastjet"),
    (None, "The install folder is not on your PATH."),
    (None, "This is not on your PATH."),
    ("Azure CLI", "Error: Azure CLI was not found in PATH."),
    (None, RAN + "FileNotFoundError: [Errno 2] No such file or directory: 'say'"),  # only macOS has it
    (None, "WARNING: tmux is not installed\nerror: no such session"),
    (None, "File not found: talk.md"),
])
def test_a_program_that_a_command_cant_find(program: str | None, output: str) -> None:
    assert lacks_program(report.screen_lines(output + "\n")) == program


@pytest.mark.parametrize(("reason", "says", "program"), [
    ("another product", "Runs in [tmux](https://x.org) sessions.", "tmux"),
    ("needs Docker", "Or against the local Docker lab:", "docker CLI"),
    ("unclear error", "It draws a dashboard.", "tmux"),  # so nobody told the reader
    ("unclear error", "It uses uv.", "uv"),  # a tool that a README should install
    ("another product", "You need [uv](https://docs.astral.sh/uv/).", "uv"),
    ("unclear error", "The demo tool.", "demo"),
    ("unclear error", "It draws a tree of tasks.", "tree"),
    ("another product", "It calls `tree`.", "tree"),
    ("unclear error", "Faster than `rg`, and unlike [rg](https://x.org) it is small.", "rg"),
    ("another product", "Faster than `rg`, which it calls.\n\nIt needs rg.", "rg"),
    ("unclear error", "Starts demo-server.", "demo-server"),  # its own
])
def test_it_is_the_readers_if_the_readme_speaks_of_it(reason: str, says: str, program: str) -> None:
    md = f"{says}\n\n```sh\ndemo start\n```\n"
    out = f"Error: {program} was not found on PATH\n"
    b = report.build("README.md", prepare_all(parse(md), md), {0: BlockResult(1, out, 1, 0.1)}, markdown=md,
                     own={"demo"}).blocks[0]
    assert (b.status, b.reason) == ("couldn't-verify", reason)


@pytest.mark.parametrize(("reason", "says", "program"), [
    ("another product", "Then paste it with [other](https://x.org).", "other"),
    ("another product", "You need other 2 or later.", "other"),
    ("unclear error", "It draws a dashboard.", "other"),  # so nobody told the reader
    ("unclear error", "Faster than `other`.", "other"),
    ("unclear error", "It has `demo-serve` too.", "demo-serve"), ("unclear error", "Run `dem` first.", "dem"),
    ("unclear error", "It needs a module of yours.", "module"),
    ("another product", "You need `module`.", "module"),
    # A link's text has to be its name alone, and an image is only a picture.
    ("another product", "Runs in [`other`](https://x.org).", "other"),
    *(("unclear error", f"{says} [other](https://x.org).", "other") for says in (
        "Built on", "Built on top of", "Built with", "Powered by", "Inspired by", "Based on", "Unlike",
        "Demo doesn't need", "Demo comes with")),
    ("unclear error", "Built on [uv](https://x.org).", "uv"),
    ("another product", "Built on [other](https://x.org).\n\nYou need [other](https://x.org).", "other"),
    ("another product", "No `uv`? Use pip.", "uv"),
    # Not a word that only looks like the command.
    ("unclear error", "You will need a server.", "Server"), ("unclear error", "You need a server.", "server"),
    ("unclear error", "You need Other 2 or later.", "other"),
    ("another product", "You need the other CLI.", "other"),
    ("another product", "You need `Other`.", "other"), ("another product", "You need UV.", "uv"),
    ("unclear error", "Built with the [Other SDK](https://x.org).", "other"),
    ("unclear error", "See the [other docs][o].\n\n[o]: https://x.org", "other"),
    ("unclear error", "![other](https://x.org/other.svg)", "other"),
    ("unclear error", "[![other](https://x.org/a.svg)](https://x.org/a/demo/actions)", "other"),
    ("another product", "[![Other](https://x.org/a.svg)](https://x.org/a/other)", "other"),
    ("unclear error", "Read it with [`pydoc`](https://docs.python.org/3/library/pydoc.html).", "pydoc"),
])
def test_a_command_that_the_readme_tells_the_reader_to_have(reason: str, says: str, program: str) -> None:
    md = f"{says}\n\n```sh\npip install demo\n```\n\n```sh\n{program} start\n```\n"
    results = {0: BlockResult(0, "", None, 1.0),
               1: BlockResult(127, f"/tmp/x.sh: line 1: {program}: command not found\n", 1, 0.1)}
    b = report.build("README.md", prepare_all(parse(md), md), results, markdown=md, own={"demo"}).blocks[1]
    assert (b.status, b.reason) == ("couldn't-verify", reason)


@pytest.mark.parametrize(("program", "reason"), [
    ("dq", "unclear error"), ("dq-serve", "unclear error"), ("d_q", "unclear error"), ("nb", "unclear error"),
    ("dqx", "another product"),
])
def test_a_command_that_the_repos_own_files_name(program: str, reason: str) -> None:
    md = f"See the [{program}](https://x.org).\n\n```sh\npip install .\n```\n\n```sh\n{program} --help\n```\n"
    results = {0: BlockResult(0, "", None, 1.0),
               1: BlockResult(127, f"/tmp/x.sh: line 1: {program}: command not found\n", 1, 0.1)}
    b = report.build("README.md", prepare_all(parse(md), md), results, markdown=md, own={"demo-kit"},
                     programs={"dq", "d-q", "nb"}).blocks[1]
    assert (b.status, b.reason) == ("couldn't-verify", reason)
    if program == "nb":
        assert "doesn't install: nb" in b.detail


@pytest.mark.parametrize(("path", "error"), [
    ("talk", "File talk not found."), (None, "Not found: talk"), ("a/talk", "Not found: a/talk"),
    (None, "File app.py not found."), (None, "File data/talk.csv not found."),
    (None, "Folder docs not found."),
])
def test_a_file_that_a_program_was_given(path: str | None, error: str) -> None:
    command = "demo talk a/talk app.py data/talk.csv docs"
    assert file_not_found(command, f"Error: {error}") == path


@pytest.mark.parametrize(("above", "path", "made"), [
    ("demo init", "my-app", True), ("npx create-demo", "chapters/one.md", True),
    ("demo init", "existing-app", False), ("demo run", "my-app", False), ("demo init", "talk.md", False),
    ("demo init", "~/my-app", False),
    ("pip install demo\ngit clone https://x.dev/a/demo", "my-app", True),
    ("git clone https://x.dev/a/demo\npip install ./demo", "my-app", False),
])
def test_what_a_step_above_should_have_made(above: str, path: str, made: bool) -> None:
    assert made_above(path, above, "") is made


@pytest.mark.parametrize(("above", "reason"), [
    ("demo --version", "needs your Git repository"), ("mkdir -p x\ncd x", "unclear error"),
    ("demo init x\ncd x", "unclear error"),
    ("git clone https://x.dev/a/x\ncd x", "needs your Git repository"),
])
def test_a_git_repository_in_a_folder_that_the_readme_makes(above: str, reason: str) -> None:
    md = f"```sh\n{above}\n```\n\n```sh\ndemo check\n```\n"
    results = {0: BlockResult(0, "", None, 0.1), 1: BlockResult(1, "Error: Not a git repository\n", 1, 0.1)}
    r = report.build("README.md", prepare_all(parse(md), md), results, markdown=md)
    assert r.blocks[-1].reason == reason


def test_an_exception_for_a_rate_limit() -> None:
    from unrot.needs import missing_need
    assert missing_need(["openai.RateLimitError: Error code: 429 - quota"]) == "rate limit"
    assert missing_need(["ValueError: no RateLimitError: here"]) is None


def test_tests_that_all_need_the_same_thing() -> None:
    line = "FAILED tests/a.py::test_{} - KeyError: 'OPENAI_API_KEY'\n"
    assert _need(line.format(1) + line.format(2) + "2 failed, 3 passed in 1s\n") == "secret"
    gpu = "FAILED tests/a.py::test_3 - RuntimeError: Found no NVIDIA driver on your system.\n"
    assert _need(line.format(1) + gpu) is None


@pytest.mark.parametrize(("output", "asks"), [
    ("  + x\nProceed with install? [Y/n] ", True),
    ("Proceed? [Y/n] npm notice\nnpm notice New major version of npm available!\nnpm notice\n", True),
    ("Done.\nnpm notice\nnpm notice New major version of npm available!\n", False),
    ("Start? [Y/n] \nBye!\n", True), ("Go on (y/N): ", True),
    ("Choose a template:\n 1. Web\n 2. Empty\n (<CTRL+C> to cancel)\n? ", True),
    ("  1.  Follow\n  0.  Exit\n\n  \u2192 Choice (0-1): \n  Cancelled.\n", True),
    ("? Which folder?  [Use arrows to move, type to filter]\n> cmd/a\n  cmd/b\n", True),
    ("? Language: \u203a - Use arrow-keys. Return to submit.\n\u276f   en\n    ja\n"
     "(node:2) [DEP1] Warning\n", True),
    ("? What?\n\u276f a\n\u2191\u2193 navigate \u2022 \u23ce select\n"
     "Error: User force closed the prompt with 0 null\n    at x.js\nNode.js v26\n", True),
    # Answered, or no question at all.
    ("Proceed (Y/n)? \n  Successfully uninstalled x\n", False), ("Steps:\n 1. a\n 2. b\nMore:\n", False),
    ("Use arrow keys to move.\nStarted on port 80\n", False), ("Requires: a\nRequired-by: ", False),
    ("Cancelled.\n", False), ("", False), ("Usage: demo [y/n] FILE\n", False),
    ("1. a\n2. b\nProvider [1]: ", True), ("1. a\n2. b\n[100%]", False), ("1. a\n2. b\n[####]", False),
    ("1. a\n2. b\nDone:", False), ("1. a\n2. b\nWant more?", False),
    ("Options:\n  --color [yes|no]", False), ("Options:\n  -y  confirm [y/n]", False),
    ("Keys:\n  Use arrow keys to scroll, q to quit", False),
])
def test_a_question_that_nobody_answered(output: str, asks: bool) -> None:
    b = _block("```sh\ndemo init\n```\n", BlockResult(0, output, None, 0.1))
    assert (b.status, b.reason, b.line) == (
        ("couldn't-verify", "prompt", 2) if asks else ("pass", None, None))


@pytest.mark.parametrize(("command", "answered"), [
    ("yes | demo", True), ("echo y | demo rm x", True), ("(echo y; echo n) | demo", True),
    ("demo <<< y", True), ("demo <answers", True), ("demo <<EOF\ny\nEOF", True),
    ("demo", False), ("demo | tee log", False), ("curl x.dev/a | sh", False), ("bash <(curl x.dev/a)", False),
    ("yes | other\ndemo", False),
])
def test_a_command_that_gets_its_answer(command: str, answered: bool) -> None:
    b = _block(f"```sh\n{command}\n```\n", BlockResult(0, "Reset? [y/N] ", None, 0.1))
    assert b.status == ("pass" if answered else "couldn't-verify")


def _block(md: str, result: BlockResult) -> report.BlockReport:
    return _strict("README.md", prepare_all(parse(md), md), {0: result}, markdown=md).blocks[0]


NO_KEY = "Error: OPENAI_API_KEY is not set\n"


UNNAMED = ": OPENAI_API_KEY, which the README doesn't mention"


def test_report() -> None:
    b = _block("```sh\ndemo ask\n```\n", BlockResult(1, NO_KEY, 1, 0.1))
    assert (b.status, b.reason, b.detail, b.line, b.exit_code) == (
        "couldn't-verify", "secret", f"secret{UNNAMED} (exit 1 at line 2)", 2, 1)


def test_a_server_that_needs_a_key() -> None:
    md = "```sh\ndemo serve --port 8000\n```\n"
    b = _block(md, BlockResult(1, NO_KEY, None, 0.1, server_error="exited with 1 before listening"))
    assert (b.status, b.reason) == ("couldn't-verify", "secret")
    assert b.detail == f"secret{UNNAMED} (server exited with 1 before listening (line 2))"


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
        lacks_program(output.split("\n"))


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
    assert "asks a question or needs a terminal (exit 1 at line 10)" in out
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


@pytest.mark.parametrize(("command", "output"), [
    ("demo watch", ""), ("uv run demo watch --release", "built 3 files"), ("A=en demo monitor  # hi", ""),
    ("cd app && ./bin/demo daemon", "started (8 monitors)"), ("npx demo -i in.css --watch", "Done in 9ms"),
    ("tail -f demo.log", "x"), ("sudo journalctl -u demo.service -f", "-- No entries --"),
    ("demo go", "Listening. Press Ctrl+C to stop."), ("cd app && demo go", "Use Ctrl-C to quit"),
    ("npm run watch", "Waiting for file changes"),
    ("npm run dev", "Found 0 errors. Watching for file changes."),
    ("npm run dev", "Completed running 'index.js'. Waiting for file changes before restarting..."),
])
def test_a_command_that_is_meant_to_go_on(command: str, output: str) -> None:
    assert stays(f"pip install demo\n{command}\n# That's all.\n", 2, output.split("\n"), False)
    # What comes after it didn't run, so there is more to try than this.
    assert not stays(f"{command}\ndemo x", 1, output.split("\n"), False)


@pytest.mark.parametrize(("command", "output"), [
    ("demo train", "epoch 3"), ("demo ask 'what to watch'", ""), ("tail -n 5 demo.log", ""),
    ("demo watch", "could not reach the server, retrying"),
    ("demo go", "Press Ctrl+C to stop\nTraceback (most recent call last):"),
    # It waits for something that isn't there.
    ("demo go", "Waiting for the database on localhost:5432 (press Ctrl+C to quit)"),
    ("demo watch", "Connecting to localhost:5432 ..."), ("demo go", "Press Ctrl+C to cancel"),
    ("pip install watch", ""), ("demo daemon status", ""), ("demo monitor list", ""),
    ("demo crawl --follow x.com", ""), ("git checkout watch", ""), ("demo add daemon", ""),
    ("npm run dev", "[1] npm run api exited with code 1\n[0] Watching for file changes."),
    ("npm run dev", "[nodemon] app crashed - waiting for file changes before starting..."),
    ("npm run dev", "Failed running 'index.js'. Waiting for file changes before restarting..."),
    # Nobody knows which of them it is.
    ("demo build && demo watch", ""), ("demo watch; demo build", ""),
])
def test_a_command_that_only_takes_long(command: str, output: str) -> None:
    assert not stays(command, 1, output.split("\n"), False)


@pytest.mark.parametrize(("command", "output", "as_asked"), [
    ("timeout 5 demo", "tick", True), ("cd x && timeout -s INT 5s python3 a.py", "tick", True),
    ("timeout 5 python3 -m http.server 8123", "", True),
    ("timeout --foreground -k 1 10 demo serve", "", True),
    ("timeout 5 demo", "", False),  # it may hang
    ("pip install x\ntimeout 5 demo", "Successfully installed x-1\n\n[notice] To update, run: pip", False),
    ("timeout 5 demo", "ConnectionError: refused, again", False), ("demo", "tick", False),
    ("timeout 60 ./wait-for-db.sh", "checking", False),
    ("timeout 60 sh -c 'until demo ping; do :; done'", "x", False),
    ("timeout 60 npm test", "test 1 of 3", False), ("timeout 600 demo", "tick", False),
    ("timeout 5m demo", "tick", False), ("demo list && timeout 5 demo", "tick", False),
    ("timeout 5 demo\ndemo list", "tick", False), ("timeout", "", False), ("timeout 5", "", False),
])
def test_a_command_that_the_readme_itself_stops(command: str, output: str, as_asked: bool) -> None:
    line = next((i for i, ln in enumerate(command.split("\n"), 1) if "timeout" in ln), 1)
    assert ended_as_asked(command, line, output.split("\n")) is as_asked


def test_who_says_how_to_stop_it() -> None:
    tip = ["Tip: press Ctrl+C to quit at any time"]
    assert stays("demo go", 1, tip, False)
    assert not stays("demo hi\ndemo go", 2, tip, False) and not stays("demo hi && demo go", 1, tip, False)
    assert not stays("demo go", None, tip, False)
    # A full-screen program, unless there is an error on its screen.
    assert stays("cd x && demo go", 1, [""], True) and not stays("demo go", 1, ["demo.toml not found"], True)
    for script, at in (("demo go\ndemo x", 1), ("demo go && demo x", 1), ("demo go", None)):
        assert not stays(script, at, [""], True), script


@pytest.mark.parametrize(("before", "script"), [
    ("VERSION=2", "curl x/$VERSION"), ("A=1 B=2", "demo ${B:-3}"), ("read -r NAME", "demo $NAME"),
    ("for i in 1; do demo; done", "echo $i"), ("printf -v A x", "echo $A"),
    ("alias demo='python3 -m demo'", "cd x && demo list"), ("ask() { demo; }", "echo $(ask)"),
    ("function ask {\n demo\n}", "ask"), ("source env.sh", "demo"), (". ./.env", "demo"),
    ('eval "$(demo hook)"', "demo"), ("python3 -m venv v\nsource v/bin/activate", "deactivate"),
    ("demo &", "kill $!"), ("demo &", "kill %1"), ("", "cd -"), ("", "fg"),
    ('make\nexec "$SHELL"', "demo"), ("a && exec bash -l", "demo"),
])
def test_what_a_new_shell_does_not_have(before: str, script: str) -> None:
    assert needs_first_shell(script, before)


@pytest.mark.parametrize(("before", "script"), [
    ("export VERSION=2", "curl x/$VERSION"), ("A=1\nexport A", "echo $A"), ("A=1 demo", "echo $A"),
    ("VERSION=2", "curl $HOME/VERSION"), ("source v/bin/activate", "demo list"),
    ('. "$HOME/.cargo/env"', "cargo run"), ("for x in demo; do echo; done", "demo list"),
    ("alias d=demo", "demo d"), ("demo &", "# wait\nkill 12"), ("exec 3>&1\nbash a.sh", "demo"),
])
def test_what_a_new_shell_has_too(before: str, script: str) -> None:
    assert not needs_first_shell(script, before)


@pytest.mark.parametrize(("output", "command", "readme", "theirs"), [
    ("requests.exceptions.HTTPError: 401 Client Error: Unauthorized for url: https://x.dev/v1", "demo ask",
     "Set your API key", True),
    ("Error: 401 Unauthorized", "demo ask", "cp .env.example .env", True),
    ("curl: (22) The requested URL returned error: 401", "curl -f https://x.dev", "export X_TOKEN=abc", True),
    ("urllib.error.HTTPError: HTTP Error 401: Unauthorized", "demo ask", "an access token", True),
    ("Error: 401 Unauthorized", "demo ask", "Ask it anything", False),  # the README leaves it out
    ("curl: (22) The requested URL returned error: 401", "curl -f http://localhost:80", "Set API_KEY", False),
    ("Error: 401 Unauthorized: http://127.0.0.1:80/a", "demo ask", "Set your API key", False),
    ("Error: 404 Not Found", "demo ask", "Set your API key", False),
    ("Warning: 401 Unauthorized\nError: no such file", "demo ask", "Set your API key", False),
    ("Error: 401 tests failed", "demo ask", "Set your API key", False),
    *(("Error: 401 Unauthorized", "demo ask", readme, False) for readme in (
        "No API key needed! Just run it.", "It works without any API key.", "You don't need an API key",
        "No account or `.env` needed", "Zero API keys", "An API key isn't required.", "**No\nAPI key**")),
    *(("Error: 401 Unauthorized", "demo ask", readme, True) for readme in (
        "No API key needed with Ollama. For others, set your API key:", "It won't work without an API key",
        "No installation: set your API key", "demo --no-cache\nexport DEMO_API_KEY=x"))])
def test_a_key_that_is_refused_is_the_readers(output: str, command: str, readme: str, theirs: bool) -> None:
    assert refuses_key(output.split("\n"), command, readme) == theirs


@pytest.mark.parametrize(("need", "output"), [
    ("prompt", "Error: could not open a new TTY: open /dev/tty: no such device or address"),
    ("prompt", "could not open TTY"),
    ("another product", "keyring.errors.NoKeyringError: No recommended backend was available. Install a "
                        "recommended 3rd party\n  backend package"),
    ("needs Docker", "Error: Docker is not running"),
    ("needs Docker", 'ERROR: failed to create cluster: failed to get docker info: command "docker info" '
                     'failed with error: exec: "docker": executable file not found in $PATH\n\n'
                     'Command Output: '),
    ("needs Docker", "Error: the Docker daemon is not reachable"),
    ("root", "dpkg: error: requested operation requires superuser privilege")])
def test_more_needs(need: str, output: str) -> None:
    assert missing_need(output.split("\n")) == need


DOCTOR = ["docker not found", "OPENAI_API_KEY: not set", "Run `demo login` first."]


@pytest.mark.parametrize(("before", "command", "error"), [
    ("npm install\nnpm run doctor", "npm run biuld", 'npm error Missing script: "biuld"'),
    ("make doctor", "make instal", "make: *** No rule to make target 'instal'.  Stop."),
    ("demo doctor", "bash scripts/build.sh", "bash: scripts/build.sh: No such file or directory"),
    ("demo doctor", "sh ./build.sh", "sh: 0: cannot open ./build.sh: No such file"),
    ("demo doctor", "demo check && ./build.sh", "/tmp/b/0.sh: line 2: ./build.sh: No such file or directory"),
    ("demo doctor", "python3 app.py", "python3: can't open file '/home/x/app.py': [Errno 2] No such file"),
])
def test_what_an_earlier_command_printed_is_no_excuse(before, command, error) -> None:
    tips = ["npm error To see a list of scripts, run:", "npm error   npm run"]
    assert missing_need(own_output([*DOCTOR, error, *tips], command, before)) is None
    # Not if that one may have been to make what is missing, or the command's own words come first.
    for made in ("demo init", "./configure", "cmake -B build", "npm run generate", "bash setup.sh"):
        assert missing_need(own_output([*DOCTOR, error], command, made)) is not None, made
    assert missing_need(own_output([*DOCTOR, error], f"{command} && demo", before)) is not None
    assert missing_need(own_output([*DOCTOR, "Error: it failed"], command, before)) is not None


@pytest.mark.parametrize(("command", "output", "need"), [
    ("npm run up", "> up\n\ndocker: Cannot connect to the Docker daemon at unix:///x. Is the docker daemon "
     'running?\nnpm error Missing script: "down"\nnpm error A complete log', "needs Docker"),
    ("make image", "docker is required\nmake: *** [Makefile:3: image] Error 1", "needs Docker"),
    ("make image", "docker is required\nmake[1]: *** No rule to make target 'x'.  Stop.\n"
     "make: *** [Makefile:3: image] Error 2", "needs Docker"),
    ("bash run.sh conf.env", "OPENAI_API_KEY is not set\nrun.sh: line 3: conf.env: No such file or directory",
     "secret"),
    ("./run.sh conf.env", "No GPU found\n./run.sh: line 3: conf.env: No such file or directory\nBye",
     "GPU"),
    ("python3 app.py", "ValueError: OPENAI_API_KEY is not set\nSee https://x.dev\nBye", "secret"),
])
def test_what_the_command_itself_needs_whatever_it_says_next(command, output, need) -> None:
    assert missing_need(own_output(output.split("\n"), command, "pip install demo\ndemo doctor")) == need


def test_a_file_that_an_earlier_command_was_to_get() -> None:
    output = [*DOCTOR, "bash: tools/x.sh: No such file or directory"]
    assert missing_need(own_output(output, "bash tools/x.sh", "demo fetch tools/x.sh")) is not None


def test_a_node_menu_that_nobody_answers() -> None:
    warns = "Warning: Detected unsettled top-level await at file:///x/create-config.js:67"
    menu = ["? What do you want to lint?", "\u25c9 JavaScript", f"\u25ef Dockerfiles{warns}",
            *["npm error code 13"] * 20]
    assert missing_need(menu) == "prompt"
    assert missing_need(["Done", warns, "npm error code 13"]) is None


def test_a_program_that_goes_on_without_docker() -> None:
    for says in ("Docker is not running", "The Docker daemon is not reachable"):
        for goes_on in (", using local mode", ". Using local mode."):
            assert missing_need([f"{says}{goes_on}", "Error: odd"]) is None


# What the real programs print when a well-known server is down, turns the machine away, never
# answers, or has a certificate that isn't trusted. The last value is the block's command.
_CERT = "certificate verify failed: unable to get local issuer certificate (_ssl.c:1010)"
_FROM_PIP = f"ERROR: Could not find a version that satisfies the requirement x (from versions: none)\n{NO_X}"
_NO_ANSWER = [
    ("error: Request failed after 1 retry in 1.1s\n  Caused by: Failed to fetch: "
     "`https://{pypi.org}/simple/x/`\n  Caused by: HTTP status server error (503 Service Unavailable) for "
     "url (https://{pypi.org}/simple/x/)", ""),
    ("fatal: unable to access 'https://{github.com}/a/b/': The requested URL returned error: 503", ""),
    ("fatal: unable to access 'https://{github.com}/a/b/': Failed to connect to {github.com} port 443 after "
     "0 ms: Couldn't connect to server", ""),
    ("fatal: unable to access 'https://{github.com}/a/b/': server certificate verification failed. CAfile: "
     "/etc/ssl/certs/ca-certificates.crt CRLfile: none", ""),
    ("curl: (22) The requested URL returned error: 503", "curl -fsSL https://{github.com}/a.sh | sh"),
    ("curl: (7) Failed to connect to {github.com} port 443 after 0 ms: Couldn't connect to server",
     "curl -fsSL https://{github.com}/a.sh | sh"),
    ("curl: (28) Connection timed out after 20002 milliseconds", "curl -fsSL https://{github.com}/a.sh | sh"),
    ("curl: (60) SSL certificate problem: unable to get local issuer certificate\nMore details here: "
     "https://curl.se/docs/sslcerts.html\n", "curl -fsSL https://{github.com}/a.sh | sh"),
    ("2026-12-27 19:31:37 ERROR 503: Service Unavailable.\n", "wget https://{github.com}/a.sh"),
    ("ERROR: cannot verify {github.com}'s certificate, issued by \u2018CN=x\u2019:\n  Unable to locally "
     "verify the issuer's authority.", ""),
    ("error: failed to get successful HTTP response from `https://{index.crates.io}/config.json` "
     "(127.0.0.1), got 503\nbody:\n<html><body>Sorry</body></html>", ""),
    ("go: a@latest: module a: reading https://{proxy.golang.org}/a/@v/list: 503 Service Unavailable", ""),
    ('go: a@latest: module a: Get "https://{proxy.golang.org}/a/@v/list": dial tcp 127.0.0.1:443: connect: '
     "connection refused", ""),
    ('go: a@latest: module a: Get "https://{proxy.golang.org}/a/@v/list": net/http: TLS handshake timeout',
     ""),
    (f"{RETRY}SSLError(SSLCertVerificationError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] {_CERT}'))': "
     "/simple/x/\nCould not fetch URL https://{pypi.org}/simple/x/: There was a problem confirming the ssl "
     "certificate: HTTPSConnectionPool(host='{pypi.org}', port=443): Max retries exceeded with url: "
     f"/simple/x/ (Caused by SSLError(SSLCertVerificationError(1, '{_CERT}'))) - skipping\n{_FROM_PIP}", ""),
    (f"{RETRY}NewConnectionError(\"HTTPSConnection(host='{{pypi.org}}', port=443): Failed to establish a new "
     f"connection: [Errno 111] Connection refused\")': /simple/x/\n{_FROM_PIP}", ""),
    (f"{RETRY}ReadTimeoutError(\"HTTPSConnectionPool(host='{{pypi.org}}', port=443): Read timed out. (read "
     f"timeout=15.0)\")': /simple/x/\n{_FROM_PIP}", ""),
    ("npm error code ECONNREFUSED\nnpm error FetchError: request to https://{registry.npmjs.org}/x failed, "
     "reason: connect ECONNREFUSED 127.0.0.1:443\nnpm error A complete log of this run can be found in: x",
     ""),
    ("npm error code E503\nnpm error 503 Service Unavailable - GET https://{registry.npmjs.org}/x\nnpm error "
     "A complete log of this run can be found in: x", ""),
    ("npm error code UNABLE_TO_VERIFY_LEAF_SIGNATURE\nnpm error request to https://{registry.npmjs.org}/x "
     "failed, reason: unable to verify the first certificate; if the root CA is installed locally, x", ""),
    ("E: Failed to fetch http://{archive.ubuntu.com}/ubuntu/dists/noble/InRelease  403  Forbidden [IP: "
     "1.2.3.4 80]\nE: The repository 'http://{archive.ubuntu.com}/ubuntu noble InRelease' is not signed.",
     ""),
]


@pytest.mark.parametrize(("output", "script"), _NO_ANSWER)
def test_a_well_known_server_that_gives_no_proper_answer(output: str, script: str) -> None:
    def need(host: str) -> str | None:
        output_, script_ = (re.sub(r"\{([\w.]+)\}", host, text) for text in (output, script))
        return missing_need(report.screen_lines(output_ + "\n"), script_)
    assert need(r"\1") == "no network"
    assert need("downloads.demo.dev") is None  # the README's own server may be gone for good


@pytest.mark.parametrize(("output", "script"), [
    # The server did answer: the README's address is wrong, or the repository is private.
    ("curl: (22) The requested URL returned error: 404", "curl -fsSL https://github.com/a.sh | sh"),
    ("curl: (22) The requested URL returned error: 403", "curl -fsSL https://github.com/a.sh | sh"),
    ("2026-12-27 19:31:37 ERROR 404: Not Found.", "wget https://github.com/a.sh"),
    ("fatal: unable to access 'https://github.com/a/b/': The requested URL returned error: 403", ""),
    ("E: Failed to fetch http://archive.ubuntu.com/ubuntu/x.deb  404  Not Found [IP: 1.2.3.4 80]", ""),
    # Which of the two it was, curl doesn't say.
    ("curl: (22) The requested URL returned error: 503",
     "curl -fsSL https://github.com/a.sh | sh\ncurl -f https://demo.dev/b"),
    # pip got it after all, and something else failed.
    (f"{RETRY}ReadTimeoutError(\"HTTPSConnectionPool(host='pypi.org', port=443): Read timed out.\")': "
     f"/simple/x/\nSuccessfully installed x-1.0\n{TRACE}KeyError: 'a'", ""),
    # Its own server, and a program that only speaks of one.
    ("curl: (7) Failed to connect to localhost port 8000 after 0 ms: Couldn't connect to server",
     "curl http://localhost:8000"),
    ("error: test 12 of https://github.com/a/b expected 503 Service Unavailable\nerror: 1 test failed", ""),
])
def test_an_answer_that_is_no_trouble_with_the_network(output: str, script: str) -> None:
    assert missing_need(report.screen_lines(output + "\n"), script) is None


_NOT_BUILT = ("  error: subprocess-exited-with-error\n{}\n      [end of output]\n"
              "  note: This error originates from a subprocess, and is likely not a problem with pip.\n"
              "  ERROR: Failed building wheel for foo\nFailed to build foo\n"
              "error: failed-wheel-build-for-install\n")


@pytest.mark.parametrize("said", [
    "urllib.error.HTTPError: HTTP Error 503: Service Unavailable",
    "urllib.error.URLError: <urlopen error [Errno 110] Connection timed out>",
    "urllib.error.URLError: <urlopen error [Errno 101] Network is unreachable>",
    "urllib.error.URLError: <urlopen error EOF occurred in violation of protocol (_ssl.c:1006)>",
    "TimeoutError: The read operation timed out", "socket.timeout: timed out",
    "http.client.RemoteDisconnected: Remote end closed connection without response",
    "http.client.IncompleteRead: IncompleteRead(1234 bytes read, 555 more expected)",
    "ConnectionResetError: [Errno 104] Connection reset by peer",
    "error: failed to get successful HTTP response from `https://demo.dev/x` (151.101.1.1), got 503",
    "  [28] Timeout was reached (Connection timed out)", "  The requested URL returned error: 503",
    'go: a@v1: Get "https://demo.dev/x": dial tcp 1.2.3.4:443: i/o timeout', "npm error code ECONNRESET",
    "error: RPC failed; HTTP 500 curl 22\nfatal: the remote end hung up unexpectedly"])
def test_a_build_whose_download_got_no_answer(said: str) -> None:
    assert _need(_NOT_BUILT.format(said)) == "no network"
    # The command's own address may be wrong, and pip may have got it in the end.
    assert _need(said) is None
    assert _need(_NOT_BUILT.format(said) + "Traceback (most recent call last):\nKeyError: 'a'") is None


@pytest.mark.parametrize("said", [
    "urllib.error.HTTPError: HTTP Error 404: Not Found", "urllib.error.HTTPError: HTTP Error 403: Forbidden",
    "subprocess.TimeoutExpired: Command 'make' timed out after 60 seconds", "x.c:503: error: expected ';'",
    "warning: spurious network error (3 tries remaining): [28] Timeout was reached\nx.c:3: error: no ;",
    "Connection reset by peer, once more\nx.o: undefined reference to `demo'\nmake: *** [demo] Error 1"])
def test_a_build_that_fails_for_something_else(said: str) -> None:
    assert _need(_NOT_BUILT.format(said)) != "no network"


_FROM_NPM = "npm error code {0}\nnpm error request to https://registry.npmjs.org/x failed, reason: {1}"


@pytest.mark.parametrize("output", [
    "HTTPSConnectionPool(host='pypi.org', port=443): Read timed out.",
    "HTTPSConnectionPool(host='pypi.org', port=443): ConnectionResetError(104, 'Connection reset by peer')",
    _FROM_NPM.format("ETIMEDOUT", "connect ETIMEDOUT 104.16.0.35:443"),
    _FROM_NPM.format("ECONNRESET", "read ECONNRESET"),
    _FROM_NPM.format("EAI_AGAIN", "getaddrinfo EAI_AGAIN registry.npmjs.org")])
def test_each_word_for_a_server_that_does_not_answer(output: str) -> None:
    assert _need(output) == "no network"


def test_a_command_that_waits_for_a_server_until_its_time_is_up() -> None:
    tries = (f"{RETRY}ReadTimeoutError(\"HTTPSConnectionPool(host='{{}}', port=443): Read timed out. (read "
             "timeout=15.0)\")': /simple/x/\n")
    for output, reason in ((tries.format("pypi.org"), "no network"),
                           (tries.format("pypi.demo.dev"), "timed out"),
                           (tries.format("pypi.org") + "Collecting x\nRunning ...\n", "timed out")):
        late = BlockResult(None, output, None, 25.0, timed_out=True)
        assert _block("```sh\npip install x\n```\n", late).reason == reason, output


def test_only_for_another_machine() -> None:
    mac = ("  \u00d7 No solution found when resolving dependencies:\n  \u2570\u2500\u25b6 Because all "
           "versions of mlx-metal have no wheels with a matching platform tag (e.g.,\n      "
           "`manylinux_2_39_x86_64`) and you require mlx-metal, we can conclude that\n      your "
           "requirements are unsatisfiable.")
    assert _need(mac) == "no build for this machine"
    assert _need(mac.replace("platform tag", "Python ABI tag")) is None


@pytest.mark.parametrize("output", [
    "Error: could not connect to localhost:6379: Connection refused. See https://github.com/acme/demo#redis",
    "Error: connection refused (more help: https://github.com/acme/demo/wiki)",
    "Error (https://github.com/acme/demo/issues/1): could not connect to 127.0.0.1:6379: Connection refused",
])
def test_a_link_in_an_error_is_not_the_server_that_failed(output: str) -> None:
    assert _need(output) is None


@pytest.mark.parametrize(("question", "no"), [
    ("Install it? [y/N] ", True), ("Go on (y/n)?", True), ("Go on [yes/No]:", True), ("Go on? [N/y]", True),
    ("Go on? (default: no)", True), ("Go on? [Y/N]", True), ("Go on? [y/N/q]", True),
    ("Go on? [Y/n] ", False), ("Proceed ([y]/n)? ", False), ("Go on? [Yes/no]", False), ("Name: ", False),
    ("  --color  Use colors (default: no)", False), ("any/none", False), ("Go on? (default: yes)", False),
    ("Go on? (yes/no) [yes] ", False), ("Go on? (yes/no) [no]:", True), ("Go on (y/n) [default=y]", False),
    ("Go on [yes/no] (default: yes)", False), ("Go on [y/n] (default: no)", True),
])
def test_questions_that_enter_says_no_to(question: str, no: bool) -> None:
    assert enter_is_no(f"Hello\n{question}\n") is no


@pytest.mark.parametrize(("output", "asks"), [
    ("Token (leave blank to skip) []: Aborted!", True), ("Press Enter to continue...\n\nAborted.", True),
    ("Add it, and skip what is missing? [Y/n]: Aborted.", True), ("Type !edit to skip\n> Aborted!", True),
    ("Without AI? [Y/n]: \u274c Error: ", True), ("API URL (e.g. https://x.org):\nsetup cancelled.", True),
    # It says what went wrong, or nobody was asked.
    ("Go on without AI? [Y/n]: y\nError: no such file: a.csv", False), ("[Y/n]: Error: no model x", False),
    ("Skipped (x): aborted", False), ("Skipping [a, b]: cancelled", False), ("[INFO] skip\nAborted!", False),
    ("Press Enter to continue...\nerror: skipped a.csv, no such file\nAborted.", False),
])
def test_a_question_that_speaks_of_something_else_too(output: str, asks: bool) -> None:
    assert (missing_need(output.split("\n")) == "prompt") is asks
