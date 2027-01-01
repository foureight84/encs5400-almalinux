#!/bin/bash
# Offline tests for encs-router-vm, with fake qm, pvesm and ip commands. No VM
# is made and nothing is downloaded. Above all: remove must never delete a VM
# that the tool did not make.
set -uo pipefail
HERE=$(cd "$(dirname "$0")" && pwd); R=${1:-$HERE/../payload/opt/encs-host/encs-router-vm}
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT; mkdir "$T/bin" "$T/vms"; export LOG=$T/log
fake() { { echo '#!/bin/bash'; cat; } > "$T/bin/$1"; chmod +x "$T/bin/$1"; }
# VM 900 is the switch's bootstrap VM, 910 and 912 routers this tool made.
fake qm <<'E'
echo "qm $*" >> "$LOG"
case "$1 $2" in
    "status 900"|"status 912") echo "status: running" ;;
    "status 910") echo "status: stopped" ;;
    "config 900") echo "name: encs-switch" ;;
    "config 910"|"config 912"|"config 913") ;;
    status*|config*) exit 2 ;;
    "set 920") case "$*" in *--scsi0*) [ -z "${FAIL_DISK:-}" ] ;; esac ;;
esac
E
fake ip <<'E'
case "$*" in *"root 192.168.1."*) echo "192.168.1.0/24 dev vmbr0" ;; *"match 192.168.1."*) echo "192.168.1.0/24 dev vmbr0" ;; *match*) echo "default via 192.168.1.1" ;; esac
E
fake id <<<'echo 0'
fake pvesm <<'E'
echo "Name Type Status Total"
for s in ${STORES-nfs:inactive local-zfs:active local-lvm:active}; do echo "${s%:*} x ${s#*:} 1"; done
E
for c in sfdisk losetup resize2fs openssl curl; do fake $c <<<'exit 0'; done
sed "s#^CONFS=.*#CONFS=$T/vms#" "$R" > "$T/router.sh"; R=$T/router.sh
echo "#encs-switch, not the encs-openwrt-router" > "$T/vms/900.conf"
printf '#encs-openwrt-router\n#Made by\nname: x\n' | tee "$T/vms/910.conf" > "$T/vms/912.conf"
# 913 was a router once: only a snapshot of it still says so.
printf 'name: x\n[old]\n#encs-openwrt-router\n' > "$T/vms/913.conf"
export PATH="$T/bin:$PATH"
ok=0; bad=0
# try <name> <text expected> <arguments>
try() { local n=$1 w=$2 o; shift 2; : > "$LOG"; o=$(bash "$R" "$@" 2>&1 < /dev/null)
    if [[ $o == *"$w"* ]]; then ok=$((ok+1)); else bad=$((bad+1)); echo "FAIL $n: $o"; fi; }
untouched() { if grep -qE '^qm (stop|destroy|create|set|start)' "$LOG"; then bad=$((bad+1)); echo "FAIL $1: $(cat "$LOG")"; else ok=$((ok+1)); fi; }

try "remove, someone else's VM" "not made by this tool" remove --id 900 --yes;  untouched "VM 900 left alone"
try "remove, only a snapshot says so" "not made by this tool" remove --id 913 --yes; untouched "VM 913 left alone"
try "remove, no such VM"        "there is no VM 999"    remove --id 999 --yes;  untouched "nothing removed"
try "remove, running"           "router off"            remove --id 912 --yes;  untouched "a running router stays"
try "remove, not confirmed"     "nothing changed"       remove --id 910;        untouched "asks first"
try "remove, its own VM"        ""                      remove --id 910 --yes
if [ "$(grep -vE '^qm (config|status)' "$LOG")" = "qm destroy 910 --purge" ]; then ok=$((ok+1)); else bad=$((bad+1)); echo "FAIL remove: $(cat "$LOG")"; fi
try "only one router" "a router VM already: 910" create --id 911 --yes
rm "$T/vms/910.conf" "$T/vms/912.conf"
try "VM number"     "must be a VM number"   create --id 1 --yes
try "VM name"       "--name takes"          create --name 'a b' --yes
try "no value"      "needs a value"         create --lan
try "typo"          "unknown option"        create --lam 10.0.0.1
try "odd package"   "list of package names" create --packages 'a;reboot' --yes
try "bad source"    "--manage-from must"    create --manage-from 192.168.1.300/24 --yes
try "VM exists"     "exists already"        create --id 900 --yes
untouched "refusals change nothing"
try "default address" "10.54.0.1/24, and it hands out" create --id 911
untouched "asks before creating"
# From here on with the image step left out: what happens around the VM itself.
sed 's#^prepare_image() {.*#&\n    trap cleanup EXIT; disk=/dev/null; return 0#' "$R" > "$T/made.sh"; R=$T/made.sh
try "create" "router on" create --id 920 --yes
if grep -q destroy "$LOG" || [ "$(grep '^qm' "$LOG" | grep -vE 'status|config' | tail -1 | grep -c 'description encs-openwrt-router')" != 1 ]; then bad=$((bad+1)); echo "FAIL the mark comes last: $(cat "$LOG")"; else ok=$((ok+1)); fi
FAIL_DISK=1 try "create, no room for the disk" "Removing the unfinished VM 920" create --id 920 --yes
if grep -q "qm destroy 920 --purge" "$LOG" && ! grep -q "description" "$LOG"; then ok=$((ok+1)); else bad=$((bad+1)); echo "FAIL unfinished VM: $(cat "$LOG")"; fi
try "the usual storage" "VM 914, OpenWrt" create --id 914
try "  is local-lvm" "on local-lvm" create --id 914
STORES="nfs:inactive local-zfs:active" try "Proxmox on ZFS" "on local-zfs" create --id 914
STORES="" try "nowhere to put it" "no storage here takes VM disks" create --id 914
try "a storage that is not there" "These are: local-zfs local-lvm" create --id 914 --storage nope
try "VM 910 is taken" "VM 911, OpenWrt" create
untouched "choosing changes nothing"
made=900 try "a variable called made" "nothing changed" create --id 920; untouched "destroys nothing of somebody else's"

(
    export ENCS_SOURCE_ONLY=1; set --
    # shellcheck source=/dev/null
    . "$R"
    # shellcheck disable=SC2034  # used by what was just sourced
    yes=1
    f=0; is() { [ "$2" = "$3" ] || { echo "FAIL $1: got '$2', want '$3'"; f=1; }; }
    (lan=''; ask_lan; echo "$lan") > "$T/o" 2>&1;              is "default address" "$(cat "$T/o")" 10.54.0.1/24
    (lan=10.9.0.1; ask_lan; echo "$lan") > "$T/o" 2>&1;        is "no prefix given" "$(cat "$T/o")" 10.9.0.1/24
    (lan=192.168.1.9/24; ask_lan) > "$T/o" 2>&1;               is "same as the home network" "$(grep -c overlaps "$T/o")" 1
    (lan=10.9.0.1/33; ask_lan) > "$T/o" 2>&1;                  is "bad prefix" "$(grep -c 'must look' "$T/o")" 1
    # shellcheck disable=SC2034
    lan=10.54.0.1/24 isolate=1 manage=192.168.1.0/24
    first_boot bc:24:11:00:00:01 bc:24:11:00:00:02 > "$T/fb"
    sh -n "$T/fb" || f=1; package_job > "$T/pj"; sh -n "$T/pj" || f=1; agent_port > "$T/ap"; sh -n "$T/ap" || f=1
    # shellcheck disable=SC2034
    name=ENCS-OpenWRT
    is "made unplugged and off" "$(vm_args aa bb | grep -oE 'link_down=1|onboot 0' | wc -l | tr -d ' ')" 3
    is "only VLAN 1 of the switch" "$(vm_args aa bb | grep -c 'virtio=aa,bridge=swbr0,tag=1,')" 1
    is "first boot sets" "$(grep -cE "hostname='ENCS-OpenWRT'|ipaddr='10.54.0.1/24'|src_ip='192.168.1.0/24'|dest_ip='192.168.0.0/16'" "$T/fb")" 4
    for d in README.md docs/ROUTER.md; do
        is "$d names the version it installs" "$(grep -oE 'OpenWrt [0-9]+\.[0-9.]+[0-9]|\*\*[0-9]+\.[0-9]+\.[0-9]+\*\*' "$HERE/../$d" | tr -d '*' | sed 's/OpenWrt //' | sort -u)" "$VER"
    done
    is "the ESXi steps use that version" "$(grep '^V=' "$HERE/../docs/ROUTER.md")" "V=$VER"
    is "and its checksum" "$(grep -c "$SHA" "$HERE/../docs/ROUTER.md")" 1
    # shellcheck disable=SC2034
    isolate=0 manage=''; is "nothing opened unless asked" "$(first_boot a b | grep -c 'firewall')" 0
    exit $f
) && ok=$((ok+1)) || bad=$((bad+1))
echo "$ok passed, $bad failed"; [ "$bad" = 0 ]
