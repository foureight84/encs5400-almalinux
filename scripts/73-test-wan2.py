#!/usr/bin/env python3
"""Offline tests for Feature B (dual WAN: GE0/0 + GE0/1, main + backup).

Written BEFORE implementing Feature B so every safety rule fails first:
  - Each WAN port gets its own bridge (wanbr0, wanbr1); never both in one.
  - router_off never puts both GE0/0 and GE0/1 into swbr0 together.
  - router_danger covers wanbr1 as well as wanbr0.
  - Overlapping WAN1/WAN2/LAN IP ranges are detected and reported.
  - Upgrading 1-WAN -> 2-WAN never resets/deletes the VM; 2-WAN -> 1-WAN works.
  - router_off -> router_on preserves both WANs.
  - OpenWrt first_boot / wan2-config / wan2-remove / encs-wan-check are valid
    POSIX sh and match cards by MAC address.

    python3 scripts/73-test-wan2.py [-v]
"""
import contextlib
import importlib.util
import io
import os
import re
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BUNDLE = os.path.join(ROOT, "payload", "opt", "encs-host")

VERBOSE = "-v" in sys.argv
FAILURES = []
CHECKS = [0]


def check(cond, what):
    CHECKS[0] += 1
    if cond:
        if VERBOSE:
            print(f"  ok   {what}")
    else:
        FAILURES.append(what)
        print(f"  FAIL {what}")


def load(name):
    loader = SourceFileLoader(name.replace("-", "_") + "_b",
                              os.path.abspath(os.path.join(BUNDLE, name)))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


v = load("encs-switch-vnet")

BASE_PVE = """auto lo
iface lo inet loopback

auto nic4
iface nic4 inet manual

auto vmbr0
iface vmbr0 inet static
    address 192.168.1.57/24
    gateway 192.168.1.1
    bridge-ports nic4
    bridge-stp off
    bridge-fd 0

auto nic5
iface nic5 inet manual
    mtu 9216

auto sw2363
iface sw2363 inet static
    address 169.254.1.1/16
    vlan-raw-device nic5
    vlan-id 2363
    mtu 9216
"""


def quiet_exit(fn):
    try:
        fn()
        return ""
    except SystemExit as e:
        return str(e.code)


def stanza_ports(text, br):
    m = re.search(rf"^iface {re.escape(br)} .*?bridge[-_]ports ([^\n]*)",
                  text, re.M | re.S)
    return m.group(1).split() if m else None


class DualWanWorld:
    def __init__(self, uplink="GE0/0", vm_nets=2):
        self.d = tempfile.TemporaryDirectory()
        self.ifaces = os.path.join(self.d.name, "interfaces")
        self.ifaces_new = os.path.join(self.d.name, "interfaces.new")
        self.vmconf = os.path.join(self.d.name, "vms")
        os.makedirs(self.vmconf)
        self.backups = os.path.join(self.d.name, "backups")
        self.lock = os.path.join(self.d.name, "lock")
        self.live = {}
        self.up = set()
        self.log = []
        self.broken = []
        self.guest_scripts = []
        self.uplink = uplink
        self.vm_nets = vm_nets
        self.saved = {}

    def __enter__(self):
        for attr, val in (
            ("IFACES", self.ifaces),
            ("IFACES_NEW", self.ifaces_new),
            ("VMCONF", self.vmconf),
            ("BACKUP_ROOT", self.backups),
            ("LOCK", self.lock),
            ("ROUTER_TOOL", os.path.join(BUNDLE, "encs-router-vm")),
            ("backplane_nic", lambda strict=True: "nic5"),
            ("uplink_ports", lambda: [("GE0/0", "nic0"), ("GE0/1", "nic3")]),
            ("iface_exists", lambda n: n in ("nic0", "nic3", "nic5", "swbr0",
                                             "sw2363", "vmbr0") or n in self.live),
            ("is_card", lambda n: n in ("nic0", "nic3", "nic5", "nic9")),
            ("link_word", lambda n: "link up"),
            ("mgmt_bridge", lambda: "vmbr0"),
            ("bridge_members", self.members),
            ("reload_network", self.reload),
            ("vm_running", lambda i: i in self.up),
            ("run", self.run),
            ("qm", self.qm),
            ("front_port_state", lambda: (["gi0", "gi7"], ["gi2"], [])),
            ("blink_ports", lambda: self.log.append("blink")),
            ("wait_for_address", lambda i, w: ("192.168.1.49", True)),
            ("cmd_startup", lambda a: self.log.append("order")),
            ("run_to_end", self.builder),
            ("apply_guest_wan2", lambda vmid, w1, w2: (
                self.guest_scripts.append(("add", vmid, w1, w2)), True, None)[1:]),
            ("remove_guest_wan2", lambda vmid: (
                self.guest_scripts.append(("remove", vmid)), True, None)[1:]),
            ("router_outside_addresses", lambda vmid: {
                "net1": ["192.168.1.49/24"],
                "net2": ["192.168.88.10/24"],
            } if "net2:" in self.vmtext(vmid) else {"net1": ["192.168.1.49/24"]}),
        ):
            self.saved[attr] = getattr(v, attr, None)
            if hasattr(v, attr):
                setattr(v, attr, val)

        self.write(BASE_PVE)
        if self.vm_nets:
            self.make_vm("910", nets=self.vm_nets)
        self.go(v.cmd_init)
        if self.uplink:
            self.go(v.cmd_uplink, port=self.uplink)
        self.reload()
        self.log.clear()
        return self

    def __exit__(self, *a):
        for attr, val in self.saved.items():
            if val is not None:
                setattr(v, attr, val)
        self.d.cleanup()

    def write(self, text):
        open(self.ifaces, "w").write(text)

    def text(self):
        return open(self.ifaces).read()

    def vmtext(self, vmid="910"):
        p = os.path.join(self.vmconf, f"{vmid}.conf")
        return open(p).read() if os.path.exists(p) else ""

    def make_vm(self, vmid, nets=2, notes="encs-openwrt-router\nMade by",
                off=True):
        ld = ",link_down=1" if off else ""
        lines = [f"#{x}" for x in notes.split("\n") if x]
        lines += ["name: ENCS-OpenWRT", "onboot: 0",
                  "scsi0: local-lvm:vm-910-disk-0,size=1G",
                  f"net0: virtio=bc:24:11:00:00:01,bridge=swbr0,tag=1{ld}",
                  f"net1: virtio=bc:24:11:00:00:02,bridge=wanbr0{ld}"]
        if nets >= 3:
            lines.append(f"net2: virtio=bc:24:11:00:00:03,bridge=wanbr1{ld}")
        open(os.path.join(self.vmconf, f"{vmid}.conf"), "w").write(
            "\n".join(lines) + "\n")

    def builder(self, cmd):
        self.log.append("build " + " ".join(cmd[1:]))
        nets = 3 if "--wan2" in cmd else 2
        self.make_vm("910", nets=nets)
        return 0

    def members(self, br):
        out = list(self.live.get(br, []))
        if out:
            for i in sorted(self.up):
                out += [f"tap{i}i{n}" for n, b in re.findall(
                    r"^net(\d): .*bridge=(\w+)", self.vmtext(i), re.M)
                    if b == br]
        return out

    def check_safety(self, when):
        if {"nic0", "nic3"} <= set(self.live.get("swbr0", [])):
            self.broken.append(f"BOTH WANs in swbr0 at {when}")
        for br in ("wanbr0", "wanbr1"):
            cards = [x for x in self.live.get(br, []) if x in ("nic0", "nic3")]
            if len(cards) > 1:
                self.broken.append(f"2 WANs in {br} at {when}")
        for i in self.up:
            m = re.search(r"^net0: (.*)$", self.vmtext(i), re.M)
            if (m and "bridge=swbr0" in m.group(1)
                    and "link_down" not in m.group(1)
                    and {"nic0", "nic3"} & set(self.live.get("swbr0", []))):
                self.broken.append(f"router+uplink live at {when}")

    def reload(self):
        self.log.append("reload")
        self.live = {}
        for br in ("swbr0", "wanbr0", "wanbr1"):
            p = stanza_ports(self.text(), br)
            if p is not None:
                self.live[br] = p
        self.check_safety("reload")
        return 0

    def run(self, cmd):
        if cmd[:2] == ["qm", "status"]:
            return 0, "status: " + ("running" if cmd[2] in self.up else "stopped")
        return 1, ""

    def qm(self, *cmd):
        self.log.append(cmd[0])
        what, vmid = cmd[:2]
        if what == "start":
            for n, b in re.findall(r"^net(\d): .*bridge=(\w+)",
                                   self.vmtext(vmid), re.M):
                if b not in self.live:
                    return 1, f"bridge '{b}' does not exist"
            self.up.add(vmid)
        elif what == "shutdown":
            self.up.discard(vmid)
        elif what == "set":
            text = self.vmtext(vmid)
            i = 2
            while i < len(cmd):
                k = cmd[i][2:]
                val = cmd[i + 1]
                i += 2
                if k == "delete":
                    text = re.sub(rf"^{re.escape(val)}: .*\n?", "", text,
                                  flags=re.M)
                elif re.search(rf"^{re.escape(k)}: ", text, re.M):
                    text = re.sub(rf"^{re.escape(k)}: .*$", f"{k}: {val}",
                                  text, flags=re.M)
                else:
                    text = text.rstrip("\n") + f"\n{k}: {val}\n"
            open(os.path.join(self.vmconf, f"{vmid}.conf"), "w").write(text)
        self.check_safety(" ".join(cmd))
        return 0, ""

    def go(self, fn, **kw):
        a = dict(yes=True, reload=True, force=False, tui=False)
        a.update(kw)
        with contextlib.redirect_stdout(io.StringIO()):
            return fn(type("A", (), a)())

    def router(self, action, **kw):
        a = dict(action=action, wan=None, wan2=None, lan=None,
                 manage_from=None, isolate=False, no_uplink=False, uplink=None)
        a.update(kw)
        return self.go(v.cmd_router, **a)


def main():
    print("== separate bridges invariant")
    check(hasattr(v, "WAN2_BRIDGE"), "WAN2_BRIDGE exists")
    check(hasattr(v, "parse_wan_map"), "parse_wan_map exists")
    check(hasattr(v, "subnet_overlap_warnings"),
          "subnet_overlap_warnings exists")
    if not all(hasattr(v, a) for a in ("WAN2_BRIDGE", "parse_wan_map",
                                       "subnet_overlap_warnings")):
        print(f"\n{CHECKS[0]} checks, {len(FAILURES)} failed")
        sys.exit(1)

    rendered = v.render_managed(
        "nic5", [], uplinks=(), wan=[("nic0", "GE0/0"), ("nic3", "GE0/1")])
    check(stanza_ports(rendered, "wanbr0") == ["nic0"],
          "wanbr0 holds only nic0")
    check(stanza_ports(rendered, "wanbr1") == ["nic3"],
          "wanbr1 holds only nic3")
    check(rendered.count("disable_ipv6") == 2,
          "both wanbr0 and wanbr1 disable host IPv6")
    check(v.parse_wan(rendered) == ["nic0", "nic3"],
          "parse_wan returns ordered [nic0, nic3]")
    check(v.parse_wan_map(rendered) == [("wanbr0", "nic0"), ("wanbr1", "nic3")],
          "parse_wan_map returns ordered pairs")

    # After GUI drops BEGIN/END markers
    stripped = "\n".join(x for x in rendered.splitlines()
                         if not x.startswith("# ")) + "\n"
    check(v.parse_wan(stripped) == ["nic0", "nic3"],
          "parse_wan survives GUI stripping BEGIN/END markers")

    # Foreign wanbr1 is NOT parsed as ours and triggers foreign_wan
    foreign = BASE_PVE + "\nauto wanbr1\niface wanbr1 inet manual\n    bridge-ports nic3\n"
    check(v.parse_wan(foreign) == [], "foreign wanbr1 is ignored by parse_wan")
    check(v.foreign_wan(foreign), "foreign_wan detects unmanaged wanbr1")

    # Duplicate WAN NIC, >2 WANs, or colliding bridge names refused
    for bad in ([("nic0", "GE0/0"), ("nic0", "GE0/0")],
                [("nic0", "GE0/0"), ("nic3", "GE0/1"), ("nic9", "nic9")]):
        try:
            v.render_managed("nic5", [], uplinks=(), wan=bad)
            check(False, f"render_managed refuses bad wan list {bad}")
        except ValueError:
            check(True, f"render_managed refuses bad wan list {bad}")

    old_w2 = v.WAN2_BRIDGE
    try:
        v.WAN2_BRIDGE = v.WAN_BRIDGE
        try:
            v.render_managed("nic5", [], uplinks=(), wan=[("nic0", "GE0/0")])
            check(False, "render_managed refuses WAN_BRIDGE == WAN2_BRIDGE")
        except ValueError:
            check(True, "render_managed refuses WAN_BRIDGE == WAN2_BRIDGE")
    finally:
        v.WAN2_BRIDGE = old_w2

    # parse_wan_map edge cases
    dup = rendered + "\nauto wanbr0\niface wanbr0 inet manual\n    bridge-ports nic9\n"
    check(all(br != "wanbr0" for br, _ in v.parse_wan_map(dup)),
          "duplicate wanbr0 stanza excluded from parse_wan_map")
    two_in_one = (BASE_PVE + "\nauto wanbr0\niface wanbr0 inet manual\n"
                  "#GE0/0: Changed by encs-switch-vnet router.\n"
                  "    bridge-ports nic0 nic3\n")
    check(v.parse_wan_map(two_in_one) == [],
          "two ports in one wanbr0 stanza excluded from parse_wan_map")
    empty_managed = (BASE_PVE + "\nauto wanbr0\niface wanbr0 inet manual\n"
                     "#GE0/0: Changed by encs-switch-vnet router.\n"
                     "    bridge-ports none\n")
    check(not v.foreign_wan(empty_managed) and v.parse_wan(empty_managed) == [],
          "managed empty wanbr0 is not falsely flagged as foreign")
    trailing_cmt = (BASE_PVE + "\nauto wanbr0\niface wanbr0 inet manual\n"
                    "    bridge-ports nic0\n\n"
                    "#GE0/1: Changed by encs-switch-vnet router.\n"
                    "auto wanbr1\niface wanbr1 inet manual\n")
    check(v.parse_wan(trailing_cmt) == [],
          "comment after blank line does not taint previous stanza")

    print("== overlap detection & MAC parsing")
    check(v._net_mac("virtio=AA:BB:CC:DD:EE:01,bridge=wanbr0") == "aa:bb:cc:dd:ee:01",
          "_net_mac extracts virtio MAC")
    check(v._net_mac("e1000=AA:BB:CC:DD:EE:02,bridge=wanbr0") == "aa:bb:cc:dd:ee:02",
          "_net_mac extracts non-virtio MAC")
    check(v.subnet_overlap_warnings(
        ["10.54.0.1/24"], {"net1": ["192.168.1.49/24", "192.168.1.50/24"]}
    ) == [], "multiple IPs on same WAN do not self-overlap")
    check(v.subnet_overlap_warnings(
        ["fd00::1/64"], {"net1": ["192.168.1.49/24"], "net2": ["192.168.88.10/24"]}
    ) == [], "mixed IPv4/IPv6 does not raise TypeError")
    check(v.subnet_overlap_warnings(
        ["10.54.0.1/24"], {"net1": ["192.168.1.49/24"], "net2": ["192.168.88.10/24"]}
    ) == [], "distinct subnets produce no overlap warning")
    ov1 = v.subnet_overlap_warnings(
        ["10.54.0.1/24"], {"net1": ["192.168.1.49/24"], "net2": ["192.168.1.80/24"]})
    check(len(ov1) == 1 and "192.168.1.0/24" in ov1[0],
          f"same subnet on WAN1 and WAN2 detected: {ov1}")
    ov2 = v.subnet_overlap_warnings(
        ["10.54.0.1/24"], {"net1": ["10.0.0.5/16"], "net2": ["10.0.1.5/24"]})
    check(len(ov2) == 1, f"nested subnet overlap detected: {ov2}")
    ov3 = v.subnet_overlap_warnings(
        ["192.168.88.1/24"], {"net1": ["192.168.1.49/24"], "net2": ["192.168.88.10/24"]})
    check(len(ov3) == 1 and "LAN" in ov3[0],
          f"WAN2/LAN overlap detected: {ov3}")

    print("== live safety checks (wanbr1)")
    with DualWanWorld(uplink="GE0/0", vm_nets=2) as h:
        # Upgrade existing 1-WAN VM to 2-WAN without deleting/resetting it
        h.router("on", wan="GE0/0", wan2="GE0/1")
        check(h.live == {"swbr0": ["nic5"], "wanbr0": ["nic0"],
                         "wanbr1": ["nic3"]},
              f"upgrade 1->2 puts each WAN on its own bridge: {h.live}")
        check("net2:" in h.vmtext() and "bridge=wanbr1" in h.vmtext(),
              "upgrade adds net2 on wanbr1")
        check("bc:24:11:00:00:01" in h.vmtext()
              and "bc:24:11:00:00:02" in h.vmtext(),
              "upgrade preserves existing net0/net1 MACs")
        check(h.guest_scripts and h.guest_scripts[-1][0] == "add",
              "upgrade configures wan2 inside guest OS")
        check("build" not in " ".join(h.log),
              "upgrade never rebuilds or deletes the VM")
        check(h.broken == [], f"no safety rule broken: {h.broken}")

        # live_problem catches 2 cards in wanbr0
        h.live["wanbr0"].append("nic3")
        check(v.live_problem(h.text(), "nic5") is not None,
              "live_problem catches 2 cards in one WAN bridge")
        h.live["wanbr0"].remove("nic3")

        # uplink refuses both ports while router is on
        for port in ("GE0/0", "GE0/1"):
            check("router off" in quiet_exit(lambda p=port: h.go(v.cmd_uplink, port=p)),
                  f"uplink {port} refused while dual-WAN router is on")

        # router_on refuses same port for wan and wan2
        check("different" in quiet_exit(
            lambda: h.router("on", wan="GE0/0", wan2="GE0/0")),
              "same port for wan and wan2 refused")

        # router_on --wan GE0/1 on active dual-WAN swaps cleanly
        h.router("on", wan="GE0/1")
        check(h.live == {"swbr0": ["nic5"], "wanbr0": ["nic3"],
                         "wanbr1": ["nic0"]},
              f"router_on --wan GE0/1 swaps main and backup cleanly: {h.live}")
        h.router("on", wan="GE0/0")
        check(h.live == {"swbr0": ["nic5"], "wanbr0": ["nic0"],
                         "wanbr1": ["nic3"]},
              "router_on --wan GE0/0 swaps back cleanly")

        # router_off --uplink refuses a conflicting NIC (nic4 on vmbr0)
        saved_pick = v.pick_uplink
        saved_ex = v.iface_exists
        try:
            v.pick_uplink = lambda w, *a: (w, None)
            v.iface_exists = lambda n: n == "nic4" or saved_ex(n)
            check("vmbr0" in quiet_exit(lambda: h.router("off", uplink="nic4")),
                  "router_off --uplink nic4 refused because vmbr0 owns it")
        finally:
            v.pick_uplink = saved_pick
            v.iface_exists = saved_ex

        # router_off with 2 WANs picks ONE port, never both
        h.router("off")
        check(h.live == {"swbr0": ["nic5", "nic0"]},
              f"router_off picks only GE0/0, never both: {h.live}")
        check(h.vmtext().count("link_down=1") == 3,
              "router_off sets link_down=1 on net0, net1, and net2")
        check("wanbr0" not in h.text() and "wanbr1" not in h.text(),
              "router_off removes both wanbr0 and wanbr1")
        check(h.broken == [], f"no safety rule broken on off: {h.broken}")

        # router_on with net2 kept and no second port refuses silent deletion
        saved_ports = v.uplink_ports
        try:
            v.uplink_ports = lambda: [("GE0/0", "nic0")]
            err = quiet_exit(lambda: h.router("on"))
            check("backup card (net2)" in err and "net2:" in h.vmtext(),
                  f"router_on refuses to silently delete net2: {err}")
        finally:
            v.uplink_ports = saved_ports

        # router_on round-trip preserves both WANs when net2 exists
        h.router("on")
        check(h.live == {"swbr0": ["nic5"], "wanbr0": ["nic0"],
                         "wanbr1": ["nic3"]},
              f"router_on restores both WANs when net2 exists: {h.live}")
        check("link_down=1" not in h.vmtext(),
              "router_on clears link_down on all 3 cards")

        # router_off with explicit --uplink GE0/1 picks GE0/1 only
        h.router("off", uplink="GE0/1")
        check(h.live == {"swbr0": ["nic5", "nic3"]},
              f"router_off --uplink GE0/1 picks only GE0/1: {h.live}")

        # router_off --no-uplink puts neither in swbr0
        h.router("on")
        h.router("off", no_uplink=True)
        check(h.live == {"swbr0": ["nic5"]},
              f"router_off --no-uplink keeps swbr0 isolated: {h.live}")

        # Downgrade 2-WAN -> 1-WAN (--wan2 none)
        h.router("on", wan="GE0/0", wan2="none")
        check(h.live == {"swbr0": ["nic5"], "wanbr0": ["nic0"]},
              f"downgrade 2->1 removes wanbr1: {h.live}")
        check("net2:" not in h.vmtext(), "downgrade 2->1 removes net2 from VM")
        check(h.guest_scripts[-1] == ("remove", "910"),
              "downgrade 2->1 cleans up wan2 inside guest OS")
        check(h.broken == [], f"no safety rule broken on downgrade: {h.broken}")

    # router_danger catches guest on wanbr1 even when wanbr0 is empty
    with DualWanWorld(uplink="GE0/0", vm_nets=2) as h:
        h.live["wanbr1"] = ["nic3"]
        h.make_vm("950", nets=3, notes="", off=False)
        h.up.add("950")
        why = v.router_danger()
        check(why is not None and "wanbr1" in why,
              f"router_danger catches running VM on wanbr1: {why}")

    # _guest_run_script JSON error handling
    print("== guest exec reply validation")
    real_sp = v.subprocess.run
    try:
        v.subprocess.run = lambda *a, **k: type(
            "P", (), {"returncode": 0, "stdout": "not-json", "stderr": ""})()
        ok, err = v._guest_run_script("910", "echo hi", wait=0)
        check(not ok and "non-JSON" in (err or ""),
              f"non-JSON rc=0 stdout fails cleanly: {ok} {err}")
        v.subprocess.run = lambda *a, **k: type(
            "P", (), {"returncode": 0, "stdout": '{"exited":0,"pid":42}', "stderr": ""})()
        ok, err = v._guest_run_script("910", "echo hi", wait=0)
        check(not ok and "still running" in (err or ""),
              f"exited=0 reply fails cleanly without claiming success: {ok} {err}")
    finally:
        v.subprocess.run = real_sp

    # encs-router-vm POSIX sh checks for dual-WAN helpers
    print("== encs-router-vm dual-WAN scripts")
    env = dict(os.environ, ENCS_SOURCE_ONLY="1")
    for fn, args in (
        ("first_boot", "bc:24:11:00:00:01 bc:24:11:00:00:02 bc:24:11:00:00:03"),
        ("wan2_config", "BC:24:11:00:00:02 BC:24:11:00:00:03"),
        ("wan2_remove", ""),
        ("wan_check_script", ""),
        ("wan_check_service", ""),
    ):
        r = subprocess.run(
            ["bash", "-c",
             f'. "{os.path.join(BUNDLE, "encs-router-vm")}"; '
             f'lan=10.54.0.1/24 name=ENCS-OpenWRT isolate=0 manage=""; '
             f'{fn} {args}'],
            env=env, capture_output=True, text=True)
        check(r.returncode == 0 and bool(r.stdout.strip()),
              f"encs-router-vm {fn} produces script")
        if r.returncode == 0 and r.stdout.strip():
            sh = subprocess.run(["sh", "-n"], input=r.stdout,
                                capture_output=True, text=True)
            check(sh.returncode == 0,
                  f"encs-router-vm {fn} is valid POSIX sh: {sh.stderr.strip()}")
            if fn in ("first_boot", "wan2_config"):
                check("bc:24:11:00:00:03" in r.stdout and "metric='20'" in r.stdout,
                      f"{fn} matches wan2 by lowercased MAC and sets metric 20")
            if fn == "first_boot":
                check(r.stdout.index("WAN2=") < r.stdout.index("else"),
                      "first_boot nests WAN2 inside LAN&&WAN guard")
            if fn == "wan2_config":
                check("uci -q get network.wan6" in r.stdout,
                      "wan2_config guards network.wan6 under set -e")
                check("return 0;" in r.stdout,
                      "wan2_config nic() exits 0 even when last interface does not match")
            if fn == "wan2_remove":
                check("network.wan.metric" in r.stdout
                      and "/etc/encs-wan-check.conf" in r.stdout,
                      "wan2_remove cleans up wan metric and conf file")
            if fn == "wan_check_script":
                check('@.route[@.target="0.0.0.0" && @.mask=0].nexthop' in r.stdout,
                      "wan_check_script filters specifically for default route")

    # TUI mode prompt fits 80 columns with all 5 options
    print("== TUI 80-col prompt fit")
    tui_src = open(os.path.join(BUNDLE, "encs-switch-tui")).read()
    check('opts["b"] = ("backup", "backup WAN")' in tui_src
          and '"r": ("on", "router")' in tui_src
          and '"x": ("cut", "no uplink")' in tui_src
          and 'opts["d"] = ("delete", "delete")' in tui_src,
          "TUI mode picker uses shortened labels")
    opts = [("r", "router"), ("n", "no router"), ("x", "no uplink"),
            ("b", "backup WAN"), ("d", "delete")]
    rendered_prompt = "mode: " + "  ".join(f"({k}){lbl}" for k, lbl in opts)
    check(len(rendered_prompt) <= 78,
          f"TUI ask_pick prompt fits 78 chars ({len(rendered_prompt)}): {rendered_prompt}")

    print(f"\n{CHECKS[0]} checks, {len(FAILURES)} failed")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
