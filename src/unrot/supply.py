"""Tools that unrot installs itself, when a README runs one without saying how
to get it: the README still fails, but the rest of it can be tried."""

# Each Python tool gets a virtual environment of its own, so nothing it needs
# ends up among the README's packages.
_PIP = {"uv": "uv", "uvx": "uv", "pipx": "pipx", "poetry": "poetry", "pdm": "pdm", "hatch": "hatch",
        "pipenv": "pipenv", "tox": "tox", "nox": "nox", "pre-commit": "pre-commit",
        "virtualenv": "virtualenv", "just": "rust-just", "cmake": "cmake", "ninja": "ninja"}
_NPM = {"pnpm": "pnpm", "yarn": "yarn", "bun": "bun", "bunx": "bun"}
_APT = {"jq": "jq", "ffmpeg": "ffmpeg", "git-lfs": "git-lfs"}


# As the Dockerfile sets up its own: what `python`, `pip` and the packages'
# commands are goes by these links.
_PYTHON = """set -e
tools=$(mktemp -d)
trap 'rm -rf "$tools"' EXIT
python3 -m venv "$tools/venv"
"$tools/venv/bin/pip" install -q --no-cache-dir uv
export UV_PYTHON_INSTALL_DIR=/opt/python UV_PYTHON_INSTALL_BIN=0 UV_CACHE_DIR="$tools/cache"
"$tools/venv/bin/uv" python install -q 3.%d
py=$(readlink -f "$("$tools/venv/bin/uv" python find --managed-python --no-project 3.%d)")
bin=$(dirname "$py")
rm -rf "$bin"/../lib/python3*/EXTERNALLY-MANAGED
"$py" -m ensurepip --upgrade >/dev/null
"$py" --version | grep -q "^Python 3[.]%d[.]"
for n in python python3 python3.%d; do sudo ln -sfn "$py" /usr/local/bin/$n; done
for n in pip pip3; do sudo ln -sfn "$bin/pip3" /usr/local/bin/$n; done
ln -sfn "$(dirname "$bin")" /opt/python/current
"""


def python_command(minor: int) -> str:
    """The sh script that makes Python 3.`minor` the container's Python."""
    return _PYTHON % ((minor,) * 4)


def install_command(tool: str) -> str | None:
    """The sh script that puts a tool on the PATH, or None if unrot has no
    way to install it."""
    if package := _PIP.get(tool):
        home = f"$HOME/.local/share/unrot-tools/{package}"
        # uv comes with uvx, and pipx looks for nothing else.
        names = ("uv", "uvx") if package == "uv" else (tool,)
        # Behind ~/.local/bin on the PATH, where the README may install its
        # own (`uv tool install tox`), and where sudo looks too.
        links = "".join(f' && sudo ln -sf "{home}/bin/{name}" "/usr/local/bin/{name}"' for name in names)
        return f'python3 -m venv "{home}" && "{home}/bin/pip" install -q --no-cache-dir {package}{links}'
    if package := _NPM.get(tool):
        return f"npm install -g --no-fund --no-audit {package}"
    if package := _APT.get(tool):
        return ("sudo apt-get -qq update"
                f" && sudo DEBIAN_FRONTEND=noninteractive apt-get -qq install -y {package}")
    return None
