#!/bin/bash
# Try unrot on READMEs that the study never looked at, on the study's machine
# but apart from the study: its own copy of unrot, its own results, its own
# service. Run as root:
#
#   fresh.sh start COMMIT UNTIL [SERVICE...]
#
# starts the service unrot-fresh and comes back at once. It waits until none of
# the SERVICEs and neither of the study's runs any more, tries COUNT (100)
# READMEs, and stops at UNTIL ("2030-01-31 12:00 UTC") if it isn't done by then:
# what is complete stays in /var/lib/unrot-fresh/results. The study's folder is
# only read. Starting it again after a stop goes on where it was.
set -Eeuo pipefail

REPO=${REPO:-https://github.com/ArtyomSimitian/unrot}
STUDY=${STUDY:-/var/lib/unrot-study}
LIB=${LIB:-/usr/local/lib/unrot-study}
FRESH=${FRESH:-/var/lib/unrot-fresh}
OWNER=${OWNER:-unrot}
SELF=${SELF:-/usr/local/lib/unrot-fresh/fresh.sh}  # root's, unlike what is in $FRESH
COUNT=${COUNT:-100}
JOBS=${JOBS:-4}
PAUSE=${PAUSE:-60}  # seconds between looks at the other services, and between two tries

say() { echo "$*" | tee "$FRESH/status"; }
as_owner() {
    setpriv --reuid="$OWNER" --regid="$OWNER" --init-groups \
        env HOME="$FRESH" UV_PYTHON_DOWNLOADS="${UV_PYTHON_DOWNLOADS:-never}" "$@"
}
runs() {  # SERVICE: also one that is about to start or stop
    case $(systemctl show -p ActiveState --value "$1") in
        active | activating | deactivating | reloading) return 0 ;;
    esac
    return 1
}
busy() { for s in "$@"; do if runs "$s"; then echo "$s"; return; fi; done; }
seconds_left() { echo $(($(date -d "$1" +%s) - $(date +%s))); }

start() {
    local commit=$1 until=$2
    [[ $commit =~ ^[0-9a-f]{40}$ ]] || { echo "not a full commit: $commit" >&2; exit 1; }
    [ "$(seconds_left "$until")" -gt 0 ] || { echo "$until is over" >&2; exit 1; }
    [ -e "$STUDY/results/full/candidates.json" ] || { echo "no study in $STUDY" >&2; exit 1; }
    if runs unrot-fresh; then echo "it is already running: $(cat "$FRESH/status")"; exit 0; fi
    systemctl reset-failed unrot-fresh 2>/dev/null || true
    install -d -o "$OWNER" -g "$OWNER" "$FRESH"
    install -d "$(dirname "$SELF")"
    # The file may be one that came through a pipe.
    curl -fsSL --retry 5 -o "$SELF" \
        "${REPO/github.com/raw.githubusercontent.com}/$commit/study/machine/fresh.sh"
    systemd-run --quiet --unit=unrot-fresh --setenv=COUNT="$COUNT" --setenv=JOBS="$JOBS" -p KillMode=mixed -p TimeoutStopSec=150 \
        -p StandardOutput=append:"$FRESH/log" -p StandardError=append:"$FRESH/log" \
        bash "$SELF" work "$@"
    echo "started: it waits for the other services, then tries $COUNT READMEs, until $until at the latest"
}

work() {
    local commit=$1 until=$2 other image code tries=0
    shift 2
    trap 'say "FAILED at line $LINENO: $BASH_COMMAND"' ERR
    while other=$(busy "$@" unrot-study unrot-study-pilot); [ -n "$other" ]; do
        [ "$(seconds_left "$until")" -gt 0 ] || { say "never started: $other ran until $until"; exit 0; }
        say "waiting for $other"
        sleep "$PAUSE"
    done

    say "setting up unrot $commit"
    [ -d "$FRESH/unrot/.git" ] || as_owner git clone -q "$REPO" "$FRESH/unrot"
    cd "$FRESH/unrot"
    as_owner git fetch -q origin "$commit"
    as_owner git checkout -q --detach "$commit"
    as_owner uv sync --locked
    image=$(as_owner uv run --locked python -c 'from unrot.image import ensure_image; print(ensure_image())')
    # As the study's services do: no safe machine, no strangers' commands.
    "$LIB/network.sh"
    "$LIB/check.sh" "$image" unrot-study.service

    while [ "$(seconds_left "$until")" -gt 0 ]; do
        say "running until $until at the latest"
        code=0
        # SIGTERM first, on which every container is removed. In the
        # background, as `systemctl stop` only tells this script.
        timeout --kill-after=150 "$(seconds_left "$until")" setpriv --reuid="$OWNER" --regid="$OWNER" --init-groups \
            env HOME="$FRESH" UV_PYTHON_DOWNLOADS="${UV_PYTHON_DOWNLOADS:-never}" \
            uv run --locked python study/batch.py --out "$FRESH/results" --not-in "$STUDY/results/full" \
            --count "$COUNT" --jobs "$JOBS" --runtime runsc &
        batch=$!
        trap 'kill -TERM "$batch" || :; wait "$batch" || :; say "stopped"; exit 0' TERM
        wait "$batch" || code=$?
        trap - TERM
        case $code in
            0) say "done"; exit 0 ;;
            124 | 137) break ;;
        esac
        tries=$((tries + 1))
        [ "$tries" -lt 5 ] || { say "FAILED five times, the log says why"; exit 1; }
        say "exit $code, trying again"
        sleep $((PAUSE * tries))
    done
    say "stopped at $until: what is complete is in the results"
}

case ${1-} in
    start | work) [ $# -ge 3 ] || { echo "usage: fresh.sh start COMMIT UNTIL [SERVICE...]" >&2; exit 1; }; "$@" ;;
    *) echo "usage: fresh.sh start COMMIT UNTIL [SERVICE...]" >&2; exit 1 ;;
esac
