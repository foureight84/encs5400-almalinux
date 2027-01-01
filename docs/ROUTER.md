# The router VM

How to put a router between the front ports and your network, the way Cisco's
NFVIS did it, and how to take it out again. The router is
[OpenWrt](https://openwrt.org) in a small Proxmox VM called `ENCS-OpenWRT`. The
tools download it, set it up and start it.

Proxmox only. You need the host tools 0.2.5-rc4 or newer, the `swbr0` bridge
(`n` in the TUI's vnet view), and internet on the Proxmox host the first time.

- [Do you need it?](#do-you-need-it)
- [Set it up](#set-it-up)
- [First login](#first-login)
- [Getting to things](#getting-to-things)
- [Go back to no router](#go-back-to-no-router)
- [Good to know](#good-to-know)
- [OpenWrt version and upgrades](#openwrt-version-and-upgrades)
- [When something is wrong](#when-something-is-wrong)
- [From a shell](#from-a-shell)
- [How it works](#how-it-works)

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
| `--wan GE0/1` | which port it gets. Works at any time |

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
