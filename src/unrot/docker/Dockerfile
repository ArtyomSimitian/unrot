# unrot-base: the "brand-new user" machine. See docs/design.md section 5.
# Everything below is pinned so a study run months later gets the same
# machine: base image digest, exact Python, Node, Go and Rust versions, and
# a SHA-256 for every download.
# apt packages are not pinned; they come from the 24.04 archive at build time.
ARG BASE=ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
FROM ${BASE}

# ARG, not ENV: only apt during the build should be non-interactive. A
# README's own `apt-get install` sees what a new user's terminal would.
ARG DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8

# The second group is what an ordinary Ubuntu 24.04 install comes with (its
# ubuntu-minimal, ubuntu-standard and ubuntu-server packages) and the bare
# Docker image leaves out: a README may take these commands for granted. The
# third is libraries that any Ubuntu desktop has and Python packages load
# without shipping them, OpenCV and Qt above all.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git openssh-client build-essential sudo iproute2 \
      unzip xz-utils \
      software-properties-common wget gnupg lsb-release file rsync less nano \
      vim-tiny procps psmisc lsof time bc zip iputils-ping netcat-openbsd \
      libgl1 libegl1 libglib2.0-0t64 libsm6 libxext6 libxrender1 libxkbcommon0 \
      libfontconfig1 libdbus-1-3 libasound2t64 \
 && rm -rf /var/lib/apt/lists/*

# A normal user with passwordless sudo, like a developer's laptop.
# ubuntu:24.04 already ships user "ubuntu" (uid 1000). sudo's PATH gets the
# Python, Node and Go below too, so `sudo pip ...`, `sudo npm install -g`
# and the tools they install work. It leaves out /opt/unrot/bin, so `sudo
# git clone` runs the real git, and the user's own ~/.local, ~/.cargo and
# ~/go, as on a real machine.
RUN printf '%s\n' \
      'Defaults secure_path="/opt/python/current/bin:/opt/node/bin:/usr/local/go/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"' \
      'ubuntu ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/ubuntu \
 && chmod 0440 /etc/sudoers.d/ubuntu \
 && visudo -cf /etc/sudoers.d/ubuntu

# Python without the PEP 668 lock, owned by the user so a plain
# `pip install foo` works, as with pyenv or the python.org installer.
# `python`, `python3` and `pip` are this one: it comes before Ubuntu's own
# /usr/bin/python3, which add-apt-repository needs.
# uv is only used to fetch a standalone CPython build, then removed with
# its cache, so nothing of it is left for a README to rely on.
ARG UV_VERSION=0.11.32
ARG UV_SHA256_X86_64=aab924fd522efd06f1c5f3b93a243864fc453132c94b2dc49f1371b528a4b967
ARG UV_SHA256_AARCH64=4d4fa08d95b06642e5800df6a22bd71455f23f988269e18da2847971d8c0bf31
ARG PYTHON_VERSION=3.12.13
RUN arch=$(uname -m) \
 && case $arch in \
      x86_64) sum=$UV_SHA256_X86_64 ;; \
      aarch64) sum=$UV_SHA256_AARCH64 ;; \
      *) echo "unrot-base: unsupported architecture $arch (x86_64 and aarch64 only)" >&2; exit 1 ;; \
    esac \
 && curl -fsSL -o /tmp/uv.tar.gz \
      "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-${arch}-unknown-linux-gnu.tar.gz" \
 && echo "$sum  /tmp/uv.tar.gz" | sha256sum -c - \
 && tar -xzf /tmp/uv.tar.gz -C /usr/local/bin --strip-components=1 \
 && export UV_PYTHON_INSTALL_DIR=/opt/python UV_PYTHON_INSTALL_BIN=0 UV_CACHE_DIR=/tmp/uv-cache \
 && uv python install "$PYTHON_VERSION" \
 && PY=$(uv python find "$PYTHON_VERSION") \
 && rm -f "$(dirname "$PY")"/../lib/python3*/EXTERNALLY-MANAGED \
 && for n in python python3; do ln -s "$PY" /usr/local/bin/$n; done \
 && "$PY" -m ensurepip --upgrade >/dev/null \
 && for n in pip pip3; do ln -s "$(dirname "$PY")/pip3" /usr/local/bin/$n; done \
 && ln -s "$(dirname "$(dirname "$PY")")" /opt/python/current \
 && chown -R ubuntu:ubuntu /opt/python \
 && rm -rf /usr/local/bin/uv /usr/local/bin/uvx /tmp/uv.tar.gz /tmp/uv-cache /root/.local /root/.cache

# Node: the official LTS tarball, owned by the user (as with nvm), so a
# plain `npm install -g foo` works without sudo. npm, npx and corepack come
# with it, as shipped.
ARG NODE_VERSION=26.15.1
ARG NODE_SHA256_X86_64=382e7f8a496c242fcfa2063d23d7904cb5b0629a6cb059e26548f047511e41ae
ARG NODE_SHA256_AARCH64=47740c479c839dec174bfffccda8207540211c4d33031759fa168472f2fa6420
RUN case $(uname -m) in \
      x86_64) arch=x64 sum=$NODE_SHA256_X86_64 ;; \
      aarch64) arch=arm64 sum=$NODE_SHA256_AARCH64 ;; \
      *) echo "unrot-base: unsupported architecture $(uname -m) (x86_64 and aarch64 only)" >&2; exit 1 ;; \
    esac \
 && curl -fsSL -o /tmp/node.tar.xz \
      "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-${arch}.tar.xz" \
 && echo "$sum  /tmp/node.tar.xz" | sha256sum -c - \
 && mkdir /opt/node && tar -xJf /tmp/node.tar.xz -C /opt/node --strip-components=1 \
 && chown -R ubuntu:ubuntu /opt/node \
 && rm /tmp/node.tar.xz

# Go: the official release in /usr/local/go, as go.dev/doc/install says.
# Fetched from the Go module proxy (the zip `go` itself downloads for
# GOTOOLCHAIN switches: same files as the go.dev tarball, under a
# golang.org/toolchain@... prefix), because proxy.golang.org is reachable
# where dl.google.com may not be.
ARG GO_VERSION=1.27.5
ARG GO_SHA256_X86_64=4759eb3a2fe575e774414e1d470f4ba6306dabcd41721064d788ef09836a1476
ARG GO_SHA256_AARCH64=925e6c32e83fc4081e5728484cfb43feefb530e39d38ee355a9753dba7d0993e
RUN case $(uname -m) in \
      x86_64) arch=amd64 sum=$GO_SHA256_X86_64 ;; \
      aarch64) arch=arm64 sum=$GO_SHA256_AARCH64 ;; \
      *) echo "unrot-base: unsupported architecture $(uname -m) (x86_64 and aarch64 only)" >&2; exit 1 ;; \
    esac \
 && name="v0.0.1-go${GO_VERSION}.linux-${arch}" \
 && curl -fsSL -o /tmp/go.zip "https://proxy.golang.org/golang.org/toolchain/@v/${name}.zip" \
 && echo "$sum  /tmp/go.zip" | sha256sum -c - \
 && unzip -q /tmp/go.zip -d /tmp/go \
 && mv "/tmp/go/golang.org/toolchain@${name}" /usr/local/go \
 && rm -rf /tmp/go /tmp/go.zip \
 && /usr/local/go/bin/go version

# Console scripts from `pip install` (e.g. `ruff`) land in
# /opt/python/current/bin; those from `pip install --user` and user-level
# installers (pipx, rustup-style scripts) in ~/.local/bin. Both are on PATH,
# ~/.local/bin first, as Ubuntu's ~/.profile puts it for a login shell.
# Go's `go install` puts binaries in ~/go/bin, and rustup's cargo in
# ~/.cargo/bin; both are on PATH as their installers tell a user to set it.
ENV PATH=/home/ubuntu/.local/bin:/home/ubuntu/.cargo/bin:/home/ubuntu/go/bin:/opt/python/current/bin:/opt/node/bin:/usr/local/go/bin:$PATH

USER ubuntu
WORKDIR /home/ubuntu

# Rust: rustup in the user's home, as `curl https://sh.rustup.rs | sh` puts
# it, with a pinned stable toolchain (minimal profile: rustc, cargo,
# rust-std). rustup checks the toolchain's own checksums.
ARG RUSTUP_VERSION=1.29.4
ARG RUSTUP_SHA256_X86_64=dd881cd289f588cae10e098b675fe77e2dc66cba7246a2ef2381f33a0f363c13
ARG RUSTUP_SHA256_AARCH64=62688ed6e38d7331725d3d7d6029811188350be85d74f07f6edf22929a8a9125
ARG RUST_VERSION=1.100.1
RUN arch=$(uname -m) \
 && case $arch in \
      x86_64) sum=$RUSTUP_SHA256_X86_64 ;; \
      aarch64) sum=$RUSTUP_SHA256_AARCH64 ;; \
      *) echo "unrot-base: unsupported architecture $(uname -m) (x86_64 and aarch64 only)" >&2; exit 1 ;; \
    esac \
 && curl -fsSL -o /tmp/rustup-init \
      "https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/${arch}-unknown-linux-gnu/rustup-init" \
 && echo "$sum  /tmp/rustup-init" | sha256sum -c - \
 && chmod +x /tmp/rustup-init \
 && /tmp/rustup-init -y -q --no-modify-path --profile minimal --default-toolchain "$RUST_VERSION" \
 && rm /tmp/rustup-init \
 && rm -rf ~/.rustup/downloads ~/.rustup/tmp \
 && cargo --version
