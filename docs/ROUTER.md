# The router VM

How to put a router between the front ports and your network, the way Cisco's
NFVIS did it, and how to take it out again. The router is
[OpenWrt](https://openwrt.org) in a small Proxmox VM called `ENCS-OpenWRT`. The
tools download it, set it up and start it.

This is for Proxmox. On ESXi you can build the same thing yourself: see [On ESXi,
by hand](#on-esxi-by-hand), which still needs testing.

You need the host tools 0.2.5-rc4 or newer, the `swbr0` bridge
(`n` in the TUI's vnet view), and internet on the Proxmox host the first time.

- [Do you need it?](#do-you-need-it)
- [Set it up](#set-it-up)
- [First login](#first-login)
- [Getting to things](#getting-to-things)
- [Go back to no router](#go-back-to-no-router)
- [Second internet connection (backup WAN)](#second-internet-connection-backup-wan)
- [Good to know](#good-to-know)
- [OpenWrt version and upgrades](#openwrt-version-and-upgrades)
- [When something is wrong](#when-something-is-wrong)
- [From a shell](#from-a-shell)
- [How it works](#how-it-works)
- [On ESXi, by hand](#on-esxi-by-hand)

## Do you need it?

```
no router    device -> GE1/x -> switch -> GE0/0 -> your network
router VM    device -> GE1/x -> switch -> ENCS-OpenWRT -> GE0/0 -> your network or modem
```

| | No router | Router VM |
|---|---|---|
| Devices on `GE1/x` get their address from | your own router | ENCS-OpenWRT |
| They are on | the same network as everything else | a network of their own |
| Firewall and internet are set up on | your own router | ENCS-OpenWRT's web page |
| PoE, VLANs and port settings | `encs-switch-tui` | `encs-switch-tui` |
| `GE0/0` (or `GE0/1`) is | the switch's uplink | the router's alone |

If you already have a router and just want eight more ports, stay with **no
router**. Use the **router VM** for a separate network, or when this box should
be your router.

You can switch between the two at any time. Nothing on the switch itself
changes.

## Set it up

1. **Check the cables.** `GE0/0` or `GE0/1` goes to your network or modem.
   Nothing on `GE1/x` may lead back to your own network: the router hands out
   addresses there, and would do so for your whole house.
2. Open `encs-switch-tui` on the Proxmox host, press `TAB`, pick **VM
   networks**, and press `R`. Type `r` for router VM.
3. Answer the questions. ENTER takes the suggestion.

   | Question | |
   |---|---|
   | Which port goes to your network or modem? | asked only when no uplink is set |
   | The router's address in the new network | `10.54.0.1/24`. Devices get addresses from the same range. It must differ from your own network: if it overlaps, or is your own router's address, it says so and asks again |
   | Allow its web page from your own network too? | yes, unless only devices behind it should manage it |

4. Read the plan and type `yes`. Nothing has changed until then.
5. **Write down the password.** It is shown once, after `login`, and is not
   stored anywhere.

This takes about two minutes the first time, and under a minute after that.
The front ports lose their link for a few seconds, so that devices ask for a new
address.

## First login

Open `https://10.54.0.1` from a device on `GE1/x`. From your own network, use
the address the router has on `GE0/x`. The TUI shows it when it is done, and
`encs-switch-vnet router` shows it any time.

1. The browser warns about the certificate. That is normal, the router made it
   itself.
2. Log in as `root` with the password you wrote down.
3. It asks whether to check online for firmware upgrades. **Yes** is fine: it
   only tells you about them. Then press *Save & Apply*. Do not install an
   upgrade from there yet, see
   [OpenWrt version and upgrades](#openwrt-version-and-upgrades).
4. Choose your own password under *System → Administration → Router Password*.

Most settings in OpenWrt wait in a list until you press *Save & Apply*. The
password is saved right away.

## Getting to things

| From | To | Works? |
|---|---|---|
| a device behind the router | the internet | yes |
| a device behind the router | your own network | yes, unless made with `--isolate` |
| your own network | the router's web page and SSH | on its `GE0/x` address, if you said yes to that question |
| your own network | a device behind the router | no, until you open it |
| a device behind the router | the switch's management | no |

**To reach one service on a device behind it**, forward a port: *Network →
Firewall → Port Forwards → Add*. For example external port `8080`, internal IP
`10.54.0.129`, internal port `80`. Then open `http://<its GE0/x address>:8080`
from your own network.

**To reach everything behind it**, you need two things:

1. On your own router, a static route: network `10.54.0.0/24`, gateway the
   router's `GE0/x` address. Give that address a fixed lease there as well.
2. On ENCS-OpenWRT, *Network → Firewall → Traffic Rules → Add*: protocol *Any*,
   source zone `wan`, source address your network (`192.168.1.0/24`),
   destination zone `lan`, action *accept*.

Do not use either of these for anything that should stay private when `GE0/x`
goes to a modem: `wan` is the internet then.

**Devices get addresses** from `10.54.0.100` to `10.54.0.249`. *Status →
Overview* lists them. Give one a fixed address under *Network → DHCP and DNS →
Static Leases*.

## Go back to no router

Press `R` in the same view:

| | |
|---|---|
| `n` no router | the front ports are on your own network again |
| `x` no router, no uplink | the front ports have no way out. **Use this one when `GE0/x` goes to a modem**, or your devices are on the internet with no firewall |
| `d` delete VM | only after one of the other two. Its settings are gone |

`n` and `x` stop the VM and keep it. The next time, `r` starts the same one with
all its settings.

## Second internet connection (backup WAN)

The router VM can use **both** `GE0/0` (main) and `GE0/1` (backup), matching
stock NFVIS (`wan-br` and `wan2-br`). Each port gets its own bridge (`wanbr0`
and `wanbr1`) and its own card on the VM (`net1` and `net2`). The two ports are
never joined into one bridge.

- **Turn it on** on an existing router VM without resetting or deleting it:
  - TUI: `TAB` → **VM networks** → `R` → `b` (backup WAN) → `GE0/1`
  - Shell: `encs-switch-vnet router on --wan GE0/0 --wan2 GE0/1 --yes`
- **Turn it off** and go back to one connection:
  - TUI: `R` → `b` → `none`
  - Shell: `encs-switch-vnet router on --wan2 none --yes`
- **Make a new 2-WAN router from scratch:** `encs-router-vm create --wan2`

**How failover works:**
- **Cable unplug:** `encs-link-watch.service` watches the physical `GE0/0` and
  `GE0/1` links and mirrors them onto the router VM via QEMU's `set_link`
  (without changing `link_down=1` in the VM config). OpenWrt drops the dead
  route immediately and uses the backup (`metric 20`). Measured on an ENCS 5412:
  failover in **under 1 second**, failback in **2.1–6.7 seconds**.
- **Dead provider behind a working link:** a small built-in service
  (`/usr/sbin/encs-wan-check`) pings `1.1.1.1` and `8.8.8.8` over the main
  connection (`wan`, `metric 10`). After two failed checks it raises `wan` to
  `metric 30` so traffic moves to `wan2` (`metric 20`) without dropping the DHCP
  lease, and restores `metric 10` after two good checks. No `mwan3` or
  `iptables` packages are needed.

**Good to know for dual WAN:**
- **Use the RJ45 jacks on `GE0/0` and `GE0/1`.** Copper SFPs do not work there
  without our stopgap driver.
- **Different IP ranges required.** If both connections share a range (for
  example both `192.168.1.0/24`), routing cannot tell them apart.
  `encs-switch-vnet router` checks and warns.
- **Going to no router** (`n`) puts only **one** port (`GE0/0` by default, or
  `--uplink GE0/1`) into `swbr0`. Both ports are never joined together. The
  backup card (`net2`) is kept unplugged so `router on` restores both
  connections.
- **Going back to 0.2.4 or older:** remove the second WAN first (`--wan2 none`),
  then switch to no router (`router off --yes`).

## Good to know

- **Never cable a `GE1/x` port to your own network while the router is on.** The
  tools look for that before they switch over, and refuse. They cannot see a
  cable you plug in later.
- **Only ports in VLAN 1 are behind the router.** That is all eight, unless you
  moved some. A port in another VLAN has no internet of its own.
- **Your own VMs** on `swbr0` without a VLAN tag are behind the router too.
- **It shows 231 MB of memory and has 256.** The Linux kernel keeps the rest for
  itself. About 65 MB is in use.
- **Back it up while it is on.** With the router off, Proxmox says `bridge
  'wanbr0' does not exist`, for a backup and when you try to start the VM
  yourself. That is on purpose: a router started by accident would hand out
  addresses on your own network.
- **Switch to no router before you install an older version of these tools.**
  If you added a second connection (`GE0/1`), remove it first (`--wan2 none`).
  Versions before 0.2.5 do not know this mode. See [Going back to an older
  version](../README.md#going-back-to-an-older-version).
- **Keep the line `encs-openwrt-router` in the VM's notes.** The tools find the
  VM by it. If you clone the VM, take it out of the clone's notes.
- **Do not upgrade OpenWrt from its web page yet.** See
  [OpenWrt version and upgrades](#openwrt-version-and-upgrades).
- **If this box is your router, your internet goes down with it.** After a
  power-off everything comes back by itself. Devices have their address about two
  and a half minutes after Proxmox is up, because the switch has to start first.

Tested on an ENCS 5412 with Proxmox 9: making it from nothing in the TUI, both
directions, and a full power-off with the router on. Not tested: a modem on
`GE0/x`, and OpenWrt upgrades.

## OpenWrt version and upgrades

> **Warning:** do not install an OpenWrt upgrade on this VM yet, neither from
> the message after login nor with `owut` or `sysupgrade`. Nobody has tested it
> here. It may lose the part that tells Proxmox the router's address, and it may
> change the VM's disk layout.

**The tools do not fetch the latest OpenWrt.** They always install the version
they were tested with, **25.12.7**, and refuse a download whose checksum does not
match. So a new OpenWrt release cannot break the setup, but it also does not
reach you by itself.

- **A newer version comes with a newer release of these tools**, and only for
  routers made after that. Updating the tools does not touch a router you
  already have.
- **Security fixes are therefore yours to watch**, above all when `GE0/x` goes
  straight to a modem. OpenWrt lists them on its
  [security advisories](https://openwrt.org/advisory) page.
- **To move to a newer version**, update the tools, switch to no router (`x` if
  `GE0/x` goes to a modem), delete the VM with `d`, and make a new one with `r`.
  **This erases all its settings**, so write down what you changed first.
- **If you want to try an upgrade anyway**, back up the VM in Proxmox first,
  while the router is on. Restoring that backup is the way back.

`VER` at the top of `/usr/local/sbin/encs-router-vm` is the version your tools
install. On the router, `cat /etc/openwrt_release` shows what it runs.

## When something is wrong

Start with `encs-switch-vnet router`. It compares the settings with what is
really connected, and says `PROBLEM` if they differ.

| | |
|---|---|
| **You lost the password** | On the Proxmox host: `qm terminal 910`, press ENTER, type `passwd`. It asks for no password there. `Ctrl+O` leaves |
| **`outside: unknown yet`** | Normal for two or three minutes after it was made. After that, check the cable in `GE0/x` and that something there hands out addresses |
| **A device has its old address** | Unplug it and plug it in again |
| **"a front port is cabled to your own network"** | The port it names leads to your router or to this host. Unplug it |
| **"does not exist yet - n creates it"** | `swbr0` is missing. Press `n` in the same view |
| **"these VMs all have the line…"** | You have a clone. Take the line out of the notes of the one that is not the router |
| **A step failed** | The old network settings go back and it says why. Running the same thing again is safe |
| **The session dropped halfway** | Run the same thing again, it finishes what is left |
| **"overlaps … your own network"** | Choose another range, for example `10.60.0.1/24` |
| **No internet, and `GE0/x` goes to a different network than the Proxmox host** | The tools only know the networks the host is on. If that other network uses the router's range too, delete the VM and make it with another |

## From a shell

```sh
encs-switch-vnet router               # which mode this is, and its GE0/x address
encs-switch-vnet router on            # shows the plan, changes nothing
encs-switch-vnet router on --yes
encs-switch-vnet router off --yes     # keeps the VM
encs-switch-vnet router off --no-uplink --yes
encs-switch-vnet router delete --yes  # only after off
```

Options for `router on`. All but `--wan` count only when the VM is made:

| | |
|---|---|
| `--lan 10.54.0.1/24` | its address for the devices behind it |
| `--manage-from 192.168.1.0/24` | open its web page and SSH from there. Without it, only from behind the router |
| `--isolate` | devices behind it get internet, but cannot reach private addresses |
| `--wan GE0/1` | which main port it gets. Works at any time |
| `--wan2 GE0/1` | add a backup port (`wanbr1` / `net2`), or `none` to remove it |
| `--uplink GE0/1` | for `router off`: which port joins `swbr0` when both are in use |

It becomes VM 910 or the next free number, on `local-lvm` or else the first
storage that takes VM disks. To choose that, its name or extra OpenWrt packages,
make it yourself first:

```sh
encs-router-vm create --name my-router --storage local-zfs --packages "tcpdump"
encs-switch-vnet router on --yes
```

`encs-router-vm` alone lists every option. `encs-router-vm build` only writes a
disk image. That image holds the password and your SSH keys, so do not share it.

## How it works

| NFVIS | Here | Holds |
|---|---|---|
| `lan-br` | `swbr0` | the switch, and the router's inside card (`net0`, VLAN 1 only) |
| `wan-br` | `wanbr0` | `GE0/x`, and the router's outside card (`net1`) |

With the router on, `GE0/x` is not connected to the switch at all, so no switch
setting can get around the router. `wanbr0` exists only in that mode. The host
itself has no address on it.

The router's DHCP server must never reach your own network. So *on* takes the
uplink out before it starts the VM, and *off* stops the VM before it puts one
back. Each checks what is connected, and not just what the settings say.

The image is the official OpenWrt one, checked against its SHA-256. The tools
add the address, a random password, the SSH keys that may log in to the Proxmox
host as root, the guest agent and WireGuard. Everything else is stock OpenWrt,
and its [documentation](https://openwrt.org/docs/start) applies.

To use OPNsense, VyOS or another router instead, see
[Another router](../README.md#another-router) in the README.

## On ESXi, by hand

> **Testing needed.** Nobody has run these steps on ESXi yet. They are written
> from our [ESXi guide](ESXI.md), which was tested on a real ENCS 5412 with ESXi
> 8.0 U3, and from the router VM on Proxmox. Each step says what it should
> achieve and how to check it, so if a command is wrong, you can tell, and do it
> your own way. Please
> [tell us](https://github.com/foureight84/encs5400-almalinux/issues) what you
> had to change.

The tools on this page do not work on ESXi: no `R` key, no `encs-switch-vnet
router`. You build the same thing yourself:

```
device -> GE1/x -> switch -> vSwitchENCS -> ENCS-OpenWRT -> vSwitchWAN -> GE0/0 -> your network or modem
                             (encs-lan)                     (encs-wan)
```

**The one rule:** the router hands out addresses on its first network card. That
card must only ever reach the front ports, and no `GE1/x` port may be cabled to
your own network while the router is on.

**Before you start**, finish [the ESXi guide](ESXI.md) up to step 8. The switch
must be up, `vSwitchENCS` and the port group `encs-lan` must exist, and the front
ports you want must be enabled and saved in `encs-switch-tui`. They are off after
a cold start until something turns them on.

### Step 1: a virtual switch for GE0/0

**Goal:** `GE0/0` gets a virtual switch of its own, with nothing on it but the
router's outside card. It must not join `vSwitchENCS`. ESXi treats two network
ports on one vSwitch as two ways to the same network, and does not pass traffic
from one to the other. Some VMs would then use the wrong one.

First find out which `vmnic` is `GE0/0`. On our 5412 under Proxmox it is PCI
address `0000:02:00.0`, and `GE0/1` is `0000:02:00.1`. The management jack is
`0000:0f:00.0`; **leave that one alone**, or you lose access to ESXi.

```sh
esxcli network nic list                  # find the vmnic at 0000:02:00.0
esxcli network vswitch standard list     # it must not be an uplink of any vSwitch
```

To be sure, unplug the cable in `GE0/0` and see which one goes to `Down`. Then,
with your own number instead of `vmnic0`:

```sh
# a new, empty virtual switch
esxcli network vswitch standard add --vswitch-name=vSwitchWAN
# GE0/0 becomes its way out
esxcli network vswitch standard uplink add --uplink-name=vmnic0 --vswitch-name=vSwitchWAN
# a port group for the router's outside card to plug into
esxcli network vswitch standard portgroup add --portgroup-name=encs-wan --vswitch-name=vSwitchWAN
```

**Check:** `esxcli network vswitch standard list` shows `vSwitchWAN` with one
uplink and the port group `encs-wan`. `vSwitch0` and `vSwitchENCS` look the same
as before.

### Step 2: the OpenWrt disk

**Goal:** the official OpenWrt image as a disk that ESXi can use. OpenWrt has no
ready-made one, so you convert it on a Linux machine with `qemu-img` (package
`qemu-utils`).

```sh
V=25.12.7
F=openwrt-$V-x86-64-generic-ext4-combined.img
curl -fsSLO https://downloads.openwrt.org/releases/$V/targets/x86/64/$F.gz
# must print OK: this is the file we tested with
echo "968ef1e1c9aaa312048a13f175c9fe98de758b304fffa08cb9e61e182fca4821  $F.gz" | sha256sum -c
gunzip $F.gz
# a round size, because VMware disks should be whole megabytes. OpenWrt itself
# keeps using about 100 MB of it, and needs 23
qemu-img resize -f raw $F 1G
# streamOptimized is VMware's format for uploading, not for running
qemu-img convert -f raw -O vmdk -o subformat=streamOptimized $F openwrt-upload.vmdk
```

Copy it to the ESXi host and unpack it there into a disk a VM can run from.
Change `datastore1` if yours has another name:

```sh
scp openwrt-upload.vmdk root@<esxi>:/vmfs/volumes/datastore1/
ssh root@<esxi>
cd /vmfs/volumes/datastore1
mkdir -p encs-openwrt
vmkfstools -i openwrt-upload.vmdk -d thin encs-openwrt/openwrt.vmdk
rm openwrt-upload.vmdk
```

**Check:** the folder holds a small `openwrt.vmdk` and a large
`openwrt-flat.vmdk`.

### Step 3: the VM

**Goal:** a small VM that boots from that disk, with its **first** card on the
front ports and its **second** on `GE0/0`. In the ESXi web page, *Create /
Register VM → Create a new virtual machine*:

| Setting | Value | Why |
|---|---|---|
| Name | `ENCS-OpenWRT` | step 5 finds it by this name, so no spaces |
| Guest OS | Linux, *Other 5.x or later Linux (64-bit)* | only a hint for ESXi |
| CPU, memory | 1 or 2, 256 MB | what we use on Proxmox |
| Hard disk | remove the new one, add *Existing hard disk*, `encs-openwrt/openwrt.vmdk` | |
| SCSI controller | VMware Paravirtual | OpenWrt has this driver built in |
| Network adapter 1 | `encs-lan`, VMXNET 3 | inside, the front ports |
| Network adapter 2 | `encs-wan`, VMXNET 3, **untick *Connect at power on*** | outside. Stays unplugged until step 4 has set it up |
| VM options → Boot → Firmware | **BIOS** | this image does not boot with EFI |

`encs-lan` has no VLAN ID, so the router sees only VLAN 1 of the switch. That
keeps it, and everything behind it, away from the switch's management in VLAN
2363. Do not give it a port group with VLAN ID 4095, which means all of them.

### Step 4: set up OpenWrt

**Goal:** an address range that differs from your own network, and a password. A
fresh OpenWrt has no password, uses `192.168.1.1`, and hands out addresses on its
first card right away.

Unplug everything from `GE1/x`, start the VM, open its console and press ENTER.

```sh
# is the first card really the one on encs-lan? Compare with the MAC addresses
# that ESXi shows for network adapter 1 and 2
cat /sys/class/net/eth0/address      # must be adapter 1
cat /sys/class/net/eth1/address      # must be adapter 2
```

**If they are the other way around, stop.** Swap the two port groups in the VM's
settings, and look again. Then:

```sh
uci -q delete network.lan.ipaddr                 # drop the standard address
uci set network.lan.ipaddr='10.54.0.1/24'        # the router's own, for devices behind it
uci set system.@system[0].hostname='ENCS-OpenWRT'
uci commit                                       # save
passwd                                           # choose a password
reboot
```

To open its web page and SSH from your own network as well, add this rule before
you restart. Use your own range. **Leave it out if `GE0/0` goes to a modem.**

```sh
uci set firewall.encs_manage=rule
uci set firewall.encs_manage.name='Manage from your network'
uci set firewall.encs_manage.src='wan'
uci set firewall.encs_manage.src_ip='192.168.1.0/24'
uci set firewall.encs_manage.proto='tcp'
uci set firewall.encs_manage.dest_port='22 80 443'
uci set firewall.encs_manage.target='ACCEPT'
uci commit firewall
```

After the restart, edit the VM: tick *Connect* and *Connect at power on* for
adapter 2. Then plug your devices back into `GE1/x`.

**Check**, in the console:

```sh
uci get network.lan.ipaddr                       # 10.54.0.1/24
ifstatus wan | grep '"address"'                  # an address from your network or modem
ping -c 3 1.1.1.1                                # the internet
cat /tmp/dhcp.leases                             # devices on GE1/x, with 10.54.0.x
```

From here on, [First login](#first-login) and [Getting to
things](#getting-to-things) apply, except for what they say about the TUI.

### Step 5: start it after the switch

**Goal:** after a power cut, ESXi starts the switch first and the router once the
switch is up. The start-up script from [step 8 of the ESXi
guide](ESXI.md#8-boot-ordering--and-coming-back-from-a-power-cut-on-your-own) does
that for every VM in `START_AFTER`. It does not change an entry that is already
there, so look at what you have, remove it, and add it again with **all** VMs
that need the switch. If your switch VM is not called `encs-switch`, put
`VM="its-name"` in front as well.

```sh
cd /vmfs/volumes/datastore1/encs-esxi
grep START_AFTER /etc/rc.local.d/local.sh        # what is there now
sh encs-esxi-bootstrap remove-hook
START_AFTER="ENCS-OpenWRT" sh encs-esxi-bootstrap install-hook
```

Do not put the router in ESXi's own autostart list as well: it would start before
the switch.

**Check:** `grep START_AFTER /etc/rc.local.d/local.sh` names your VM.

### Going back

Shut down the VM, and take it out of `START_AFTER` as in step 5. To remove the
rest:

```sh
esxcli network vswitch standard portgroup remove --portgroup-name=encs-wan --vswitch-name=vSwitchWAN
esxcli network vswitch standard remove --vswitch-name=vSwitchWAN
```

ESXi cannot connect `GE0/0` to the front ports without a router. What you can do,
**only with the router off**, is run one cable from a `GE1/x` port to your own
network.

### What needs testing

Done: the disk from step 2, unpacked with `qemu-img` instead of `vmkfstools`,
starts on a virtual machine with VMware's disk controller and network cards (QEMU
on Proxmox, 2026-12-31). The cards came up
in the right order, the commands of step 4 worked up to the firewall rule, and the
settings survived a restart. That rule is the one the Proxmox tools use.

| | What to look for |
|---|---|
| Step 1 | Is `GE0/0` at `0000:02:00.0` in ESXi too? Does it get a link, with a cable in its network jack and with an SFP? |
| Step 2 | Does `vmkfstools -i` take the file? |
| Step 3 | Does the VM start with these settings? Is adapter 1 `eth0`? |
| Step 4 | Does a device on `GE1/x` get a `10.54.0.x` address and reach the internet? |
| **Safety** | With the router on, does a device on your **own** network still get its address from your own router only? |
| Step 5 | Does everything come back by itself after the power cord was out for 30 seconds? |
| Modem | Does it work with `GE0/0` straight on a modem? Not tested on Proxmox either |

When you report back, please add your ESXi version and build (`vmware -vl`) and
your ENCS model.
