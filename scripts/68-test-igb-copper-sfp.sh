#!/bin/bash
# Offline tests for 67-igb-copper-sfp.sh: which ports it picks, which kernel
# source it asks for, and that the patch inside it is intact. Needs no root and
# no hardware. Building and loading the module is not covered here.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export ENCS_SYS=$T/sys ENCS_SOURCE_ONLY=1
# shellcheck source=/dev/null
. "$HERE/67-igb-copper-sfp.sh"
ok=0; bad=0
is() { if [ "$2" = "$3" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "FAIL $1: got '$2', want '$3'"; fi; }
card() { # card <pci> <device id> [vendor]
    mkdir -p "$PCI/devices/$1"; echo "$2" > "$PCI/devices/$1/device"; echo "${3:-0x8086}" > "$PCI/devices/$1/vendor"; }
fresh() { rm -rf "$T/sys"; mkdir -p "$PCI/devices"; }

is "tag, normal"        "$(source_tag 7.0.14-15-pve)"        v7.0.14
is "tag, x.y.0"         "$(source_tag 7.3.0-1-pve)"          v7.3
is "tag, x.y.10"        "$(source_tag 7.3.10-1-pve)"         v7.3.10
is "tag, backport"      "$(source_tag 6.14.11-9-bpo12-pve)"  v6.14.11
is "tag, nonsense"      "$(source_tag foo || echo refused)"  refused

fresh; card 0000:02:00.0 0x1522; card 0000:02:00.1 0x1522; card 0000:0f:00.0 0x1533; card 0000:08:00.0 0x1572
is "ports, ENCS 5412"   "$(ports)" "0000:02:00.0 0000:02:00.1"
card 0000:05:00.0 0x1521; card 0000:05:00.1 0x1521
is "ports, plus an RJ45 I350 in the NIM slot" "$(ports)" "0000:02:00.0 0000:02:00.1"
card 0000:06:00.0 0x1522; card 0000:06:00.1 0x1522
is "ports, two SFP I350 cards" "$(ports || echo refused)" refused
fresh; card 0000:02:00.0 0x1522
is "ports, only one"    "$(ports || echo refused)" refused
fresh; card 0000:02:00.0 0x1522; card 0000:03:00.0 0x1522
is "ports, on two cards" "$(ports || echo refused)" refused
fresh; card 0000:0f:00.0 0x1533
is "ports, MGMT only"   "$(ports || echo refused)" refused
fresh
is "ports, none"        "$(ports || echo refused)" refused

is "patch touches one file" "$(patch_text | grep -c '^diff --git')" 1
# An editor that turns tabs into spaces breaks the patch without a word.
is "patch hunks match their headers" "$(patch_text | awk '
    /^@@/ { if (n && (o || w)) b++; split($2,a,","); split($3,c,","); o=a[2]; w=c[2]; n++; next }
    n && /^ /  { o--; w-- }  n && /^-/ { o-- }  n && /^\+/ { w-- }
    END { if (o || w) b++; print n+0 " hunks, " b+0 " wrong" }')" "11 hunks, 0 wrong"
is "patch keeps its tabs" "$(patch_text | grep -cE '^[-+ ] {4,}')" 0

echo "$ok passed, $bad failed"
[ "$bad" = 0 ]
