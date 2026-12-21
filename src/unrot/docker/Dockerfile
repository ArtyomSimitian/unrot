# unrot-base: the "brand-new user" machine. See docs/design.md section 5.
FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    LANG=C.UTF-8

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git openssh-client build-essential sudo \
 && rm -rf /var/lib/apt/lists/*

# A normal user with passwordless sudo, like a developer's laptop.
# ubuntu:24.04 already ships user "ubuntu" (uid 1000).
RUN echo 'ubuntu ALL=(ALL) NOPASSWD:ALL' > /etc/sudoers.d/ubuntu \
 && chmod 0440 /etc/sudoers.d/ubuntu

# Python without the PEP 668 lock, owned by the user so a plain
# `pip install foo` works, as with pyenv or the python.org installer.
# `python` and `pip` point at it; Ubuntu's own python3 is not installed.
# uv is only used to fetch a standalone CPython build, then removed.
ARG UV_VERSION=0.11.32
ENV UV_PYTHON_INSTALL_DIR=/opt/python
RUN curl -fsSL "https://github.com/astral-sh/uv/releases/download/${UV_VERSION}/uv-$(uname -m)-unknown-linux-gnu.tar.gz" \
      | tar -xz -C /usr/local/bin --strip-components=1 \
 && uv python install 3.12 \
 && PY=$(uv python find 3.12) \
 && rm -f "$(dirname "$PY")"/../lib/python3.12/EXTERNALLY-MANAGED \
 && for n in python python3; do ln -s "$PY" /usr/local/bin/$n; done \
 && "$PY" -m ensurepip --upgrade >/dev/null \
 && for n in pip pip3; do ln -s "$(dirname "$PY")/pip3" /usr/local/bin/$n; done \
 && ln -s "$(dirname "$(dirname "$PY")")" /opt/python/current \
 && chown -R ubuntu:ubuntu /opt/python \
 && rm /usr/local/bin/uv /usr/local/bin/uvx

# Console scripts from `pip install` (e.g. `ruff`) land in the first one, and
# from `pip install --user` or user-level installers in ~/.local/bin, so both
# are on PATH, as Ubuntu's ~/.profile would do for a login shell.
ENV PATH=/home/ubuntu/.local/bin:/opt/python/current/bin:$PATH

USER ubuntu
WORKDIR /home/ubuntu
