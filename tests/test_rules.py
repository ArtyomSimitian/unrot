"""The rules about what a fresh Linux machine can't run (rules.py)."""

import pytest

from tests.timing import cpu_limit
from unrot.parser import parse
from unrot.planner import Step, notes, prepare_all
from unrot.rules import EDITOR, paths_here, simple_commands


def _steps(md: str, files: set[str] | None = None) -> list[Step]:
    return prepare_all(parse(md), md, None if files is None else files.__contains__)


def _one(commands: str, files: set[str] | None = None) -> Step:
    [s] = _steps(f"# X\n\n```bash\n{commands}\n```\n", files)
    return s


def _why(commands: str, files: set[str] | None = None) -> str | None:
    return _one(commands, files).unverified


# -- another OS ----------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "brew install x", "winget install x", "choco install x", "sudo pacman -S x", "sudo dnf install x",
    "nix run nixpkgs#x", "irm https://x.dev/i.ps1 | iex", r".\venv\Scripts\activate",
    r"venv\Scripts\activate.bat", "$env:X='1'", "brew update && brew install x", "sudo port install x",
    "sudo eopkg install x", "py -m pip install x", "py -3.12 -m venv .venv", "mkdir -p x && pbpaste > x/a",
    "HOMEBREW_X=1 \\\n  brew install x", "pip install x  # Windows", "open x.html  # on macOS",
])
def test_commands_for_another_os_are_skipped(command: str) -> None:
    s = _one(command)
    assert (s.action, s.reason) == ("skip", "other OS")


@pytest.mark.parametrize("command", [
    "apt-get install brew-tools", "pip install x  # Linux / macOS", "py --help",
    "pip install x  # macOS needs 3.12 or later",
    "echo brew", "pip install x  # works on macOS too", "brew install x || sudo apt-get install x",
    "if command -v brew; then brew install x; else sudo apt install x; fi", "port x", "uvx windows-mcp list",
])
def test_commands_for_us_too_run(command: str) -> None:
    assert _one(command).action == "run"


def test_other_os_lines_are_dropped_one_at_a_time() -> None:
    s = _one("brew install --cask office   # macOS\nsudo apt-get install -y office  # Debian / Ubuntu")
    assert s.action == "run" and s.line_map == (5,)
    assert s.script == "sudo apt-get install -y office  # Debian / Ubuntu\n"


def test_os_comments_reach_to_the_next_blank_line_or_comment() -> None:
    s = _one("# Windows\nx.cmd setup\nset A=1\n\n# Linux and macOS\nmake\n")
    assert s.script is not None and "setup" not in s.script and "make" in s.script


def test_block_is_skipped_when_the_rest_uses_what_brew_installs() -> None:
    assert _one("brew install tool\ntool backup").reason == "other OS"
    both = _one("brew install tool\npip install tool\ntool backup")
    assert both.script == "pip install tool\ntool backup\n"


@pytest.mark.parametrize(("before", "skipped"), [
    ("## macOS\n\n", True), ("## Install on Windows\n\n", True), ("## Install (Mac OS X)\n\n", True),
    ("## Dependencies OSX\n\n", True), ("## Fedora/CentOS 8 package\n\n", True), ("## Arch Linux\n\n", True),
    ("### On ALT Linux\n\n", True), ("### On Void Linux\n\n", True), ("### On openSUSE Linux\n\n", True),
    ("### Alt Linux and Ubuntu\n\n", False), ("### Avoid Linux containers\n\n", False),
    ("On macOS:\n\n", True), ("**macOS (Homebrew)**\n\n", True), ("Install it first. On Windows, run:\n\n",
    True),
    ("<details><summary>macOS</summary>\n\n", True), ("## Windows\n\n### PowerShell\n\n", True),
    ("## Windows\n\n### Option 2: WSL\n\n", False), ("## macOS and Linux\n\n", False),
    ("## Sliding windows\n\n", False), ("## Running Windows-MCP\n\n", False), ("On macOS or Linux:\n\n",
    False),
    ("On macOS, MPS was tested with PyTorch 2.3.0, and it should also support any version >= 2.6.\n\n",
    False),
    ("Works on macOS.\n\n", False),
    ("**On macOS**: Download `x-mac` from [the releases page](https://x.org/releases) and run\n\n", True),
    ("**On Linux**: Download `x-linux` from [the releases page](https://x.org/releases) and run\n\n", False),
    ("**macOS**: There is no package yet, so clone the repo with all of its submodules and run\n\n", False),
    ("**macOS**: Get it from the App Store. For all others, download the archive and run\n\n", False),
    ("## Local use (Apple Silicon)\n\n", True),
    ("## Install\n\nFor Python 3.13+ on Windows, you may need the headers:\n\n", True),
    ("## Install\n\nFor Python 3.13+ on Windows and elsewhere, you may need the headers:\n\n", False),
    ("## Install\n\nFor anything but Python on Windows: use this:\n\n", False),
    ("## Install\n\nFor systems other than those running on Windows, use pip:\n\n", False),
    ("## Install\n\nIf you saw it in the talk on Windows, get it like this:\n\n", False),
    # Which chip, not which system.
    ("## CPU / Apple Silicon\n\n", False), ("## Apple Silicon or NVIDIA\n\n", False),
    ("## Install\n\nApple Silicon (MPS) or CPU:\n\n", False),
    ("## macOS (Apple Silicon, CPU only)\n\n", True),
    # The summary goes for all of its <details>.
    ("<details><summary>Linux and macOS</summary>\n\n### macOS\n\nIts log is there:\n\n", True),
    ("<details><summary>macOS</summary>\n\nIt has a watcher.\n\nIts log is there:\n\n", True),
    ("<details><summary>macOS is supported, too</summary>\n\nIts log is there:\n\n", False),
    ("<details><summary>macOS and Linux</summary>\n\nIts log is there:\n\n", False),
    # Folded away, with its headings.
    ("<details><summary>Windows</summary>\n\nGet the installer.</details>\n\n", False),
    ("<details><summary>Others</summary>\n\n### macOS\n\nGet it.\n\n</details>\n\n", False),
    ("> [!NOTE]\n> On macOS:\n\n", False),
    ("## Windows, or by hand\n\n", True),
])
def test_text_around_the_block(before: str, skipped: bool) -> None:
    [s] = _steps(f"# X\n\n{before}```bash\npip install x\n```\n")
    assert (s.skip_reason == "other OS") is skipped


@pytest.mark.parametrize(("comment", "skipped"), [
    ("# macOS and Linux", False), ("\n# Linux/Mac:", False), ("# On Ubuntu or WSL", False),
    ("#Linux (bash)", False),
    # Nothing about Linux, or more than its name.
    ("# macOS", True), ("# WSL", True), ("# Install Linux", True), ("# Linux is next", True),
    ("make\n# Linux", True),
    ("# in the shell", True),
])
def test_a_block_that_says_it_is_for_linux_beats_the_heading(comment: str, skipped: bool) -> None:
    [s] = _steps(f"# X\n\n## Windows, or by hand\n\n```bash\n{comment}\nmake x\n```\n")
    assert (s.skip_reason == "other OS") is skipped
    # The text right above it says more than a heading.
    [s] = _steps(f"# X\n\nOn Windows:\n\n```bash\n{comment}\nmake x\n```\n")
    assert s.skip_reason == "other OS"


def test_a_step_after_one_for_macos_in_the_same_list_item_is_for_all() -> None:
    first, then = _steps("# X\n\n1. On macOS, install libomp first:\n\n"
                         "   ```bash\n   brew install libomp\n   ```\n\n"
                         "   Install the package:\n\n   ```bash\n   pip install x\n   ```\n")
    assert first.skip_reason == "other OS" and then.script == "pip install x\n"


def test_apple_silicon_beside_another_chip_drops_no_command() -> None:
    [s] = _steps("# X\n\n```bash\n# Apple Silicon / CPU\npip install x\n\n"
                 "# Apple Silicon\npip install y\n```\n")
    assert "install x" in (s.script or "") and "install y" not in (s.script or "")


# -- placeholders ------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    'pip install "git+https://github.com/a/b@v<release-version>#subdirectory=x"', "x 'https://x.dev/v<n>'",
    "x run <session_id>", "x --name <your name>", 'x --dir "<path>"', "pip install x==<version>",
    "cd <X_HOME>",
    r"x C:\Users\<user>\x.log", "git clone https://github.com/<you>/x", "x config set key YOUR_VALUE",
    "x your-file",
    "x /path/to/data", "x path/to/data", "x path-to-file.pdf", "x worker path.to.the.module:broker",
    "x --dsn postgresql://user:pass@host/db",
    "x [options] file", "x {source_file_or_directory}",
    "x --load {out/.../m}",
    "x process 'https://youtube.com/watch?v=...'", "x --data DATA_PATH", "x --proxy=IP_ADDRESS:PORT",
    "python SCRIPT.py", "ssh user@host", "x xxxx", "x --set url=$SERVICE_URL", "x -o [--cache]",
    "cd <本目录>", "esptool.py --port </dev/ttyUSB0> erase_flash",
    "x peers add --token-file <peer's token>", "mkdir -p /path/to/x", "x init /path/to/x",
    "x /path/of/your/repo", "x a /some/file",
    "x -r age1pq167[...]", "x -r age1pq167[…]", "x -k sk-ab12…9f", "echo a > /path/to/dir/a.txt",
    "x --store /abs/path/x", "cd /desired/path/", "x --to=/full/path/x", "x caminho/para/x.po",
    "x ruta/al/x", "x chemin/vers/x", "x pfad/zur/x", "x --host 192.168.x.x a", "x 10.0.0.x:80",
    "sudo apt install python3.x",
    "x --repo username/my-demo", "x hf://datasets/owner/dataset@v1",
    "x --config CONFIG", "x --sheet-id=ID", "x show [RUN_ID]",
    'x "https://x.dev/USERNAME/"', "x https://x.dev/@CHANNEL/videos", "x https://x.dev/v/VIDEO_ID?a=1",
    "git clone https://github.com/tu-usuario/x", "git clone https://github.com/seu_usuário/x",
    "git clone https://github.com/votre-utilisateur/x", "git clone https://github.com/DEIN-BENUTZERNAME/x",
    "x --user tuo-nome",
    "curl -LO https://x.dev/v[VERSION]/x-[VERSION]-linux.tar.gz", "curl -LO https://x.dev/v{version}/x.tar.gz",
    'curl -LO "https://x.dev/v{version}/x.tar.gz"', "wget https://x.dev/v[LATEST]/x", "wget https://x.dev/VERSION/x",
    "wget https://x.dev/vVERSION", "wget https://x.dev/x-VERSION.tar.gz", "wget https://x.dev/x_vVERSION_linux",
    "wget https://x.dev/{{VERSION}}/x", "pip install x==VERSION", "pip install 'x[a]==VERSION'",
    "npm i x@VERSION", "go install x.dev/y@vVERSION", "pip install x==[version]",
    "git clone -b vVERSION https://x.dev/y", "git clone --branch=[tag] https://x.dev/y",
    "pnpm --filter ... build", "x --only web...",
    "x show [PATH] [--all]", 'IP="the IP address of the other machine"', "export N='your name of the demo'",
])
def test_placeholders(command: str) -> None:
    s = _one(f"make\n{command}")
    assert (s.action, s.unverified, s.stop_line) == ("couldn't-verify", "placeholder", 5)
    assert s.script == "make\n" and s.line_map == (4,)


@pytest.mark.parametrize("command", [
    'echo "<b>bold</b>"', "sort <in.txt >out.txt", "sort <in.txt -u >out.txt", "x 2>&1 >log",
    "x path/office", "x /some/files", "echo a >/tmp/path/to/a",
    "x </dev/null 2>/dev/null", "nohup x </dev/null 2>&1",
    "diff <(a) <(b)",
    "cat <<EOF >c.html\n<name> your-key YOUR_KEY\nEOF", "make  # see <url> or your-docs", "go test ./...",
    "x --type 'List<String>'", 'git commit -m "your message"', 'x "What is your name?"', "echo done...",
    "mkdir your-project", "x init my-app", "echo {a,b} {1..5}", "find . -name '*.py' -exec wc {} +",
    "x --style='{based_on: pep8}'", 'curl -d \'{"a": {"b": 1}}\' http://localhost', "awk '{print $1}' f",
    "echo $HOME $PATH $USER", "for f in a b; do echo $f; done", "X=1\necho $X", "export PATH=$PATH:~/bin",
    "read NAME\necho $NAME", "[ -f x ] && make", "export DEBUG=TRUE", "PID=$!\nkill $PID", "x <<< word",
    'TITLE="The Lord of the Rings"', 'MSG="the best part of the show"',
    'MSG="the best of all"', 'TITLE="the state of affairs"',
    "x https://github.com/NVIDIA/x", "x https://x.dev/LICENSE", "x https://x.dev/USERNAME.md",
    # Names that only begin like "your user" in another language.
    "git clone https://github.com/tunome/x", "x --name sunome", "x tu-berlin",
    "git clone https://github.com/usuarios/x",
    "x run --model SMALL", "x --lang EN", "x show [ab]", "[ALL]", "mkdir -p out/path",
    "mkdir /some\ntouch /some/file\ncat /some/file", "mkdir -p /some/dir/\ncd /some/dir",
    "ls a[.]*", "git log main...dev",
    "mkdir a && cd $_", "curl -s -o /dev/null -w %{http_code} https://x.dev", "pnpm --filter web... build",
    "pnpm --filter=web... build", "turbo run build -F ...web",
    # A file of that name, what the shell or the tool puts in, or what is printed.
    "curl -s https://x.dev/main/VERSION", "curl -s https://x.dev/VERSION.txt", "curl https://x.dev/X_VERSION-1/a",
    "curl https://x.dev/releases/latest/a", "VERSION=1\ncurl https://x.dev/v${VERSION}/a$VERSION",
    'cargo binstall --pkg-url "https://x.dev/v{version}/a" x', "x tag --format 'v{version}'",
    "PY3_VERSION=3.11.4\nwget https://x.dev/$PY3_VERSION/x-$PY3_VERSION.tgz",
    "x src/user/dataset.py", "x --in=a/owner/my-config.yaml", "x data/user/dataset", "npm i x@1.2.x",
    "nvm install 18.x", "x 192.168.1.10", "x /full/pathology", "x /real/time/x", "x ruta/x",
    "k8s_VERSION=1\ncurl https://x.dev/v$k8s_VERSION/a",
    "go list -f '{{.Version}}' x", 'echo "https://x.dev/v{VERSION}/a"', "x a@latest", "grep VERSION a",
    "curl https://x.dev/CONVERSION/a", "git clone -b versions https://x.dev/y",
])
def test_not_placeholders(command: str) -> None:
    assert _why(command, files={"f", "in.txt"}) is None


@pytest.mark.parametrize(("name", "command", "blank"), [
    ("VERSION", 'curl -LO "https://x.dev/{VERSION}/a"', False), ("VERSION", "pip install x==VERSION", False),
    ("VERSION", "git clone -b vVERSION https://x.dev/y", False), ("tag", "wget https://x.dev/[tag]/a", False),
    ("VER", "wget https://x.dev/VERSION/a", True), ("version", "wget https://x.dev/VERSION/a", True),
    ("VERSION", "wget https://x.dev/VERSION/[tag]", True),
])
def test_a_version_that_is_set_above_only_lacks_its_dollar(name: str, command: str, blank: bool) -> None:
    assert _why(f"{name}=1.2\n{command}") == ("placeholder" if blank else None)
    assert _why(f"{command}\n{name}=1.2") == "placeholder"
    assert _why(f"export {name}=1.2 && {command}") == ("placeholder" if blank else None)
    # These set nothing for it.
    assert _why(f"make {name}=1.2\n{command}") == _why(f"{name}=1.2 make\n{command}") == "placeholder"
    assert _steps(f"```sh\n{name}=1.2\n```\n\n```sh\n{command}\n```\n")[1].unverified == "placeholder"


@pytest.mark.parametrize(("command", "script"), [
    ("x check [--json] [--root DIR]  # all", "x check  # all\n"),
    ("pip install x [--user]", "pip install x\n"),
    ("x a b [--level 1|2] c", "x a b c\n"),
    ("echo 'a [--b] c'", "echo 'a [--b] c'\n"), ("x a  # or x a [--b]", "x a  # or x a [--b]\n"),
    ("true && [-f y ] || true", "true && [-f y ] || true\n"),  # a test without its space
    # Not all of it can go.
    ("x [-r] [-e [NAMES ...]]", None), ("x say \"a b\" | --press c [--again]", None),
    ("x a [-b]\n  [--c] d", None),
])
def test_options_in_brackets_may_be_left_out(command: str, script: str | None) -> None:
    assert _one(command).script == script


def test_many_blank_lines_are_fast() -> None:
    with cpu_limit(5):
        assert _one("x a" + "\n" * 40_000 + "x b [-c]").script == "x a" + "\n" * 40_000 + "x b\n"


def test_variables_may_be_set_in_an_earlier_block() -> None:
    use = "```bash\ncurl $BASE_URL\n```\n"
    assert _steps(use)[0].unverified == "placeholder"
    assert [s.unverified for s in _steps("```bash\nexport BASE_URL=http://x\n```\n\n" + use)] == [None, None]
    assert [s.unverified for s in _steps("```bash\nsource .env.sh\n```\n\n" + use)] == [None, None]
    # Set only further down: too late.
    assert _steps(use + "\n```bash\nexport BASE_URL=http://x\n```\n")[0].unverified == "placeholder"


# -- secrets --------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    'export OPENAI_API_KEY="your-api-key"', "export OPENAI_API_KEY=sk-...", "export HF_TOKEN=<token>",
    "export API_KEY=", "x --api-key your_key", "x --token=<token>", "x login", "x auth login",
    "gh auth login",
    "x account login", "aws configure", "git push origin main", "uv publish",
    'echo "API_KEY=your-key" > .env',
    "curl -H \"Authorization: Bearer $OPENAI_API_KEY\" https://x.dev", "DB_PASSWORD=<password> x",
    "curl -H 'Authorization: Bearer YOUR_TOKEN' https://x.dev", 'curl -H "X-API-Key: ab_xxx" https://x.dev',
    "x --token my-api-key", "x connect wss://example.com:443 --token mysecret",
    "x connect ws://vps:8080 --token=mysecret", "x deploy", "x deploy app.py --name demo", "uvx x deploy",
])
def test_secrets(command: str) -> None:
    assert _why(command) == "secret"


@pytest.mark.parametrize("command", [
    "export MAX_TOKENS=512", "export SECRET_KEY=$(openssl rand -hex 32)", "PGPASSWORD=postgres psql",
    "MYSQL_PASSWORD=mypassword x", "export TOKENIZERS_PARALLELISM=false", "x login --help", "git pull",
    "npm install", "echo login", "export KEY=dev\nx --key $KEY",
    "curl -H 'Authorization: Bearer demo' localhost", 'curl -H "Accept: x" localhost',
    "x serve --token mysecret", "X_TOKEN=mysecret x serve", "x connect ws://localhost:80 --token mysecret",
    "x deploy --dry-run", "x deploy --mock", "x deploy init",
    "x deploy one --server http://localhost:9900",
])
def test_not_secrets(command: str) -> None:
    assert _why(command) is None


# -- GPU and Docker ----------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "nvidia-smi", "CUDA_VISIBLE_DEVICES=0 python -m x", "export CUDA_VISIBLE_DEVICES=0,1",
    "x --device cuda:0",
    "x --device=cuda", "x --gpus 2", 'CMAKE_ARGS="-DGGML_CUDA=on" pip install x',
])
def test_gpu(command: str) -> None:
    assert _why(command) == "GPU"


@pytest.mark.parametrize("command", [
    "CUDA_VISIBLE_DEVICES= x", "CUDA_VISIBLE_DEVICES='' x", "CUDA_VISIBLE_DEVICES=-1 x",
    "pip install torch --index-url https://download.pytorch.org/whl/cu126", "x --device cpu",
])
def test_not_gpu(command: str) -> None:
    assert _why(command) is None


@pytest.mark.parametrize("command", [
    "docker run x", "sudo docker build -t x .", "docker-compose up", "docker compose up",
    "cd x && docker run y",
    "X=$(docker ps -q)", "if true; then docker run x; fi", "podman run x", "docker logs a | grep b",
])
def test_docker(command: str) -> None:
    s = _one(command)
    assert s.reason == "needs Docker at line 4" and s.script is None and not s.background


@pytest.mark.parametrize("command", [
    "pip install docker", "make  # or docker run x", "echo 'docker run x'",
    "cat <<EOF >f\ndocker run x\nEOF", "make docker",
])
def test_not_docker(command: str) -> None:
    assert _why(command) is None


# -- the reader's own files -----------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "python optimize_toy.py", "uv run main.py", "uvicorn main:app", "streamlit run app.py",
    "x --config c.yaml",
    "x < data.json", "x video.mp4", "bash run.sh", "source .env", "memray run my_script.py",
    "x export --config my.yaml", "x -t snl -i input.v -o output.snl", "x info input.maf",
])
def test_files_the_repo_does_not_have(command: str) -> None:
    assert _why(command, files=set()) == "needs your file"


@pytest.mark.parametrize("command", [
    "python tools/demo.py",  # likely a file the repo moved: a real error
    "python -m x", "echo 1 > a.py\npython a.py", "curl -O https://x.dev/a.py\npython a.py",
    "curl https://x.dev/a.py -o a.py\npython a.py", "x init\npython main.py", "tar xf a.tgz\npython main.py",
    "git clone https://github.com/a/b\ncd b\npython main.py", "x --output video.mp4", "x -o out.json",
    "python here.py", "cd sub\npython there.py", "uvicorn here:app", "cp a.env .env\nsource .env",
    "x export a.json", "x data dump out.csv", "x screenshot a.png",
    "echo 1 > input.v\nx -i input.v", "cp a.v input.v\nx input.v", "x make -o input.v\nx input.v",
    "curl -O https://x.dev/input.v\nx input.v", "curl https://x.dev/a.v -o input.v\nx input.v",
    "x make --output=input.v\nx input.v",
    # Not files at all
    "x -A my_app.tasks worker", "x my_db.duckdb", "x check my-site.com", "x serve my_app.main",
])
def test_files_that_should_be_there(command: str) -> None:
    assert _why(command, files={"here.py", "sub", "sub/there.py"}) is None


def test_without_a_repo_only_the_readme_decides() -> None:
    run = "```bash\npython app.py\n```\n"
    assert _steps(run)[0].unverified is None
    for before in ("Create a file `app.py` with your code.\n\n",
    "Save this as `app.py`:\n\n```python\n...\n```\n\n",
                   "```python title=\"app.py\"\n...\n```\n\n", "```python\n# app.py\n...\n```\n\n"):
        assert _steps(before + run)[-1].unverified == "needs your file", before
        assert _steps(before + run, files={"app.py"})[-1].unverified is None, before


# -- cutting a block ---------------------------------------------------------------------------

def test_whole_commands_are_cut() -> None:
    s = _one("pip install x \\\n  --quiet\nx run \\\n  --key <key>\nx done")
    assert s.script == "pip install x \\\n  --quiet\n" and s.stop_line == 6 and s.line_map == (4, 5)


def test_only_comments_before_the_command_leaves_nothing_to_run() -> None:
    s = _one("# Start it\ndocker run x")
    assert s.script is None and s.stop_line == 5


def test_shown_output_goes_with_its_command() -> None:
    md = "```console\n$ x a\nout a\n$ brew install y\nout b\n$ x c\nout c\n$ docker run x\nout d\n```\n"
    [s] = _steps(md)
    assert s.script == "x a\nx c\n" and s.expected == ((3, "out a"), (7, "out c")) and s.stop_line == 8


def test_output_fence_after_a_block_that_stops_is_not_compared() -> None:
    first, fence = _steps("```bash\nmake\ndocker run x\n```\n\n```\nhello\n```\n")
    assert first.expected == () and "not compared" in (fence.skip_reason or "")


def test_brew_names_a_version_with_an_at_sign() -> None:
    s = _one("# macOS\nbrew install python@3.14\n\npython3.14 -m venv venv\nsource venv/bin/activate")
    assert s.reason == "other OS" or (s.unverified == "other OS")


def test_servers_after_dropped_and_cut_lines() -> None:
    s = _one("brew install x  # macOS\nsudo apt install x\nmkdocs serve")
    assert s.background and s.server_line == 1 and s.line_map == (5, 6)
    s = _one("mkdir a\ndocker compose up")
    assert not s.background and s.script == "mkdir a\n"


def test_plain_blocks_stay_as_they_are() -> None:
    md = "```bash\n# setup\n\npip install x\n\nx --help\n```\n"
    [s] = _steps(md)
    assert s.script == "# setup\n\npip install x\n\nx --help\n" and s.line_map == (2, 3, 4, 5, 6)


# -- the lexer --------------------------------------------------------------------------------------

def test_simple_commands() -> None:
    [a, b], comment = simple_commands("A=1 sudo -E x 'a b' \"c\"d >log 2>&1 | y $V # why")
    assert [n for n, _ in a.assigns] == ["A"] and [w.text for w in a.words] == ["x", "a b", "cd"]
    assert a.writes[0] == "log" and b.name == "y" and b.words[1].variables == ["V"] and comment == "# why"


@pytest.mark.parametrize("text", [
    "x '", 'x "', "x \\", "<", "x <", "x >", "x $(", "$", "x <<", "x <<EOF", "&>", "`", "sudo",
    "sudo -u", "\\\n", "uv run",
])
def test_unfinished_input_does_not_crash(text: str) -> None:
    simple_commands(text)
    _one(text, files=set())


@pytest.mark.parametrize("piece", [
    "<a", "a.", "[a-", "{a", "$A", "your", "A_", "x ", "a=", '"a" ', "\\", "github.com/", "a_=", "; ",
    "<<A ", "-a-", "x/",
    "cuda", "-DCUDA", "macOS ", "on ", "((", "a@",
])
def test_long_lines_take_linear_time(piece: str) -> None:
    md = f"## {piece * 5000}\n\n{piece * 5000}:\n\n```bash\nx {piece * 20000}\n```\n"
    with cpu_limit(3):
        _steps(md, files=set())


# -- rules from the first half of the labeled blocks -------------------------------

@pytest.mark.parametrize("command", [
    "uvx tool login", "uv run app login", "uv tool run app login", "npx tool auth login",
    "tool deploy", "tool deploy prod --yes",
    "uvx tool deploy app",
])
def test_logins_and_deploys_need_an_account(command: str) -> None:
    assert _why(command) == "secret"


@pytest.mark.parametrize("command", [
    "make deploy", "npm run deploy", "tool deploy --help", "uvx tool run", "tool build deploy",
    # Only the name of a folder or a word.
    "cd deploy", "ls deploy", "mkdir deploy && cd deploy", "rm -r deploy", "mkdir login", "grep login a.sh",
    "cat login", "uv run ls deploy",
])
def test_other_deploys_run(command: str) -> None:
    assert _why(command) is None


def test_a_comment_that_asks_for_a_key_stops_the_block_there() -> None:
    s = _one("pip install x\n# Edit config.py and fill in your LLM API key\nx run")
    assert (s.script, s.unverified, s.stop_line) == (
        "pip install x\n# Edit config.py and fill in your LLM API key\n", "secret", 6)


@pytest.mark.parametrize("comment", [
    "# no API key needed", "# Optional: set an API key", "# list API keys",
    "# If you add an API key, it is used",
])
def test_comments_that_only_mention_a_key_run(comment: str) -> None:
    assert _why(f"{comment}\nx run") is None


@pytest.mark.parametrize("intro", [
    "X is a package for training models\non Apple silicon with Y.",
    "[![Build](https://x.dev/a.svg)](https://x.dev)\nJust another guided "
    "[Arch Linux](https://archlinux.org) installer with a twist.",
    "<p>English | <a href='x'>Deutsch</a></p>\n\n**X** lets agents control the Windows operating system.",
    "X is a fast clipboard manager designed for macOS.",
    "Fast training for small models, optimized for Apple Silicon.",
    "X writes Raspberry Pi images to a card on macOS.", "X turns any website into a macOS app of its own.",
    "X is a Python library, a CLI, and a macOS app for Reminders on macOS.",
    "X is a window manager for Windows, styled after i3.",
    "X builds macOS apps and macOS installers from scripts.",
    "X is a Swift library for macOS automation, a CLI, and a macOS app.",
    "X runs small models on Apple Silicon under macOS, with a CPU fallback for Intel Macs.",
    "X runs small models on Apple Silicon, and there is no CPU fallback.",
])
def test_a_project_for_another_os_has_nothing_to_run(intro: str) -> None:
    [s] = _steps(f"# X\n\n{intro}\n\n## Install\n\n```sh\npip install x\n```\n")
    assert (s.action, s.reason) == ("skip", "other OS")


@pytest.mark.parametrize("intro", [
    "X is a package for training models on Apple silicon and Linux.",
    "X is a fast window manager library for Python with sliding windows.",
    "X is a small package for training models.\n\nThe demo app was tested on Windows only so far.",
    "X is a small package for training models.\n\n## Notes\n\nFirst written for macOS users.",
    "X makes pictures from text, optimized for Apple Silicon (Metal) with a CPU fallback.",
    "X has controls styled after Microsoft's design for Windows, and its icons.",
    "X is a small assistant for Windows 10/11 PCs and Raspberry Pi 4.",
    "X is a migration engine, CLI, Python library, and Windows desktop studio.",
    "X turns your Python script into macOS apps and Windows installers.",
])
def test_projects_for_us_too_run(intro: str) -> None:
    [s] = _steps(f"# X\n\n{intro}\n\n```sh\npip install x\n```\n")
    assert s.action == "run"


def test_what_pacman_installs_is_not_there_either() -> None:
    assert _one("pacman-key --init\npacman -Sy archtool\narchtool").reason == "other OS"
    # "install" inside a name is not an install.
    assert _one("pacman -Sy myinstall\nmyinstall").reason == "other OS"


@pytest.mark.parametrize("command", [
    "tool serve --port 8000", "uv run tool serve --host 0.0.0.0 --port=8000", "llama-server -m x --port 8080",
    "tool webserver --port 8000", "python -m tool.web  # starts the UI on http://localhost:5000",
])
def test_servers_that_give_their_port_are_background(command: str) -> None:
    assert _one(f"pip install tool\n{command}").action == "background"


@pytest.mark.parametrize("command", [
    "tool client --port 8000", "curl -s x.dev  # like http://localhost:5000",
    "tool  # see http://localhost:5000/docs for the API", "tool web &",
])
def test_these_stay_in_the_foreground(command: str) -> None:
    assert _one(command).action == "run"


@pytest.mark.parametrize("command", [
    "tool --port 8081", "python -m tool.server --transport http --port=8765",
])
def test_any_tool_with_a_port_is_a_server(command: str) -> None:
    assert _one(f"pip install tool\n{command}").action == "background"


@pytest.mark.parametrize("command", [
    "tool-client say hi --server 127.0.0.1 --port 8090", "aws ec2 allow --port 2049",
    "tool config --port 8000", "psql --port 5432", "tool --port 8000 | tee log",
    "tool --port 8000 && tool stop",
    "docker_build.sh --port 80",
])
def test_not_every_port_is_a_servers(command: str) -> None:
    assert _one(command).action == "run"


@pytest.mark.parametrize("after", [
    "Then open http://localhost:3000 in your browser.", "It listens at `ws://127.0.0.1:8765/v1`.",
    "\nGo to <http://127.0.0.1:8000/>.",
])
def test_the_address_below_a_block_tells_a_server(after: str) -> None:
    for tool in ("tool", "tool serve", "python app/run.py", "pip install tool\ntool web"):
        assert _steps(f"# X\n\n```sh\n{tool}\n```\n\n{after}\n")[0].action == "background", tool
    indented = "# X\n\nRun\n\n    pip install tool\n    tool web\n\n"
    assert _steps(f"{indented}{after}\n")[0].action == "background"
    for other in ("pip install tool", "tool init", "curl localhost:3000/x", "bash docker/docker_build.sh",
                  "tool service start", "git clone https://github.com/a/tool", "tool &"):
        assert _steps(f"# X\n\n```sh\n{other}\n```\n\n{after}\n")[0].action == "run", other


def test_an_address_further_down_is_not_about_the_block() -> None:
    for between in ("Done.\n\n", "## Server\n\n", "```py\nx\n```\n\n"):
        md = f"# X\n\n```sh\ntool check\n```\n\n{between}Open http://localhost:3000.\n"
        assert _steps(md)[0].action == "run", between


# -- files a tool is given ------------------------------------------------------

@pytest.mark.parametrize("command", [
    "labeler street.jpg", "trainer train --config model.yaml --dataset reviews.csv", "uvx lister ./talk.mp3",
    "python -m profiler data.csv", "uv run tool agents.yaml", "compile-deps deps.in",
    "tool summarise < notes.txt", "tool -c tool.conf", "viewer things.db",
])
def test_a_file_given_to_a_tool_is_yours(command: str) -> None:
    for files in (None, set[str]()):
        assert _why(f"pip install x\n{command}", files) == "needs your file"
    names = {w.removeprefix("./") for w in command.split()}
    assert _why(command, names) is None
    for name in names:  # downloaded, written, or in a folder unrot can't look into
        if "." in name:
            fetch = f"wget https://x.dev/{name} https://x.dev/model.yaml https://x.dev/reviews.csv"
            assert _why(f"{fetch}\n{command}") is None
    assert _why(f"cd examples\n{command}") is None
    assert _why(f"git clone https://github.com/a/b\n{command}") is None


@pytest.mark.parametrize("command", [
    "tool say hi --write-media hello.mp3 -o out.srt", "tool bench --json results.json", "tool -t example.com",
    "tool run llama3.2", "tool new thing.yaml", "cat notes.txt", "cp example.yaml config.yaml",
    "tool src/a.csv",
    "tool --name=x.csv", "tool https://x.dev/a.csv", "tool say 'see a.csv'",
    "wget https://x.dev/in.csv\ntool in.csv out.html",
])
def test_these_are_not_files_a_tool_needs(command: str) -> None:
    assert _why(command) is None


def test_a_file_a_tool_makes_later_is_there_then() -> None:
    render = "```sh\ncv render me.yaml\n```\n\n"
    md = f"# X\n\n{render}```sh\ncv new me\n```\n\n{render}"
    assert [s.unverified for s in _steps(md)] == ["needs your file", None, None]


@pytest.mark.parametrize("make", [
    "tool -i <your-video> -o out.mov", "tool --input path/to/x --output-file=out.mov",
    "tool <video> > out.mov",
])
def test_what_a_command_that_did_not_run_makes_is_missing(make: str) -> None:
    md = f"# X\n\n```sh\ngit clone https://github.com/a/b\n{make}\n```\n\n```sh\nplayer out.mov\n```\n"
    assert _steps(md)[1].unverified == "needs your file"
    assert _steps(md, {"out.mov"})[1].unverified is None
    assert _steps(md.replace("player", "pip install y\ny z -o"))[1].unverified is None
    # Made after all, or run on the README's own word.
    assert _steps(md.replace("player", "tool demo -o out.mov\nplayer"))[1].unverified is None
    assert _steps(md.replace("```sh\ngit", "<!-- unrot: run -->\n```sh\ngit"))[1].unverified is None


@pytest.mark.parametrize(("command", "why"), [
    ('tool get "https://video.example.com/watch/BVxxxxx"', "placeholder"),
    ("tool get ab12XXXXXXXX", "placeholder"),
    ("curl -X POST /api/users -d '{}'", "placeholder"),
    ("curl -o /tmp/x https://example.com/x", None),
    ("scan --file /user/tf/example.tf", "placeholder"), ("tool --voice /voices/me.wav", "placeholder"),
    ("launch --multi_gpu --num_processes 2 a/b.py", "GPU"), ("tool embed --gpu-ids 0,1", "GPU"),
    ("tool get https://example.com/xxl/maxx", None), ("tool /usr/share/dict/a.txt", None),
    ("tool /data/a/b.csv", None),
    ("tool -o /reports/x/a.html", None), ("tool --gpu-layers 0", None),
])
def test_more_stand_ins(command: str, why: str | None) -> None:
    assert _why(command) == why


def test_new_patterns_are_linear() -> None:
    for text in ("[" * 20_000, "![a](" * 5_000, "a-" * 20_000, "<a " * 10_000, "on the " * 10_000):
        with cpu_limit(5, text[:6]):
            _steps(f"# X\n\n{text}\n\n```sh\n{text}\nx serve # {text}\n# add {text}\n```\n")


@pytest.mark.parametrize("piece", [
    "build", "client", "x", "/a", "a.b", "a.py ", "--port ", "-o a.py ", "localhost:",
    "https://a/", "-VERSION", "{version", "[a", "a==", "frob-1.0/bin/", "dpkg ", "make install ",
])
def test_long_words_take_linear_time(piece: str) -> None:
    text = piece * 10_000
    with cpu_limit(3):
        _steps(f"# X\n\n```sh\n{text}!\n```\n{text}\n\n```sh\nx {text}\nx serve {text}\n```\n")


# -- valid shell the rules must read right -----------------------------------------

@pytest.mark.parametrize("command", [
    # << in arithmetic is no heredoc: the next line is a command.
    "SIZE=$((1<<20))\ndocker ps", 'echo "$((1 << (2 + 1)))"\ndocker ps', "(( n = 1 << 4 ))\ndocker ps",
    # Substitutions in double quotes, and what comes after one.
    'ID="$(docker ps -q)"', 'echo "a `docker ps`"', 'x "$(x "$(docker ps -q)" b)"',
    'x "$(x "a")" && docker ps',
    'x "$(case $1 in a) docker ps;; esac)"', "x $(case $1 in a|b) docker ps;; esac)", "x `docker ps`",
    # Options with a value.
    "sudo --user postgres docker ps", "sudo -iu postgres docker ps", "sudo -u postgres -g x docker ps",
    "env -u FOO docker ps", "env -i docker ps", "env -C /tmp A=1 docker ps", "time -p docker ps",
    "exec -a name docker ps", "sudo -E docker ps", "sudo -- docker ps",
    # Bodies.
    "case $1 in a) docker ps;; esac", "case $1 in (a) docker ps;; esac", "setup() { docker ps; }",
    "function setup { docker ps; }", "x=(a b)\ndocker ps", "x=(a $(docker ps))", "diff <(docker ps) a",
    "((x); docker ps)",
])
def test_docker_is_found_wherever_it_runs(command: str) -> None:
    s = _one(command, files=set())
    assert s.unverified == "needs Docker" and s.stop_line == 4 + command.count("\n")


@pytest.mark.parametrize("command", [
    "case $1 in\ndocker) make;;\nesac", "case $1 in podman|docker) make;; esac",
    "case $1 in\na) make;;\n(docker | podman)\nmake;;\nesac", "x=$(case $1 in docker) echo a;; esac)",
    'x="$(case $1 in\na) echo;;\ndocker) echo a;;\nesac)"', "tools=(docker git)",
    "tools=(\n  git # one\n  docker\n)",
    "tools+=(docker)", "x $(pwd) docker", "command -v docker", "echo `pwd` docker", "docker_x a#b docker",
    "make \\\n  docker",
])
def test_these_only_name_docker(command: str) -> None:
    assert _why(command) is None


def test_the_words_of_an_array_are_values() -> None:
    assert _why("args=(--name <your-name>)") == "placeholder"
    assert _why("KEYS=()\nKEYS=(a b)") is None


@pytest.mark.parametrize("command", [
    'echo "Price: \\$AMOUNT"', 'awk "{print \\$NF}" f', "echo \\$AMOUNT", "echo '$AMOUNT'",
    # Every way to set a variable.
    "echo a b | while read x y; do echo $x $y; done", 'read -p "Name: " NAME\necho $NAME',
    "export FOO BAR\necho $FOO $BAR", "export A=1 B=2\necho $B", ": ${PORT:=8000}\necho $PORT",
    "mapfile -t L < f\necho $L", "readarray -t L < f\necho $L", 'printf -v OUT "%s" a\necho $OUT',
    "select o in a b; do echo $o; done", "f() { local a b; echo $a $b; }", "declare -r X\necho $X",
    'while getopts "ab" opt; do echo $opt; done',
    # Set on a line of the same command.
    "for f in a b; do\n  up=$(echo $f)\n  echo $up\ndone", "go() {\n  local dir=/tmp\n  ls $dir\n}\ngo",
    # One command after the other.
    ". /etc/os-release && echo $VERSION_CODENAME",
    'echo "deb https://x.dev $(. /etc/os-release && echo "$VERSION_CODENAME") main"',
])
def test_these_variables_are_no_placeholders(command: str) -> None:
    assert _why(command, files={"f"}) is None


@pytest.mark.parametrize("command", [
    # Named, but not set.
    'read -p "Your $NAME" x', "export A=$B", "echo \\\\$AMOUNT", 'echo "a \\\\$AMOUNT"',
    # A virtualenv sets no variables of the README's, and a subshell keeps its own.
    "python3 -m venv v\nsource v/bin/activate\ngit ls-remote $REPO_URL", ". v/bin/activate && x $REPO_URL",
    "x $_2",
    "x $(. /etc/os-release && echo $ID)\nx $REPO_URL", "(source a.sh)\nx $REPO_URL",
])
def test_these_variables_are_still_placeholders(command: str) -> None:
    assert _why(command) == "placeholder"


def test_a_key_is_still_missing_after_a_virtualenv() -> None:
    assert _why("source v/bin/activate\ncurl -H \"X-Key: $OPENAI_API_KEY\" https://x.dev") == "secret"


# -- one command after the other ----------------------------------------------------

@pytest.mark.parametrize("command", [
    "cd sub && python there.py", "wget https://x.dev/get.py && python get.py", "source .env && x $FOO",
    "git clone https://github.com/a/b && cd b && python main.py", "(cd sub && python there.py)",
    "echo 1 > a.py; python a.py",
])
def test_a_command_sees_what_the_one_before_it_did(command: str) -> None:
    assert _why(command, files={"sub", "sub/there.py", ".env"}) is None


def test_a_line_that_stops_leaves_nothing_behind() -> None:
    files = {"sub", "sub/there.py"}
    line = "tool -o out.mov && player <your-video>"
    for chain in (line, f"cd sub && {line}", f"tool init && {line}"):
        [_, after] = _steps(f"```sh\n{chain}\n```\n\n```sh\nplayer out.mov\n```\n", files)
        assert after.unverified == "needs your file", chain
    [_, after] = _steps("```sh\n. a.sh && x <your-key>\n```\n\n```sh\nx $REPO_URL\n```\n", files)
    assert after.unverified is None  # the reader has run it


def test_a_subshell_that_stops_leaves_its_shell_as_it_was() -> None:
    files = {"sub", "sub/there.py"}
    for inside, after, why in (("cd sub", "python there.py", "needs your file"),
                               ("cd gone", "python main.py", "needs your file"),
                               ("source a.sh", "x $REPO_URL", "placeholder")):
        md = f"```sh\n({inside} && x <your-key>)\n```\n\n```sh\n{after}\n```\n"
        assert [s.unverified for s in _steps(md, files)] == ["placeholder", why]


def test_a_subshell_keeps_its_folder() -> None:
    files = {"sub", "sub/there.py"}
    assert _why("(cd sub && ls)\npython there.py", files) == "needs your file"
    assert _why('x "$(cd sub && pwd)"\npython there.py', files) == "needs your file"
    assert _why("(tar xf a.tgz)\npython main.py", files) is None


# -- another shell -----------------------------------------------------------------


@pytest.mark.parametrize(("above", "skipped"), [
    ("### Fish", True), ("**Fish:**", True), ("For zsh users, add to `~/.zshrc`:", True), ("fish:", True),
    ("or for `zsh` add this line to `~/.zshrc`:", True), ("zsh (the default on a Mac):", False),
    ("### Nushell setup", True), ("### Completion (zsh)", True), ("### Setup for Elvish", True),
    ("Add this to `~/.config/fish/config.fish`:", True), ("Add this to `$nu.config-path`:", True),
    ("<details>\n<summary>Fish</summary>\n\n> Add this to the end of your config file:", True),
    ("<details>\n<summary><b>Xonsh</b></summary>\n\nAdd this:\n\n</details>\n\nThen:", False),
    ("**Bash / Zsh**", False), ("zsh or bash:", False), ("### Zsh\n\n#### Linux", False),
    ("### zsh: no matches found: demo[x]", False), ("Quote it, as zsh reads the brackets:", False),
    ("Demo completes commands in bash, zsh and fish:", False), ("### Fishing", False),
    ("### Fish\n\nIn bash:", False), ("Now start your shell again:", False), ("### fish.py", False),
])
def test_blocks_for_another_shell(above: str, skipped: bool) -> None:
    md = f"# Demo\n\n{above}\n\n```sh\ndemo init\n```\n"
    [s] = _steps(md)
    assert (s.reason == "other shell") is skipped
    assert _steps(md.replace("```sh", "<!-- unrot: run -->\n```sh"))[0].action == "run"


@pytest.mark.parametrize(("above", "code", "skipped"), [
    ("For zsh (the macOS default), add it to your PATH:", 'export PATH="$HOME/.demo/bin:$PATH"', False),
    ("For zsh, add to `~/.zshrc`:", 'export PATH="$HOME/.demo/bin:$PATH"', False),
    ("If you use zsh, quote the extra:", "pip install 'demo[cli]'", False),
    ("If you use zsh, quote the extra:", "sh install.sh 'demo[cli]'", False),
    ("**Zsh**", "demo completion > ~/.demo", True), ("### Zsh", "eval \"$(demo init zsh)\"", True),
    ("**Zsh**", "export FPATH=~/x:$FPATH\nautoload -U compinit && compinit", True),
    ("**Zsh**", "fpath=(~/x $fpath)", True), ("**Zsh**", "echo 'eval x' >> ~/.zshrc", True),
])
def test_what_is_only_for_zsh(above: str, code: str, skipped: bool) -> None:
    [s] = _steps(f"# Demo\n\n{above}\n\n```sh\n{code}\n```\n")
    assert (s.reason == "other shell") is skipped


@pytest.mark.parametrize(("code", "skipped"), [
    ("bindkey '^ ' accept", True), ("# Off\nzstyle ':x' aliases no\n\nzstyle ':x' mode auto  # on", True),
    ("fpath=(~/x $fpath)\nautoload -U compinit && compinit", True), ("setopt x\ndemo init", False),
    ("git clone https://x.dev/a ~/.zsh/a\nautoload -U compinit", False), ("zsh -c 'bindkey x'", False),
    ("curl -sL https://x.dev/sh/a.fish | source && a install b", True),
    ("# Set it up\ndemo init | source", False),  # a mistake, if nothing names fish
    ("curl -fsSL https://x.dev/install.sh | source", False), ("# In fish\ndemo init | source", True),
    ("pip install demo\ndemo init | source", False), ("demo init | source /dev/stdin", False),
    ("# Fish\ndemo init fish | source\n# Bash\neval \"$(demo init bash)\"", False),
    ("source <(demo init)", False), ("cat >> ~/x.fish <<EOF\ndemo init | source\nEOF", False),
    ("echo 'demo init | source' >> ~/x.fish", False), ("X=1", False),
])
def test_what_no_bash_can_run_is_for_another_shell(code: str, skipped: bool) -> None:
    [s] = _steps(f"# Demo\n\nNow set it up.\n\n```sh\n{code}\n```\n")
    assert (s.reason == "other shell") is skipped
    assert _one(code).block.text and _steps(
        f"<!-- unrot: run -->\n```sh\n{code}\n```\n")[0].reason == "directive: run"


@pytest.mark.parametrize(("line", "left"), [
    ('eval "$(demo completion zsh)"  # or bash', True), ("source <(demo completion zsh)", True),
    ('eval "$(_DEMO_COMPLETE=zsh_source demo)"', True), ("eval (env _DEMO_COMPLETE=fish_source demo)", True),
    ("demo completion fish | source  # ~/.config/fish/config.fish", True),
    ("eval `demo init --shell=tcsh`", True),
    ("autoload -U compinit && compinit", True),
    ('eval "$(demo completion bash)"  # or zsh', False), ("demo completion zsh > _demo", False),
    ("eval \"$(zsh -c 'demo env')\"", False), ('eval "$(demo env --for zsh-tools)"', False),
    ('eval "$(demo init zsh)" && demo go', False), ("source <(demo init zsh); demo go", False),
    ("source ~/.zsh/demo.sh", False), ("chsh -s $(which zsh)", False), ("demo init | source", False),
])
def test_a_line_that_only_another_shell_can_load(line: str, left: bool) -> None:
    md = f"# Demo\n\nNow set it up.\n\n```sh\n./demo go\n{line}\nmake\n```\n"
    [s] = _steps(md)
    assert s.left_out == (((7, "other shell"),) if left else ())
    assert s.script == ("./demo go\nmake\n" if left else f"./demo go\n{line}\nmake\n")
    assert _steps(md.replace("```sh", "<!-- unrot: run -->\n```sh"))[0].left_out == ()
    if left:
        assert _one(line).reason == "other shell"


@pytest.mark.parametrize("shell", ["Zsh", "Fish"])
def test_what_a_heading_for_another_shell_covers(shell: str) -> None:
    def reasons(*parts: str) -> list[bool]:
        return [s.reason == "other shell" for s in _steps("# Demo\n\n" + "\n\n".join(parts) + "\n")]

    completion, run = "```sh\n./demo completion\n```", "```sh\n./demo go\n```"
    assert reasons(f"### {shell}", completion, "Now run it:", run) == [True, False]
    assert reasons(f"### {shell}", "Add this:", completion, completion) == [True, True]
    assert reasons(f"### {shell}", completion, "Then:", completion) == [True, True]


@pytest.mark.parametrize("title", ["Fish", "Autosuggestions for zsh", "Nushell"])
def test_the_title_is_not_a_heading_for_another_shell(title: str) -> None:
    code = "```sh\ndemo completion\n```\n"
    assert _steps(f"# {title}\n\nA tool.\n\n{code}\n## Use\n\n{code}\n# License\n\n{code}")[0].action == "run"
    assert _steps(f"### Sponsors\n\n# {title}\n\n{code}")[0].action == "run"
    assert _steps(f"# Demo\n\n# {title}\n\n{code}")[0].reason == "other shell"


# -- notes about another OS -----------------------------------------------------------

@pytest.mark.parametrize("note", [
    r"# On Windows: .venv\Scripts\activate", r"# On Windows, run .venv\Scripts\activate",
    "# Windows: .venv/Scripts/activate.bat", "# macOS: brew install python",
    "# Fedora: sudo dnf install python3", "# Windows: py -m venv .venv", "# macOS: xcode-select --install",
    "# Arch: `sudo pacman -S python`",
])
def test_a_note_with_the_other_systems_command_is_no_label(note: str) -> None:
    lines = "python3 -m venv .venv\n{}source .venv/bin/activate{}\npip install x"
    for text in (lines.format(f"{note}\n", ""), lines.format("", f"  {note}")):
        assert _one(text).script == f"{text}\n"


def test_a_trailing_note_gives_the_other_systems_command() -> None:
    command = "cat a.out | jc --lsof  # Windows: type a.out | jc --lsof"
    assert _one(command).action == "run"


@pytest.mark.parametrize("block", [
    "# Windows: use PowerShell\nset A=1", "# macOS, Apple silicon\npip install x-mac",
    "# macOS (Homebrew):\nx setup", "# On Windows, run\nset A=1",
    # Words, no command.
    "# macOS: brew\nx setup", "# macOS: use brew\nx setup", "# Windows: open PowerShell as admin\nx setup",
    "# Windows: git bash only\nx setup", "# macOS: open Terminal\nx setup", "# macOS: just use pip\nx setup",
    "# macOS: npm needs sudo\nx setup", "# macOS: pip install x\npip install x-mac",
    "# macOS: make sure that it is there\nx setup", "# macOS, zsh: source ~/.zshrc\nx setup",
])
def test_a_label_may_go_on_after_the_system(block: str) -> None:
    assert _one(block).reason == "other OS"
    assert _one(f"{block}\n\nmake").script == "\nmake\n"


@pytest.mark.parametrize(("prose", "skipped"), [
    ("Windows is not supported.", False), ("Mac users may skip this step.", False),
    ("Windows support is planned.", False), ("Homebrew is not needed.", False),
    ("Windows isn't supported, so run:", False),
    ("It is quick. To install Demo from PyPI on Windows:", True), ("To install it on Linux or macOS:", False),
    ("It is quick. To install it, also on Windows:", False), ("To run the tests against Windows:", False),
    ("It is quick. Install it unless you are on Windows:", False),
    ("It is quick. Run it if you aren't on Windows:", False), ("On macOS you can use:", True),
    ("For Mac users", True),
])
def test_prose_about_a_system_is_no_label(prose: str, skipped: bool) -> None:
    [s] = _steps(f"# X\n\n{prose}\n\n```bash\nmake\n```\n")
    assert (s.reason == "other OS") is skipped


# -- what's left when an install is dropped -----------------------------------------

@pytest.mark.parametrize(("block", "left"), [
    ("# macOS\npip install x==6.0\n\n# Linux\npip install x==6.1\n\nno-such",
     "\n# Linux\npip install x==6.1\n\nno-such\n"),
    ("# macOS\npip install x\n\n# Linux\npip install x", "\n# Linux\npip install x\n"),
    ("brew install git node\ngit init a\nnode -v\nno-such", "git init a\nnode -v\nno-such\n"),
    ("brew install frob\n# Then\nfrob go", None),
    # Linux has it another way.
    ("brew install frob\nsudo curl -fsSLo /usr/local/bin/frob https://x.dev/frob-linux\nfrob go",
     "sudo curl -fsSLo /usr/local/bin/frob https://x.dev/frob-linux\nfrob go\n"),
    ("brew install frob\nwget https://x.dev/frob_1.0_amd64.deb\nsudo dpkg -i frob_1.0_amd64.deb\nfrob go",
     "wget https://x.dev/frob_1.0_amd64.deb\nsudo dpkg -i frob_1.0_amd64.deb\nfrob go\n"),
    ("brew install frob\ntar xzf frob-v1.0.tgz\nsudo mv frob-v1.0/frob /usr/local/bin/\nfrob go",
     "tar xzf frob-v1.0.tgz\nsudo mv frob-v1.0/frob /usr/local/bin/\nfrob go\n"),
    ("brew install frob\ngit clone https://x.dev/Frob.git\ncd Frob && make\nsudo make install\nfrob go",
     "git clone https://x.dev/Frob.git\ncd Frob && make\nsudo make install\nfrob go\n"),
    ("brew install frob\ncurl -sS https://frob.dev/get.sh | sudo bash\nfrob go",
     "curl -sS https://frob.dev/get.sh | sudo bash\nfrob go\n"),
    ("brew install frob\nsudo install -m 755 frob-linux /usr/local/bin/frob\nfrob go",
     "sudo install -m 755 frob-linux /usr/local/bin/frob\nfrob go\n"),
    ("brew install frob\ncurl https://x.dev/frob | sudo tee /usr/local/bin/frob >/dev/null\nfrob go",
     "curl https://x.dev/frob | sudo tee /usr/local/bin/frob >/dev/null\nfrob go\n"),
    ("brew install frob\ncurl https://x.dev/frob > ~/bin/frob\nfrob go",
     "curl https://x.dev/frob > ~/bin/frob\nfrob go\n"),
])
def test_an_install_for_another_os_is_dropped_alone(block: str, left: str | None) -> None:
    s = _one(block)
    assert s.script == left and (left is not None or s.reason == "other OS")


@pytest.mark.parametrize(("block", "left", "line"), [
    ("brew install frob\nfrob go\npip install x", None, 5),
    ("brew install frob\nmkdir b && cd b\nfrob ..\nmake", "mkdir b && cd b\n", 6),
    ("brew install frob\npip install x\nfrob go && ls\nfrob x || true\nmake", "pip install x\n", 6),
    ("brew install frob\npip install frobnicate\nfrob go", "pip install frobnicate\n", 6),
    # These only name it, or come too late.
    ("brew install frob\ngit clone https://x.dev/frob\nfrob go", "git clone https://x.dev/frob\n", 6),
    ("brew install frob\ngit clone https://x.dev/frob-demo\nmake install\nfrob go",
     "git clone https://x.dev/frob-demo\nmake install\n", 7),
    ("brew install frob\ncp frob/a.txt .\nfrob go", "cp frob/a.txt .\n", 6),
    ("brew install frob\ncurl -O https://x.dev/frob/a.sh\nfrob go", "curl -O https://x.dev/frob/a.sh\n", 6),
    ("brew install frob\nls\nfrob go\nsudo mv frob /usr/bin", "ls\n", 6),
    ("brew install frob\nexport FROB=/opt/homebrew/bin/frob\nfrob go",
     "export FROB=/opt/homebrew/bin/frob\n", 6),
    ("brew install frob\nln -s /opt/homebrew/bin/frob ~/bin/frob\nfrob go",
     "ln -s /opt/homebrew/bin/frob ~/bin/frob\n", 6),
    ("brew install frob\ncp /usr/local/bin/frob old\nfrob go", "cp /usr/local/bin/frob old\n", 6),
    ("brew install frob\ncurl -O https://x.dev/bin/frob\nfrob go", "curl -O https://x.dev/bin/frob\n", 6),
    ("brew install frob\ndpkg -s frob\nfrob go", "dpkg -s frob\n", 6),
])
def test_a_block_stops_where_it_needs_a_dropped_install(block: str, left: str | None, line: int) -> None:
    # What comes after `cmake ..` can't work without it, and isn't the README's mistake.
    s = _one(block)
    assert (s.action, s.script, s.reason) == ("couldn't-verify", left, f"other OS at line {line}")


@pytest.mark.parametrize("head", ["deps() {", "deps()\n{", "function deps {", "function deps() {"])
def test_a_function_that_handles_both_systems_stays(head: str) -> None:
    text = f'{head}\nif [ "$(uname)" = Darwin ]; then\nbrew install jq\nelse\necho linux\nfi\n}}\ndeps'
    assert _one(text).script == f"{text}\n"


# -- gaps found by changing the rules on purpose --------------------------------------

@pytest.mark.parametrize(("command", "why"), [
    ("python \\\n  gone.py", "needs your file"), ("mkdir \\\n  your-app", None),
    ("go build ...", None), ("go list ...", None), ("x ...", "placeholder"),
    ("demo new --factor a ... --factor z", "placeholder"), ("demo -- uvx some-mcp-server", "placeholder"),
    ("demo some-other-name", None),
    ('demo "FILE"', None), ("demo FILE", "placeholder"),
    ("cargo publish --dry-run", None), ("cargo publish", "secret"),
    ("demo API_KEY=xxx", "placeholder"), ("demo API_KEY=abc", None), ('demo "API_KEY=xxx"', "secret"),
])
def test_rules_that_no_test_covered(command: str, why: str | None) -> None:
    assert _why(command, files=set()) == why


def test_the_projects_system_is_told_before_the_second_heading() -> None:
    prose = "This little tool here runs only on Windows and nothing else."
    run = "```sh\nmake\n```\n"
    assert _steps(f"# X\n\n{prose}\n\n{run}")[0].reason == "other OS"
    assert _steps(f"# X\n\n## Usage\n\n{prose}\n\n{run}")[0].action == "run"


def test_a_file_the_readme_asks_for_later_was_not_asked_for_yet() -> None:
    use, make = "```sh\npython tools/new.py\n```\n\n", "Create `new.py`:\n\n```python\n...\n```\n\n"
    assert _steps(use + make, files=set())[0].unverified is None
    assert _steps(make + use, files=set())[1].unverified == "needs your file"


# -- time -------------------------------------------------------------------------------

@pytest.mark.parametrize("block", [
    "tool --" + "log" * 10_000 + "% data.py", "tool --" + "device" * 40_000, "echo " + "$" * 700_000,
    "cat " + "<<E " * 100_000 + "\n" + "E\n" * 100_000, "\n".join(["cd l"] * 6_000) + "\npython x.py",
    "brew install {0}\npip install {1} {0}\n{2}".format(
        " ".join(f"k{i}" for i in range(12_000)), " ".join(f"zz{i}" for i in range(12_000)),
        "\n".join(f"k{i}" for i in range(12_000))),
    "x " + "case x in " * 10_000, "x " + '"$(' * 10_000, "x " + "((" * 20_000, "x=(a " * 10_000,
    "x " + "`a` " * 10_000, "\n".join(f"cd l && tool f{i}.py" for i in range(5_000)),
], ids=["output flag", "gpu", "dollars", "heredocs", "cd", "installs", "case", "nested", "arithmetic",
        "array", "backquotes", "files"])
def test_crafted_blocks_take_linear_time(block: str) -> None:
    md = f"# X\n\n```sh\n{block}\n```\n"
    with cpu_limit(25):
        _steps(md, files={"l", *("/".join(["l"] * n) for n in range(2, 2_100))})
        # Loose: a slow machine takes twice as long as CI, and quadratic would take minutes.


def test_a_folder_name_stays_within_the_systems_limit() -> None:
    asked: list[int] = []

    def exists(path: str) -> bool:
        asked.append(len(path))
        return True

    md = "```sh\n" + "cd l\n" * 5_000 + "```\n"
    prepare_all(parse(md), md, exists)
    assert max(asked) <= 4096


def test_what_follows_a_case_in_a_substitution() -> None:
    line = 'echo "x $(case $(uname -m) in a) echo 1;; *) echo 2;; esac)" && docker ps'
    assert _one(line).reason.startswith("needs Docker")
    commands, _ = simple_commands(line)
    assert [c.name for c in commands][-2:] == ["echo", "docker"]


@pytest.mark.parametrize("block", [
    "a" * 100_000 + "=(" + "b " * 50_000 + ")",
    "\n".join(["brew install " + " ".join(f"a{i}" for i in range(20_000)),
               "pip install " + " ".join(f"b{i}" for i in range(20_000)),
               *(f"a{i}" for i in range(20_000))]),
])
def test_more_crafted_blocks_take_linear_time(block: str) -> None:
    with cpu_limit(10):
        _one(block)


def test_many_blocks_that_stop_take_linear_time() -> None:
    blocks = [f"foo a{i}.csv" for i in range(5_000)] + ["x init && docker x"] * 5_000
    with cpu_limit(15):
        steps = _steps("".join(f"```sh\n{b}\n```\n" for b in blocks))
    assert steps[-1].reason.startswith("needs Docker")


def test_a_stop_brings_back_the_readers_files() -> None:
    steps = _steps("```sh\nfoo my.csv\n```\n```sh\nx init && docker x\n```\n```sh\nbar my.csv\n```\n")
    reasons = [s.reason.split(" at ")[0] for s in steps]
    assert reasons == ["needs your file", "needs Docker", "needs your file"]


def test_only_set_a_reads_other_variables() -> None:
    assert _one("set -e\ngit ls-remote $REPO_URL").reason.startswith("placeholder")


def test_a_windows_command_installs_nothing() -> None:
    assert _one("# Windows\npy app\n\napp go").script == "\napp go\n"
    assert _one("brew install frob\ninstall -d x").script == "install -d x\n"


def test_a_local_install_for_another_os_provides_no_command() -> None:
    linux = "python3 -m venv .venv\n. .venv/bin/activate\npip install -e .\npytest"
    s = _one("# Windows\npy -m venv .venv\npip install -e .\n# Linux\n" + linux)
    assert s.action == "run" and s.script == "# Linux\n" + linux + "\n"


@pytest.mark.parametrize(("name", "package"), [("php", "php8.3-cli"), ("lua", "lua5.4"), ("php", "php8.3")])
def test_a_package_with_a_version_provides_the_command(name: str, package: str) -> None:
    s = _one(f"brew install {name}\nsudo apt install -y {package}\n{name} -v")
    assert s.script == f"sudo apt install -y {package}\n{name} -v\n"


@pytest.mark.parametrize(("script", "paths"), [
    ("conda env create --file environment.yml", {"environment.yml"}), ("./install.py", {"./install.py"}),
    ("pip install -r requirements/dev.txt", {"requirements/dev.txt"}), ("cd server\npython a.py", {"server"}),
    ("demo --config=conf/a.yaml", {"conf/a.yaml"}), ("make build", {"Makefile"}),
    ("pip install -e '.[dev]'", {"pyproject.toml", "setup.py"}),
    ("uv sync --all-extras", {"pyproject.toml", "setup.py"}), ("ls", set()),
    ("npm install", {"package.json"}), ("npm install x", set()), ("npm run dev", {"package.json"}),
    ("cd ~/x\npython a.py", set()), ("curl https://x.io/a.sh", set()), ("cat /etc/a.txt", set()),
])
def test_paths_here(script: str, paths: set[str]) -> None:
    assert set(paths_here(script)) == paths
    assert set(paths_here(f"cd demo && {script}", after_cd=True)) == paths
    assert paths_here(f"cd demo && {script}") == ["demo"]


@pytest.mark.parametrize(("script", "paths"), [
    # What the block writes isn't needed.
    ("cp a.toml b.toml", {"a.toml"}), ("curl -o data/x.csv https://x.dev", set()), ("touch a.json", set()),
    ("python a.py --output out/b.json", {"a.py"}), ("python a.py --output=out/b.json", {"a.py"}),
    ("echo x > a.txt\ncat a.txt", set()), ("wget https://x.dev/a.csv\ndemo a.csv b.csv", {"b.csv"}),
    ("wget https://x.dev/d -O a.csv", set()), ("mkdir src/a\ncd src/a", set()),
    # Nor is anything sure if the block names what is above.
    ("cp ../a.toml b.toml\npython a.py", set()), ("pip install -r ../a.txt\nmake", set()),
    ("make\ncd ..", set()), ("demo --config=../a.toml b.json", set()),
])
def test_paths_after_cd(script: str, paths: set[str]) -> None:
    assert set(paths_here(f"cd demo\n{script}", after_cd=True)) == paths


# -- fourth audit -----------------------------------------------------------------

@pytest.mark.parametrize(("command", "why"), [
    ("git clone --branch vX.Y.Z https://x.dev/a", "placeholder"), ("tar xf tool-X.X.X.tar.gz", "placeholder"),
    ("tool X.Yes AX.Y.Z", None),
    ("tool <language(optional)>", "placeholder"),
    ("tool --dir <your folder like \"log/\"> -v", "placeholder"),
    ("make\ntool --device <a|b> --x", "placeholder"),
    ("sort <in.txt | uniq> out.txt", None), ("sort <in.txt|uniq> out.txt", None),
    ("tool <in.txt 2>&1", None), ("tool <in.txt 2>/dev/null", None),
    ('export FORMAT="{time} | <lvl>{message}</lvl>"', None), ('tool "<lvl> x"', "placeholder"),
    ("tool --path_to_data ./data", None), ("tool path_to_data", "placeholder"),
    ("CUDA_DEVICE_ORDER=PCI_BUS_ID tool", None),
    ("uv sync --extra cuda", None), ("conda install -y cuda", None), ("tool run cuda", "GPU"),
    ("pip install x --device cuda:0", "GPU"),
    ('tool --api-key ""', None), ('tool --api-key=""', None), ("tool --api-key=", "secret"),
    ("export API_KEY=''", "secret"),
    ('tool --eos_token "<|im_end|>"', None), ("tool --hf_token '<token>'", "secret"),
    ("tool get https://x.dev/c out.md", None), ("tool --proxy https://x.dev in.csv", "needs your file"),
    ("tool --download-archive archive.txt x", None),
    ("cp config.example.yaml my_config.yaml", None), ("cp my_config.yaml b.yaml", "needs your file"),
])
def test_narrower_and_wider_patterns(command: str, why: str | None) -> None:
    assert _why(command, files={"in.txt", "config.example.yaml"}) == why


def test_a_choice_between_two_other_systems_is_dropped() -> None:
    assert _one("sudo dnf install -y a || sudo yum install -y a").reason == "other OS"


@pytest.mark.parametrize(("before", "skipped"), [
    ("- Linux:\n```sh\nx\n```\n- Windows (Command Prompt):\n", True), ("* **macOS:**\n\n", True),
    ("Tested on:\n\n- Linux\n- Windows\n\n", False),  # a list of what works
    ("## Running on a Mac\n\n", True), ("### On your Mac\n\n", True),
    ("## Data that stays on your Mac\n\n", False),
    ("## Alpine based version\n\n", False), ("## Alpine\n\n", True),
])
def test_more_labels(before: str, skipped: bool) -> None:
    assert (_steps(f"# X\n\n{before}```sh\ntool a\n```\n")[-1].reason == "other OS") is skipped


def test_a_note_that_starts_with_a_system_is_no_label() -> None:
    assert _one("make arch  # Arch only has a 'latest' archive").action == "run"
    assert _one("make arch  # Arch only").reason == "other OS"


def test_a_file_in_the_folder_the_readme_went_to() -> None:
    files = {"examples", "examples/sample.txt"}
    assert _why("cd examples\ntool count sample.txt", files) is None
    assert _why("cd examples\ntool count other.txt", files) == "needs your file"


@pytest.mark.parametrize(("name", "there", "yours"), [
    ("pipelnie.yaml", "pipeline.yaml", False), ("photo.jpg", "photos.jpg", False),
    ("jobs.yaml", "jobs.yml", False), ("photo.jpg", "photo.jpeg", False),
    # Another file, or too short to tell.
    ("scan2.csv", "scan1.csv", True), ("team-b.csv", "team-a.csv", True), ("scan12.csv", "scan21.csv", True),
    ("a.csv", "b.csv", True), ("cats.csv", "bats.csv", True), ("flow.yaml", "pipeline.yaml", True),
])
def test_a_missing_file_a_typo_away_from_another(name: str, there: str, yours: bool) -> None:
    reason = "needs your file" if yours else None
    assert _why(f"tool count {name}", {there}) == reason
    assert _why(f"pip install x > {there}\ntool count {name}", set()) == reason
    # The README has its reader write it.
    steps = _steps(f"# X\n\nCreate a `{name}`.\n\n```sh\ntool count {name}\n```\n", {there})
    assert steps[-1].unverified == "needs your file" and not steps[-1].misspelt


def test_many_long_names_are_quick() -> None:
    names = " ".join(f"-i {'a' * 30}{i}.csv" for i in range(3000))
    with cpu_limit(2):
        _why(f"tool count {names}", set())


def test_showing_the_readers_file_does_not_make_it() -> None:
    show = "cat input.html | tool > output.txt\n"
    assert _why(f"{show}tool -i input.html", files=set()) == "needs your file"
    assert _why(f"{show}tool -i input.html", files={"input.html"}) is None
    # The tool may have made this one.
    assert _why("tool run\ncat report.json\ntool -i report.json", files=set()) is None


@pytest.mark.parametrize(("command", "reason"), [
    ("cat input.html | tool", "needs your file"), ("tool < input.html", "needs your file"),
    ("cat input.html | tool > out.txt && ls", "needs your file"),
    ("cat scan.csv |tool --all | head", "needs your file"),
    # Not given to another command, there, or no file of theirs.
    ("cat input.html", None), ("cat input.html || true", None), ("ls | cat input.html", None),
    ("cat there.txt | tool", None), ("cat src/a.html | tool", None), ("cat Makefile | tool", None),
    ("echo x > scan.csv\ncat scan.csv | tool", None),
])
def test_a_file_that_is_piped_into_a_tool(command: str, reason: str | None) -> None:
    assert _piped(command) == reason


def _piped(commands: str, own: tuple[str, ...] = ("Tool",)) -> str | None:
    md = f"# X\n\n```sh\n{commands}\n```\n"
    return prepare_all(parse(md), md, {"there.txt", "gen.py"}.__contains__, own=own)[0].unverified


def test_a_file_that_is_piped_into_another_tool_or_that_a_script_may_make() -> None:
    pipe = "cat scan.csv | tool"
    assert _piped(pipe, own=("demo",)) is None and _piped(pipe, own=()) is None
    for tool in ("wc -l", "head -1", "grep x", "python3 -c x"):  # the README's own file, which it lacks
        assert _piped(f"cat data.json | {tool}") is None
    for made in ("python3 gen.py", "tool pages/a.pdf", "bash -c 'echo a > scan.csv'", "make"):
        assert _piped(f"{made}\n{pipe}") is None
        assert _piped(f"{made} && {pipe}") is None
    for no in ("pip install tool", "tool --version", "ls", "npm install -g tool", "echo hi"):
        assert _piped(f"{no}\n{pipe}") == "needs your file"


def test_a_key_step_that_copies_the_env_file() -> None:
    s = _one("# Add your API keys\ncp .env.example .env\n# Install\nuv sync\ntool run")
    assert (s.unverified, s.stop_line) == ("secret", 8)
    s = _one("# Add your API keys\ncp .env.example .env\nuv sync && tool run")
    assert (s.unverified, s.stop_line) == ("secret", 6)
    assert _one("# Add your API keys\nuv sync").stop_line == 5


@pytest.mark.parametrize("prose, other", [
    ("foo is built for macOS, and it needs Google Chrome.", True),
    ("It requires macOS, Python 3.13 or newer, and approval for its extension:", True),
    ("The app only runs on Windows.", True),
    ("foo works on macOS and Linux.", False),
    ("foo is built for macOS or any other desktop.", False),
    ("If it requires macOS, skip this.", False),
    ("The sync feature needs macOSX-style paths.", False),
])
def test_a_lead_in_that_says_the_program_is_for_another_os(prose: str, other: bool) -> None:
    md = f"# T\n\n## Quick start\n\n{prose}\n\n```sh\npip install foo\n```\n"
    [step] = prepare_all(parse(md), md)
    assert (step.skip_reason == "other OS") is other


def test_one_feature_for_another_os() -> None:
    md = "# T\n\nMLX needs macOS and requires macOS. The rest runs anywhere:\n\n```sh\npip install foo\n```\n"
    [step] = prepare_all(parse(md), md)
    assert step.skip_reason is None


@pytest.mark.parametrize(("command", "why"), [
    ("demo top --pid 12345", "placeholder"), ("demo top --pid $$", None), ("demo --pid-file 12345", None)])
def test_the_number_of_a_process_is_the_readers(command: str, why: str | None) -> None:
    assert _why(command) == why


def test_django_makes_manage_py_for_each_project() -> None:
    assert _why("./manage.py doctor", set()) == "needs your file"
    assert _why("manage.py doctor", set()) == "needs your file"
    assert _why("./manage.py doctor", {"./manage.py", "manage.py"}) is None


@pytest.mark.parametrize(("note", "skipped"), [
    ("Windows: download from python.org", False), ("On Windows, install it from https://x.dev/get.", False),
    ("**Windows:** [download the installer](https://x.dev/a)", False), ("- Mac: get it from x.org", False),
    ("Windows: open cmd and run", True), ("Windows: install it from x.dev and then run", True),
    ("Windows: install it from x.dev:", True), ("Windows: install", True), ("Windows (PowerShell)", True)])
def test_where_to_get_it_on_another_system_is_no_label(note: str, skipped: bool) -> None:
    [s] = _steps(f"# X\n\n{note}\n\n```bash\npython main.py\n```\n")
    assert (s.reason == "other OS") == skipped


@pytest.mark.parametrize(("command", "opens"), [
    ("nano config.py", True), ("sudo vim /etc/demo.conf", True), ("$EDITOR .env", True), ("code .", True),
    ("${EDITOR:-vi} .env", True), ("vim +12 a.py", True), ("emacs -nw a.py", True), ("crontab -e", True),
    ("code --install-extension x", False), ("vim -es +q a.py", False), ("nvim --headless +qa", False),
    ("vim +PlugInstall +qall", False), ("nano --version", False), ("crontab a.txt", False)])
def test_an_editor_waits_for_the_reader(command: str, opens: bool) -> None:
    s = _one(f"pip install x\n{command}\ndemo run")
    assert (s.unverified == EDITOR) == opens
    if opens:
        assert (s.script, s.stop_line) == ("pip install x\n", 5)


def test_a_projects_own_editor_is_run() -> None:
    md = "# Micro\n\n```sh\nmicro a.txt\n```\n"
    [s] = prepare_all(parse(md), md, own={"micro"})
    assert s.unverified != EDITOR


# -- a folder of the reader's ------------------------------------------------------

@pytest.mark.parametrize(("commands", "script"), [
    ("cd your-project\ndemo init", "cd ~/my-project\ndemo init\n"),
    ("cd /path/to/your/project && demo init .", "cd ~/my-project && demo init .\n"),
    ("cd <your project>  # yours\n\n# Set it up\nuvx demo setup --yes",
     "cd ~/my-project  # yours\n\n# Set it up\nuvx demo setup --yes\n"),
    ("cd 'your-app'\npython3 -m venv .venv\ndemo run", "cd ~/my-project\npython3 -m venv .venv\ndemo run\n"),
    ("cd ~/code/my-app\nnpm install -D @me/demo", "cd ~/my-project\nnpm install -D @me/demo\n"),
    ("pip install demo\ncd my-app/\ngit init", "pip install demo\ncd ~/my-project\ngit init\n"),
])
def test_a_new_folder_for_the_readers_project(commands: str, script: str) -> None:
    s = _one(commands)
    assert (s.script, s.unverified) == (script, None) and s.readers_folder is not None
    name = s.readers_folder[1]
    assert f"cd {name}" in commands and f"in a new folder instead of {name} at line" in s.reason
    assert any(f"for `cd {name}` on line" in n for n in notes([s]))


@pytest.mark.parametrize("commands", [
    "cd your-project\ndemo check", "cd your-project", "cd your-project\npip install -r requirements.txt",
    "cd your-project\npip install -e .", "cd your-project\npip install ./demo",
    "cd your-project\nnpm install",
    "cd your-project\npython init", "cd your-project && demo init --key YOUR_KEY",
    "cd your-project\ndemo init <name>", "(cd your-project && demo init)"])
def test_the_readers_project_needs_code(commands: str) -> None:
    s = _one(commands)
    assert (s.script, s.unverified, s.stop_line) == (None, "placeholder", 4) and s.readers_folder is None


def test_a_folder_that_the_readme_makes_or_has() -> None:
    for md in "demo new my-app\ncd my-app\ndemo init", "mkdir -p x/my-app\ncd x/my-app\ndemo init":
        assert _one(md).script == f"{md}\n"
    assert _one("cd my-app\ndemo init", {"my-app"}).readers_folder is None
    assert _one("cd app\ndemo init").readers_folder is None
    # It may be the README's own mistake, in the name or in what makes the folder.
    for md in "mkdir myapp\ncd my-app\nnpm init -y", "npx create-demo-app\ncd my-site\ndemo init":
        assert _one(md).readers_folder is None
    for md in ("demo new your-app\ncd your-app\ndemo init", "mkdir -p x/your-app\ncd x/your-app\ndemo init"):
        s = _one(md)
        assert (s.unverified, s.stop_line, s.readers_folder) == ("placeholder", 5, None)
    assert _one("cd x/your-app\ndemo init", {"x/your-app"}).unverified == "placeholder"
    # What only comes later doesn't make it, and nothing makes /path/to/project.
    for md in "cd your-app\ndemo init\ndemo new your-app", "demo --project x\ncd /path/to/project\ndemo init":
        assert _one(md).readers_folder is not None
    # Its own clone is no new project.
    md = "```sh\ncd /path/to/demo\ndemo init\n```\n"
    assert prepare_all(parse(md), md, own={"demo"})[0].unverified == "placeholder"


def test_many_folders_take_linear_time() -> None:
    with cpu_limit(5):
        _one("cd your-project\ndemo check\n" * 3000)
        _one("cd your-project\n" + "# x\n" * 20_000)
        _steps("```sh\ncd my-app\ndemo init\n```\n\n" * 2000)


# -- commands typed as on Windows ------------------------------------------------------

@pytest.mark.parametrize("fence", ["", "sh"])
@pytest.mark.parametrize(("block", "script", "line"), [
    (r"""python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python app.py""", "python -m venv .venv\n", 5),
    ("python -m venv .venv\n.venv/Scripts/pip install -e .\npytest", "python -m venv .venv\n", 5),
    ("mkdir a\\b\ncd a\\b\npython x.py", None, 4), ("python tests\\test_x.py", None, 4),
    ("git clone https://github.com/me/x\ncd x\\y\nmake", "git clone https://github.com/me/x\n", 5),
    ("cd x\npip install -r .\\requirements.txt", "cd x\n", 5),
])
def test_a_block_ends_at_a_windows_step_that_the_rest_needs(fence, block, script, line) -> None:
    [s] = _steps(f"# X\n\n```{fence}\n{block}\n```\n", {"x", "app.py", "x.py"})
    assert (s.unverified, s.stop_line, s.script) == ("other OS", line, script)


def test_a_windows_script_that_the_rest_may_need() -> None:
    s = _one("scripts\\setup\npip install x")
    assert (s.unverified, s.stop_line, s.script) == ("other OS", 4, None)
    # `/usr/local/bin/` is no other way beside it.
    s = _one("/usr/local/bin/demo --version\ncd x\\y\ndemo")
    assert (s.unverified, s.stop_line, s.script) == ("other OS", 5, "/usr/local/bin/demo --version\n")


@pytest.mark.parametrize("command", [
    r"C:\x\run.exe", r".\run", r"dist\x.exe --help", r"x-env\Scripts\activate", "x-env/Scripts/activate",
    "# Windows\n.venv\\Scripts\\python x.py",
    ".venv\\Scripts\\python x.py  # Windows",
])
def test_a_program_by_its_windows_path_is_for_windows(command) -> None:
    assert _one(command).reason == "other OS"


@pytest.mark.parametrize("command", [
    r"x \d+ a\.b", r"python -m x small\_y", "python my\\ file.py", r"tools/Scripts/build.sh",
    "source scripts/activate.sh", r'x build "C:\a\b.exe"',
])
def test_other_backslashes_are_no_windows_paths(command) -> None:
    assert _one(command, {"my file.py", "tools/Scripts/build.sh"}).reason == "shell block (bash)"


def test_both_ways_side_by_side_leave_the_one_for_linux() -> None:
    s = _one(".venv\\Scripts\\python x.py\n.venv/bin/python x.py", {"x.py"})
    assert (s.script, s.left_out) == (".venv/bin/python x.py\n", ((4, "other OS"),))


@pytest.mark.parametrize(("block", "script"), [
    (r""".venv\Scripts\python -m pip install x   # macOS: .venv/bin/python
.venv\Scripts\x.exe --help""", """.venv/bin/python -m pip install x   # macOS: .venv/bin/python
.venv/bin/x --help
"""),
    ("python -m venv e && .\\e\\Scripts\\activate  # Linux/macOS: source e/bin/activate\npip list",
     "python -m venv e && source e/bin/activate  # Linux/macOS: source e/bin/activate\npip list\n"),
])
def test_a_comment_that_gives_the_path_on_macos_is_followed(block, script) -> None:
    for fence in ("", "bash"):
        [s] = steps = _steps(f"```{fence}\n{block}\n```\n\npip install x")
        assert s.script == script
        assert any("as the comment on line 2 says" in note for note in notes(steps))


@pytest.mark.parametrize("comment", [
    "# macOS: other/bin/python", "# macOS: .venv/bin/python3.12", "# not .venv/bin/python",
    "# macOS: your python",
])
def test_only_the_same_program_of_the_same_venv_counts(comment) -> None:
    s = _one(f"python -m venv .venv\n.venv\\Scripts\\python x.py  {comment}")
    assert (s.unverified, s.unix_venv) == ("other OS", ())


# -- a script that isn't in the repo --------------------------------------------

def _after(setup: str, command: str, files: set[str], between: str = "",
           publishes: bool = False) -> str | None:
    md = f"# X\n\n## Install\n\n```sh\n{setup}\n```\n\n## Usage\n\n{between}```sh\n{command}\n```\n"
    return prepare_all(parse(md), md, lambda path: path in files, own={"demo"},
                       publishes=publishes)[-1].unverified


@pytest.mark.parametrize(("setup", "command"), [
    ("pip install -r requirements.txt", "python server.py"), ("uv sync", "bash setup.sh"),
    ("poetry install", "streamlit run app.py"), ("pip install -r requirements.txt", "uvicorn main:app"),
    ("npm install", "node index.js"), ("yarn", "node index.js"),
    ("pnpm i --frozen-lockfile", "node index.js"),
    ("pip install -e .", "python server.py"),
])
def test_a_missing_script_of_an_app_is_not_the_readers(setup: str, command: str) -> None:
    files = {"requirements.txt", "package.json", "src/server.py", "demo"}
    assert _after(setup, command, files) is None


CODE = "```python\nimport {}\n{}.run()\n```\n\n"


@pytest.mark.parametrize(("setup", "command", "between"), [
    ("pip install demo", "python main.py", ""),  # which sets up no repo
    ("npm install express", "node index.js", ""),
    ("pip install -e .", "python main.py", CODE.replace("{}", "demo")),
    ("pip install -e .", "python main.py", CODE.replace("{}", "dm")),  # what the repo calls it
    ("pip install -e .", "python main.py", CODE.replace("{}", "demo") + "### Run it\n\n"),
    ("pip install -e .", "python main.py", CODE.replace("{}", "flask")),  # right above it
    ("pip install -e .", "python main.py", "Run your script:\n\n"),
    ("pip install -r requirements.txt", "python main.py", "Your training script needs no change:\n\n"),
    ("pip install -r requirements.txt", "python my_script.py", ""),
    ("pip install -r requirements.txt", "tool --config config.yaml", ""),
])
def test_the_script_may_still_be_the_readers(setup: str, command: str, between: str) -> None:
    files = {"requirements.txt", "package.json", "src/dm", "src", "demo"}
    assert _after(setup, command, files, between) == "needs your file"


@pytest.mark.parametrize(("setup", "command", "between"), [
    ("npm install", "node index.js", "```js\nconst demo = require('other-name')\n```\n\n### Run it\n\n"),
    ("pip install -e .", "python main.py", "```\nimport dm\n```\n\n"),
    ("pip install -e .", "python train.py", ""),
])
def test_the_readers_script_for_a_published_package(setup: str, command: str, between: str) -> None:
    files = {"package.json", "pyproject.toml"}
    assert _after(setup, command, files, between, publishes=True) == "needs your file"
    assert _after(setup, command, files, between) is None


@pytest.mark.parametrize(("says", "theirs"), [
    ("In the `backend` folder:", True), ("Go to services/api. There, run:", True), ("### Backend", True),
    ("Demo has its code in demo/:", True), ("In the demo folder:", True),
    ("Run Demo:", False),  # every README has the project's name
    ("In the `frontend` folder:", False), ("Start the server:", False),
    ("```text\nbackend/\n  main.py\n```", False),  # which doesn't say where to run it
])
def test_a_script_in_a_folder_that_the_text_names(says: str, theirs: bool) -> None:
    files = {"requirements.txt", "backend/main.py", "services/api/main.py", "demo/main.py", "frontend"}
    found = _after("pip install -r requirements.txt", "python main.py", files, f"{says}\n\n")
    assert found == ("needs your file" if theirs else None)


@pytest.mark.parametrize(("says", "theirs"), [
    ("Copy `main.example.py` to `main.py`, then:", True), ("Get [main.py](https://example.org/x):", True),
    ("Each folder is one example. Go there and run:", True), ("Go to the folder of a chapter:", True),
    ("Clone it into `ComfyUI/custom_nodes`, then:", True), ("Demo is an extension for X:", True),
    ("Now run your solution:", True), ("Start your app:", True),
    ("Go to the project folder:", False), ("See `domain.py`, then start it:", False),
])
def test_a_script_that_the_text_explains(says: str, theirs: bool) -> None:
    files = {"requirements.txt", "app.py", "main.example.py"}
    found = _after("pip install -r requirements.txt", "python main.py", files, f"{says}\n\n")
    assert found == ("needs your file" if theirs else None)


def test_a_script_shown_below_its_command() -> None:
    md = ("# X\n\n```sh\npip install -r requirements.txt\n```\n\n```sh\npython main.py\n```\n\n"
          "where `main.py` is:\n\n```python\nprint(1)\n```\n")
    steps = prepare_all(parse(md), md, lambda path: path == "requirements.txt", publishes=False)
    assert steps[1].unverified == "needs your file"


def test_a_contributors_setup_further_down_changes_nothing() -> None:
    md = ("# X\n\n```sh\npip install demo\n```\n\n```sh\npython main.py\n```\n\n"
          "## Contributing\n\n```sh\npip install -e .\n```\n")
    assert prepare_all(parse(md), md, lambda path: False)[1].unverified == "needs your file"


def test_commands_in_a_fence_for_python_are_no_code() -> None:
    shown = "```python\npython src/other.py\n```\n\n"
    assert _after("pip install -r requirements.txt", "python server.py", set(), shown) is None
