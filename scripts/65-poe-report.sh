#!/bin/bash
# Print how one port negotiated its PoE power, to paste into a bug report.
#
#   bash 65-poe-report.sh gi0          # GE1/0 is gi0 ... GE1/7 is gi7
#
# Run it on the hypervisor. It only reads from the switch. MAC and IP
# addresses are masked, but look the output over before posting it: a device
# can put its name or location in what it announces.
#
# Run it twice, with CDP on for the port and then off, reconnecting the device
# and waiting two minutes each time. The difference is the interesting part.
set -uo pipefail
PORT="${1:-gi0}"
API="${ENCS_API:-encs-switch-api}"
case "$PORT" in gi[0-7]) ;; *) echo "usage: $0 gi0..gi7" >&2; exit 1 ;; esac

mask() {
    sed -E -e 's/([0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}/(mac)/g' \
           -e 's/([0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4}/(mac)/g' \
           -e 's/>[0-9A-Fa-f]{12}</>(mac)</g' \
           -e 's/([0-9]{1,3}\.){3}[0-9]{1,3}/(ip)/g'
}

# Only the block that belongs to $PORT.
one_port() {
    awk -v want="<interfaceName>$PORT</interfaceName>" '
        /<(Entry|Interface|InterfaceEntry)>/   { block = ""; inside = 1 }
        inside                                 { block = block $0 "\n" }
        /<\/(Entry|Interface|InterfaceEntry)>/ {
            if (inside && index(block, want)) printf "%s", block
            inside = 0 }'
}

show() {    # show <table> [one_port]
    local body
    echo "== $1"
    if ! body=$("$API" get "{$1}" 2>&1); then
        echo "$body" | head -3; return
    fi
    if [ $# -gt 1 ]; then echo "$body" | one_port | mask
    else echo "$body" | sed '/<ActionStatus>/,$d' | grep -vE '^<(\?xml|/?ResponseData|/?DeviceConfiguration|version)' | mask
    fi
}

echo "PoE report for $PORT, $(date '+%F %T')"
encs-switch-tui --version 2>/dev/null
for t in PoEPSEInterfaceList CDPInterfaceList LLDPInterfaceList \
         CDPAdvertisementInterfaceList LLDPDot3AdvertisementInterfaceList; do
    show "$t" one_port
done
# Whole tables: what a neighbour entry looks like is not known yet.
for t in CDPNeighborList LLDPNeighborDot3List LLDPMEDNeighborList; do
    show "$t"
done
