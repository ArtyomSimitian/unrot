"""The rules about what a fresh Linux machine can't run (rules.py)."""

import time

import pytest

from unrot.parser import parse
from unrot.planner import Step, prepare_all
from unrot.rules import simple_commands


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
    "HOMEBREW_X=1 \\\n  brew install x", "pip install x  # Windows", "open x.html  # on macOS",
])
def test_commands_for_another_os_are_skipped(command: str) -> None:
    s = _one(command)
    assert (s.action, s.reason) == ("skip", "other OS")


@pytest.mark.parametrize("command", [
    "apt-get install brew-tools", "pip install x  # Linux / macOS",
    "pip install x  # macOS needs 3.12 or later",
    "echo brew", "pip install x  # works on macOS too", "brew install x || sudo apt-get install x",
    "if command -v brew; then brew install x; else sudo apt install x; fi", "port x", "uvx windows-mcp serve",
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
    ("On macOS:\n\n", True), ("**macOS (Homebrew)**\n\n", True), ("Install it first. On Windows, run:\n\n",
    True),
    ("<details><summary>macOS</summary>\n\n", True), ("## Windows\n\n### PowerShell\n\n", True),
    ("## Windows\n\n### Option 2: WSL\n\n", False), ("## macOS and Linux\n\n", False),
    ("## Sliding windows\n\n", False), ("## Running Windows-MCP\n\n", False), ("On macOS or Linux:\n\n",
    False),
    ("On macOS, MPS was tested with PyTorch 2.3.0, and it should also support any version >= 2.6.\n\n",
    False),
    ("Works on macOS.\n\n", False),
])
def test_text_around_the_block(before: str, skipped: bool) -> None:
    [s] = _steps(f"# X\n\n{before}```bash\npip install x\n```\n")
    assert (s.skip_reason == "other OS") is skipped


# -- placeholders ------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    "x run <session_id>", "x --name <your name>", 'x --dir "<path>"', "pip install x==<version>",
    "cd <X_HOME>",
    r"x C:\Users\<user>\x.log", "git clone https://github.com/<you>/x", "x config set key YOUR_VALUE",
    "x your-file",
    "x /path/to/data", "x path/to/data", "x [options] file", "x {source_file_or_directory}",
    "x --load {out/.../m}",
    "x process 'https://youtube.com/watch?v=...'", "x --data DATA_PATH", "x --proxy=IP_ADDRESS:PORT",
    "python SCRIPT.py", "ssh user@host", "x xxxx", "x --set url=$SERVICE_URL", "x -o [--cache]",
    "cd <本目录>",
])
def test_placeholders(command: str) -> None:
    s = _one(f"make\n{command}")
    assert (s.action, s.unverified, s.stop_line) == ("couldn't-verify", "placeholder", 5)
    assert s.script == "make\n" and s.line_map == (4,)


@pytest.mark.parametrize("command", [
    'echo "<b>bold</b>"', "sort <in.txt >out.txt", "sort <in.txt -u >out.txt", "x 2>&1 >log",
    "diff <(a) <(b)",
    "cat <<EOF >c.html\n<name> your-key YOUR_KEY\nEOF", "make  # see <url> or your-docs", "go test ./...",
    "x --type 'List<String>'", 'git commit -m "your message"', 'x "What is your name?"', "echo done...",
    "mkdir your-project", "x init my-app", "echo {a,b} {1..5}", "find . -name '*.py' -exec wc {} +",
    "x --style='{based_on: pep8}'", 'curl -d \'{"a": {"b": 1}}\' http://localhost', "awk '{print $1}' f",
    "echo $HOME $PATH $USER", "for f in a b; do echo $f; done", "X=1\necho $X", "export PATH=$PATH:~/bin",
    "read NAME\necho $NAME", "[ -f x ] && make", "export DEBUG=TRUE", "PID=$!\nkill $PID", "x <<< word",
])
def test_not_placeholders(command: str) -> None:
    assert _why(command, files={"f", "in.txt"}) is None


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
])
def test_secrets(command: str) -> None:
    assert _why(command) == "secret"


@pytest.mark.parametrize("command", [
    "export MAX_TOKENS=512", "export SECRET_KEY=$(openssl rand -hex 32)", "PGPASSWORD=postgres psql",
    "MYSQL_PASSWORD=mypassword x", "export TOKENIZERS_PARALLELISM=false", "x login --help", "git pull",
    "npm install", "echo login", "export KEY=dev\nx --key $KEY",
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
])
def test_files_the_repo_does_not_have(command: str) -> None:
    assert _why(command, files=set()) == "needs your file"


@pytest.mark.parametrize("command", [
    "python tools/demo.py",  # likely a file the repo moved: a real error
    "python -m x", "echo 1 > a.py\npython a.py", "curl -O https://x.dev/a.py\npython a.py",
    "curl https://x.dev/a.py -o a.py\npython a.py", "x init\npython main.py", "tar xf a.tgz\npython main.py",
    "git clone https://github.com/a/b\ncd b\npython main.py", "x --output video.mp4", "x -o out.json",
    "python here.py", "cd sub\npython there.py", "uvicorn here:app", "cp a.env .env\nsource .env",
])
def test_files_that_should_be_there(command: str) -> None:
    assert _why(command, files={"here.py", "sub", "sub/there.py"}) is None


def test_without_a_repo_only_the_readme_decides() -> None:
    run = "```bash\npython app.py\n```\n"
    assert _steps(run)[0].unverified is None
    for before in ("Create a file `app.py` with your code.\n\n",
    "Save this as `app.py`:\n\n```python\nx\n```\n\n",
                   "```python title=\"app.py\"\nx\n```\n\n", "```python\n# app.py\nx\n```\n\n"):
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
    start = time.monotonic()
    _steps(md, files=set())
    assert time.monotonic() - start < 3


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
])
def test_a_project_for_another_os_has_nothing_to_run(intro: str) -> None:
    [s] = _steps(f"# X\n\n{intro}\n\n## Install\n\n```sh\npip install x\n```\n")
    assert (s.action, s.reason) == ("skip", "other OS")


@pytest.mark.parametrize("intro", [
    "X is a package for training models on Apple silicon and Linux.",
    "X is a fast window manager library for Python with sliding windows.",
    "X is a small package for training models.\n\nThe demo app was tested on Windows only so far.",
    "X is a small package for training models.\n\n## Notes\n\nFirst written for macOS users.",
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
    "tool serve", "tool client --port 8000", "curl -s x.dev  # like http://localhost:5000",
    "tool  # see http://localhost:5000/docs for the API", "tool serve --port 8000 &",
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
    ("scan --file /user/tf/example.tf", "placeholder"), ("tool --voice /voices/me.wav", "placeholder"),
    ("launch --multi_gpu --num_processes 2 a/b.py", "GPU"), ("tool embed --gpu-ids 0,1", "GPU"),
    ("tool get https://example.com/xxl/maxx", None), ("tool /usr/share/dict/a.txt", None),
    ("tool /data/a/b.csv", None),
    ("tool -o /reports/x/a.html", None), ("tool --gpu-layers 0", None),
])
def test_more_stand_ins(command: str, why: str | None) -> None:
    assert _why(command) == why


def test_new_patterns_are_linear() -> None:
    start = time.monotonic()
    for text in ("[" * 20_000, "![a](" * 5_000, "a-" * 20_000, "<a " * 10_000, "on the " * 10_000):
        _steps(f"# X\n\n{text}\n\n```sh\n{text}\nx serve # {text}\n# add {text}\n```\n")
    assert time.monotonic() - start < 5


@pytest.mark.parametrize("piece", [
    "build", "client", "x", "/a", "a.b", "a.py ", "--port ", "-o a.py ", "localhost:",
])
def test_long_words_take_linear_time(piece: str) -> None:
    text = piece * 10_000
    start = time.monotonic()
    _steps(f"# X\n\n```sh\n{text}!\n```\n{text}\n\n```sh\nx {text}\nx serve {text}\n```\n")
    assert time.monotonic() - start < 3
