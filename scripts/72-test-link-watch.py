#!/usr/bin/env python3
"""Offline tests for encs-link-watch - no host, no QEMU, no switch.

Exercises every safety rule, /etc/network/interfaces parsing edge cases,
carrier-reading edge cases, VM-restart recovery, error backoff, multi-WAN
bridge mapping, real AF_UNIX QMP framing, and packaging completeness.

    python3 scripts/72-test-link-watch.py [-v]
"""
import importlib.util
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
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


def load_lw():
    path = os.path.join(BUNDLE, "encs-link-watch")
    if not os.path.exists(path):
        print(f"  FAIL missing {path}")
        sys.exit(1)
    loader = SourceFileLoader("encs_link_watch", path)
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


IFACES_NONE = """
auto nic5
iface nic5 inet manual

auto swbr0
iface swbr0 inet manual
    bridge-ports nic5 nic0
    bridge-vlan-aware yes
"""

IFACES_FOREIGN_WAN = """
auto nic0
iface nic0 inet manual

auto wanbr0
iface wanbr0 inet manual
    bridge-ports nic0
    bridge-stp off
"""

IFACES_ONE_WAN = """
auto nic5
iface nic5 inet manual

auto nic0
iface nic0 inet manual
#GE0/0: outside network of the router VM, the NFVIS wan-br equivalent. The GE1/x front ports are not on it. Changed by encs-switch-vnet router.

auto wanbr0
iface wanbr0 inet manual
#GE0/0: outside network of the router VM, the NFVIS wan-br equivalent. The GE1/x front ports are not on it. Changed by encs-switch-vnet router.
    bridge-ports nic0
    bridge-stp off
    bridge-fd 0

auto swbr0
iface swbr0 inet manual
    bridge-ports nic5
    bridge-vlan-aware yes
"""

IFACES_TWO_WAN = IFACES_ONE_WAN + """
auto nic3
iface nic3 inet manual
#GE0/1: outside network of the router VM, the NFVIS wan-br equivalent. The GE1/x front ports are not on it. Changed by encs-switch-vnet router.

auto wanbr1
iface wanbr1 inet manual
#GE0/1: outside network of the router VM, the NFVIS wan-br equivalent. The GE1/x front ports are not on it. Changed by encs-switch-vnet router.
    bridge-ports nic3
    bridge-stp off
    bridge-fd 0
"""

IFACES_TWO_PORTS_ONE_BR = """
auto wanbr0
iface wanbr0 inet manual
#GE0/0, GE0/1: outside network of the router VM. Changed by encs-switch-vnet router.
    bridge-ports nic0 nic3
"""

CONF_910 = """#encs-openwrt-router
#Made by encs-router-vm.
name: ENCS-OpenWRT
net0: virtio=bc:24:11:aa:bb:01,bridge=swbr0,tag=1
net1: virtio=bc:24:11:aa:bb:02,bridge=wanbr0
"""

CONF_910_LINKDOWN = """#encs-openwrt-router
name: ENCS-OpenWRT
net0: virtio=bc:24:11:aa:bb:01,bridge=swbr0,tag=1
net1: virtio=bc:24:11:aa:bb:02,bridge=wanbr0,link_down=1
"""

CONF_910_TWO_WAN = """#encs-openwrt-router
name: ENCS-OpenWRT
net0: virtio=bc:24:11:aa:bb:01,bridge=swbr0,tag=1
net1: virtio=bc:24:11:aa:bb:02,bridge=wanbr0
net2: virtio=bc:24:11:aa:bb:03,bridge=wanbr1
"""

CONF_910_SWBR_TRAP = """#encs-openwrt-router
name: ENCS-OpenWRT
net0: virtio=bc:24:11:aa:bb:01,bridge=swbr0,tag=1
net1: virtio=bc:24:11:aa:bb:02,bridge=swbr0
"""

CONF_910_NET0_ON_WAN = """#encs-openwrt-router
name: ENCS-OpenWRT
net0: virtio=bc:24:11:aa:bb:01,bridge=wanbr0
"""

CONF_910_TWO_ON_WAN = """#encs-openwrt-router
name: ENCS-OpenWRT
net0: virtio=bc:24:11:aa:bb:01,bridge=swbr0,tag=1
net1: virtio=bc:24:11:aa:bb:02,bridge=wanbr0
net2: virtio=bc:24:11:aa:bb:03,bridge=wanbr0
"""

CONF_SNAP_ONLY = """[snap1]
#encs-openwrt-router
net1: virtio=bc:24:11:aa:bb:02,bridge=wanbr0
"""

CONF_900 = """name: encs-switch
net0: virtio=bc:24:11:00:00:01,bridge=vmbr0
net1: virtio=bc:24:11:00:00:02,bridge=wanbr0
"""


class FakeSys:
    def __init__(self, root):
        self.root = root
        self.ifaces = os.path.join(root, "interfaces")
        self.vmconf = os.path.join(root, "qemu-server")
        self.rundir = os.path.join(root, "run")
        self.netdir = os.path.join(root, "net")
        for d in (self.vmconf, self.rundir, self.netdir):
            os.makedirs(d, exist_ok=True)
        self.write(self.ifaces, IFACES_NONE)

    def write(self, path, text):
        with open(path, "w") as f:
            f.write(text)

    def set_vm(self, vmid, conf, pid=None):
        self.write(os.path.join(self.vmconf, f"{vmid}.conf"), conf)
        pidfile = os.path.join(self.rundir, f"{vmid}.pid")
        if pid is None:
            if os.path.exists(pidfile):
                os.unlink(pidfile)
        else:
            self.write(pidfile, f"{pid}\n")

    def set_nic(self, name, carrier=None, flags="0x1003", oper="up",
                is_bridge=False):
        d = os.path.join(self.netdir, name)
        os.makedirs(d, exist_ok=True)
        self.write(os.path.join(d, "flags"), f"{flags}\n")
        self.write(os.path.join(d, "operstate"), f"{oper}\n")
        bdir = os.path.join(d, "bridge")
        if is_bridge:
            os.makedirs(bdir, exist_ok=True)
        elif os.path.isdir(bdir):
            shutil.rmtree(bdir)
        cpath = os.path.join(d, "carrier")
        if carrier is None:
            if os.path.exists(cpath):
                os.unlink(cpath)
        else:
            self.write(cpath, f"{carrier}\n")


class MockQMP:
    def __init__(self, path, handler=None):
        self.path = path
        self.handler = handler
        self.calls = []
        self.stop = threading.Event()
        self.srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.srv.bind(path)
        self.srv.listen(4)
        self.srv.settimeout(0.1)
        self.thr = threading.Thread(target=self._serve, daemon=True)
        self.thr.start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self._handle(conn)
            finally:
                conn.close()

    def _handle(self, conn):
        conn.settimeout(2)
        if self.handler is not None:
            self.handler(conn, self.calls)
            return
        f = conn.makefile("rwb", buffering=0)
        f.write(b'{"QMP":{"version":{"qemu":{"major":11,"minor":0,"micro":3}},'
                b'"capabilities":[]}}\n')
        while True:
            raw = f.readline()
            if not raw:
                return
            msg = json.loads(raw.decode())
            ex = msg.get("execute")
            if ex == "qmp_capabilities":
                f.write(b'{"event":"DUMMY","data":{}}\n')
                f.write(b'{"event":"DUMMY2","data":{}}\n')
                f.write(b'{"return":{}}\n')
            elif ex == "set_link":
                self.calls.append(msg.get("arguments"))
                f.write(b'{"event":"NIC_RX_FILTER_CHANGED","data":{}}\n')
                f.write(b'{"return":{}}\n')
            else:
                f.write(b'{"error":{"class":"CommandNotFound","desc":"no"}}\n')

    def close(self):
        self.stop.set()
        self.srv.close()
        self.thr.join(timeout=1)


def main():
    lw = load_lw()
    tmp = tempfile.mkdtemp(prefix="encs-lw-test-")
    try:
        fs = FakeSys(tmp)
        sent = []
        fail_next = [0]

        def fake_set_link(sock_path, name, up, timeout=3.0):
            if fail_next[0] > 0:
                fail_next[0] -= 1
                return False, "busy"
            sent.append((os.path.basename(sock_path), name, up))
            return True, None

        w = lw.LinkWatcher(
            ifaces_path=fs.ifaces,
            vmconf_dir=fs.vmconf,
            run_dir=fs.rundir,
            net_dir=fs.netdir,
            set_link_fn=fake_set_link,
            pid_alive_fn=lambda pid: pid in (1111, 2222, 3333),
            resync_interval=10.0,
            log_fn=lambda _msg: None,
        )

        print("== parse_wan_bridges edge cases")
        check(lw.parse_wan_bridges(
            "iface wanbr0 inet manual\n#Changed by encs-switch-vnet router\n"
            "    bridge_ports nic0\n"
        ) == [("wanbr0", "nic0")], "underscore bridge_ports accepted")
        check(lw.parse_wan_bridges(
            "iface wanbr0 inet manual\n#Changed by encs-switch-vnet router\n"
            "    bridge-ports nic0 # GE0/0\n"
        ) == [("wanbr0", "nic0")], "inline # comment stripped")
        check(lw.parse_wan_bridges(
            "iface wanbr0 inet manual\n#Changed by encs-switch-vnet router\n"
            "    bridge-ports \\\n    nic0\n"
        ) == [], "backslash continuation rejected safely")
        check(lw.parse_wan_bridges(
            "iface wanbr0 inet manual\n#Changed by encs-switch-vnet router\n"
            "    bridge-ports nic0\n    bridge-ports nic3\n"
        ) == [], "multiple bridge-ports lines fail closed")
        check(lw.parse_wan_bridges(
            "iface wanbr0 inet manual\n#Changed by encs-switch-vnet router\n"
            "    bridge-ports nic0\n"
            "iface wanbr0 inet6 manual\n    # duplicate\n"
        ) == [], "duplicate iface wanbr0 stanzas fail closed")
        check(lw.parse_wan_bridges(
            "iface wanbr0 inet manual\n#Changed by encs-switch-vnet router\n"
            "    bridge-ports nic0\n"
            "auto\twanbr1\n"
            "iface\twanbr1\tinet manual\n#Changed by encs-switch-vnet router\n"
            "    bridge-ports nic3\n"
        ) == [("wanbr0", "nic0"), ("wanbr1", "nic3")],
            "tab-separated stanza headers parsed cleanly")
        check(lw.parse_wan_bridges(
            "iface wanbr0 inet manual\nChanged by encs-switch-vnet router\n"
            "    bridge-ports nic0\n"
        ) == [], "non-comment marker line does not qualify")

        print("== no-router and foreign bridge safety")
        fs.set_nic("nic0", carrier=0)
        fs.set_vm("910", CONF_910, pid=1111)
        check(w.targets() == [], "no-router mode produces no targets")
        w.sync_once(now=0.0)
        check(sent == [], "no-router mode never calls set_link")

        fs.write(fs.ifaces, IFACES_FOREIGN_WAN)
        check(w.targets() == [], "foreign wanbr0 (missing marker) is ignored")
        w.sync_once(now=1.0)
        check(sent == [], "foreign wanbr0 never calls set_link")

        print("== single-WAN link tracking")
        fs.write(fs.ifaces, IFACES_ONE_WAN)
        fs.set_nic("nic0", carrier=0, flags="0x1003", oper="down")
        t = w.targets()
        check(t == [("910", 1111, "wanbr0", "nic0", "net1")],
              f"single WAN target matched: {t}")
        w.sync_once(now=10.0)
        check(sent == [("910.qmp", "net1", False)],
              f"carrier 0 sends set_link net1 False: {sent}")
        w.sync_once(now=11.0)
        check(len(sent) == 1, "unchanged carrier does not spam QMP")

        fs.set_nic("nic0", carrier=1, flags="0x1003", oper="up")
        w.sync_once(now=12.0)
        check(sent[-1] == ("910.qmp", "net1", True),
              f"carrier 1 sends set_link net1 True: {sent}")

        print("== admin-down, bridge, and missing NIC handling")
        fs.set_nic("nic0", carrier=1, flags="0x1002", oper="down")
        check(lw.read_carrier("nic0", net_dir=fs.netdir) is False,
              "admin-down NIC with stale carrier=1 reads False")
        w.sync_once(now=13.0)
        check(sent[-1] == ("910.qmp", "net1", False),
              "admin-down NIC sets VM link down")

        fs.set_nic("nic0", carrier=None, flags="0x1003", oper="up")
        check(lw.read_carrier("nic0", net_dir=fs.netdir) is None,
              "unreadable carrier with IFF_UP set returns None")

        fs.set_nic("nic0", carrier=1, flags="0x1003", is_bridge=True)
        check(lw.read_carrier("nic0", net_dir=fs.netdir) is None,
              "bridge device is refused as carrier source")

        shutil.rmtree(os.path.join(fs.netdir, "nic0"))
        check(lw.read_carrier("nic0", net_dir=fs.netdir) is None,
              "missing NIC directory returns None")
        before = len(sent)
        w.sync_once(now=14.0)
        check(len(sent) == before, "missing NIC is skipped, no bogus set_link")

        fs.set_nic("nic0", carrier=0, flags="0x1003", oper="down")
        w.sync_once(now=15.0)
        check(len(sent) == before, "matching cached state stays quiet")

        print("== VM restart, missed event, backoff, and stale eviction")
        fs.set_vm("910", CONF_910, pid=2222)
        w.sync_once(now=16.0)
        check(sent[-1] == ("910.qmp", "net1", False),
              "VM restart (new pid) re-syncs even when carrier stayed 0")

        w.sync_once(now=27.0)
        check(sent[-1] == ("910.qmp", "net1", False) and len(sent) == before + 2,
              "periodic resync re-applies state after resync_interval")

        fail_next[0] = 1
        fs.set_nic("nic0", carrier=1, flags="0x1003", oper="up")
        w.sync_once(now=28.0)
        check(len(sent) == before + 2, "failed set_link is not cached")
        w.sync_once(now=28.5)
        check(len(sent) == before + 2, "backoff delays immediate QMP retry")
        w.sync_once(now=31.0)
        check(sent[-1] == ("910.qmp", "net1", True),
              "watcher retries after backoff window expires")

        # Carrier change resets backoff immediately (both back to cached state and new state)
        fail_next[0] = 1
        fs.set_nic("nic0", carrier=0, flags="0x1003", oper="down")
        w.sync_once(now=32.0)
        check(bool(w.backoff), "backoff recorded after failure")
        fs.set_nic("nic0", carrier=1, flags="0x1003", oper="up")
        w.sync_once(now=32.1)
        check(not w.backoff, "returning to already-synced carrier clears backoff")

        w.state.clear()
        fail_next[0] = 1
        fs.set_nic("nic0", carrier=0, flags="0x1003", oper="down")
        w.sync_once(now=33.0)
        check(bool(w.backoff), "backoff recorded on uncached failure")
        before_bc = len(sent)
        fs.set_nic("nic0", carrier=1, flags="0x1003", oper="up")
        w.sync_once(now=33.1)
        check(len(sent) == before_bc + 1 and sent[-1] == ("910.qmp", "net1", True)
              and not w.backoff,
              "carrier change bypasses backoff and calls set_link immediately")

        # Stale last_err/backoff evicted when failing target disappears
        w2 = lw.LinkWatcher(
            ifaces_path=fs.ifaces,
            vmconf_dir=fs.vmconf,
            run_dir=fs.rundir,
            net_dir=fs.netdir,
            set_link_fn=lambda *_a: (False, "down"),
            pid_alive_fn=lambda pid: pid == 2222,
            resync_interval=10.0,
            log_fn=lambda _msg: None,
        )
        w2.sync_once(now=1.0)
        check(bool(w2.last_err) and bool(w2.backoff), "failure recorded")
        fs.write(fs.ifaces, IFACES_NONE)
        w2.sync_once(now=2.0)
        check(not w2.last_err and not w2.backoff and not w2.state,
              "last_err and backoff evicted when target disappears")
        fs.write(fs.ifaces, IFACES_ONE_WAN)

        print("== safety guards")
        fs.set_vm("910", CONF_910_LINKDOWN, pid=2222)
        check(w.targets() == [],
              "net1 with link_down=1 in VM conf is left alone")

        fs.set_vm("910", CONF_910_SWBR_TRAP, pid=2222)
        check(w.targets() == [],
              "net1 on swbr0 is never touched")

        fs.set_vm("910", CONF_910_NET0_ON_WAN, pid=2222)
        check(w.targets() == [],
              "net0 is never touched even if attached to wanbr0")

        fs.set_vm("910", CONF_910_TWO_ON_WAN, pid=2222)
        check(w.targets() == [],
              "two VM NICs on same wanbr0 refused")

        fs.set_vm("910", CONF_SNAP_ONLY, pid=2222)
        check(w.targets() == [],
              "[snap] header on line 1 ignored")

        fs.set_vm("910", CONF_900, pid=2222)
        check(w.targets() == [],
              "unmarked VM (e.g. bootstrap VM 900) is never touched")

        fs.set_vm("910", CONF_910, pid=2222)
        fs.set_vm("911", CONF_910, pid=3333)
        check(w.targets() == [],
              "two running marked routers -> refuses to guess")
        os.unlink(os.path.join(fs.vmconf, "911.conf"))
        os.unlink(os.path.join(fs.rundir, "911.pid"))

        fs.write(fs.ifaces, IFACES_TWO_PORTS_ONE_BR)
        check(w.targets() == [],
              "WAN bridge with 2 physical cards is refused")

        print("== multi-WAN bridge mapping (wanbr0 + wanbr1)")
        fs.write(fs.ifaces, IFACES_TWO_WAN)
        fs.set_vm("910", CONF_910_TWO_WAN, pid=2222)
        fs.set_nic("nic0", carrier=1)
        fs.set_nic("nic3", carrier=0)
        t2 = w.targets()
        check(t2 == [
            ("910", 2222, "wanbr0", "nic0", "net1"),
            ("910", 2222, "wanbr1", "nic3", "net2"),
        ], f"two WAN bridges map independently: {t2}")
        sent.clear()
        w.state.clear()
        w.sync_once(now=100.0)
        check(sent == [
            ("910.qmp", "net1", True),
            ("910.qmp", "net2", False),
        ], f"two WAN links synced independently: {sent}")
        conf_path = os.path.join(fs.vmconf, "910.conf")
        check(open(conf_path).read() == CONF_910_TWO_WAN,
              "watcher never modifies VM config file")

        print("== real AF_UNIX QMP framing")
        sock_path = os.path.join(tmp, "mock.qmp")
        srv = MockQMP(sock_path)
        try:
            ok, err = lw.qmp_set_link(sock_path, "net1", False, timeout=2.0)
            check(ok and err is None,
                  f"qmp_set_link succeeds with multiple async events: {ok} {err}")
            check(srv.calls == [{"name": "net1", "up": False}],
                  f"QMP received exact payload: {srv.calls}")
            ok2, _ = lw.qmp_set_link(sock_path, "net1", True, timeout=2.0)
            check(ok2 and srv.calls[-1] == {"name": "net1", "up": True},
                  "qmp_set_link up=True succeeds")
        finally:
            srv.close()

        # Non-dict JSON greeting
        sock_bad = os.path.join(tmp, "mock-bad.qmp")
        srv_bad = MockQMP(sock_bad, handler=lambda c, _: c.sendall(b"null\n"))
        try:
            ok, err = lw.qmp_set_link(sock_bad, "net1", False, timeout=1.0)
            check(not ok and "greeting" in (err or ""),
                  f"non-dict JSON greeting rejected cleanly: {ok} {err}")
        finally:
            srv_bad.close()

        # Error on qmp_capabilities and non-dict error value
        def _caps_err(c, _):
            c.sendall(b'{"QMP":{"capabilities":[]}}\n')
            c.recv(1024)
            c.sendall(b'{"error":"oops"}\n')

        sock_cerr = os.path.join(tmp, "mock-cerr.qmp")
        srv_cerr = MockQMP(sock_cerr, handler=_caps_err)
        try:
            ok, err = lw.qmp_set_link(sock_cerr, "net1", False, timeout=1.0)
            check(not ok and err == "oops",
                  f"non-dict qmp_capabilities error handled: {ok} {err}")
        finally:
            srv_cerr.close()

        # Event flood stops cleanly at MAX_QMP_EVENTS
        def _flood(c, _):
            try:
                c.sendall(b'{"QMP":{"capabilities":[]}}\n')
                c.recv(1024)
                for _i in range(40):
                    c.sendall(b'{"event":"SPAM","data":{}}\n')
            except OSError:
                pass

        sock_flood = os.path.join(tmp, "mock-flood.qmp")
        srv_flood = MockQMP(sock_flood, handler=_flood)
        try:
            ok, err = lw.qmp_set_link(sock_flood, "net1", False, timeout=1.0)
            check(not ok and "events" in (err or ""),
                  f"event flood bounded cleanly: {ok} {err}")
        finally:
            srv_flood.close()

        ok, err = lw.qmp_set_link(os.path.join(tmp, "missing.qmp"),
                                  "net1", False, timeout=1.0)
        check(not ok and err, "missing QMP socket fails cleanly")

        print("== packaging")
        unit = open(os.path.join(BUNDLE, "encs-link-watch.service")).read()
        install_sh = open(os.path.join(BUNDLE, "install.sh")).read()
        release_sh = open(os.path.join(ROOT, "scripts", "release.sh")).read()
        readme = open(os.path.join(ROOT, "README.md")).read()
        bundle_readme = open(os.path.join(BUNDLE, "README")).read()
        tui = open(os.path.join(BUNDLE, "encs-switch-tui")).read()
        check("Wants=pve-cluster.service" in unit,
              "service unit Wants=pve-cluster.service")
        check("encs-link-watch" in install_sh, "install.sh installs encs-link-watch")
        check("encs-link-watch.service" in release_sh
              and "systemctl enable --now encs-link-watch" in release_sh,
              "release.sh stages, lists, and prints upgrade steps for encs-link-watch")
        check("scp encs-switch-tui encs-switch-api encs-switch-vnet encs-router-vm encs-link-watch" in readme
              and "systemctl enable --now encs-link-watch" in readme,
              "README.md includes encs-link-watch in manual update and scp")
        check("encs-link-watch" in bundle_readme
              and "encs-link-watch.service" in bundle_readme,
              "bundle README lists encs-link-watch and its service")
        check("encs-link-watch.service" in tui,
              "encs-switch-tui _post_update enables it")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{CHECKS[0]} checks, {len(FAILURES)} failed")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
