#!/bin/bash
# check.sh IMAGE [UNIT]
# Is the machine safe to run READMEs on? The study's services run this first,
# and don't start if it fails. Every "can't reach" has a counterpart that
# must be reachable, so that a broken test can't look like a working block.
# UNIT is a service that must not be running at the same time.
set -uo pipefail

image=$1
other=${2-}
failed=0
listener=
neighbour=

say() { echo "check: $*"; }
bad() { say "FAILED: $*"; failed=1; }

# shellcheck disable=SC2329  # called by the trap
cleanup() {
    [ -z "$listener" ] || kill "$listener" 2>/dev/null
    [ -z "$neighbour" ] || docker rm -f "$neighbour" >/dev/null 2>&1
}
trap cleanup EXIT

inside() {  # COMMAND...: in a container like a README's
    timeout 900 docker run --rm --runtime runsc --memory 7g --pids-limit 4096 \
        --entrypoint "" "$image" "$@"
}

# curl's exit code: 0 if anything answered, 7 if refused, 28 if it timed out.
blocked() {  # WHAT URL
    inside curl -s -o /dev/null --noproxy '*' --max-time 10 "$2"
    case $? in
        7 | 28) say "ok: a container can't reach $1" ;;
        0) bad "a container can reach $1 ($2)" ;;
        *) bad "can't tell whether a container reaches $1 ($2)" ;;
    esac
}
answers() {  # URL: from this machine, with some time to start
    curl -s -o /dev/null --noproxy '*' --max-time 5 --retry 10 --retry-delay 1 --retry-all-errors "$1"
}

if [ -n "$other" ]; then
    case $(systemctl show -p ActiveState --value "$other") in
        active | activating | deactivating) say "FAILED: $other is running"; exit 1 ;;
    esac
fi

if [[ $(inside uname -r) = *gvisor ]]; then say "ok: containers run on gVisor"; else
    bad "containers don't run on gVisor"
fi

metadata=http://169.254.169.254/
if answers "$metadata"; then blocked "the metadata server" "$metadata"; else
    bad "this machine itself can't reach the metadata server"
fi

gateway=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}')
empty=$(mktemp -d)
python3 -m http.server --bind "$gateway" --directory "$empty" 8099 >/dev/null 2>&1 &
listener=$!
if answers "http://$gateway:8099/"; then blocked "this machine" "http://$gateway:8099/"; else
    bad "the test server on this machine didn't start"
fi

neighbour=$(docker run -d --rm --runtime runsc --entrypoint "" "$image" \
    python3 -m http.server --directory /opt 8099)
address=$(docker inspect -f '{{.NetworkSettings.Networks.bridge.IPAddress}}' "$neighbour")
if [ -n "$address" ] && answers "http://$address:8099/"; then
    blocked "another container" "http://$address:8099/"
else
    bad "the test server in a container didn't start"
fi

for url in https://pypi.org/simple/pip/ https://github.com/; do
    if inside curl -fsS -o /dev/null --max-time 30 --retry 3 "$url"; then say "ok: a container reaches $url"; else
        bad "a container can't reach $url"
    fi
done

if [ "$(inside sudo -n id -u)" = 0 ]; then say "ok: sudo works"; else bad "sudo doesn't work"; fi

# More than the limit in daemon.json. "No space" has to come before the end.
written=$(inside bash -c 'dd if=/dev/zero of=~/fill bs=1M count=37888 2>&1; stat -c "%s bytes" ~/fill')
bytes=$(sed -n 's/ bytes$//p' <<<"$written" | tail -1)
if grep -q "No space left on device" <<<"$written" && [ "${bytes:-0}" -ge $((32 << 30)) ]; then
    say "ok: a container's disk is full at $((bytes >> 20)) MB"
else
    bad "the 35 GB disk limit doesn't hold: ${written##*$'\n'}"
fi

rmdir "$empty"
[ $failed = 0 ] && say "all good"
exit $failed
