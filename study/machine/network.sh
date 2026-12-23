#!/bin/bash
# What READMEs' containers may reach: the internet, and nothing else. Run by
# unrot-network.service after Docker at every boot, as neither iptables nor tc
# rules survive one. Running it again changes nothing.
set -euo pipefail

UPLOAD=50mbit  # for the whole machine: uploads cost money past 200 GB

# Chains of our own, each replaced in one step. Containers' traffic to
# elsewhere passes DOCKER-USER, that to this machine passes INPUT.
iptables-restore -w --noflush <<'RULES'
*filter
:UNROT-OUT - [0:0]
:UNROT-HOST - [0:0]
-A UNROT-OUT -d 169.254.0.0/16 -j REJECT
-A UNROT-OUT -d 10.0.0.0/8 -j REJECT
-A UNROT-OUT -d 172.16.0.0/12 -j REJECT
-A UNROT-OUT -d 192.168.0.0/16 -j REJECT
-A UNROT-OUT -d 100.64.0.0/10 -j REJECT
-A UNROT-HOST -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
-A UNROT-HOST -j REJECT
COMMIT
RULES

# Only from docker0, so SSH isn't affected.
first() {  # CHAIN TARGET: the jump is the chain's first rule, and there once
    while iptables -w -D "$1" -i docker0 -j "$2" 2>/dev/null; do :; done
    iptables -w -I "$1" 1 -i docker0 -j "$2"
}
first DOCKER-USER UNROT-OUT
first INPUT UNROT-HOST

# fq_codel gives each connection its turn, so a README that uploads a lot
# doesn't slow SSH down.
dev=$(ip -o route get 8.8.8.8 | sed -n 's/.* dev \([^ ]*\).*/\1/p')
tc qdisc replace dev "$dev" root handle 1: tbf rate "$UPLOAD" burst 256kb latency 400ms
tc qdisc replace dev "$dev" parent 1:1 handle 10: fq_codel
