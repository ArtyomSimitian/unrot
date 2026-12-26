#!/bin/bash
# Makes a fresh Ubuntu 24.04 machine ready for the study (docs/design.md,
# section 7). Google Cloud runs it as root at every boot, as the machine's
# startup script; README.md has the commands. It does not start the study.
#
# setup.sh [COMMIT]: the commit of unrot to use, by default the one in the
# machine's metadata (unrot-commit). There are no keys or tokens in here, and
# none are needed.
set -euo pipefail

REPO=https://github.com/ArtyomSimitian/unrot
STATE=/var/lib/unrot-study
LIB=/usr/local/lib/unrot-study

DOCKER_KEY=9DC858229FC7DD38854AE2D88D81803C0EBFCD88
DOCKER_VERSION=5:29.10.1-1~ubuntu.24.04~noble
CONTAINERD_VERSION=2.4.2-4~ubuntu.24.04~noble
BUILDX_VERSION=0.39.1-1~ubuntu.24.04~noble
# gVisor's apt index only lists its newest version, but the packages stay, so
# this one is fetched by itself. The checksum stands in for the index's key.
GVISOR_VERSION=20261223.0
GVISOR_SHA256=8c033245068990b13657cf47ce153b86c303a4a3a0b32c258d9233c909e40c40
UV_VERSION=0.11.32
UV_SHA256=aab924fd522efd06f1c5f3b93a243864fc453132c94b2dc49f1371b528a4b967

mkdir -p "$STATE"
status() { echo "$*" | tee "$STATE/setup-status"; }
trap 'status "FAILED at line $LINENO of setup.sh: $BASH_COMMAND"' ERR
fetch() { curl -fsSL --retry 5 --retry-all-errors "$@"; }

commit=${1-}
if [ -z "$commit" ]; then
    commit=$(fetch -H "Metadata-Flavor: Google" \
        http://169.254.169.254/computeMetadata/v1/instance/attributes/unrot-commit)
fi
[[ $commit =~ ^[0-9a-f]{40}$ ]]  # a full commit, not a branch that moves

# Already done for this commit and script: a later boot. The services start
# by themselves, and nothing here may disturb a study that goes on.
done="$commit $(sha256sum <"$0")"
if [ "$(cat "$STATE/setup-done" 2>/dev/null)" = "$done" ]; then
    status "ready: $commit"
    exit 0
fi
if systemctl -q is-active unrot-study.service unrot-study-pilot.service unrot-fresh.service; then
    echo "setup.sh: a study is running, stop it first" >&2
    exit 1
fi
status "running: $commit"
rm -f "$STATE/setup-done"

# The same machine from the first README to the last.
systemctl disable --now apt-daily.timer apt-daily-upgrade.timer unattended-upgrades.service || true

export DEBIAN_FRONTEND=noninteractive
apt_get() { apt-get -o DPkg::Lock::Timeout=600 -o Acquire::Retries=5 -y "$@"; }
apt_get update
apt_get install ca-certificates curl git gnupg iptables iproute2 python3

tmp=$(mktemp -d)
fetch -o "$tmp/docker.asc" https://download.docker.com/linux/ubuntu/gpg
keys=$(gpg --homedir "$tmp" --with-colons --show-keys "$tmp/docker.asc")
grep -q "^fpr:*$DOCKER_KEY:" <<<"$keys"
install -D -m 0644 "$tmp/docker.asc" /etc/apt/keyrings/docker.asc
echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable" \
    >/etc/apt/sources.list.d/docker.list
apt_get update
apt_get install --allow-downgrades "docker-ce=$DOCKER_VERSION" "docker-ce-cli=$DOCKER_VERSION" \
    "containerd.io=$CONTAINERD_VERSION" "docker-buildx-plugin=$BUILDX_VERSION"

fetch -o "$tmp/runsc.deb" \
    "https://storage.googleapis.com/gvisor/releases/pool/$GVISOR_VERSION/binary-amd64/runsc.deb"
echo "$GVISOR_SHA256  $tmp/runsc.deb" | sha256sum -c -
dpkg -i "$tmp/runsc.deb"

fetch -o "$tmp/uv.tar.gz" \
    "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-x86_64-unknown-linux-gnu.tar.gz"
echo "$UV_SHA256  $tmp/uv.tar.gz" | sha256sum -c -
tar -xzf "$tmp/uv.tar.gz" -C /usr/local/bin --strip-components=1
rm -rf "$tmp"

# The upload cap needs a kernel module that small cloud kernels may leave out.
modprobe sch_tbf || apt_get install "linux-modules-extra-$(uname -r)"

# The study's own user. Being in the docker group, it could become root; it
# is there against mistakes, as READMEs only run in containers.
id unrot >/dev/null 2>&1 || useradd --system --home-dir "$STATE" --shell /usr/sbin/nologin unrot
usermod -aG docker unrot
chown unrot:unrot "$STATE"
as_unrot() { runuser -u unrot -- env HOME="$STATE" UV_PYTHON_DOWNLOADS=never "$@"; }

src=$STATE/unrot
[ -d "$src/.git" ] || as_unrot git clone -q "$REPO" "$src"
as_unrot git -C "$src" fetch -q origin "$commit"
as_unrot git -C "$src" checkout -q --detach "$commit"

machine=$src/study/machine
install -D -m 0644 "$machine/daemon.json" /etc/docker/daemon.json
install -D -m 0755 -t "$LIB" "$machine/network.sh" "$machine/check.sh"
install -m 0644 -t /etc/systemd/system "$machine"/unrot-*.service
systemctl daemon-reload
systemctl restart docker.service
systemctl enable unrot-network.service
systemctl restart unrot-network.service

cd "$src"
as_unrot uv sync --locked
image=$(as_unrot uv run --locked python -c 'from unrot.image import ensure_image; print(ensure_image())')
as_unrot uv run --locked python -c 'import sys; sys.path.insert(0, "study"); import batch; batch.ensure_tools_image()'
printf 'UNROT_IMAGE=%s\nUV_PYTHON_DOWNLOADS=never\n' "$image" >"$STATE/env"

"$LIB/check.sh" "$image"
echo "$done" >"$STATE/setup-done"
status "ready: $commit"
