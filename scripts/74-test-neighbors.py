#!/usr/bin/env python3
"""Offline tests for Feature C (LLDP/CDP neighbours).

Uses the exact XML captured from the live ENCS 5412 on 2027-01-01 (with
synthetic probe values). Checks:
  - XML parsing for LLDPMEDNeighborList (including nested MngAddrList),
    LLDPNeighborDot3List, and CDPNeighborList (including addr=ffffffff).
  - Capability bitstring decoders matching the 5412's LSB-first format.
  - Sanitization of control chars / ANSI escape codes / oversized names.
  - Redaction helper hides MACs, IPs, names, and serial numbers.
  - Raw wire frame parsers (parse_lldp_frame, parse_cdp_frame) for GE0/x,
    including truncated/malformed frames.
  - fetch_neighbors and detail view tolerate empty lists, missing tables,
    and malicious strings.

    python3 scripts/74-test-neighbors.py [-v]
"""
import importlib.util
import os
import struct
import sys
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


loader = SourceFileLoader("encs_switch_tui_c",
                          os.path.join(BUNDLE, "encs-switch-tui"))
spec = importlib.util.spec_from_loader(loader.name, loader)
t = importlib.util.module_from_spec(spec)
loader.exec_module(t)

REAL_LLDP_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<ResponseData><DeviceConfiguration><version>1.0</version>
<LLDPMEDNeighborList type="section">
<NeighborEntry>
<interfaceID>50</interfaceID>
<interfaceType>1</interfaceType>
<interfaceName>te2</interfaceName>
<neighborID>1</neighborID>
<deviceIDSubtype>4</deviceIDSubtype>
<deviceID>02:54:00:cc:dd:ee</deviceID>
<advertisedPortIDSubtype>5</advertisedPortIDSubtype>
<advertisedPortID>nic5</advertisedPortID>
<TTL>55</TTL>
<portDescription>ENCS Probe Port</portDescription>
<systemName>encs-probe-lldp</systemName>
<systemDescription>ENCS5400 test sender</systemDescription>
<systemCapabilitiesSupported>0010100000000000</systemCapabilitiesSupported>
<systemCapabilitiesEnabled>0010100000000000</systemCapabilitiesEnabled>
<MACPHYAOperationalMAUType>30</MACPHYAOperationalMAUType>
<MEDDeviceType>4</MEDDeviceType>
<InvntryMfrName>Acme</InvntryMfrName>
<InvntryModelName>Sw-1</InvntryModelName>
<InvntrySerNo>SN12345</InvntrySerNo>
<MngAddrList>
<AddrEntry>
<addrSubtype>1</addrSubtype>
<addr>192.0.2.1</addr>
</AddrEntry>
</MngAddrList>
</NeighborEntry>
</LLDPMEDNeighborList>
</DeviceConfiguration><ActionStatus><requestURL>LLDPMEDNeighborList</requestURL><statusCode></statusCode></ActionStatus></ResponseData>"""

REAL_DOT3_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<ResponseData><DeviceConfiguration><version>1.0</version>
<LLDPNeighborDot3List type="section">
<NeighborEntry>
<interfaceName>te2</interfaceName>
<interfaceType>1</interfaceType>
<interfaceID>50</interfaceID>
<neighborID>1</neighborID>
<pwrClass>4</pwrClass>
<pwrPseAllocatedPowerValue>255</pwrPseAllocatedPowerValue>
<pwrPdRequestedPowerValue>255</pwrPdRequestedPowerValue>
<maxFrmSize>9216</maxFrmSize>
</NeighborEntry>
</LLDPNeighborDot3List>
</DeviceConfiguration><ActionStatus><requestURL>LLDPNeighborDot3List</requestURL><statusCode></statusCode></ActionStatus></ResponseData>"""

REAL_CDP_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<ResponseData><DeviceConfiguration><version>1.0</version>
<CDPNeighborList type="section">
<Entry>
<interfaceName>te2</interfaceName>
<interfaceType>1</interfaceType>
<interfaceID>50</interfaceID>
<remDeviceIndex>2</remDeviceIndex>
<remDeviceID>encs-probe-cdp</remDeviceID>
<TTL>57</TTL>
<capability>11010000000000000000000000000000</capability>
<platform>ENCS-5412!</platform>
<remPortID>nic5</remPortID>
<remOSVer>ENCS Probe OS 1.0!</remOSVer>
<addrType>65535</addrType>
<addr>ffffffff</addr>
<remCDPVer>2</remCDPVer>
<remSysName></remSysName>
<nativeVLANID>1</nativeVLANID>
<duplex>3</duplex>
<VTPMgmtDomain>vtp0</VTPMgmtDomain>
<powerConsumption>0</powerConsumption>
<AddressList></AddressList>
</Entry>
</CDPNeighborList>
</DeviceConfiguration><ActionStatus><requestURL>CDPNeighborList</requestURL><statusCode></statusCode></ActionStatus></ResponseData>"""

EMPTY_XML = """<?xml version="1.0" encoding="UTF-8" ?>
<ResponseData><DeviceConfiguration><version>1.0</version>
<CDPNeighborList type="section"></CDPNeighborList>
</DeviceConfiguration><ActionStatus><requestURL>CDPNeighborList</requestURL><statusCode></statusCode></ActionStatus></ResponseData>"""


class FakeSwitch(t.Switch):
    def __init__(self, mapping):
        self.mapping = mapping

    def get(self, table):
        if table not in self.mapping:
            raise t.SwitchError(f"no table {table}")
        return self.mapping[table]


def make_lldp_frame(src=b"\x02\x54\x00\x11\x22\x33", name=b"mikrotik\x1b[31m!"):
    def tlv(tp, val):
        return struct.pack("!H", ((tp & 0x7f) << 9) | (len(val) & 0x1ff)) + val
    body = (
        tlv(1, b"\x04" + src) +
        tlv(2, b"\x05ether1") +
        tlv(3, struct.pack("!H", 120)) +
        tlv(4, b"uplink port") +
        tlv(5, name) +
        tlv(6, b"RouterOS 7.16") +
        tlv(7, struct.pack("!HH", 0x0014, 0x0014)) +
        tlv(8, b"\x05\x01\xc0\xa8\x58\x01\x02\x00\x00\x00\x00\x00") +
        tlv(0, b"")
    )
    return b"\x01\x80\xc2\x00\x00\x0e" + src + b"\x88\xcc" + body


def make_cdp_frame(src=b"\x02\x54\x00\x44\x55\x66", dev=b"core-sw\x07"):
    def tlv(tp, val):
        return struct.pack("!HH", tp, 4 + len(val)) + val
    tlvs = (
        tlv(0x0001, dev) +
        tlv(0x0002, struct.pack("!IBBBH4s", 1, 1, 1, 0xcc, 4, b"\xc0\x00\x02\x09")) +
        tlv(0x0003, b"Gi1/0/1") +
        tlv(0x0004, struct.pack("!I", 0x0000000b)) +
        tlv(0x0005, b"IOS 15.2") +
        tlv(0x0006, b"WS-C2960X") +
        tlv(0x000a, struct.pack("!H", 10))
    )
    hdr = struct.pack("!BBH", 2, 180, 0) + tlvs
    llc = b"\xaa\xaa\x03\x00\x00\x0c\x20\x00"
    pay = llc + hdr
    return b"\x01\x00\x0c\xcc\xcc\xcc" + src + struct.pack("!H", len(pay)) + pay


def main():
    for attr in ("clean_text", "lldp_caps", "cdp_caps", "parse_lldp_frame",
                 "parse_cdp_frame", "fetch_neighbors", "redact_neighbor"):
        check(hasattr(t, attr), f"encs-switch-tui defines {attr}")
    if FAILURES:
        print(f"\n{CHECKS[0]} checks, {len(FAILURES)} failed")
        sys.exit(1)

    print("== clean_text and redaction")
    check(t.clean_text("ap\x1b[31m-1\x00\n\t ok\u202e") == "ap-1 ok",
          "clean_text strips ANSI escapes, control chars, and BiDi overrides")
    check(t.clean_text("a\x1bPfoo\x1b\\b\x9b31mc") == "abc",
          "clean_text strips DCS and 8-bit CSI sequences")
    check(len(t.clean_text("x" * 200, maxlen=32)) == 32,
          "clean_text truncates oversized strings")
    check(t.clean_text(None) == "", "clean_text handles None")
    red = t.redact_neighbor({
        "device": "SecretAP", "deviceID": "02:54:00:cc:dd:ee",
        "remote": "ether1-secret", "mgmtIP": "192.168.1.99",
        "mgmtAddrs": ["192.168.1.99"], "platform": "SecretOS 7.16",
        "mfr": "SecretVendor", "sysDesc": "SecretHost kernel",
        "serial": "SN12345", "port": "GE1/0", "proto": "LLDP"})
    for leak in ("SecretAP", "02:54:00:cc:dd:ee", "ether1-secret",
                 "192.168.1.99", "SecretOS", "SecretVendor", "SecretHost",
                 "SN12345"):
        check(leak not in str(red), f"redact_neighbor hides {leak}")
    check(red["port"] == "GE1/0", "redact_neighbor keeps local port")

    print("== capability decoders")
    check(t.lldp_caps("0010100000000000") == "bridge, router",
          f"lldp_caps decodes real 5412 bitstring: {t.lldp_caps('0010100000000000')}")
    check(t.cdp_caps("11010000000000000000000000000000") == "router, tb-bridge, switch",
          f"cdp_caps decodes real 5412 bitstring: {t.cdp_caps('11010000000000000000000000000000')}")
    check(t.lldp_caps("") == "" and t.cdp_caps("") == "",
          "empty capability strings return empty")

    print("== switch XML parsing (real 5412 schema)")
    sw = FakeSwitch({
        "LLDPMEDNeighborList": REAL_LLDP_XML,
        "LLDPNeighborDot3List": REAL_DOT3_XML,
        "CDPNeighborList": REAL_CDP_XML,
    })
    data = t.fetch_neighbors(sw)
    rows, extra = data["rows"], data["extra"]
    check(len(rows) == 2, f"both LLDP and CDP rows returned: {len(rows)}")
    lldp_r = next(r for r in rows if r["proto"] == "LLDP")
    cdp_r = next(r for r in rows if r["proto"] == "CDP")
    check(lldp_r["port"] == "te2" and lldp_r["device"] == "encs-probe-lldp",
          f"LLDP port and device parsed: {lldp_r}")
    check(lldp_r["mgmtIP"] == "192.0.2.1",
          f"nested MngAddrList IP extracted: {lldp_r}")
    check(lldp_r["remote"] == "nic5" and lldp_r["maxFrmSize"] == "9216",
          f"LLDP enriched with Dot3 maxFrmSize: {lldp_r}")
    check(cdp_r["device"] == "encs-probe-cdp" and cdp_r["mgmtIP"] == "",
          f"CDP device parsed and addr=ffffffff suppressed: {cdp_r}")
    check(cdp_r["platform"] == "ENCS-5412!" and cdp_r["nativeVLAN"] == "1",
          f"CDP platform and native VLAN parsed: {cdp_r}")

    # Missing tables & empty lists
    rows_e = t.fetch_neighbors(FakeSwitch({"CDPNeighborList": EMPTY_XML}))["rows"]
    check(rows_e == [], "missing LLDP/Dot3 + empty CDP returns [] cleanly")

    # Malicious control characters (valid XML 1.0 escape AND invalid &#7; XML)
    evil_xml = REAL_LLDP_XML.replace("encs-probe-lldp", "evil&#27;[2Jbox")
    rows_evil = t.fetch_neighbors(FakeSwitch({"LLDPMEDNeighborList": evil_xml}))["rows"]
    check(rows_evil and "\x1b" not in rows_evil[0]["device"],
          f"ANSI stripped from switch XML: {rows_evil}")
    bad_xml = REAL_LLDP_XML.replace("encs-probe-lldp", "evil&#7;box")
    rows_bad = t.fetch_neighbors(FakeSwitch({"LLDPMEDNeighborList": bad_xml}))["rows"]
    check(rows_bad and rows_bad[0]["device"] == "evilbox" and "\x07" not in rows_bad[0]["device"],
          f"invalid XML 1.0 control ref stripped safely: {rows_bad}")
    broken_xml = "<ResponseData><unclosed"
    rows_brk = t.fetch_neighbors(FakeSwitch({"LLDPMEDNeighborList": broken_xml}))["rows"]
    check(rows_brk == [], "unclosed/corrupt XML returns [] without crashing")

    print("== raw wire frame parsers (GE0/x)")
    f_lldp = make_lldp_frame()
    pl = t.parse_lldp_frame(f_lldp, "nic3")
    check(pl is not None and pl["proto"] == "LLDP" and pl["ifname"] == "nic3",
          f"parse_lldp_frame parses LLDP: {pl}")
    check(pl["device"] == "mikrotik!" and "\x1b" not in pl["device"],
          f"parse_lldp_frame sanitizes device name: {pl}")
    check(pl["mgmtIP"] == "192.168.88.1" and pl["remote"] == "ether1",
          f"parse_lldp_frame extracts IP and port ID: {pl}")
    check(t.parse_lldp_frame(b"\x01\x02", "nic0") is None,
          "truncated LLDP frame ignored")
    check(t.parse_lldp_frame(f_lldp[:20], "nic0") is None,
          "truncated LLDP TLV ignored")
    # Missing mandatory TLVs rejected
    check(t.parse_lldp_frame(
        b"\x01\x80\xc2\x00\x00\x0e\x02\x54\x00\x11\x22\x33\x88\xcc\x00\x00",
        "nic0") is None, "LLDP frame without mandatory TLVs rejected")
    # Port ID subtype 3 = MAC, Chassis ID subtype 5 = netaddr
    check(t._decode_lldp_id(b"\x03\xaa\xbb\xcc\xdd\xee\xff", is_port=True) == "aa:bb:cc:dd:ee:ff",
          "LLDP Port ID subtype 3 decoded as MAC")
    check(t._decode_lldp_id(b"\x05\x01\xc0\x00\x02\x05", is_port=False) == "192.0.2.5",
          "LLDP Chassis ID subtype 5 decoded as IPv4")

    f_cdp = make_cdp_frame()
    pc = t.parse_cdp_frame(f_cdp, "nic0")
    check(pc and pc["proto"] == "CDP" and pc["device"] == "core-sw"
          and pc["mgmtIP"] == "192.0.2.9" and pc["remote"] == "Gi1/0/1"
          and pc["platform"] == "WS-C2960X" and pc["nativeVLAN"] == "10",
          f"parse_cdp_frame parses CDP: {pc}")
    # Ethernet-padded CDP frame (trailing zero bytes beyond 802.3 length)
    pc_pad = t.parse_cdp_frame(f_cdp + b"\x00" * 16, "nic0")
    check(pc_pad is not None and pc_pad["device"] == "core-sw",
          "parse_cdp_frame handles Ethernet zero-padding via 802.3 length")
    check(t.parse_cdp_frame(b"\x00" * 10, "nic0") is None,
          "truncated CDP frame ignored")

    # HostNeighborListener purges expired entries on insert
    hl = t.HostNeighborListener()
    for i in range(hl.MAX_ENTRIES):
        hl.store({"ifname": "nic0", "proto": "LLDP", "deviceID": f"id-{i}",
                  "device": f"d-{i}", "remote": "e1", "ttl": "30"}, now=0.0)
    hl.store({"ifname": "nic0", "proto": "LLDP", "deviceID": "fresh",
              "device": "fresh", "remote": "e1", "ttl": "60"}, now=100.0)
    snap = hl.snapshot(now=100.0)
    check(len(snap) == 1 and snap[0]["device"] == "fresh",
          "HostNeighborListener purges stale entries before MAX_ENTRIES cap")

    # Replay service SW_IP support & bash syntax
    unit = open(os.path.join(BUNDLE, "encs-switch-replay.service")).read()
    check("$${SW_IP:-169.254.1.0}" in unit and "/dev/tcp/" in unit,
          "encs-switch-replay.service waits on TCP 443 and honors SW_IP")

    check("neighbors" in t.SPECS and "neighbors" in t.MENU_VIEWS,
          "neighbors view registered in SPECS and MENU_VIEWS")
    detail = t.neighbors_detail(lldp_r)
    check(any("192.0.2.1" in ln for ln in detail)
          and any("bridge, router" in ln for ln in detail),
          f"neighbors_detail shows mgmt IP and capabilities: {detail}")

    print(f"\n{CHECKS[0]} checks, {len(FAILURES)} failed")
    sys.exit(1 if FAILURES else 0)


if __name__ == "__main__":
    main()
