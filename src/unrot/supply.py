"""Tools that unrot installs itself, when a README runs one without saying how
to get it: that is only a note (a failure with --strict), and the rest can be tried."""

import re

# Each Python tool gets a virtual environment of its own, so nothing it needs
# ends up among the README's packages.
_PIP = {"uv": "uv", "uvx": "uv", "pipx": "pipx", "poetry": "poetry", "pdm": "pdm", "hatch": "hatch",
        "pipenv": "pipenv", "tox": "tox", "nox": "nox", "pre-commit": "pre-commit",
        "virtualenv": "virtualenv", "just": "rust-just", "cmake": "cmake", "ninja": "ninja",
        "ctest": "cmake", "cpack": "cmake", "task": "go-task-bin"}
_NPM = {"pnpm": "pnpm", "yarn": "yarn", "bun": "bun", "bunx": "bun",
        "corepack": "corepack"}  # a part of Node.js up to 24
_APT = {"jq": "jq", "ffmpeg": "ffmpeg", "git-lfs": "git-lfs"}

# Miniforge, not where its installer puts it: a README may run that itself.
# Its packages come from conda-forge, not from
# Anaconda's own channel (`defaults`), whose terms a company has to look at first: that
# one is only used if the README names it. conda answers Y, as nobody is there to (apt does
# the same). mamba has to be told where a certificate of the image's own is.
_MINIFORGE = """case $(uname -m) in
  x86_64) sum=40056e9f80834988db372dd68fe3c62d1dde98ea1d83d47c68e3850e64d188d7 ;;
  aarch64) sum=52ee785a0d93d7ad9d917bb02acba83e4ffa86d5ea8d39e1fca34a0f88493648 ;;
  *) exit 1 ;;
esac
to=$HOME/.unrot/miniforge3
mkdir -p "$HOME/.unrot"
new=$(mktemp -d) && trap 'rm -rf "$new"' EXIT &&
curl -fsSL -o "$new/conda.sh" "https://github.com/conda-forge/miniforge/releases/download/\
26.11.0-0/Miniforge3-26.11.0-0-Linux-$(uname -m).sh" &&
echo "$sum  $new/conda.sh" | sha256sum -c - >/dev/null &&
bash "$new/conda.sh" -b -p "$to" >/dev/null &&
printf 'always_yes: true\nauto_activate: false\n' >>"$to/.condarc" &&
{ [ -z "$SSL_CERT_FILE" ] || printf 'ssl_verify: "%s"\n' "$SSL_CERT_FILE" >>"$to/.condarc"; } &&
sudo ln -sf "$to/bin/conda" "$to/bin/mamba" /usr/local/bin/"""
_MICROMAMBA = """case $(uname -m) in
  x86_64) arch=64 sum=73ffc9f5294c552c6abf3c647a014e3076a19e6dccd01286302e923a1cba9d1d ;;
  aarch64) arch=aarch64 sum=5f052d6b83c48b49cadd4a1819600835e8d9d33052879a9b68c9880de90e4b07 ;;
  *) exit 1 ;;
esac
to=$HOME/micromamba
mkdir -p "$to" "$HOME/.local/bin" &&
curl -fsSL -o "$to/new" "https://github.com/mamba-org/micromamba-releases/releases/download/\
2.10.0-1/micromamba-linux-$arch" &&
echo "$sum  $to/new" | sha256sum -c - >/dev/null &&
chmod +x "$to/new" && mv "$to/new" "$HOME/.local/bin/micromamba" &&
printf 'channels:\n  - conda-forge\nalways_yes: true\n' >"$to/.condarc" &&
{ [ -z "$SSL_CERT_FILE" ] || printf 'ssl_verify: "%s"\n' "$SSL_CERT_FILE" >>"$to/.condarc"; }"""
# What a new terminal has after `conda init bash`: the functions, without which `conda
# activate` fails. But not conda's own environment, whose Python would hide the image's;
# its programs (conda-lock, and what `source activate` reads) come last on the PATH.
# mamba's functions and micromamba's have the same names, so each says which it is.
_CONDA_SHELL = """\
export MAMBA_ROOT_PREFIX="$HOME/.unrot/miniforge3"
. "$MAMBA_ROOT_PREFIX/etc/profile.d/conda.sh"
. "$MAMBA_ROOT_PREFIX/etc/profile.d/mamba.sh"
mamba() {
  local -x MAMBA_ROOT_PREFIX="$HOME/.unrot/miniforge3"
  __mamba_exe() ( "$HOME/.unrot/miniforge3/bin/mamba" "$@" )
  __mamba_wrap "$@"
}
case ":$PATH:" in *":$HOME/.unrot/miniforge3/bin:"*) ;; *) PATH="$PATH:$HOME/.unrot/miniforge3/bin" ;; esac"""
_MICROMAMBA_SHELL = """\
export MAMBA_ROOT_PREFIX="$HOME/micromamba"
eval "$(command micromamba shell hook --shell bash)"
micromamba() {
  local -x MAMBA_ROOT_PREFIX="$HOME/micromamba"
  __mamba_exe() ( command micromamba "$@" )
  __mamba_wrap "$@"
}"""
# In conda's own environment, which a reader's terminal is in at first, pip and conda install
# into the same Python. This one has the image's version, and finds what pip installed there.
# It has no name, or a README's `conda activate my-env` might find it.
_ENVIRONMENT = r"""
if [[ -z ${CONDA_PREFIX-} ]]; then
  \builtin unset CONDA_PREFIX
  __unrot_py=$(\builtin command python -c 'import sys, sysconfig
print("%d.%d" % sys.version_info[:2], sysconfig.get_path("purelib"))') &&
  { [[ -d $HOME/.unrot/env ]] ||
    \builtin command timeout -k 5 240 \
      conda create -q -p "$HOME/.unrot/env" "python=${__unrot_py%% *}" pip; } &&
  \builtin printf 'import site; site.addsitedir("%s")\n' "${__unrot_py#* }" \
    >"$HOME/.unrot/env/lib/python${__unrot_py%% *}/site-packages/unrot.pth" &&
  conda activate "$HOME/.unrot/env"
  \builtin unset __unrot_py
fi >/dev/null 2>&1"""


# As the Dockerfile sets up its own: what `python`, `pip` and the packages'
# commands are goes by these links.
_PYTHON = """set -e
tools=$(mktemp -d)
trap 'rm -rf "$tools"' EXIT
python3 -m venv "$tools/venv"
"$tools/venv/bin/pip" install -q --no-cache-dir uv
export UV_PYTHON_INSTALL_DIR=/opt/python UV_PYTHON_INSTALL_BIN=0 UV_CACHE_DIR="$tools/cache"
"$tools/venv/bin/uv" python install -q 3.%s
py=$(readlink -f "$("$tools/venv/bin/uv" python find --managed-python --no-project 3.%s)")
bin=$(dirname "$py")
rm -rf "$bin"/../lib/python3*/EXTERNALLY-MANAGED
"$py" -m ensurepip --upgrade >/dev/null
"$py" --version | grep -q "^Python 3[.]%s[.]"
for n in python python3 python3.%s; do sudo ln -sfn "$py" /usr/local/bin/$n; done
for n in pip pip3; do sudo ln -sfn "$bin/pip3" /usr/local/bin/$n; done
ln -sfn "$(dirname "$bin")" /opt/python/current
"""

# One more, for a README that calls it by its name (`python3.11 -m venv x`): what `python` is stays.
# Its pip installs for the user, as Ubuntu's does, so that programs come where the shell looks.
_BESIDE = f"""{_PYTHON[:_PYTHON.index("for n in python ")]}\
printf '[install]\\nuser = true\\n' >"$bin/../pip.conf"
sudo ln -sfn "$py" /usr/local/bin/python3.%s
"""

# Another release of Node.js in place of the one on the PATH, as with nvm: what the README installed with
# `npm install -g` comes along. The first one is kept, for `_NODE_BACK`.
_NODE = """set -e
case $(uname -m) in x86_64) arch=x64 ;; aarch64) arch=arm64 ;; *) exit 1 ;; esac
new=$(mktemp -d)
trap 'rm -rf "$new"' EXIT
cd "$new"
from=https://nodejs.org/dist/latest-v%d.x
curl -fsSL -o sums "$from/SHASUMS256.txt"
file=$(grep -Eo "node-v%d[.][0-9.]+-linux-$arch[.]tar[.]xz" sums | head -n 1)
curl -fsSL -o "$file" "$from/$file"
grep -F "  $file" sums | sha256sum -c - >/dev/null
mkdir node
tar -xJf "$file" -C node --strip-components=1
node/bin/node --version | grep -q "^v%d[.]"
for of in /opt/node/lib/node_modules/*; do
  [ -e "node/lib/node_modules/${of##*/}" ] || cp -a "$of" node/lib/node_modules/
done
for of in /opt/node/bin/*; do
  [ -e "node/bin/${of##*/}" ] || cp -a "$of" node/bin/
done
if [ -d /opt/node-first ]; then sudo rm -rf /opt/node; else sudo mv /opt/node /opt/node-first; fi
sudo mv node /opt/node
"""
_NODE_BACK = "[ ! -d /opt/node-first ] || { sudo rm -rf /opt/node && sudo mv /opt/node-first /opt/node; }"


def node_command(major: int | None) -> str:
    """The sh script that makes the newest release of a major version the container's Node.js, or the
    image's own again."""
    return _NODE_BACK if major is None else _NODE % ((major,) * 3)


def python_command(minor: int) -> str:
    """The sh script that makes Python 3.`minor` the container's Python."""
    return _PYTHON % ((minor,) * 4)


def shell_command(tool: str) -> str | None:
    """What a terminal that was opened after the install runs first, if the
    tool is more than a program: bash for the README's shell."""
    return _CONDA_SHELL if tool in ("conda", "mamba") else _MICROMAMBA_SHELL if tool == "micromamba" else None


def environment_command() -> str:
    """The bash that activates a conda environment, for `conda install x`, if none is active."""
    return _ENVIRONMENT


# The `packageManager` of the project around the shell. That is for corepack, which Node.js doesn't come with
# any more, and both yarn and pnpm refuse to be another version than the one it names.
MANAGER = r"""d=$PWD; while [ -n "$d" ]; do
  grep -shoE '"packageManager"[[:space:]]*:[[:space:]]*"(yarn|pnpm|bun)@[0-9][^"+]*' "$d/package.json" &&
  break; d=${d%/*}; done"""
_MANAGER = re.compile(r'"(yarn|pnpm|bun)@(\d{1,9})(\.\d{1,9}\.\d{1,9}(?:-[\w.-]{1,80})?)\s*$')


def install_command(tool: str, manager: str = "") -> str | None:
    """The sh script that puts a tool on the PATH, or None if unrot has no
    way to install it. In the version that the project names, going by what MANAGER printed."""
    if package := _PIP.get(tool):
        home = f"$HOME/.local/share/unrot-tools/{package}"
        # uv comes with uvx, and pipx looks for nothing else.
        names = ("uv", "uvx") if package == "uv" else (tool,)
        # Behind ~/.local/bin on the PATH, where the README may install its
        # own (`uv tool install tox`), and where sudo looks too.
        links = "".join(f' && sudo ln -sf "{home}/bin/{name}" "/usr/local/bin/{name}"' for name in names)
        return f'python3 -m venv "{home}" && "{home}/bin/pip" install -q --no-cache-dir {package}{links}'
    if package := _NPM.get(tool):
        install = "npm install -g --no-fund --no-audit"
        if (named := _MANAGER.search(manager)) and named[1] == package:
            # Since its second version, yarn isn't on npm by that name.
            name = "@yarnpkg/cli-dist" if package == "yarn" and int(named[2]) > 1 else package
            return f"{install} {name}@{named[2]}{named[3]} || {install} {package}"
        return f"{install} {package}"
    if package := _APT.get(tool):
        return ("sudo apt-get -qq update"
                f" && sudo DEBIAN_FRONTEND=noninteractive apt-get -qq install -y {package}")
    if tool in ("conda", "mamba"):
        return _MINIFORGE
    if version := re.fullmatch(r"python3\.(\d{1,2})", tool):
        return _BESIDE % ((version[1],) * 4)
    return _MICROMAMBA if tool == "micromamba" else None
