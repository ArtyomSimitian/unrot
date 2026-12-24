# unrot-base plus the tools READMEs most often take for granted (docs/design.md,
# section 7). A README that stops for want of one of them is run again in here,
# to see whether the rest of it works. x86_64 only, like the study's machine.
# Versions are pinned, except for what comes from Ubuntu's archive.
ARG BASE
FROM ${BASE}

USER root
ARG DEBIAN_FRONTEND=noninteractive
RUN apt-get update \
 && apt-get install -y --no-install-recommends cmake ffmpeg jq ninja-build \
 && rm -rf /var/lib/apt/lists/*

# Ubuntu's own gh is from 2024 and lacks commands that READMEs use (`gh skill`).
ARG GH_VERSION=2.105.0
ARG GH_SHA256=79e7ab5db738c48777b696e374f8b428f0647debfb424f44d2f426370407fe2f
RUN curl -fsSL -o /tmp/gh.tar.gz \
      "https://github.com/cli/cli/releases/download/v${GH_VERSION}/gh_${GH_VERSION}_linux_amd64.tar.gz" \
 && echo "$GH_SHA256  /tmp/gh.tar.gz" | sha256sum -c - \
 && tar -xzf /tmp/gh.tar.gz -C /usr/local --strip-components=1 --no-same-owner --wildcards '*/bin/gh' \
 && rm /tmp/gh.tar.gz

# conda, as after its installer and `conda init`: BASH_ENV gives every bash
# the `conda` function, without which `conda activate` fails. It answers Y, as
# nobody is there to (apt does the same, section 5).
ARG MINIFORGE_VERSION=26.5.3-0
ARG MINIFORGE_SHA256=14db468222ad564658656f769506056209b6dc375f5e7dfd31eb5ebbf08fa529
RUN curl -fsSL -o /tmp/conda.sh \
      "https://github.com/conda-forge/miniforge/releases/download/${MINIFORGE_VERSION}/Miniforge3-${MINIFORGE_VERSION}-Linux-x86_64.sh" \
 && echo "$MINIFORGE_SHA256  /tmp/conda.sh" | sha256sum -c - \
 && bash /tmp/conda.sh -b -p /opt/conda \
 && rm /tmp/conda.sh \
 && printf 'always_yes: true\nauto_activate: false\n' >> /opt/conda/.condarc \
 && ln -s /opt/conda/bin/mamba /usr/local/bin/mamba \
 && chown -R ubuntu:ubuntu /opt/conda
ENV BASH_ENV=/opt/conda/etc/profile.d/conda.sh

USER ubuntu
ARG UV_VERSION=0.14.0
RUN pip install --no-cache-dir --target /tmp/uv "uv==${UV_VERSION}" \
 && mkdir -p ~/.local/bin && mv /tmp/uv/bin/uv /tmp/uv/bin/uvx ~/.local/bin/ && rm -rf /tmp/uv \
 && for tool in pipx==1.22.0 poetry==2.5.3 pdm==2.30.0 hatch==1.18.2 pipenv==2026.14.5 tox==4.71.1 \
      nox==2026.10.20 pre-commit==4.7.0 virtualenv==21.19.0 rust-just==1.60.0; do \
      uv tool install --no-cache --python /opt/python/current/bin/python3 "$tool" || exit 1; done \
 && npm install -g --no-fund --no-audit pnpm@12.30.1 yarn@1.22.22 bun@1.5.0 deno@2.9.10 \
 && npm cache clean --force

# study/batch.py names the tools it counts on.
ARG TOOLS
RUN bash -c 'for tool in $TOOLS; do command -v "$tool" \
      && { "$tool" --version || "$tool" -version; } >/dev/null 2>&1 || exit 1; done'
