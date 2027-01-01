#!/usr/bin/env python3
"""Offline tests for encs-switch-vnet - no switch, no host, no network.

This tool writes two things that are expensive to get wrong: the host's
/etc/network/interfaces (a bad stanza costs the switch management VLAN on
the next boot) and te2's VLAN membership (a bad write costs it immediately,
and the only recovery is pulling the AC cord). Everything shaped like that
is a pure function here, so it can be checked without hardware.

What this CANNOT check is whether ifupdown2 likes the stanzas or the
firmware accepts the write. Run it on the box before believing either.

    python3 scripts/64-test-vnet.py [-v]
"""
import contextlib
import importlib.util
import io
import os
import re
import sys
import tempfile
import xml.etree.ElementTree as ET
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
BUNDLE = os.path.join(HERE, "..", "payload", "opt", "encs-host")

VERBOSE = "-v" in sys.argv
FAILURES = []
CHECKS = [0]


def load(name):
    loader = SourceFileLoader(name.replace("-", "_"),
                              os.path.abspath(os.path.join(BUNDLE, name)))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


v = load("encs-switch-vnet")
t = v.t


def check(cond, what):
    CHECKS[0] += 1
    if cond:
        if VERBOSE:
            print(f"  ok   {what}")
    else:
        FAILURES.append(what)
        print(f"  FAIL {what}")


def check_raises(fn, what):
    try:
        fn()
    except Exception:
        check(True, what)
        return
    check(False, what)


# What install.sh leaves behind, plus the Proxmox stanzas it must not touch.
LEGACY = """\
auto lo
iface lo inet loopback

iface enp15s0 inet manual

auto vmbr0
iface vmbr0 inet static
    address 10.0.0.10/24
    gateway 10.0.0.1
    bridge-ports enp15s0
    bridge-stp off
    bridge-fd 0

source /etc/network/interfaces.d/*

auto enp8s0f1np1
iface enp8s0f1np1 inet manual
#X710 backplane link to the Marvell switch ASIC (te2). Not a front port - the GE1/x jacks are behind the switch, not on this NIC.
    mtu 9216

auto sw2363
iface sw2363 inet static
#Marvell switch management VLAN 2363, link-local. encs-switch-tui reaches the ASIC at 169.254.1.0 over this. Not for VMs; do not delete.
    address 169.254.1.1/16
    vlan-raw-device enp8s0f1np1
    vlan-id 2363
    mtu 9216
"""


# The same machine as Proxmox 9 writes it: every NIC has a stanza, so the
# backplane has two - Proxmox's and install.sh's.
PVE = """\
auto lo
iface lo inet loopback

iface nic4 inet manual

auto vmbr0
iface vmbr0 inet static
\taddress 10.0.0.10/24
\tgateway 10.0.0.1
\tbridge-ports nic4
\tbridge-stp off
\tbridge-fd 0

iface nic0 inet manual

iface nic3 inet manual

iface nic5 inet manual

source /etc/network/interfaces.d/*

auto nic5
iface nic5 inet manual
#X710 backplane link
    mtu 9216

auto sw2363
iface sw2363 inet static
    address 169.254.1.1/16
    vlan-raw-device nic5
    vlan-id 2363
    mtu 9216
"""


class FakeHost:
    """The real commands, run against a file in a temp directory."""

    def __init__(self, text):
        self.start = text

    def __enter__(self):
        self.d = tempfile.TemporaryDirectory()
        fakes = {
            "IFACES": os.path.join(self.d.name, "interfaces"),
            "IFACES_NEW": os.path.join(self.d.name, "interfaces.new"),
            "BACKUP_ROOT": os.path.join(self.d.name, "backup"),
            "backplane_nic": lambda strict=True: "nic5",
            "i40e_ports": lambda: ["nic1", "nic5"],
            "uplink_ports": lambda: [("GE0/0", "nic0"), ("GE0/1", "nic3")],
            "iface_exists": lambda n: n in ("nic0", "nic3", "nic4", "nic5"),
            "bridge_members": lambda n: [],
            "mgmt_bridge": lambda: "vmbr0",
            "vm_users": lambda bridge=None: {}, "VMCONF": self.d.name}
        self.real = {k: getattr(v, k) for k in fakes}
        for k, f in fakes.items():
            setattr(v, k, f)
        with open(v.IFACES, "w") as f:
            f.write(self.start)
        return self

    def __exit__(self, *a):
        for k, f in self.real.items():
            setattr(v, k, f)
        self.d.cleanup()

    def text(self):
        with open(v.IFACES) as f:
            return f.read()

    def write(self, text):
        with open(v.IFACES, "w") as f:
            f.write(text)

    def go(self, fn, **kw):
        args = dict(yes=True, reload=False, force=False)
        args.update(kw)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            fn(type("args", (), args)())
        return out.getvalue()


def stanzas(text, name):
    """Live `iface name` definitions - more than one is a broken file."""
    return len(re.findall(rf"^iface {name} ", text, re.M))


def check_exits(fn, needle, what):
    try:
        fn()
    except SystemExit as e:
        check(needle in str(e.code), what)
        return
    check(False, what)


# ========================================================= the stanza file
def test_render():
    print("\n== render_managed")
    out = v.render_managed("enp8s0f1np1", [])
    check("bridge-ports enp8s0f1np1" in out, "the backplane NIC is the bridge port")
    check("bridge-vlan-aware yes" in out, "the bridge is VLAN aware")
    check("bridge-stp off" in out, "host STP off - the ASIC runs its own")
    check("mtu 9216" in out, "jumbo MTU carried through")

    # The management VLAN MUST move to the bridge: a VLAN subinterface of an
    # enslaved NIC receives nothing, and this is the failure that would look
    # like "the switch died" rather than "the config is wrong".
    mgmt = out.split("auto sw2363")[1]
    check("vlan-raw-device swbr0" in mgmt, "sw2363 hangs off the bridge")
    check("vlan-raw-device enp8s0f1np1" not in out,
          "sw2363 does NOT hang off the enslaved NIC")
    check("169.254.1.1/16" in mgmt, "management address preserved")
    check("bridge vlan add dev swbr0 vid 2363 self" in mgmt,
          "the bridge's own VLAN filter lets 2363 up to the host")

    check(out.startswith(v.BEGIN) and out.rstrip().endswith(v.END),
          "the block is bracketed by markers so it can be replaced exactly")
    named = v.render_managed("enp8s0f1np1", [("dmz", "100")])
    check("bridge-ports swbr0.100" in named,
          "a named bridge stacks on the VLAN-aware bridge")
    check(v.parse_vnets(named) == [("dmz", "100")],
          "parse_vnets recovers what render_managed wrote")
    check("bridge vlan add dev swbr0 vid 100 self" in named,
          "the named bridge's VLAN is allowed up to the bridge itself")
    check(v.parse_vnets(v.render_managed("x", [])) == [],
          "no named bridges parses empty")
    # Recovered from the file, not a state file, so init can regenerate
    # without silently dropping bridges someone is already using.
    two = v.render_managed("x", [("dmz", "100"), ("guest", "200")])
    check(v.parse_vnets(two) == [("dmz", "100"), ("guest", "200")],
          "several named bridges round-trip in order")


def test_block_in_the_main_file():
    print("\n== the block in /etc/network/interfaces")
    # Proxmox reads NOTHING but this file - "will NOT read its network
    # configuration from sourced files" is in the header it generates - so a
    # bridge in interfaces.d is one the GUI cannot offer when creating a VM.
    block = v.render_managed("enp8s0f1np1", [])
    added, replaced = v.upsert_block(LEGACY, block)
    check(not replaced, "first time appends")
    check(v.BEGIN in added and v.END in added, "markers land in the file")
    check("iface vmbr0 inet static" in added, "the rest of the file survives")
    check(added.count("10.0.0.10/24") == 1,
          "the management address is untouched, and not duplicated")

    # init runs repeatedly - re-rendering must replace, never stack.
    twice, replaced2 = v.upsert_block(added, block)
    check(replaced2 and twice == added, "second time replaces, byte for byte")
    grown, _ = v.upsert_block(added, v.render_managed("enp8s0f1np1",
                                                      [("dmz", "100")]))
    check(grown.count(v.BEGIN) == 1 and "bridge-ports swbr0.100" in grown,
          "adding a named bridge rewrites the one block")

    back, found = v.remove_block(added)
    check(found and back == LEGACY, "remove_block restores the file exactly")
    check(v.remove_block(LEGACY) == (LEGACY, False),
          "no block to remove is not an error")

    # And the case that WILL happen eventually: the GUI rewrote the file, so
    # PVE dropped our top-level markers while keeping the stanzas.
    no_markers = "\n".join(l for l in added.splitlines()
                            if not l.startswith("#"))
    stripped, gone = v.strip_ifaces(no_markers, {"swbr0", "sw2363"})
    check(sorted(gone) == ["sw2363", "swbr0"],
          "the fallback finds the stanzas by name")
    check("iface swbr0" not in stripped and "iface sw2363" not in stripped,
          "and removes them")
    check("iface vmbr0 inet static" in stripped and "10.0.0.10/24" in stripped,
          "without touching the management bridge")
    check("iface enp15s0 inet manual" in stripped,
          "or any other interface")


def test_comment_out_legacy():
    print("\n== comment_out_legacy")
    new, touched = v.comment_out_legacy(LEGACY, {"enp8s0f1np1", "sw2363", "swbr0"})
    check(sorted(touched) == ["enp8s0f1np1", "sw2363"],
          "only the stanzas we take over are touched")

    # The one thing that must never happen: losing the stanza that carries
    # the host's own management address.
    check("\nauto vmbr0" in new, "vmbr0 stanza left alone")
    check("    address 10.0.0.10/24" in new, "vmbr0's address left alone")
    check("auto lo\niface lo inet loopback" in new, "lo left alone")
    check("source /etc/network/interfaces.d/*" in new, "the source line survives")

    for line in new.splitlines():
        if "169.254.1.1/16" in line or "vlan-raw-device enp8s0f1np1" in line:
            check(line.lstrip().startswith("#"),
                  f"old management line commented: {line.strip()[:40]}")
    check("# auto sw2363" in new, "the old sw2363 stanza is commented")
    check("# auto enp8s0f1np1" in new, "the old backplane stanza is commented")
    # Commented, not deleted - whoever has to undo this at 2am needs to see
    # the address and MTU that were working.
    check("169.254.1.1/16" in new, "the old address is still readable")

    again, touched2 = v.comment_out_legacy(new, {"enp8s0f1np1", "sw2363"})
    check(touched2 == [] and again == new, "idempotent - a second pass is a no-op")


def test_teardown_restores_the_original():
    print("\n== uncomment_legacy (teardown)")
    commented, _ = v.comment_out_legacy(LEGACY, {"enp8s0f1np1", "sw2363"})
    back, restored = v.uncomment_legacy(commented)
    # The strongest statement teardown can make: the file it leaves behind is
    # byte-for-byte the one install.sh produced. Anything less and "undo"
    # becomes "something else that also seems to work".
    check(back == LEGACY, "comment -> uncomment round-trips exactly")
    check(sorted(restored) == ["enp8s0f1np1", "sw2363"],
          "both stanzas are reported as restored")

    untouched, restored2 = v.uncomment_legacy(LEGACY)
    check(untouched == LEGACY and restored2 == [],
          "a file with nothing commented is left alone")

    # Someone who tidied the commented block away gets a fresh stanza rather
    # than a host with no management VLAN at all.
    fresh = v.plain_mgmt_stanzas("enp8s0f1np1")
    check("vlan-raw-device enp8s0f1np1" in fresh,
          "the fallback puts the VLAN back on the bare NIC")
    check("169.254.1.1/16" in fresh and "vlan-id 2363" in fresh,
          "the fallback keeps the address and VLAN id")
    check("bridge" not in fresh, "the fallback mentions no bridge at all")


def test_uplink_lifecycle():
    print("\n== uplink: init, set, change, remove, teardown")
    with FakeHost(PVE) as h:
        h.go(v.cmd_init)
        plain = h.text()
        check("    bridge-ports nic5\n" in plain,
              "init on its own adds no uplink")
        h.go(v.cmd_uplink, port="GE0/0", yes=False)
        check(h.text() == plain, "without --yes nothing is written")

        h.go(v.cmd_uplink, port="GE0/0")
        one = h.text()
        check("    bridge-ports nic5 nic0\n" in one, "GE0/0 joins the bridge")
        port = one.split("auto nic0")[1].split("\nauto ")[0]
        check("bridge-access 1" in port,
              "and carries VLAN 1 only - 2363 must not leave the box")
        check("auto nic0" in one, "and comes up at boot")
        for n in ("nic0", "nic3", "nic5", "swbr0", "sw2363", "vmbr0"):
            check(stanzas(one, n) == 1, f"{n} is defined exactly once")
        check(v.parse_uplinks(one, "nic5") == ["nic0"], "it reads back")

        # The bug this exists for: a second init used to drop the uplink.
        h.go(v.cmd_init)
        check(h.text() == one, "init again changes nothing")

        h.go(v.cmd_uplink, port="ge0/1")
        two = h.text()
        check("    bridge-ports nic5 nic3\n" in two, "GE0/1 replaces GE0/0")
        check("\niface nic0 inet manual\n" in two
              and "auto nic0" not in two, "GE0/0 is a plain NIC again")

        h.go(v.cmd_uplink, port="none")
        check(h.text() == plain, "none returns to exactly what init wrote")

        h.go(v.cmd_uplink, port="GE0/0")
        out = h.go(v.cmd_teardown)
        check(h.text() == PVE, "teardown restores the original, byte for byte")
        check("GE0/0" in out or "nic0" in out, "and says the uplink goes too")


def test_uplink_after_the_gui_rewrote_the_file():
    print("\n== uplink: markers gone")

    def gui(text):
        # PVE drops top-level comments; ones inside a stanza survive.
        out, inside = [], False
        for line in text.splitlines():
            if line.startswith(("auto ", "iface ", "source ")):
                inside = line.startswith("iface ")
            if not line.strip():
                inside = False
            if line.startswith("#") and not inside:
                continue
            out.append(line)
        return "\n".join(out) + "\n"

    with FakeHost(PVE) as h:
        h.go(v.cmd_init)
        h.go(v.cmd_uplink, port="GE0/0")
        h.write(gui(h.text()))
        check(v.BEGIN not in h.text(), "(the markers really are gone)")
        loose = h.text()
        h.go(v.cmd_init)
        check(v.parse_uplinks(h.text(), "nic5") == ["nic0"],
              "init keeps the uplink")
        for n in ("nic0", "nic5", "swbr0", "sw2363"):
            check(stanzas(h.text(), n) == 1, f"{n} is defined exactly once")

        h.write(loose)
        h.go(v.cmd_uplink, port="GE0/1")
        check(v.parse_uplinks(h.text(), "nic5") == ["nic3"]
              and "auto nic0" not in h.text() and stanzas(h.text(), "nic0") == 1,
              "changing it leaves nothing behind on the old port")

        # Teardown used to append to the text it had just cleaned up, so
        # the bridge stayed and the VLAN was defined twice.
        h.write(loose)
        h.go(v.cmd_teardown)
        end = h.text()
        check("swbr0" not in re.sub("#.*", "", end), "teardown removes swbr0")
        check(stanzas(end, "sw2363") == 1 and stanzas(end, "nic5") == 1,
              "with one management VLAN and one backplane stanza left")
        check("vlan-raw-device nic5" in end, "back on the bare NIC")
        check("10.0.0.10/24" in end, "and the management address kept")


def test_uplink_refusals():
    print("\n== uplink: what it will not take")
    with FakeHost(PVE) as h:
        check_exits(lambda: h.go(v.cmd_uplink, port="GE0/0"), "init",
                    "no bridge yet -> says to run init")
        h.go(v.cmd_init)
        before = h.text()
        check_exits(lambda: h.go(v.cmd_uplink, port="nic5"), "switch itself",
                    "the backplane NIC")
        check_exits(lambda: h.go(v.cmd_uplink, port="nic1"), "switch itself",
                    "the other X710 function - te1, a loop inside the box")
        check_exits(lambda: h.go(v.cmd_uplink, port="nope9"), "network card",
                    "a name that is not a NIC")
        check(h.text() == before, "none of them wrote anything")
        h.write(before.replace("iface nic0 inet manual",
                               "iface nic0 inet static\n\taddress 10.9.9.9/24"))
        check_exits(lambda: h.go(v.cmd_uplink, port="GE0/0"), "address",
                    "a port with its own address")
        v.uplink_ports = lambda: []
        check_exits(lambda: h.go(v.cmd_uplink, port="GE0/0"), "cannot tell",
                    "panel names when the I350 cannot be identified")
    check(v.nic_conflict(PVE, "nic4") == "vmbr0 already uses it",
          "the management bridge's own port")
    check(v.nic_conflict(PVE + "\niface nic0.20 inet manual\n", "nic0"),
          "a port with a VLAN on it")
    check(v.nic_conflict(PVE, "nic0") is None, "a free port is accepted")


class RouterWorld(FakeHost):
    """FakeHost plus VMs and live bridges, for switching between modes.

    The live bridges follow the file only when it is reloaded, as on a real
    host. After every command the one rule that matters is checked, from what
    runs and how it is connected and not with the code under test: a running
    router never shares the front ports' bridge with an uplink.
    """
    NET = ("net0: virtio=bc:24:11:00:00:01,bridge=swbr0,tag=1{0}\n"
           "net1: virtio=bc:24:11:00:00:02,bridge=wanbr0{0}\n"
           "scsi0: local-lvm:vm-910-disk-0\n")

    def __init__(self, uplink="GE0/0", vm=True):
        super().__init__(PVE)
        self.uplink, self.vm = uplink, vm

    def __enter__(self):
        super().__enter__()
        self.up, self.live, self.log, self.broken = set(), {}, [], []
        self.cabled, self.fail, self.at = [], set(), {}
        self.vmconf = os.path.join(self.d.name, "vms")
        os.mkdir(self.vmconf)
        fakes = {
            "VMCONF": self.vmconf, "ROUTER_TOOL": "/bin/sh",
            "LOCK": os.path.join(self.d.name, "lock"),
            "iface_exists": lambda n: n in ("nic0", "nic3", "nic4", "nic5",
                                            "swbr0"),
            "bridge_members": self.members,
            "vm_running": lambda i: i in self.up,
            "is_card": lambda n: n.startswith("nic"),
            "qm": self.qm, "run": self.run, "reload_network": self.reload,
            "front_port_state": self.ports, "has_link": lambda n: True,
            "blink_ports": lambda: self.log.append("blink"),
            "cmd_startup": lambda a: self.log.append("order"),
            "router_outside_address": self.address}
        for k, f in fakes.items():
            self.real.setdefault(k, getattr(v, k))
            setattr(v, k, f)
        self.real["run_to_end"] = v.run_to_end
        v.run_to_end = lambda cmd: self.builder(cmd).returncode
        if self.vm:
            self.conf("910")
        self.go(v.cmd_init)
        if self.uplink:
            self.go(v.cmd_uplink, port=self.uplink)
        self.reload()
        self.log.clear()
        return self

    def __exit__(self, *a):
        super().__exit__(*a)

    def step(self, name):
        """One thing done. self.at runs something at that very moment."""
        self.log.append(name)
        if name in self.at:
            self.at.pop(name)()

    def conf(self, vmid, notes="encs-openwrt-router\nMade by", name=None,
             off=True, nets=True):
        with open(os.path.join(self.vmconf, f"{vmid}.conf"), "w") as f:
            f.write("".join(f"#{x}\n" for x in notes.split("\n") if x)
                    + f"name: {name or 'ENCS-OpenWRT'}\nonboot: 0\n"
                    + (self.NET.format(",link_down=1" if off else "")
                       if nets else ""))

    def builder(self, cmd, **kw):
        self.step("build " + " ".join(cmd[1:]))
        if "build" not in self.fail:
            self.conf("910")
        return type("R", (), {"returncode": 1 if "build" in self.fail else 0})

    def members(self, br):
        out = list(self.live.get(br, []))
        if out:
            for i in sorted(self.up):
                out += [f"tap{i}i{n}" for n, b in re.findall(
                    r"^net(\d): .*bridge=(\w+)", self.vmtext(i), re.M)
                    if b == br]
        return out

    def rule(self, when):
        for i in self.up:
            m = re.search(r"^net0: (.*)$", self.vmtext(i), re.M)
            if (m and "bridge=swbr0" in m.group(1)
                    and "link_down" not in m.group(1)
                    and {"nic0", "nic3"} & set(self.live.get("swbr0", []))):
                self.broken.append(f"{i} at {when}")

    def reload(self):
        self.step("reload")
        if "reload" in self.fail:
            self.fail.discard("reload")     # the way back works
            return 1
        if "reload for good" in self.fail:
            return 1
        self.live = {}
        for br in ("swbr0", "wanbr0"):
            m = re.search(rf"^iface {br} .*?bridge-ports ([^\n]*)",
                          self.text(), re.M | re.S)
            if m:
                self.live[br] = m.group(1).split()
        self.rule("reload")
        return 0

    def run(self, cmd):
        if cmd[:2] == ["qm", "status"]:
            return 0, "status: " + ("running" if cmd[2] in self.up
                                    else "stopped")
        return 1, ""

    def qm(self, *cmd):
        self.step(cmd[0])
        what, vmid = cmd[:2]
        if what in self.fail:
            return 1, "it broke"
        if what == "start":
            if "wanbr0" not in self.live:
                return 1, "bridge 'wanbr0' does not exist"
            self.up.add(vmid)
        elif what == "shutdown":
            self.up.discard(vmid)
        elif what == "set":
            text = self.vmtext(vmid)
            for k, val in zip(cmd[2::2], cmd[3::2]):
                text = re.sub(rf"^{k[2:]}: .*$", f"{k[2:]}: {val}", text,
                              flags=re.M)
            with open(os.path.join(self.vmconf, f"{vmid}.conf"), "w") as f:
                f.write(text)
        self.rule(" ".join(cmd))
        return 0, ""

    def address(self, vmid, wait):
        self.step("wait")
        return None if "agent" in self.fail else "192.0.2.7"

    def vmtext(self, vmid="910"):
        return v.read(os.path.join(self.vmconf, f"{vmid}.conf"))

    def ports(self):
        if "switch" in self.fail:
            raise v.t.SwitchError("no answer")
        return ["gi0", "gi1"], ["gi2"], self.cabled

    def router(self, action, **kw):
        a = dict(action=action, wan=None, lan=None, manage_from=None,
                 isolate=False, no_uplink=False)
        a.update(kw)
        return self.go(v.cmd_router, **a)


DIRECT = {"swbr0": ["nic5", "nic0"]}
ROUTED = {"swbr0": ["nic5"], "wanbr0": ["nic0"]}


def quiet_exit(fn):
    try:
        fn()
        return ""
    except SystemExit as e:
        return str(e.code)


def stop_here():
    raise KeyboardInterrupt


def test_router_mode():
    print("\n== router VM: on, off and delete")
    with RouterWorld() as h:
        before = h.text()
        out = h.router("on", yes=False)
        check(h.text() == before and h.log == [] and "Nothing changed" in out,
              "a preview touches nothing")
        check("GE1/2" in out, "and names the ports that stay outside it")
        h.router("on")
        check(h.live == ROUTED,
              "on: GE0/0 is on a bridge of its own, off the front ports'")
        check(h.up == {"910"} and "link_down" not in h.vmtext()
              and "onboot: 1" in h.vmtext(),
              "the router runs, is plugged in, and starts with the host")
        check(h.log == ["reload", "set", "order", "start", "wait", "blink"],
              "the uplink goes before the router starts")
        check(stanzas(h.text(), "nic0") == 1 == stanzas(h.text(), "wanbr0"),
              "one definition of each interface")
        check("disable_ipv6" in h.text(),
              "the host takes no IPv6 address on the outside")
        h.log.clear()
        check("nothing to do" in h.router("on") and h.log == [],
              "on again does nothing")

        # The other commands must neither undo it nor get around it.
        h.go(v.cmd_init)
        check(v.parse_wan(h.text()) == ["nic0"], "init keeps the mode")
        for port in ("GE0/0", "GE0/1"):
            check_exits(lambda: h.go(v.cmd_uplink, port=port), "router off",
                        f"uplink {port} is refused while the router is on")
        check_exits(lambda: h.go(v.cmd_teardown), "router off",
                    "so is teardown")
        check_exits(lambda: h.router("delete"), "in use", "and delete")

        # Proxmox's GUI drops the markers and keeps the stanzas.
        h.write("\n".join(x for x in h.text().splitlines()
                          if not x.startswith("# ")) + "\n")
        check(v.BEGIN not in h.text() and v.parse_wan(h.text()) == ["nic0"],
              "the mode is still known after the GUI rewrote the file")
        h.go(v.cmd_init)
        check(stanzas(h.text(), "wanbr0") == 1 == stanzas(h.text(), "nic0"),
              "and init does not define anything twice")

        h.log.clear()
        h.router("off")
        check(h.live == DIRECT and not h.up, "off: GE0/0 is the uplink again")
        check(h.log == ["shutdown", "set", "reload", "order", "blink"],
              "the router stops before the uplink comes back")
        check(h.vmtext().count("link_down=1") == 2
              and "onboot: 0" in h.vmtext(),
              "it is kept, unplugged, and does not start with the host")
        check("bc:24:11:00:00:01" in h.vmtext()
              and "bc:24:11:00:00:02" in h.vmtext(),
              "its cards keep their addresses")
        h.log.clear()
        check("nothing to do" in h.router("off") and h.log == [],
              "off again does nothing")
        h.router("on", wan="GE0/1")
        check(h.live["wanbr0"] == ["nic3"] and "nic0" not in h.live["swbr0"],
              "on with the other port")
        h.router("on", wan="GE0/0")
        check(h.live == ROUTED and h.up, "and moved from one port to the other")
        h.router("off", no_uplink=True)
        check(h.live == {"swbr0": ["nic5"]}, "off without an uplink")
        h.log.clear()
        h.router("delete")
        check(h.log == ["build remove --yes --id 910"], "delete")
        check(h.broken == [], "the two were never on together")

    with RouterWorld(vm=False) as h:
        h.fail = {"agent"}
        out = h.router("on")
        check(h.log[-3:] == ["wait", "blink", "wait"],
              "a new one is not waited for before the ports are ready")
        check("password is shown above" in out and "https://10.54.0.1" in out,
              "and it ends with where to go and the password")
        h.fail = set()
        real, v.two_sided_guests = v.two_sided_guests, lambda: ["910", "77"]
        try:
            out = h.router("off", yes=False, tui=True)
            check("VM 77" in out and "VM 910 is on" not in out,
                  "off warns about other VMs, not about the one it stops")
            check("Switching to" in out and "--yes" not in out,
                  "the TUI's preview does not talk about --yes")
            out = h.router("off", tui=True)
            check("Switching to" not in out and "Done" in out,
                  "and the plan is not shown twice")
        finally:
            v.two_sided_guests = real

    with RouterWorld(uplink=None, vm=False) as h:
        h.router("on", lan="10.9.0.1/24", manage_from="192.168.1.0/24")
        check(h.log[0] == "build create --yes --lan 10.9.0.1/24 "
                          "--manage-from 192.168.1.0/24" and h.up,
              "the first time it makes the VM, before it touches the network")
        check("exists already" in quiet_exit(
            lambda: h.router("on", lan="10.8.0.1/24")),
              "an address for a VM that exists is not ignored")


def test_router_address():
    print("\n== router VM: its address")
    real = v.run, v.home_network
    routes = ["default via 192.168.1.1 dev vmbr0 onlink",
              "169.254.0.0/16 dev sw2363", "blackhole 10.99.0.0/16",
              "192.168.1.0/24 dev vmbr0 src 192.168.1.57", "172.20.0.0/16 dev x"]
    v.run = lambda cmd: (0, "\n".join(routes))
    v.home_network = lambda: "192.168.1.0/24"
    try:
        for typed, want in (("10.54.0.1/24", "10.54.0.1/24"),
                            ("10.60.0.1", "10.60.0.1/24"),
                            ("10.60.0.0/24", "10.60.0.1/24"),
                            ("192.168.2.254/24", "192.168.2.254/24")):
            check(v.lan_address(typed) == (want, None), f"{typed} is fine")
        for typed, why in (("192.168.1.1/24", "your own router's address"),
                           ("192.168.1.200", "your own network"),
                           ("192.168.0.1/16", "your own network"),
                           ("172.20.3.1/24", "a network this host uses"),
                           ("8.8.8.8/24", "not a private range"),
                           ("10.0.0.1/7", "use /24"), ("10.0.0.1/30", "use /24"),
                           ("10.60.0.255/24", "last address"),
                           ("10.60.0.1/", "not an address"),
                           ("banana", "not an address"), ("-x", "not an address")):
            got = v.lan_address(typed)
            check(got[0] is None and why in got[1], f"{typed}: {why}")
        check(v.lan_default() == "10.54.0.1/24", "10.54.0.1 is the default")
        routes.append("10.54.0.0/24 dev y")
        check(v.lan_default() == "10.154.0.1/24",
              "and when that is taken, the next one that is free")
    finally:
        v.run, v.home_network = real
    with RouterWorld(vm=False) as h:
        run = v.run
        v.run = lambda cmd: ((0, "\n".join(routes)) if cmd[:2] == ["ip", "-4"]
                             else run(cmd))
        try:
            out = quiet_exit(lambda: h.router("on", lan="192.168.1.1/24"))
            check("your own router" in out and h.log == [],
                  "a clash is refused before anything is made")
            h.router("on")
            check("--lan 10.154.0.1/24" in h.log[0],
                  "the free default is the one the VM is made with")
        finally:
            v.run = run


def test_router_mode_failures():
    print("\n== router VM: when a step fails")
    for fail in ("build", "switch", "reload", "set", "start"):
        with RouterWorld(vm=fail != "build") as h:
            before = h.text()
            h.fail = {fail}
            err = quiet_exit(lambda: h.router("on"))
            check("ERROR" in err and not h.up and h.broken == [],
                  f"on, {fail} fails: says so, and no router runs")
            if fail in ("build", "switch", "reload"):
                check(h.text() == before and h.live == DIRECT,
                      "  the front ports are as they were")
            h.fail = set()
            h.router("off")
            check(h.live == DIRECT and h.broken == [],
                  "  off gets back to no router")
    for fail in ("shutdown", "set", "reload"):
        with RouterWorld() as h:
            h.router("on")
            h.fail = {fail}
            err = quiet_exit(lambda: h.router("off"))
            check("ERROR" in err and h.live == ROUTED,
                  f"off, {fail} fails: GE0/0 does not join the front ports")
            h.fail = set()
            h.router("on")
            check(h.up and h.broken == [], "  on brings it back")
    with RouterWorld() as h:
        h.fail = {"reload for good"}
        h.live = {"swbr0": ["nic5"]}
        check("did not work either" in quiet_exit(lambda: h.router("on")),
              "a way back that fails too is not called done")
    with RouterWorld() as h:
        h.cabled = [("gi3", "your router, 192.168.1.1")]
        before = h.text()
        check("Nothing changed" in quiet_exit(lambda: h.router("on"))
              and h.text() == before and h.log == [],
              "a front port cabled to the home network stops it")
    with RouterWorld(uplink=None) as h:
        h.conf("910", off=False)
        h.up = {"910"}          # started by hand in Proxmox
        check_exits(lambda: h.go(v.cmd_uplink, port="GE0/0"), "qm shutdown",
                    "no uplink while a router runs on the front ports")
    with RouterWorld() as h:
        h.write(h.text() + "\nauto wanbr0\niface wanbr0 inet manual\n"
                           "\tbridge-ports nic3\n")
        check(v.parse_wan(h.text()) == [], "somebody else's wanbr0 is theirs")
        check("did not make" in quiet_exit(lambda: h.router("on")),
              "and is not taken over")
        check("wanbr0 already uses it" == v.nic_conflict(h.text(), "nic3"),
              "nor is its port")
        h.go(v.cmd_init)
        check("\nauto wanbr0\n" in h.text(), "nor is it commented out")


def test_router_which_vm():
    """Notes are text anybody can edit, and a clone gets a copy of them."""
    print("\n== router VM: which one it is")
    with RouterWorld() as h:
        h.router("on")
        h.conf("910", notes="my router", off=False)
        check("lost the line" in quiet_exit(lambda: h.router("off"))
              and h.live == ROUTED and h.up == {"910"},
              "off: a running router whose notes were edited stops it")
        check("MISSING" in h.router("status"), "and status does not hide it")
    with RouterWorld() as h:
        h.router("on")
        h.conf("101", name="clone")
        for act in ("off", "on", "delete"):
            check("Take it out" in quiet_exit(lambda: h.router(act))
                  and h.live == ROUTED and h.up == {"910"},
                  f"{act}: a clone with the same notes is not guessed at")
    with RouterWorld(uplink=None) as h:
        h.conf("101", name="clone")
        h.conf("910", off=False)
        h.up = {"910"}
        check("ERROR" in quiet_exit(
            lambda: h.go(v.cmd_uplink, port="GE0/0")),
              "uplink looks at every marked VM, not the first")
    with RouterWorld(vm=False) as h:
        h.conf("100", notes="old box, replaced by encs-openwrt-router",
               name="nas")
        h.up = {"100"}
        before = h.vmtext("100")
        h.router("on")
        check(h.vmtext("100") == before and h.up == {"100", "910"},
              "a VM that only mentions the name is left alone")
    with RouterWorld() as h:
        h.router("on")
        h.conf("200", notes="", name="opnsense", off=False)
        h.up.add("200")
        check("VM 200" in quiet_exit(lambda: h.router("off"))
              and h.live == ROUTED, "off: another router on wanbr0 stops it")
    with RouterWorld() as h:
        h.conf("910", nets=True)
        text = h.vmtext().replace("scsi0: local-lvm:vm-910-disk-0\n", "")
        with open(os.path.join(h.vmconf, "910.conf"), "w") as f:
            f.write(text)
        check("no disk" in quiet_exit(lambda: h.router("on"))
              and h.log == [], "a half-made router is not started")


def test_router_interrupted():
    print("\n== router VM: interrupted, or changed underneath")
    for act, step in (("off", "reload"), ("on", "reload"), ("off", "set")):
        with RouterWorld() as h:
            if act == "off":
                h.router("on")
            h.at = {step: stop_here}    # killed, whatever no_interrupt does
            try:
                h.router(act)
            except KeyboardInterrupt:
                pass
            h.router(act)
            check(h.live == (DIRECT if act == "off" else ROUTED)
                  and bool(h.up) == (act == "on") and h.broken == [],
                  f"{act}, killed at {step}: running it again finishes it")
    with RouterWorld() as h:
        h.router("on")
        h.at = {"reload": stop_here}
        try:
            h.router("off")
        except KeyboardInterrupt:
            pass
        check("PROBLEM" in h.router("status"),
              "status says that the live network is not as the file says")
    with RouterWorld() as h:
        h.router("on")
        h.conf("200", notes="", name="opnsense", off=False)
        h.at = {"set": lambda: h.up.add("200")}
        check("VM 200" in quiet_exit(lambda: h.router("off"))
              and h.live == ROUTED and h.broken == [],
              "off: a router that starts halfway still stops it")
    with RouterWorld() as h:
        h.router("on")
        h.live["swbr0"].append("vxlan7")
        h.router("off")
        check("nic0" in h.live["swbr0"], "a tunnel on swbr0 is not in the way")
    with RouterWorld() as h:
        h.write(h.text().replace("bridge-ports nic5 nic0",
                                 "bridge-ports nic5 nic0 nic3"))
        h.reload()
        check("nothing to do" in h.router("off")
              and h.live["swbr0"] == ["nic5", "nic0", "nic3"],
              "off without a router leaves a second uplink alone")
    with RouterWorld(vm=False) as h:
        h.conf("950", notes="", off=False)
        h.live["wanbr0"], h.up = ["nic3"], {"950"}
        check("put the line" in quiet_exit(lambda: h.router("on"))
              and h.log == [], "on: no second router next to an unknown one")
    with RouterWorld(uplink="GE0/0", vm=False) as h:
        # Their own wanbr0, with a web server on it. Nothing to do with us.
        h.write(h.text() + "\nauto wanbr0\niface wanbr0 inet manual\n"
                           "\tbridge-ports nic9\n")
        h.conf("200", notes="", name="web", nets=False)
        with open(os.path.join(h.vmconf, "200.conf"), "a") as f:
            f.write("net0: virtio=aa,bridge=wanbr0\n")
        h.up = {"200"}
        h.reload()
        check("PROBLEM" not in h.router("status"),
              "somebody's own wanbr0 is no problem")
        h.go(v.cmd_uplink, port="GE0/1")
        check(v.parse_uplinks(h.text(), "nic5") == ["nic3"],
              "and does not stop the uplink from being set")
    with RouterWorld() as h:
        real, v.shutil.copy2 = v.shutil.copy2, lambda *a: (
            _ for _ in ()).throw(OSError("No space left on device"))
        before = h.text()
        try:
            err = quiet_exit(lambda: h.router("on"))
        finally:
            v.shutil.copy2 = real
        check("could not make a backup" in err and h.text() == before
              and not h.up, "no room for a backup: nothing is changed")
    # The real thing: Ctrl+C reaches a command that needs a second to clean up.
    with tempfile.TemporaryDirectory() as d:
        code = (f"import signal\nfrom importlib.machinery import "
                f"SourceFileLoader as L\nimport importlib.util as u\n"
                f"l=L('v',{v.__spec__.origin!r})\n"
                f"m=u.module_from_spec(u.spec_from_loader('v',l))\n"
                f"l.exec_module(m)\n"
                f"signal.signal(signal.SIGINT,signal.default_int_handler)\n"
                f"m.run_to_end(['bash','-c','trap \"sleep 1; touch {d}/clean;"
                f" exit 1\" INT; touch {d}/up; while :; do sleep .1; done'])")
        p = v.subprocess.Popen([sys.executable, "-B", "-c", code],
                               start_new_session=True,
                               stderr=v.subprocess.DEVNULL)
        for _ in range(100):
            if os.path.exists(f"{d}/up"):
                break
            v.time.sleep(.1)
        v.time.sleep(.3)
        os.killpg(p.pid, v.signal.SIGINT)
        p.wait(20)
        check(os.path.exists(f"{d}/clean"),
              "Ctrl+C while the VM is being made lets it clean up")
    with RouterWorld() as h:
        h.at = {"wait": stop_here}
        check("Done" in h.router("on") and h.log[-1] == "blink",
              "Ctrl+C during the wait skips only the wait")
    for act, step in (("on", "build create --yes"), ("off", "shutdown")):
        with RouterWorld(vm=act == "off") as h:
            if act == "off":
                h.router("on")
            mine = lambda: h.write(h.text().replace("10.0.0.10/24",
                                                    "10.0.0.99/24"))
            h.at = {step: mine}
            err = quiet_exit(lambda: h.router(act))
            check("10.0.0.99/24" in h.text() and "changed by something" in err,
                  f"{act}: a change made meanwhile is not overwritten")
            check("ERROR" in err and h.broken == [], "  and it says so")
    with RouterWorld() as h:
        h.router("on")
        h.live["swbr0"].append("nic9")
        check("nic9 is still in swbr0" in h.router("status"),
              "any card left on the front ports' bridge is noticed")
    with RouterWorld() as h:
        h.router("on")
        h.write(h.text().replace("bridge-ports nic5\n",
                                 "bridge-ports nic5 nic3\n"))
        check("way around the router" in h.router("status"),
              "an uplink added in the GUI next to the router is called out")
    with RouterWorld() as h:
        with open(v.LOCK, "w") as held:
            v.fcntl.flock(held, v.fcntl.LOCK_EX)
            check("another encs-switch-vnet" in quiet_exit(
                lambda: h.router("on")) and h.log == [],
                  "two at a time are not possible")
    with RouterWorld() as h:
        before = h.text()
        real, v.os.replace = v.os.replace, lambda *a: (_ for _ in ()).throw(
            OSError("No space left on device"))
        try:
            err = quiet_exit(lambda: h.go(v.cmd_uplink, port="GE0/1"))
        finally:
            v.os.replace = real
        check("did not change it" in err and h.text() == before
              and ".interfaces.encs-new" not in os.listdir(h.d.name),
              "a full disk leaves the old file whole")


def test_router_helpers():
    print("\n== router VM: links and cables")
    posts = []

    class Sw:
        fails = 0

        def login(self): pass
        def logout(self): pass

        def set_port_admin(self, n, up):
            if up and Sw.fails:
                Sw.fails -= 1
                raise v.t.SwitchError("busy")
            posts.append((n, up))

        def macs(self):
            return [{"interfaceName": p, "MACAddress": m, "VLANID": vid}
                    for p, m, vid in (("te2", "aa:bb:cc:00:00:01", "1"),
                                      ("gi5", "AA:BB:CC:00:00:02", "1"),
                                      ("gi3", "AA:BB:CC:00:00:02", "100"))]

        def set_vlan_interface(self, n, **kw):
            posts.append((n, kw))

    acc = lambda vid: {"switchportModeAdmin": "11", "accessPVID": vid}
    port = lambda a, l: {"adminState": a, "linkState": l}
    real = v.t.Switch, v.switch_state, v.home_macs, v.time.sleep
    try:
        v.t.Switch, v.time.sleep = Sw, lambda s: None
        v.switch_state = lambda sw: {
            "ifvlans": {"gi0": acc("1"), "gi1": acc("1"), "gi2": acc("1"),
                        "gi3": acc("100"), "te2": acc("1")},
            "ports": {"gi0": port("1", "1"), "gi1": port("1", "2"),
                      "gi2": port("2", "2"), "gi3": port("1", "1"),
                      "te2": port("1", "1")}}
        with contextlib.redirect_stdout(io.StringIO()):
            v.blink_ports()
        check(posts == [("gi0", False), ("gi0", True)],
              "only live front ports in VLAN 1 restart, never te2")
        posts.clear()
        Sw.fails = 2
        with contextlib.redirect_stdout(io.StringIO()):
            v.blink_ports()
        check(posts[-1] == ("gi0", True), "a port is not left off by one error")
        v.home_macs = lambda: {"aabbcc000001": "a", "aabbcc000002": "b"}
        inside, others, cabled = v.front_port_state()
        check((inside, others) == (["gi0", "gi1", "gi2"], ["gi3"]),
              "ports are sorted by whether they are in VLAN 1")
        check(cabled == [("gi5", "b")],
              "the home router behind a front port is seen, but not behind "
              "te2 or in another VLAN")
        posts.clear()
        with RouterWorld() as h:
            v.front_port_state = lambda: (["gi0"], ["gi3"], [])
            h.router("on")
            rm = lambda **kw: h.go(v.cmd_remove, **dict(dict(
                vlan="100", ports=None, delete=False, no_save=True), **kw))
            check("unplug that cable" in quiet_exit(rm) and posts == [],
                  "remove does not move a cable from home behind the router")
            check("unplug that cable" in quiet_exit(lambda: rm(force=True))
                  and posts == [], "not even with --force")
            h.router("off")
            rm()
            check([p[0] for p in posts] == ["gi3"],
                  "without a router it works as before")
    finally:
        v.t.Switch, v.switch_state, v.home_macs, v.time.sleep = real
    check(v.net_opts("virtio=aa:bb,bridge=swbr0,tag=100,link_down=1", tag="1",
                     link_down=None) == "virtio=aa:bb,bridge=swbr0,tag=1",
          "net options change in place")


def test_uplink_ports():
    print("\n== which NIC is GE0/0")

    def tree(d, nics):
        for name, pci, dev in nics:
            real = os.path.join(d, "pci", pci)
            os.makedirs(real)
            open(os.path.join(real, "vendor"), "w").write("0x8086\n")
            open(os.path.join(real, "device"), "w").write(dev + "\n")
            os.makedirs(os.path.join(d, "net", name))
            os.symlink(real, os.path.join(d, "net", name, "device"))
        return os.path.join(d, "net")

    # As read from the 5412: names do not follow PCI order.
    panel = [("nic0", "0000:02:00.0", "0x1522"),
             ("nic3", "0000:02:00.1", "0x1522"),
             ("nic4", "0000:0f:00.0", "0x1533"),
             ("nic5", "0000:08:00.1", "0x1581")]
    with tempfile.TemporaryDirectory() as d:
        check(v.uplink_ports(tree(d, panel)) == [("GE0/0", "nic0"),
                                                 ("GE0/1", "nic3")],
              "the I350 functions, by PCI address")
    with tempfile.TemporaryDirectory() as d:
        check(v.uplink_ports(tree(d, panel + [
            ("nic7", "0000:05:00.0", "0x1521"),
            ("nic8", "0000:05:00.1", "0x1521")])) == [],
              "a second I350 (a NIM card) -> no guess")
    with tempfile.TemporaryDirectory() as d:
        check(v.uplink_ports(tree(d, panel[2:])) == [], "no I350 -> nothing")


def test_mgmt_comment():
    print("\n== the management-bridge comment")
    c = v.mgmt_comment("swbr0")
    check(c.startswith("#"), "it is a comment line ifupdown2 will keep")
    check("swbr0" in c, "it names where guests should go instead")

    out, changed = v.add_mgmt_comment(LEGACY, "vmbr0", c)
    check(changed, "added to the management bridge's stanza")
    stanza = out.split("auto vmbr0")[1].split("\nsource")[0]
    check(c in stanza, "inside vmbr0's stanza, not somewhere else in the file")
    # The stanza carries this host's address. Labelling it must not disturb
    # a single setting in it.
    for line in ("    address 10.0.0.10/24", "    gateway 10.0.0.1",
                 "    bridge-ports enp15s0"):
        check(line in out, f"vmbr0 keeps {line.strip()}")
    check(len(out.splitlines()) == len(LEGACY.splitlines()) + 1,
          "exactly one line added")

    again, changed2 = v.add_mgmt_comment(out, "vmbr0", c)
    check(again == out and not changed2, "idempotent - never doubles up")

    back, removed = v.remove_mgmt_comment(out, c)
    check(removed and back == LEGACY, "teardown removes it exactly")
    check(v.remove_mgmt_comment(LEGACY, c) == (LEGACY, False),
          "removing one that is not there changes nothing")

    # A host whose default route is not over a bridge gets no comment
    # rather than one on a guessed interface.
    check(v.add_mgmt_comment(LEGACY, None, c) == (LEGACY, False),
          "no management bridge found -> nothing written")
    check(v.add_mgmt_comment(LEGACY, "vmbr9", c) == (LEGACY, False),
          "a bridge with no stanza -> nothing written")

    # Someone else's comment stays, and stays first.
    mine = "#hands off, this is the uplink"
    withtheirs = LEGACY.replace("iface vmbr0 inet static",
                                "iface vmbr0 inet static\n" + mine)
    out2, _ = v.add_mgmt_comment(withtheirs, "vmbr0", c)
    check(out2.index(mine) < out2.index(c),
          "an existing comment is kept above ours")


def test_every_stanza_is_labelled():
    print("\n== interface comments")
    out = v.render_managed("enp8s0f1np1", [("dmz", "100")])
    # Proxmox shows these in the bridge picker when someone adds a VM NIC,
    # which is the moment the difference between vmbr0 and swbr0 matters.
    for iface, needle in (("enp8s0f1np1", "backplane link"),
                          ("swbr0", "lan-net"),
                          ("sw2363", "management VLAN"),
                          ("dmz", "VLAN 100")):
        # Stop at the next stanza or at the closing marker - the END line
        # is a comment too, and it belongs to the block, not to dmz.
        stanza = out.split(f"iface {iface} ")[1].split("\nauto ")[0]
        stanza = stanza.split(v.END)[0]
        comments = [l for l in stanza.splitlines() if l.startswith("#")]
        check(len(comments) == 1, f"{iface} has exactly one comment line")
        check(comments and needle in comments[0],
              f"{iface}'s comment says what it is ({needle})")
        # A '#' line indented like an option is a syntax error to some
        # parsers; PVE writes them flush left and so must we.
        check(comments and not comments[0].startswith(" "),
              f"{iface}'s comment is flush left")

    # install.sh writes the same two stanzas before this tool ever runs, and
    # teardown puts them back. Three copies of the same sentence is two too
    # many places to drift.
    sh = open(os.path.join(BUNDLE, "install.sh")).read()
    check(v.COMMENT_BACKPLANE.lstrip("#") in sh,
          "install.sh writes the same backplane comment")
    check(v.COMMENT_MGMT_VLAN.lstrip("#").replace("2363", "$VLAN") in sh
          or v.COMMENT_MGMT_VLAN.lstrip("#") in sh,
          "install.sh writes the same management-VLAN comment")
    fallback = v.plain_mgmt_stanzas("enp8s0f1np1")
    check(v.COMMENT_BACKPLANE in fallback and v.COMMENT_MGMT_VLAN in fallback,
          "teardown's fallback stanzas keep both comments")


def test_prune_backplane_replay():
    print("\n== pruning the te2 replay file")
    with tempfile.TemporaryDirectory() as d:
        check(v.prune_backplane_replay("100", d) == (None, None),
              "no file is not an error")

        # Two user VLANs: deleting one leaves the other, and the management
        # VLAN is never touched - it is the one this session rides on.
        v.write_backplane_replay("trunkMemberVLANs", "1,100,200,2363", d)
        action, remaining = v.prune_backplane_replay("100", d)
        check(action == "rewritten", "the file is rewritten, not removed")
        check(t.vlan_list_parse(remaining) == {1, 200, 2363},
              "only the deleted VLAN goes")
        body = open(os.path.join(d, "26-backplane-vlans.xml")).read()
        check("200" in body and "2363" in body and "<te2>" not in body,
              "and that is what lands on disk")

        # Down to the firmware defaults: the file has nothing left to say,
        # and a stale one replaying a VLAN nobody has is worse than none.
        action, _ = v.prune_backplane_replay("200", d)
        check(action == "deleted", "the last user VLAN takes the file with it")
        check(not os.path.exists(os.path.join(d, "26-backplane-vlans.xml")),
              "the file is gone")

        # A file that only ever held defaults is removed on first prune.
        v.write_backplane_replay("trunkMemberVLANs", "1,300,2363", d)
        check(v.prune_backplane_replay("300", d)[0] == "deleted",
              "1 and the management VLAN alone are not worth replaying")


def test_startup_plan():
    print("\n== boot ordering")
    check(v.parse_startup("order=2,up=90") == {"order": "2", "up": "90"},
          "startup string parses")
    check(v.parse_startup("1") == {"order": "1"}, "a bare order parses")
    check(v.parse_startup("") == {}, "unset parses to nothing")
    check(v.format_startup({"up": "90", "order": "1"}) == "order=1,up=90",
          "order is written first, the way Proxmox writes it")

    boot = {"onboot": True, "startup": "order=1", "bridges": {"vmbr0"}}
    # Nothing on our bridges yet: the delay would postpone every other guest
    # at boot and buy nobody anything.
    vms = {"900": dict(boot), "5412": {"onboot": True, "startup": "",
                                       "bridges": {"vmbr0"}}}
    check(v.startup_plan(vms, ["swbr0"], "900") == [],
          "no dependents -> no delay is proposed")

    # One guest on swbr0: now both ends need setting.
    vms["901"] = {"onboot": True, "startup": "", "bridges": {"swbr0"}}
    plan = {p[0]: p[2] for p in v.startup_plan(vms, ["swbr0"], "900")}
    # The delay belongs on the BOOTSTRAP VM: qm(1) says up= waits before
    # starting the NEXT guest, so on the dependent VM it would do nothing
    # for that VM at all. This is the whole reason this function exists.
    check(plan.get("900") == "order=1,up=90",
          "the wait goes on the bootstrap VM, not the dependent one")
    check(plan.get("901") == "order=2",
          "the dependent VM only gets an order, no delay")

    # A guest on a named per-VLAN bridge counts exactly the same.
    vms["902"] = {"onboot": True, "startup": "", "bridges": {"dmz"}}
    plan2 = {p[0]: p[2] for p in v.startup_plan(vms, ["swbr0", "dmz"], "900")}
    check(plan2.get("902") == "order=2", "named bridges are covered too")

    # Already correct, and a manual guest, are both left alone.
    vms["903"] = {"onboot": True, "startup": "order=5", "bridges": {"swbr0"}}
    vms["904"] = {"onboot": False, "startup": "", "bridges": {"swbr0"}}
    got = {p[0] for p in v.startup_plan(vms, ["swbr0", "dmz"], "900")}
    check("903" not in got, "a guest already ordered after the bootstrap VM")
    check("904" not in got, "a guest that does not start at boot")

    # Symmetry: the last dependent leaving takes the delay with it, or
    # every other guest pays 90s at every boot for a bridge nothing uses.
    gone = {"900": {"onboot": True, "startup": "order=1,up=90",
                    "bridges": {"vmbr0"}},
            "5412": {"onboot": True, "startup": "", "bridges": {"vmbr0"}}}
    plan4 = {p[0]: p[2] for p in v.startup_plan(gone, ["swbr0"], "900")}
    check(plan4.get("900") == "order=1",
          "no dependents left -> the delay comes back off")
    # But only when it is exactly ours. Someone else's number is theirs.
    gone["900"]["startup"] = "order=1,up=45"
    check(v.startup_plan(gone, ["swbr0"], "900") == [],
          "a delay we did not set is left alone")

    # An existing longer delay is not shortened.
    vms["900"]["startup"] = "order=1,up=120"
    plan3 = {p[0]: p[2] for p in v.startup_plan(vms, ["swbr0"], "900")}
    check("900" not in plan3, "a longer delay already set is left alone")
    check(v.startup_plan(vms, ["swbr0"], None) == [],
          "no bootstrap VM found -> no plan, rather than a guess")


def test_boot_unit_ships_and_is_ordered():
    print("\n== encs-switch-startup.service")
    unit = open(os.path.join(BUNDLE, "encs-switch-startup.service")).read()
    # The entire value of this unit is landing before the guests start. Get
    # the ordering wrong and it fixes the boot AFTER the one that broke.
    check("Before=pve-guests.service" in unit,
          "runs before Proxmox starts the guests")
    check("After=pve-cluster.service" in unit,
          "runs after pmxcfs, or /etc/pve/qemu-server is not there to read")
    check("--fix" in unit and "--quiet" in unit,
          "applies the plan, and only speaks when it changed something")
    # A failure here must never stop guests from booting: bad ordering is a
    # slow network for a minute, a failed dependency is no VMs at all.
    check("SuccessExitStatus=0 1" in unit, "a failure cannot block the guests")

    sh = open(os.path.join(BUNDLE, "install.sh")).read()
    check("encs-switch-startup" in sh, "install.sh enables it")
    rel = open(os.path.join(HERE, "release.sh")).read()
    check(rel.count("encs-switch-startup.service") >= 2,
          "release.sh stages it and lists it in the MANIFEST")


def test_staged_gui_changes():
    print("\n== the Proxmox staging file")
    # The GUI never writes /etc/network/interfaces directly: it stages
    # interfaces.new and copies it over on Apply Configuration. An apply
    # landing between our write and the operator's ifreload would restore
    # the old sw2363 stanza while the bridge in interfaces.d stayed - two
    # definitions of one interface, and no management VLAN.
    real = v.IFACES_NEW
    try:
        with tempfile.TemporaryDirectory() as d:
            v.IFACES_NEW = os.path.join(d, "interfaces.new")
            check(v.staged_gui_changes() is False,
                  "no staging file -> nothing pending")
            open(v.IFACES_NEW, "w").write("auto lo\n")
            check(v.staged_gui_changes() is True,
                  "a staging file is detected")
    finally:
        v.IFACES_NEW = real

    # Every command that writes /etc/network/interfaces has to check.
    with FakeHost(PVE) as h:
        h.go(v.cmd_init)
        before = h.text()
        open(v.IFACES_NEW, "w").write("auto lo\n")
        for fn, kw in ((v.cmd_teardown, {}),
                       (v.cmd_uplink, {"port": "GE0/0"})):
            check_exits(lambda: h.go(fn, **kw), "staged",
                        f"{fn.__name__} refuses while a GUI change is staged")
        check(h.text() == before, "and writes nothing")
        h.go(v.cmd_uplink, port="GE0/0", force=True)
        check(h.text() != before, "--force overrides")
    with FakeHost(PVE) as h:
        open(v.IFACES_NEW, "w").write("auto lo\n")
        check_exits(lambda: h.go(v.cmd_init), "staged",
                    "cmd_init refuses while a GUI change is staged")
        check(h.text() == PVE, "and writes nothing either")



def test_vm_parsing():
    print("\n== parse_vm_nets")
    conf = """\
boot: order=virtio0
memory: 2048
net0: virtio=AA:BB:CC:DD:EE:01,bridge=vmbr0
net1: virtio=AA:BB:CC:DD:EE:02,bridge=swbr0,tag=100
net2: virtio=AA:BB:CC:DD:EE:03,bridge=swbr0
name: test

[snapshot-old]
net1: virtio=AA:BB:CC:DD:EE:02,bridge=swbr0,tag=999
"""
    nets = v.parse_vm_nets(conf)
    check(("net1", "swbr0", "100") in nets, "a tagged vNIC is found")
    check(("net2", "swbr0", None) in nets, "an untagged vNIC has no tag")
    check(("net0", "vmbr0", None) in nets, "other bridges are reported too")
    # Snapshots are appended to the same file and hold stale copies of
    # everything; counting them would report VMs on VLANs nobody is using.
    check(all(tag != "999" for _, _, tag in nets),
          "snapshot sections are ignored")


# ========================================================== switch guards
def test_norm_port():
    print("\n== norm_port")
    for given, want in (("gi0", "gi0"), ("GE1/0", "gi0"), ("ge1/7", "gi7"),
                        ("GE1-3", "gi3"), ("5", "gi5"), (" gi2 ", "gi2")):
        check(v.norm_port(given) == want, f"{given!r} -> {want}")
    for bad in ("gi8", "te2", "GE0/0", "vmbr0", "", "gi"):
        check(v.norm_port(bad) is None, f"{bad!r} refused")


def test_parse_ports():
    print("\n== parse_ports")
    # One parser for --ports and for the interactive picker: a list that is
    # valid on the command line has to stay valid at the prompt.
    check(v.parse_ports("gi0,gi3")[0] == ["gi0", "gi3"], "comma separated")
    check(v.parse_ports("0 3")[0] == ["gi0", "gi3"], "space separated")
    check(v.parse_ports("GE1/0, GE1/7")[0] == ["gi0", "gi7"], "panel names")
    check(v.parse_ports(" gi2 ")[0] == ["gi2"], "surrounding space")
    check(v.parse_ports("gi1,gi1,gi1")[0] == ["gi1"], "duplicates collapse")
    check(v.parse_ports("gi5,gi2")[0] == ["gi5", "gi2"],
          "order is preserved, not sorted")
    for bad, why in (("", "empty"), ("   ", "whitespace only"),
                     ("gi0,te2", "a backplane port"), ("gi9", "out of range"),
                     ("vmbr0", "a host bridge")):
        ports, err = v.parse_ports(bad)
        check(ports is None and err, f"{why} refused with a reason")


def test_check_vlan():
    print("\n== check_vlan")
    check(v.check_vlan("100") is None, "100 is a usable VLAN")
    check(v.check_vlan("4094") is None, "4094 is a usable VLAN")
    # Each of these is a way to lose something: VLAN 1 is not what the caller
    # thinks it is, 2363 is this session, and 2350-2449 is the module fabric
    # that switch_util.py:290 refuses outright.
    check("untagged" in (v.check_vlan("1") or ""),
          "VLAN 1 explains the untagged attachment instead")
    check("management" in (v.check_vlan(t.MGMT_VLAN) or ""),
          "the management VLAN is refused")
    for bad in ("2350", "2400", "2449"):
        check("reserved" in (v.check_vlan(bad) or ""), f"{bad} is reserved")
    check(v.check_vlan("2450") is None, "2450 is just outside the band")
    for bad in ("0", "4095", "abc", "-1"):
        check(v.check_vlan(bad) is not None, f"{bad!r} is not a VLAN id")


def test_carried_on_backplane():
    print("\n== carried_on_backplane")
    trunk = {"switchportModeAdmin": "12",
             "trunkMemberVLANs": "2-2349,2363,2450-4093",
             "trunkNativeVID": "1"}
    ok, how = v.carried_on_backplane(trunk, "100")
    check(ok and "trunk" in how, "a trunk carrying the range carries the VLAN")
    check(v.carried_on_backplane(trunk, "2400")[0] is False,
          "a VLAN outside the trunk list is not carried")
    check(v.carried_on_backplane(trunk, "1")[0] is True,
          "the native VLAN counts as carried")

    gen = {"switchportModeAdmin": "10", "generalTaggedVLANs": "100,200"}
    check(v.carried_on_backplane(gen, "200")[0] is True, "general/tagged carries")
    check(v.carried_on_backplane(gen, "300")[0] is False,
          "general without the tag does not carry")

    acc = {"switchportModeAdmin": "11", "accessPVID": "1"}
    check(v.carried_on_backplane(acc, "100")[0] is False,
          "an access port carries only its own VLAN")
    # Unknown mode returns None, not False: "cannot tell" and "no" lead to
    # different advice, and guessing here would send someone to fix the
    # wrong end.
    check(v.carried_on_backplane({"switchportModeAdmin": "13"}, "100")[0] is None,
          "an unreasonable mode reports unknown rather than guessing")


class FakePost:
    """Records posts; every write in this tool goes through set_vlan_interface."""

    def __init__(self):
        self.bodies = []

    def set_vlan_interface(self, ifname, **kw):
        vals = "".join(f"<{k}>{x}</{k}>" for k, x in sorted(kw.items())
                       if x is not None)
        body = (f"<DeviceConfiguration><VLANInterfaceISList action=\"set\">"
                f"<Entry><interfaceName>{ifname}</interfaceName>{vals}</Entry>"
                f"</VLANInterfaceISList></DeviceConfiguration>")
        self.bodies.append((ifname, kw, body))
        return body


def test_fix_backplane_merges():
    print("\n== fix_backplane")
    sw = FakePost()
    trunk = {"switchportModeAdmin": "12", "trunkMemberVLANs": "2-10,2363"}
    _, (field, merged) = v.fix_backplane(sw, trunk, "100")
    # action="set" replaces the WHOLE list. Sending just the new id would
    # drop te2 out of VLAN 2363 - i.e. out of the session doing the writing.
    check(field == "trunkMemberVLANs", "trunk mode writes the trunk list")
    ids = t.vlan_list_parse(merged)
    check(2363 in ids and 100 in ids and 2 in ids,
          "the existing VLANs survive the merge")
    check(sw.bodies[0][0] == "te2", "the write targets te2")
    check("switchportModeAdmin" not in sw.bodies[0][1],
          "the port's mode is left alone")

    sw = FakePost()
    gen = {"switchportModeAdmin": "10", "generalTaggedVLANs": "2363"}
    _, (field, merged) = v.fix_backplane(sw, gen, "100")
    check(field == "generalTaggedVLANs", "general mode writes the tagged list")
    check(t.vlan_list_parse(merged) == {100, 2363}, "merged, not replaced")

    # An access-mode te2 is not something this can reason about, and the
    # cost of being wrong is a cold power cycle.
    check_raises(lambda: v.fix_backplane(FakePost(), {"switchportModeAdmin": "11"},
                                         "100"),
                 "an access-mode backplane port is refused, not guessed at")


def test_backplane_replay_file():
    print("\n== 26-backplane-vlans.xml")
    with tempfile.TemporaryDirectory() as d:
        f = v.write_backplane_replay("trunkMemberVLANs", "2-10,100,2363", d)
        check(os.path.basename(f) == "26-backplane-vlans.xml",
              "sorts straight after 25-vlan-ports.xml")
        body = open(f).read()
        root = ET.fromstring(body)
        check(root.tag == "DeviceConfiguration", "one DeviceConfiguration")
        table = root.find("VLANInterfaceISList")
        check(table is not None and table.get("action") == "set",
              "one table, action=set")
        check(table.findtext("Entry/interfaceName") == "te2", "te2 only")
        check(table.findtext("Entry/trunkMemberVLANs") == "2-10,100,2363",
              "the merged list is what replays")
        # The empty-value element is what hangs the ASIC until AC is pulled.
        # Nothing this tool writes may contain one.
        for el in root.iter():
            if len(el) == 0 and el.tag != "version":
                check(el.text not in (None, ""),
                      f"<{el.tag}> is not an empty set element")


def main():
    for fn in (test_render, test_block_in_the_main_file,
               test_comment_out_legacy,
               test_teardown_restores_the_original,
               test_uplink_lifecycle,
               test_uplink_after_the_gui_rewrote_the_file,
               test_uplink_refusals, test_uplink_ports, test_mgmt_comment,
               test_router_mode, test_router_address,
               test_router_mode_failures,
               test_router_which_vm, test_router_interrupted,
               test_router_helpers,
               test_every_stanza_is_labelled, test_prune_backplane_replay,
               test_startup_plan, test_boot_unit_ships_and_is_ordered,
               test_staged_gui_changes,
               test_vm_parsing,
               test_norm_port, test_parse_ports, test_check_vlan,
               test_carried_on_backplane,
               test_fix_backplane_merges, test_backplane_replay_file):
        fn()
    print(f"\n{CHECKS[0]} checks, {len(FAILURES)} failed")
    for f in FAILURES:
        print(f"  FAILED: {f}")
    return 1 if FAILURES else 0


if __name__ == "__main__":
    sys.exit(main())
