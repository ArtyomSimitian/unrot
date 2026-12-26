"""Tools that unrot installs itself, when a README runs one without saying how
to get it: the README still fails, but the rest of it can be tried."""

# Each Python tool gets a virtual environment of its own, so nothing it needs
# ends up among the README's packages.
_PIP = {"uv": "uv", "uvx": "uv", "pipx": "pipx", "poetry": "poetry", "pdm": "pdm", "hatch": "hatch",
        "pipenv": "pipenv", "tox": "tox", "nox": "nox", "pre-commit": "pre-commit",
        "virtualenv": "virtualenv", "just": "rust-just", "cmake": "cmake", "ninja": "ninja"}
_NPM = {"pnpm": "pnpm", "yarn": "yarn", "bun": "bun", "bunx": "bun"}
_APT = {"jq": "jq", "ffmpeg": "ffmpeg", "git-lfs": "git-lfs"}


def install_command(tool: str) -> str | None:
    """The sh script that puts a tool on the PATH, or None if unrot has no
    way to install it."""
    if package := _PIP.get(tool):
        home = f"$HOME/.local/share/unrot-tools/{package}"
        # uv comes with uvx, and pipx looks for nothing else.
        names = ("uv", "uvx") if package == "uv" else (tool,)
        links = "".join(f' && ln -sf "{home}/bin/{name}" "$HOME/.local/bin/{name}"' for name in names)
        return (f'python3 -m venv "{home}" && "{home}/bin/pip" install -q --no-cache-dir {package}'
                f' && mkdir -p "$HOME/.local/bin"{links}')
    if package := _NPM.get(tool):
        return f"npm install -g --no-fund --no-audit {package}"
    if package := _APT.get(tool):
        return ("sudo apt-get -qq update"
                f" && sudo DEBIAN_FRONTEND=noninteractive apt-get -qq install -y {package}")
    return None
