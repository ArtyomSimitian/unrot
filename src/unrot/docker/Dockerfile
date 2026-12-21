# unrot-base: the "brand-new user" machine. See docs/design.md section 5.
# Everything below is pinned so a study run months later gets the same
# machine: base image digest, uv release checksum, exact Python version.
# apt packages are not pinned; they come from the 24.04 archive at build time.
ARG BASE=ubuntu:24.04@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09
FROM ${BASE}

# ARG, not ENV: only apt during the build should be non-interactive. A
# README's own `apt-get install` sees what a new user's terminal would.
ARG DEBIAN_FRONTEND=noninteractive
ENV LANG=C.UTF-8

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git openssh-client build-essential sudo iproute2 \
 && rm -rf /var/lib/apt/lists/*

# A normal user with passwordless sudo, like a developer's laptop.
# ubuntu:24.04 already ships user "ubuntu" (uid 1000). sudo's PATH gets the
# Python below too, so `sudo pip ...` and the tools it installs work; it
# leaves out /opt/unrot/bin, so `sudo git clone` runs the real git.
RUN printf '%s\n' \
      'Defaults secure_path="/opt/python/current/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"' \
      'ubuntu ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/ubuntu \
 && chmod 0440 /etc/sudoers.d/ubuntu \
 && visudo -cf /etc/sudoers.d/ubuntu

# Python without the PEP 668 lock, owned by the user so a plain
# `pip install foo` works, as with pyenv or the python.org installer.
# `python` and `pip` point at it; Ubuntu's own python3 is not installed.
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

# Console scripts from `pip install` (e.g. `ruff`) land in
# /opt/python/current/bin; those from `pip install --user` and user-level
# installers (pipx, rustup-style scripts) in ~/.local/bin. Both are on PATH,
# ~/.local/bin first, as Ubuntu's ~/.profile puts it for a login shell.
ENV PATH=/home/ubuntu/.local/bin:/opt/python/current/bin:$PATH

USER ubuntu
WORKDIR /home/ubuntu
