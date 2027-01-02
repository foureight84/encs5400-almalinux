#!/bin/bash
# Make copper (RJ45) SFPs work in GE0/0 and GE0/1 of a Cisco ENCS 5400 on
# Proxmox, until the fix is in the Linux kernel.
#
#   bash 67-igb-copper-sfp.sh install    # build it, use it from the next start
#   encs-igb-sfp start                   # use it now (GE0/x drops for ~15 s)
#   encs-igb-sfp status
#   encs-igb-sfp remove                  # back to the normal driver
#
# THIS IS A STOPGAP. v1 of the fix was sent to the Linux developers on
# 2027-01-01; v2 (addressing sashiko-bot review feedback on intel-wired-lan)
# was sent as [PATCH iwl-net v2] on 2027-01-01 and is waiting for review:
#   https://lore.kernel.org/netdev/  "igb: I350 with MAS never links with a
#   copper SFP, resets in a loop"
# Nobody upstream has accepted it yet, and v2 has not yet been re-tested on
# hardware (v1 was tested on 7.0.14-15-pve with FS SFP-GB-GE-T).
# You do not need this for the RJ45 jacks or for fibre SFPs.
#
# The stock igb driver mistakes a copper SFP for its own RJ45 side and resets
# the port forever (docs/FINDINGS.md, 4d). This downloads the igb source for
# your kernel, applies the patch at the end of this file, and builds it as a
# separate module, igb_sfp. Only the two GE0 ports are moved to it. MGMT uses
# igb too and stays on the normal driver, so a bad build cannot cut you off.
#
# Kernel updates: an apt hook builds the module for the new kernel. It never
# fails the update. No module for a kernel means the normal driver is used.
#
# If a start ever hangs: power off and on, and the next start skips it. Or add
# encs.noigbsfp to the kernel command line in the boot menu.
#
# This script is Apache-2.0 like the rest of the repository. The patch inside
# it changes the Linux kernel and is GPL-2.0, as is the module it builds.
set -uo pipefail

NAME=encs-igb-sfp
SBIN=/usr/local/sbin/$NAME
LIB=/usr/local/lib/$NAME
STATE=/var/lib/$NAME
TRY=$STATE/trying
UNIT=/etc/systemd/system/$NAME.service
HOOK=/etc/apt/apt.conf.d/90$NAME
SYS=${ENCS_SYS:-/sys}
PCI=$SYS/bus/pci
SRC=https://raw.githubusercontent.com/gregkh/linux      # the stable tree
IGB=drivers/net/ethernet/intel/igb

say() { echo "$NAME: $*"; }
die() { echo "$NAME: $*" >&2; exit 1; }
need_root() { [ "$(id -u)" = 0 ] || die "run this as root"; }
drv() { local l; l=$(readlink "$PCI/devices/$1/driver") && basename "$l"; }

# The PCI addresses of GE0/0 and GE0/1: functions 0 and 1 of the one I350 with
# SFP cages. A NIM card can carry an I350 as well. With two of them nothing
# says which is the panel's, so that is refused rather than guessed.
ports() {
    local d a found=()
    for d in "$PCI"/devices/*; do
        [ "$(cat "$d/vendor" 2>/dev/null)" = 0x8086 ] || continue
        [ "$(cat "$d/device" 2>/dev/null)" = 0x1522 ] || continue
        found+=("$(basename "$d")")
    done
    [ ${#found[@]} = 2 ] || return 1
    a=${found[0]%.*}
    [ "${found[0]}" = "$a.0" ] && [ "${found[1]}" = "$a.1" ] || return 1
    echo "${found[@]}"
}

# 7.0.14-15-pve -> v7.0.14, and 7.3.0-1-pve -> v7.3 (there is no v7.3.0 tag).
source_tag() {
    local v=${1%%-*}
    [[ $v =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || return 1
    echo "v${v%.0}"
}

get() {     # get <tag> <file>... into the current directory
    local tag=$1 f urls=(); shift
    for f in "$@"; do urls+=("$SRC/$tag/$IGB/$f"); done
    curl -fsS --retry 2 --connect-timeout 10 --max-time 60 --remote-name-all \
        "${urls[@]}" || return 1
    for f in "$@"; do [ -s "$f" ] || return 1; done
}

build() (   # build <kernel>; a subshell, so the trap and cd stay in here
    k=$1; kdir=/lib/modules/$k/build
    [ -e "$kdir/Makefile" ] || { say "no headers for $k: apt install proxmox-headers-$k"; exit 1; }
    tag=$(source_tag "$k") || { say "cannot tell which Linux version $k is"; exit 1; }
    w=$(mktemp -d) || exit 1; trap 'rm -rf "$w"' EXIT
    mkdir -p "$w/$IGB"; cd "$w/$IGB" || exit 1
    say "$k: getting the igb source of Linux $tag"
    get "$tag" Makefile || { say "$k: download failed"; exit 1; }
    objs=$(grep -v '^#' Makefile | grep -oE '[a-z0-9_]+\.o' | grep -vx igb.o | sort -u)
    # shellcheck disable=SC2086
    get "$tag" ${objs//.o/.c} || { say "$k: download failed"; exit 1; }
    while :; do     # the local headers, and the headers those include
        want=$(sed -nE 's/^#include "([a-z0-9_]+\.h)".*/\1/p' ./*.[ch] | sort -u |
               while read -r h; do [ -e "$h" ] || echo "$h"; done)
        [ -n "$want" ] || break
        # shellcheck disable=SC2086
        get "$tag" $want || { say "$k: download failed"; exit 1; }
    done

    # No fuzz: if the code around it has changed, somebody has to look at it.
    if ! patch_text | (cd "$w" && patch -p1 -F0 -s --no-backup-if-mismatch) >"$w/log" 2>&1; then
        say "$k: the patch does not fit. Either this kernel has a fix already, or igb changed."
        exit 1
    fi
    # Another name, and no PCI ids, so it can never claim a port by itself.
    sed -i -e 's/^char igb_driver_name\[\] = "igb";/char igb_driver_name[] = "igb_sfp";/' \
        -e '/^MODULE_DEVICE_TABLE(pci, igb_pci_tbl);$/d' \
        -e '/igb_pci_tbl\[\] = {$/,/required last entry/{/PCI_VDEVICE/d}' igb_main.c
    printf 'obj-m := igb_sfp.o\nigb_sfp-y := %s\n' "$(echo $objs)" > Makefile

    say "$k: building"
    if ! make -C "$kdir" M="$PWD" modules >"$w/log" 2>&1; then
        say "$k: the build failed:"; grep -iE 'error|No such' "$w/log" | head -5; exit 1
    fi
    strip --strip-debug igb_sfp.ko
    [ "$(modinfo -F name ./igb_sfp.ko)" = igb_sfp ] &&
        [ -z "$(modinfo -F alias ./igb_sfp.ko)" ] &&
        [[ "$(modinfo -F vermagic ./igb_sfp.ko)" == "$k "* ]] &&
        grep -q igb_sfp igb_main.c ||
        { say "$k: the module is not what it should be, not installed"; exit 1; }
    mkdir -p "$LIB/$k" && cp igb_sfp.ko "$LIB/$k/.new" && mv "$LIB/$k/.new" "$LIB/$k/igb_sfp.ko" || exit 1
    say "$k: ready"
)

# After apt has run: the running kernel and newer ones. Older ones are only
# there to fall back to, and the normal driver does for that.
build_missing() {
    local d k now; now=$(uname -r)
    for d in "$LIB"/*/; do
        k=$(basename "$d"); [ -d "/lib/modules/$k/kernel" ] || rm -rf "${LIB:?}/$k"
    done
    for d in /lib/modules/*-pve; do
        k=$(basename "$d")
        [ -d "$d/kernel" ] && [ ! -s "$LIB/$k/igb_sfp.ko" ] || continue
        [ "$(printf '%s\n' "$now" "$k" | sort -V | head -1)" = "$now" ] || continue
        build "$k" || say "$k: will use the normal driver, where copper SFPs do not work"
    done
    return 0
}

bind() {    # bind <pci> <driver>
    echo "$2" > "$PCI/devices/$1/driver_override"
    [ -z "$(drv "$1")" ] || echo "$1" > "$PCI/devices/$1/driver/unbind"
    echo "$1" > "$PCI/drivers/$2/bind"
    [ "$(drv "$1")" = "$2" ]
}

to_stock() {
    local p rc=0
    for p in "$@"; do
        [ "$(drv "$p")" = igb ] || bind "$p" igb || rc=1
        echo > "$PCI/devices/$p/driver_override"
    done
    udevadm settle --timeout=10
    return $rc
}

# A port that changes driver drops out of its bridge. At boot the network is
# not up yet and there is nothing to put back.
network_back() {
    systemctl -q is-active networking.service || return 0
    command -v ifreload >/dev/null && ifreload -a
}

load() {    # run by the service
    local p ps ko; ko=$LIB/$(uname -r)/igb_sfp.ko
    grep -qw encs.noigbsfp /proc/cmdline && { say "turned off on the kernel command line"; return 0; }
    [ -s "$ko" ] || { say "not built for $(uname -r), using the normal driver"; return 0; }
    [ -e "$TRY" ] && { say "the last attempt did not finish, using the normal driver. '$NAME start' tries again"; return 0; }
    ps=$(ports) || { say "GE0/0 and GE0/1 not found, nothing changed"; return 0; }
    for p in $ps; do
        case "$(drv "$p")" in
            igb|igb_sfp|'') ;;
            *) say "$p belongs to $(drv "$p") (passed through to a VM?), nothing changed"; return 0 ;;
        esac
    done
    mkdir -p "$STATE"; touch "$TRY"; sync
    if [ -d /sys/module/igb_sfp ] || insmod "$ko"; then
        for p in $ps; do
            [ "$(drv "$p")" = igb_sfp ] || bind "$p" igb_sfp && continue
            say "$p did not take the patched driver, going back"
            # shellcheck disable=SC2086
            to_stock $ps; break
        done
    else
        say "the module did not load, using the normal driver"
    fi
    udevadm settle --timeout=10
    rm -f "$TRY"; sync
    network_back
    for p in $ps; do say "$p $(ls "$PCI/devices/$p/net" 2>/dev/null): $(drv "$p")"; done
    return 0
}

unload() {  # run by the service
    local ps; ps=$(ports) || return 0
    [ -d /sys/module/igb_sfp ] || return 0
    # shellcheck disable=SC2086
    to_stock $ps || { say "a port did not go back to igb"; return 1; }
    rmmod igb_sfp
    network_back
}

install_it() {
    need_root
    local k self ps p v follow=() yes=; k=$(uname -r)
    [ "${1:-}" = -y ] && yes=-y
    self=$(readlink -f "${BASH_SOURCE[0]:-}"); [ -f "$self" ] || die "save the script to a file first, then run it"
    [[ $k == *-pve ]] || die "this is for Proxmox kernels, and this one is $k"
    ps=$(ports) || die "found no GE0/0 and GE0/1, or more than one I350 card. Nothing changed."
    if [ "$(cat /sys/module/module/parameters/sig_enforce 2>/dev/null)" = Y ] ||
       { [ -r /sys/kernel/security/lockdown ] && ! grep -q '\[none\]' /sys/kernel/security/lockdown; }; then
        die "Secure Boot is on, so the kernel will not load a module you built. Nothing changed."
    fi
    say "GE0/0 and GE0/1 are ${ps/ / and }"
    say "installing what the build needs"
    # The headers packages that follow kernel updates, at the version of their
    # kernel package. Without the version apt takes the newest, which brings a
    # new kernel with it.
    for p in "proxmox-kernel-$(echo "$k" | cut -d. -f1,2)" proxmox-default-kernel; do
        v=$(dpkg-query -W -f '${Version}' "$p" 2>/dev/null)
        p=${p/kernel/headers}
        [ -n "$v" ] && [ -n "$(apt-cache show "$p=$v" 2>/dev/null)" ] && follow+=("$p=$v")
    done
    [ ${#follow[@]} -gt 0 ] || say "found no headers package that follows your kernel, so after a kernel update install proxmox-headers-<version> by hand"
    # shellcheck disable=SC2086
    apt-get install $yes --no-upgrade gcc make patch curl kmod binutils libelf-dev "proxmox-headers-$k" "${follow[@]}" ||
        die "the build tools were not installed. Try 'apt update' first. Nothing else changed."
    build "$k" || die "nothing was installed"
    [ "$self" = "$SBIN" ] || install -m 0755 "$self" "$SBIN" || die "could not write $SBIN"
    cat > "$UNIT" <<EOF
[Unit]
Description=Patched igb for copper SFPs in GE0/0 and GE0/1
DefaultDependencies=no
After=local-fs.target systemd-udev-trigger.service ifupdown2-pre.service
Before=networking.service network-pre.target
Wants=network-pre.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=$SBIN load
ExecStop=$SBIN unload
TimeoutStartSec=90

[Install]
WantedBy=multi-user.target
EOF
    echo "DPkg::Post-Invoke { \"[ ! -x $SBIN ] || $SBIN build-missing || true\"; };" > "$HOOK"
    systemctl daemon-reload && systemctl -q enable $NAME || die "could not enable the service"
    build_missing
    echo
    echo "Installed. It is used from the next start of the machine."
    echo "To use it now: $NAME start   (GE0/0 and GE0/1 drop for about 15 seconds)"
}

start_it() {
    need_root
    local p n ps; [ -e "$UNIT" ] || die "not installed"
    ps=$(ports) || die "GE0/0 and GE0/1 not found"
    for p in $ps; do
        n=$(cat "$PCI/devices/$p/sriov_numvfs" 2>/dev/null || echo 0)
        [ "$n" = 0 ] || die "$p has $n virtual functions in use. It will be used from the next start instead."
    done
    rm -f "$TRY"
    say "GE0/0 and GE0/1 drop for about 15 seconds"
    systemctl restart $NAME; status
}

status() {
    local p n ps; echo "kernel:  $(uname -r)"
    [ -e "$UNIT" ] && echo "service: $(systemctl is-enabled $NAME), $(systemctl is-active $NAME)" || echo "service: not installed"
    echo "built:   $(cd "$LIB" 2>/dev/null && echo *)"
    [ -e "$TRY" ] && echo "WARNING: the last attempt did not finish, so it is skipped. '$NAME start' tries again"
    ps=$(ports) || { echo "GE0/0 and GE0/1 not found"; return 1; }
    for p in $ps; do
        n=$(ls "$PCI/devices/$p/net" 2>/dev/null)
        echo "GE0/${p##*.}:   ${n:-no interface}, driver $(drv "$p"), link $(cat "$SYS/class/net/$n/carrier" 2>/dev/null || echo '? (port is down)')"
    done
}

remove_it() {
    need_root
    if [ -e "$UNIT" ]; then
        systemctl disable --now $NAME
        [ ! -d /sys/module/igb_sfp ] || die "the patched driver is still in use, so nothing was deleted. Try again, or power the machine off and on and run this again."
    fi
    rm -rf "$LIB" "$STATE"; rm -f "$HOOK" "$UNIT" "$SBIN"
    systemctl daemon-reload
    echo "Removed. GE0/0 and GE0/1 use the normal driver. Take copper SFPs out: they will not link after a power-off."
    echo "Packages that were installed for the build are still there."
}

patch_text() {
    cat <<'PATCH'
diff --git a/drivers/net/ethernet/intel/igb/igb_main.c b/drivers/net/ethernet/intel/igb/igb_main.c
--- a/drivers/net/ethernet/intel/igb/igb_main.c
+++ b/drivers/net/ethernet/intel/igb/igb_main.c
@@ -2031,6 +2031,12 @@ static void igb_power_down_link(struct igb_adapter *adapter)
 		igb_shutdown_serdes_link_82575(&adapter->hw);
 }
 
+static bool igb_is_internal_copper(const struct e1000_hw *hw)
+{
+	return hw->phy.media_type == e1000_media_type_copper &&
+	       !hw->dev_spec._82575.sgmii_active;
+}
+
 /**
  * igb_check_swap_media -  Detect and switch function for Media Auto Sense
  * @adapter: address of the board private structure
@@ -2038,29 +2044,39 @@ static void igb_power_down_link(struct igb_adapter *adapter)
 static void igb_check_swap_media(struct igb_adapter *adapter)
 {
 	struct e1000_hw *hw = &adapter->hw;
-	u32 ctrl_ext, connsw;
+	bool is_internal_copper;
 	bool swap_now = false;
+	u32 ctrl_ext, connsw;
 
 	ctrl_ext = rd32(E1000_CTRL_EXT);
 	connsw = rd32(E1000_CONNSW);
 
+	/* An SGMII copper SFP reports e1000_media_type_copper, but it sits
+	 * on the SerDes side of the port, so it is already the alternate
+	 * media. Treat it like fiber/serdes so we wait for copper_tries
+	 * before swapping back to the internal copper PHY instead of looping
+	 * in the copper-to-serdes path.
+	 */
+	is_internal_copper = igb_is_internal_copper(hw);
+
 	/* need to live swap if current media is copper and we have fiber/serdes
 	 * to go to.
 	 */
 
-	if ((hw->phy.media_type == e1000_media_type_copper) &&
+	if (is_internal_copper &&
 	    (!(connsw & E1000_CONNSW_AUTOSENSE_EN))) {
 		swap_now = true;
-	} else if ((hw->phy.media_type != e1000_media_type_copper) &&
+	} else if (!is_internal_copper &&
 		   !(connsw & E1000_CONNSW_SERDESD)) {
 		/* copper signal takes time to appear */
 		if (adapter->copper_tries < 4) {
-			adapter->copper_tries++;
+			WRITE_ONCE(adapter->copper_tries,
+				   adapter->copper_tries + 1);
 			connsw |= E1000_CONNSW_AUTOSENSE_CONF;
 			wr32(E1000_CONNSW, connsw);
 			return;
 		} else {
-			adapter->copper_tries = 0;
+			WRITE_ONCE(adapter->copper_tries, 0);
 			if ((connsw & E1000_CONNSW_PHYSD) &&
 			    (!(connsw & E1000_CONNSW_PHY_PDN))) {
 				swap_now = true;
@@ -2068,6 +2084,8 @@ static void igb_check_swap_media(struct igb_adapter *adapter)
 				wr32(E1000_CONNSW, connsw);
 			}
 		}
+	} else if (!is_internal_copper) {
+		WRITE_ONCE(adapter->copper_tries, 0);
 	}
 
 	if (!swap_now)
@@ -2075,19 +2093,21 @@ static void igb_check_swap_media(struct igb_adapter *adapter)
 
 	switch (hw->phy.media_type) {
 	case e1000_media_type_copper:
-		netdev_info(adapter->netdev,
-			"MAS: changing media to fiber/serdes\n");
-		ctrl_ext |=
-			E1000_CTRL_EXT_LINK_MODE_PCIE_SERDES;
-		adapter->flags |= IGB_FLAG_MEDIA_RESET;
-		adapter->copper_tries = 0;
-		break;
+		if (is_internal_copper) {
+			netdev_info(adapter->netdev,
+				    "MAS: changing media to fiber/serdes\n");
+			ctrl_ext |=
+				E1000_CTRL_EXT_LINK_MODE_PCIE_SERDES;
+			adapter->flags |= IGB_FLAG_MEDIA_RESET;
+			WRITE_ONCE(adapter->copper_tries, 0);
+			break;
+		}
+		fallthrough;
 	case e1000_media_type_internal_serdes:
 	case e1000_media_type_fiber:
 		netdev_info(adapter->netdev,
 			"MAS: changing media to copper\n");
-		ctrl_ext &=
-			~E1000_CTRL_EXT_LINK_MODE_PCIE_SERDES;
+		ctrl_ext &= ~E1000_CTRL_EXT_LINK_MODE_MASK;
 		adapter->flags |= IGB_FLAG_MEDIA_RESET;
 		break;
 	default:
@@ -2253,7 +2273,7 @@ static void igb_enable_mas(struct igb_adapter *adapter)
 	u32 connsw = rd32(E1000_CONNSW);
 
 	/* configure for SerDes media detect */
-	if ((hw->phy.media_type == e1000_media_type_copper) &&
+	if (igb_is_internal_copper(hw) &&
 	    (!(connsw & E1000_CONNSW_SERDESD))) {
 		connsw |= E1000_CONNSW_ENRGSRC;
 		connsw |= E1000_CONNSW_AUTOSENSE_EN;
@@ -2294,6 +2314,8 @@ void igb_reset(struct igb_adapter *adapter)
 	struct e1000_fc_info *fc = &hw->fc;
 	u32 pba, hwm;
 
+	WRITE_ONCE(adapter->copper_tries, 0);
+
 	/* Repartition Pba for greater than 9k mtu
 	 * To take effect CTRL.RST is required.
 	 */
@@ -5580,9 +5602,11 @@ static void igb_watchdog_task(struct work_struct *work)
 			link = false;
 	}
 
-	/* Force link down if we have fiber to swap to */
+	/* Force link down if we have fiber to swap to. An SGMII PHY or copper
+	 * SFP is already using that side of the port.
+	 */
 	if (adapter->flags & IGB_FLAG_MAS_ENABLE) {
-		if (hw->phy.media_type == e1000_media_type_copper) {
+		if (igb_is_internal_copper(hw)) {
 			connsw = rd32(E1000_CONNSW);
 			if (!(connsw & E1000_CONNSW_AUTOSENSE_EN))
 				link = 0;
@@ -5601,6 +5625,8 @@ static void igb_watchdog_task(struct work_struct *work)
 		if (!netif_carrier_ok(netdev)) {
 			u32 ctrl;
 
+			WRITE_ONCE(adapter->copper_tries, 0);
+
 			hw->mac.ops.get_speed_and_duplex(hw,
 							 &adapter->link_speed,
 							 &adapter->link_duplex);
@@ -5710,8 +5736,9 @@ no_wait:
 					return;
 				}
 			}
-			pm_schedule_suspend(netdev->dev.parent,
-					    MSEC_PER_SEC * 5);
+			if (!adapter->copper_tries)
+				pm_schedule_suspend(netdev->dev.parent,
+						    MSEC_PER_SEC * 5);
 
 		/* also check for alternate media here */
 		} else if (!netif_carrier_ok(netdev) &&
@@ -5722,6 +5749,9 @@ no_wait:
 				/* return immediately */
 				return;
 			}
+			if (!adapter->copper_tries)
+				pm_schedule_suspend(netdev->dev.parent,
+						    MSEC_PER_SEC * 5);
 		}
 	}
 
@@ -9658,9 +9688,17 @@ static int igb_runtime_idle(struct device *dev)
 {
 	struct net_device *netdev = dev_get_drvdata(dev);
 	struct igb_adapter *adapter = netdev_priv(netdev);
+	struct e1000_hw *hw = &adapter->hw;
 
-	if (!igb_has_link(adapter))
+	if (!igb_has_link(adapter)) {
+		if (!test_bit(__IGB_DOWN, &adapter->state) &&
+		    (adapter->flags & IGB_FLAG_MAS_ENABLE) &&
+		    !igb_is_internal_copper(hw) &&
+		    (READ_ONCE(adapter->copper_tries) ||
+		     !(rd32(E1000_CONNSW) & E1000_CONNSW_SERDESD)))
+			return -EBUSY;
 		pm_schedule_suspend(dev, MSEC_PER_SEC * 5);
+	}
 
 	return -EBUSY;
 }
PATCH
}

[ -n "${ENCS_SOURCE_ONLY:-}" ] && return 0      # for scripts/68
case "${1:-}" in
    install)        install_it "${2:-}" ;;
    start)          start_it ;;
    status)         status ;;
    remove)         remove_it ;;
    build)          need_root; build "${2:-$(uname -r)}" ;;
    build-missing)  need_root; build_missing ;;
    load)           need_root; load ;;
    unload)         need_root; unload ;;
    *) echo "usage: $(basename "$0") install [-y] | start | status | remove" >&2; exit 2 ;;
esac
