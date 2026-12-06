"""OSA-ICC: OSC channels, after the "OSA-Express3 Integrated Console
Controller Dual-Port User's Guide" (SA23-2266-02, 2013: zEC12, HMC 2.13).

An OSC channel is a channel path whose devices are all 3270 (displays) or
3287 (printers).  On a real machine the OSA-ICC card is a TN3270E server on
one or two physical ports: each TN3270E session it accepts is tied to one
device of one partition, chosen by the session table with the client's LU
name and IP address (chapter 2).  Here the Support Element is the card:

* it listens on each configured physical port (HOST_IP:PORT) while the image
  is active and the channel is online;
* a client is assigned to a session of the table by the guide's connection
  rules (LU name, client IP and IP filter), and the session is relayed to
  Hercules' console port (CNSLPORT, on the loopback interface) as a client of
  that device ("IBM-3278-2@0700");
* it shows the OSA-ICC three-line logo instead of Hercules' own, keeps a
  session for a client that left when Defer Host Disconnect is set, and can
  drop a session;
* the session and server configuration is edited with panels or as a source
  file in the guide's <OSC_SERVER>/<CONFIG_SESSION> format, validated with
  the guide's codes (chapter 7), and made active with Activate configuration,
  which restarts the listeners and drops the sessions.

The partition of a session is its CSS (0) and MIF image ID (the image's LPAR
number); a session's device must be a device of the channel.

In IOCP Mode an OSC channel path that several partitions of its CSS can use
is shared: one configuration (stored per CSS and channel), one card while any
of those partitions is active with the channel online, and each session goes
to the partition its CSS and IID name (the IOCDS's MIF image ID), on that
image's console port.
"""

import asyncio
import copy
import fcntl
import json
import os
import re
import shutil
import socket
import struct
import time

from aiohttp import web

from .console import TelnetConsole, IAC, DO, DONT, WILL, WONT, SB, SE, EOR, OPT_BINARY, OPT_TTYPE, OPT_EOR
from .media import IP_RE, parse_devlist, profile_devices

OSC_TYPES = {"3270", "3287"}


def m15():
    """The 3215 mode's module (imported late: it imports this one)."""
    from . import osc3215
    return osc3215


def osc_mode(devs) -> str:
    """"3270" for an OSC channel of 3270s and 3287s, "3215" for one of 3215
    consoles (OSA-ICC 3215 mode; the two do not mix), "" for anything else."""
    t = {d["type"].upper() for d in devs}
    if t and t <= OSC_TYPES:
        return "3270"
    if t == {"3215"} and all(d.get("osc3215") for d in devs):
        return "3215"
    return ""
OPT_TN3270E = 40
E_ASSOCIATE, E_CONNECT, E_DEVICE_TYPE, E_FUNCTIONS, E_IS, E_REASON, E_REJECT, E_REQUEST, E_SEND = range(9)
R_DEVICE_IN_USE, R_INV_NAME, R_INV_DEVICE_TYPE, R_UNSUPPORTED = 1, 3, 4, 7
# A client's terminal type goes on to Hercules with the session's device
# number after it ("IBM-3278-2-E@0400"), and Hercules takes the device from
# what follows the first "@" and reads the type as a C string: a type with an
# "@" and a NUL in it named any other device of the image.
TTYPE_RE = re.compile(r"IBM-[A-Z0-9-]{1,28}", re.I)
FUNCTIONS_WAIT = 2.0      # seconds a TN3270E client has to send FUNCTIONS REQUEST before the session starts

MAX_SESSIONS = 120
CONSOLE_TYPES = {1: "TN3270", 2: "Operator Console", 3: "Printer"}
CARD_MODES = ["Auto negotiate", "10 Mb, half duplex", "10 Mb, full duplex", "100 Mb, half duplex", "100 Mb, full duplex"]
PORT_DEFAULTS = {"name": "", "host_ip": "0.0.0.0", "port": 0, "subnet": "0.0.0.0", "frame": "DIX", "mtu": 1492}

# Chapter 7, tables 2 to 5.  X and Y are filled in with session numbers.
CODES = {
    62: "Invalid server gateway value: {v}",
    72: "Invalid server subnetMask value: {v}",
    506: "This session is in Definition Error state because CSS is not defined in IOCDS",
    507: "This session is in Definition Error state because IID is not defined for CSS in IOCDS",
    508: "This session is in Definition Error state because Device is not defined for IID in IOCDS",
    509: "This session is in Definition Error state because device is not defined in IOCDS",
    990: "The session type does not match the device: Hercules device {v}.",
    991: "Host IP {v} is not an address of the Support Element; the physical port cannot be started.",
    1010: "Sessions {x} and {y} are defining same device; i.e. same css/mifid/device",
    1020: "Can't have multiple <OSC_SERVER> tags",
    1021: "Can't have <OSC_SERVER> tag within session configuration",
    1022: "Card configuration already done",
    1030: "Illegal </OSC_SERVER> position",
    1031: "Server configuration section has to be closed by </OSC_SERVER>",
    1032: "Missing HOST_IP tag",
    1033: "Missing PORT tag",
    1037: "Missing NAME tag",
    1039: "Can't have multiple HOST_IP tags",
    1040: "No host IP value",
    1041: "Can't have host IP outside of card configuration area",
    1042: "Host IP value is in bad format",
    1043: "Have to define host IP between <OSC_PHYSICAL_PORT#> and </OSC_PHYSICAL_PORT#> tags",
    1044: "Host name value is too long - 15 char is Max.",
    1045: "No host name value",
    1046: "Unsupported name format",
    1047: "Can't have name outside of card configuration area",
    1048: "Can't have multiple NAME tags",
    1049: "Have to define host name between <OSC_PHYSICAL_PORT#> and </OSC_PHYSICAL_PORT#> tags",
    1050: "No host port value",
    1051: "Can't have host port outside of card configuration area",
    1052: "Out of range port value",
    1053: "Can't have multiple PORT tags",
    1054: "Have to define host port between <OSC_PHYSICAL_PORT#> and </OSC_PHYSICAL_PORT#> tags",
    1055: "Host port value used for previous physical port definition",
    1056: "Host IP value used for previous physical port definition",
    1057: "Host IP for Physical Port 0 and Physical Port 1 are defined in the same segment",
    1060: "No gateway router value",
    1061: "Can't define gateway outside of the card configuration area",
    1062: "Invalid gateway address value or format",
    1063: "Can't have multiple DEFAULT_GATEWAY tags",
    1070: "No subnet mask value",
    1071: "Can't define subnet mask outside of the card configuration area",
    1072: "Invalid subnet address value or format",
    1073: "Can't have multiple SUBNET_MASK tags in card configuration area",
    1074: "Have to define host subnet mask between <OSC_PHYSICAL_PORT#> and </OSC_PHYSICAL_PORT#> tags",
    1080: "No value for Ethernet standard",
    1081: "Can't define Ethernet standard outside of card configuration",
    1082: "Unknown Ethernet standard value or format",
    1083: "Can't have multiple ETHERNET tags in card configuration area",
    1084: "Have to define host Ethernet standard between <OSC_PHYSICAL_PORT#> and </OSC_PHYSICAL_PORT#> tags",
    1090: "No value for MTU",
    1091: "Can't define MTU outside of card configuration",
    1092: "MTU value outside of 256-1492 range",
    1093: "MTU value has to be a decimal number",
    1094: "Can't have multiple MTU tags in card configuration area",
    1095: "Have to define host MTU between <OSC_PHYSICAL_PORT#> and </OSC_PHYSICAL_PORT#> tags",
    1100: "Can't have <CONFIG_SESSION> tag within card configuration area",
    1101: "Can't have multiple <CONFIG_SESSION> tags",
    1102: "Sessions configuration already done",
    1110: "Illegal </CONFIG_SESSION> position",
    1120: "<SESSION# needs to end with >, i.e.<SESSION#>",
    1121: "Trying to configure session outside of session configuration area",
    1122: "Session # is not between [1 and 120]",
    1123: "Overlapping configuration for different session",
    1124: "</SESSION# needs to end with >, i.e.</SESSION#>",
    1125: "Wrong session # in a </SESSION#> tag",
    1126: "This Session # has already been configured",
    1127: "Session # has to be a decimal number",
    1128: "This session is missing one of the mandatory tags : css, iid or device",
    1130: "Can't define CSS outside of session configuration area",
    1131: "Have to define CSS between <SESSION#> and </SESSION#> tags",
    1132: "Unsupported CSS value",
    1133: "CSS value is not present",
    1134: "Can't have multiple CSS tags in session configuration area",
    1140: "Can't define MIFID (IID) outside of session configuration area",
    1141: "Have to define MIFID (IID) between <SESSION#> and </SESSION#> tags",
    1142: "Unsupported MIFID (IID) value. Range is [01 - 0F].",
    1143: "MIFID (IID)value not present",
    1144: "Can't have multiple MIFID (IID) tags in session configuration area",
    1150: "Can't define device outside of session configuration area",
    1151: "Have to define device between <SESSION#> and </SESSION#> tags",
    1152: "Unsupported device value",
    1153: "Device value not present",
    1154: "Can't have multiple DEVICE tags in session configuration area",
    1160: "Can't define group name outside of session configuration area",
    1161: "Have to define group name between <SESSION#> and </SESSION#> tags",
    1162: "Unsupported group length",
    1163: "Group name value not present",
    1164: "Group name value not present or no quotes",
    1165: "Can't have multiple GROUP tags in session configuration area",
    1170: "Can't define client's IP outside of session configuration area",
    1171: "Have to define client IP between <SESSION#> and </SESSION#> tags",
    1172: "Client IP value in bad format",
    1173: "Client IP value not present",
    1174: "Can't have multiple CLIENT_IP tags in session configuration area",
    1175: "Client mask selected bits are unsupported based on CIDR notation",
    1180: "Can't define type outside of session configuration area",
    1181: "Have to define console type between <SESSION#> and </SESSION#> tags",
    1182: "Undefined console type value",
    1183: "Console type value not present",
    1184: "Can't have multiple CONSOLE_TYPE tags in session configuration area",
    1190: "Can't define Defer Host Disconnect outside of session configuration area",
    1191: "Have to define Defer Host Disconnect between <SESSION#> and </SESSION#> tags",
    1192: "Value for a Defer Host Disconnect has to be a whole decimal number",
    1193: "Defer Host Disconnect value either too small or too large.",
    1194: "Defer Host Disconnect value not present",
    1195: "Can't have multiple DEFER_HOST_DISCONNECT tags in session configuration area",
    1200: "Can't define Response outside of session configuration area",
    1201: "Have to define Response between <SESSION#> and </SESSION#> tags",
    1202: "Unsupported value of Response",
    1203: "Response value not present",
    1204: "Can't have multiple RESPONSE tags in session configuration area",
    1210: "Can't define Read timeout outside of session configuration area",
    1211: "Have to define Read timeout between <SESSION#> and </SESSION#> tags",
    1212: "Read timeout value is too small. Range is (5-300]",
    1213: "Read timeout value is too large. Range is (0-300]",
    1214: "Read timeout value is not present",
    1215: "Read timeout value should be a whole decimal number",
    1216: "Can't have multiple READ_TIMEOUT tags in session configuration area",
    1221: "LU (group) name has to be unique per partition (CSS.IID). LU names in sessions {x} and {y} are in conflict.",
    1222: "Session IP has to be unique per partition (CSS.IID) when is used without Group (LU) name. IPs in sessions {x} and {y} are in conflict.",
    1223: "When used in combination with the IP, LU name can't be used again, if it was already used in other session by it self. Sessions {x} and {y} are in conflict.",
    1224: "Same LU name can't be used again, if it was already used in other session together with IP. Sessions {x} and {y} are in conflict.",
    1225: "Neither group (LU) name nor IP is specified for session # {x}. At least one has to be specified",
    1283: "Server data must be defined before validation process",
    1290: "Illegal Token",
    1300: "Can't define IP filter outside of session configuration area",
    1301: "Can't define IP filter without client IP",
    1302: "Have to define IP filter between <SESSION#> and </SESSION#> tags",
    1303: "IP filter value is in bad format",
    1304: "IP filter value not present",
    1305: "Can't have multiple IP_FILTER tags in session configuration area",
    1310: "<OSC_PHYSICAL_PORT# needs to end with >, i.e. <OSC_PHYSICAL_PORT#>",
    1311: "Trying to configure physical port outside of physical port configuration area",
    1312: "Physical port # is not between [0 and 1]",
    1313: "Overlapping configuration for different physical port",
    1314: "</OSC_PHYSICAL_PORT# needs to end with >; i.e. </OSC_PHYSICAL_PORT#>",
    1315: "Wrong physical port # in a </OSC_PHYSICAL_PORT#> tag",
    1316: "This Physical port # has already been configured",
    1317: "Physical port # has to be a decimal number",
}

# Panel validation words some messages differently (table 4).
PANEL_TEXT = {
    1042: "Invalid server IP value: {v}", 1046: "Unsupported name format: {v}", 1052: "Invalid server port value: {v}",
    1082: "Invalid server LAN PARM value: {v}", 1092: "Invalid server MTU value: {v}",
    1132: "Session # {x} has out of range CSS value.", 1142: "Session # {x} has out of range IID value.",
    1152: "Session # {x} has out of range deviceNumber value.", 1162: "Session #{x} has invalid group name length",
    1163: "Session #{x} has invalid group name", 1172: "Session #{x} has invalid session IP value",
    1182: "Session # {x} has invalid Type.", 1202: "Session # {x} has invalid RSP value.",
    1212: "Session # {x} has invalid RTO value.", 1303: "Session #{x} has invalid IP mask",
    506: "Session {x} is in Definition Error state because CSS is not defined in IOCDS",
    507: "Session {x} is in Definition Error state because IID is not defined for CSS in IOCDS",
    508: "Session {x} is in Definition Error state because device is not defined for IID in IOCDS",
    509: "Session {x} is in Definition Error state because device is not defined in IOCDS",
}


def msg(code, *, x="", y="", v="", panel=False, session=None, port=None, line=0):
    text = (PANEL_TEXT.get(code) if panel else None) or CODES.get(code, "")
    return {"code": code, "severity": "W" if code < 1000 else "E", "text": text.format(x=x, y=y, v=v),
            "where": f"Session {session}" if session is not None else (f"Physical port {port}" if port is not None else ""),
            "session": session, "port": port, "line": line}


def has_errors(msgs) -> bool:
    return any(m["code"] >= 1000 for m in msgs)


def ip_ok(v) -> bool:
    return bool(IP_RE.match(str(v)))


def ip_int(v) -> int:
    return struct.unpack("!I", socket.inet_aton(v))[0]


def mask_ok(v) -> bool:
    """A contiguous (CIDR) mask."""
    if not ip_ok(v):
        return False
    n = ip_int(v)
    return n == 0 or (n | (n - 1)) & 0xFFFFFFFF == 0xFFFFFFFF and ((~n & 0xFFFFFFFF) + 1) & (~n & 0xFFFFFFFF) == 0


NAME_RE = re.compile(r"^[\x21-\x7E]{1,15}$")
GROUP_RE = re.compile(r'^[\x20\x21\x23-\x7E]{1,8}$')


def empty_config():
    return {"server": {"ports": {}, "gateway": "0.0.0.0"}, "sessions": []}


def port_configured(p) -> bool:
    return bool(p) and (p.get("host_ip") not in ("", "0.0.0.0") or int(p.get("port") or 0) != 0)


def session_defaults(index):
    return {"index": index, "css": 0, "iid": 1, "device": "", "lu": "", "client_ip": "", "ip_filter": "255.255.255.255",
            "type": 1, "dhd": None, "rsp": False, "rto": 60}


# ------------------------------------------------------------- validation

def partitions(ctx: dict) -> dict:
    """(css, iid) -> {name, devices} of the partitions that can use the
    channel: the image itself, or every partition of a shared channel."""
    return ctx.get("parts") or {(0, ctx["iid"]): {"name": "", "devices": ctx["devices"]}}


def definition_error(ctx: dict, css: int, iid: int, devnum: str):
    """(message code or 0, the partition's devices) for a session's CSS, IID
    and device: 506 the CSS has no partition on the channel, 507 the IID is
    not a partition that can use the channel, 509 the device is not one of
    that partition's devices on the channel."""
    parts = partitions(ctx)
    if not any(k[0] == css for k in parts):
        return 506, {}
    part = parts.get((css, iid))
    if part is None:
        return 507, {}
    if devnum not in part["devices"]:
        return 509, part["devices"]
    return 0, part["devices"]


def validate(cfg: dict, ctx: dict, panel=True) -> list:
    """Check a configuration against the guide's rules.  ctx: iid (the
    image's MIF ID), devices {devnum: device type} of the channel, local
    (addresses of the SE host).  Panel validation reports every message;
    the source file validation stops at the first error (as on the HMC)."""
    out = []
    P = dict(panel=panel)
    ports = {k: v for k, v in cfg["server"]["ports"].items() if port_configured(v)}
    if not ports:
        out.append(msg(1283, **P))
    seen_ip, seen_port = {}, {}
    for pid, p in sorted(ports.items()):
        w = dict(port=int(pid), **P)
        host = str(p.get("host_ip", ""))
        if not ip_ok(host) or host == "0.0.0.0":
            out.append(msg(1042, v=host, **w))
        elif ctx.get("local") is not None and host not in ctx["local"]:
            out.append(msg(991, v=host, **w))
        name = str(p.get("name", ""))
        if not name:
            out.append(msg(1037 if not panel else 1046, v=name, **w))
        elif len(name) > 15:
            out.append(msg(1044 if not panel else 1046, v=name, **w))
        elif not NAME_RE.match(name):
            out.append(msg(1046, v=name, **w))
        try:
            tcp = int(p.get("port"))
        except (TypeError, ValueError):
            tcp = -1
        if not 1 <= tcp <= 65535:
            out.append(msg(1052, v=p.get("port"), **w))
        if str(p.get("frame", "DIX")).upper() not in ("DIX", "SNAP"):
            out.append(msg(1082, v=p.get("frame"), **w))
        try:
            mtu = int(p.get("mtu", 1492))
        except (TypeError, ValueError):
            mtu = -1
        if not 256 <= mtu <= 1492:
            out.append(msg(1092, v=p.get("mtu"), **w))
        subnet = str(p.get("subnet") or "")
        if subnet and not mask_ok(subnet):
            out.append(msg(72 if panel else 1072, v=subnet, **w))
        elif not subnet:
            out.append(msg(72, v="(none)", **w))
        if tcp in seen_port:
            out.append(msg(1055, **w))
        seen_port[tcp] = pid
        if host in seen_ip:
            out.append(msg(1056, **w))
        seen_ip[host] = pid
    if len(ports) == 2:
        a, b = ports.get("0", {}), ports.get("1", {})
        try:
            ma, mb = ip_int(a.get("subnet") or "255.255.255.255"), ip_int(b.get("subnet") or "255.255.255.255")
            if ip_int(a["host_ip"]) & ma == ip_int(b["host_ip"]) & mb and ip_ok(a["host_ip"]):
                out.append(msg(1057, port=1, **P))
        except (OSError, KeyError, TypeError):
            pass
    gw = str(cfg["server"].get("gateway") or "0.0.0.0")
    if not ip_ok(gw):
        out.append(msg(62 if panel else 1062, v=gw, **P))

    seen_dev, by_index = {}, {}
    for s in cfg["sessions"]:
        x = s["index"]
        w = dict(session=x, x=x, **P)
        if not 1 <= x <= MAX_SESSIONS:
            out.append(msg(1122, **w))
        if x in by_index:
            out.append(msg(1126, **w))
        by_index[x] = s
        bad = False
        if s.get("css") not in (0, 1, 2, 3):
            out.append(msg(1132, **w)); bad = True
        if not isinstance(s.get("iid"), int) or not 1 <= s["iid"] <= 15:
            out.append(msg(1142, **w)); bad = True
        try:
            dev = int(str(s.get("device")), 16)
            if not 0 <= dev <= 0xFFFF:
                raise ValueError
        except (TypeError, ValueError):
            out.append(msg(1152, **w)); bad = True
            dev = None
        lu = s.get("lu") or ""
        if lu and len(lu) > 8:
            out.append(msg(1162, **w))
        elif lu and not GROUP_RE.match(lu):
            out.append(msg(1163, **w))
        cip = s.get("client_ip") or ""
        if cip and (not ip_ok(cip)):
            out.append(msg(1172, **w))
        filt = s.get("ip_filter") or "255.255.255.255"
        if not ip_ok(filt):
            out.append(msg(1303, **w))
        elif not mask_ok(filt):
            out.append(msg(1175, **w))
        if s.get("type") not in CONSOLE_TYPES:
            out.append(msg(1182, **w))
        dhd = s.get("dhd")
        if dhd is not None and (not isinstance(dhd, int) or not 0 <= dhd <= 86400):
            out.append(msg(1193, **w))
        if s.get("rsp") not in (True, False):
            out.append(msg(1202, **w))
        rto = s.get("rto")
        if rto is not None and (not isinstance(rto, int) or rto > 300 or rto < 5):
            out.append(msg(1212 if panel or (isinstance(rto, int) and rto < 5) else 1213, **w))
        if not lu and not cip:
            out.append(msg(1225, **w))
        if bad or dev is None:
            continue
        key = (s["css"], s["iid"], dev)
        if key in seen_dev:
            out.append(msg(1010, session=x, x=seen_dev[key], y=x, panel=panel))
        seen_dev[key] = x
        # Definition error: the device must be a device of this channel in
        # the partition the session names
        devnum = f"{dev:04X}"
        code, devices = definition_error(ctx, s["css"], s["iid"], devnum)
        if code:
            out.append(msg(code, **w))
        else:
            want = "3287" if s.get("type") == 3 else "3270"
            if devices[devnum] != want:
                out.append(msg(990, v=f"{devnum} is a {devices[devnum]}, session type {CONSOLE_TYPES.get(s.get('type'), '?')}", **w))

    # connection rules (chapter 2)
    ss = [s for s in cfg["sessions"] if isinstance(s.get("iid"), int)]
    for i, a in enumerate(ss):
        for b in ss[i + 1:]:
            same = (a["css"], a["iid"]) == (b["css"], b["iid"])
            la, lb = (a.get("lu") or "").upper(), (b.get("lu") or "").upper()
            ia, ib = a.get("client_ip") or "", b.get("client_ip") or ""
            w = dict(session=b["index"], x=a["index"], y=b["index"], panel=panel)
            if la and la == lb and not same:
                out.append(msg(1221, **w))
            elif la and la == lb and same and bool(ia) != bool(ib):
                out.append(msg(1224 if ia else 1223, **w))
            elif same and not la and not lb and ia and ia == ib:
                out.append(msg(1222, **w))
    return out


def first_error(msgs):
    """Source file validation: the warnings, and the first error only."""
    out = []
    for m in msgs:
        out.append(m)
        if m["code"] >= 1000:
            break
    return out


# ------------------------------------------------------- the source file

def to_source(cfg: dict, title: str) -> str:
    L = [f"// OSA-ICC configuration of {title}",
         f"// Generated by the Hercules SE/HMC console on {time.strftime('%m/%d/%Y %H:%M:%S')}",
         "// CONSOLE_TYPE: 1 = TN3270, 2 = operator console, 3 = printer",
         "<OSC_SERVER>"]
    ports = {k: v for k, v in cfg["server"]["ports"].items() if port_configured(v)}
    if not ports:
        ports = {"0": dict(PORT_DEFAULTS, name="OSC_PORT_0")}
    for pid, p in sorted(ports.items()):
        L += [f"<OSC_PHYSICAL_PORT{pid}>",
              f"  HOST_IP= {p.get('host_ip', '0.0.0.0')}",
              f"  SUBNET_MASK= {p.get('subnet') or '0.0.0.0'}",
              f"  PORT= {p.get('port', 0)}",
              f"  ETHERNET_FRAME= {p.get('frame', 'DIX')}",
              f"  MTU= {p.get('mtu', 1492)}",
              f"  NAME= {p.get('name', '')}",
              f"</OSC_PHYSICAL_PORT{pid}>"]
    L += [f"  DEFAULT_GATEWAY= {cfg['server'].get('gateway') or '0.0.0.0'}", "</OSC_SERVER>", "<CONFIG_SESSION>"]
    for s in sorted(cfg["sessions"], key=lambda s: s["index"]):
        L.append(f"<SESSION{s['index']}>")
        L.append(f"  CSS= {s['css']:02X} IID= {s['iid']:02X} DEVICE= {str(s['device']).upper()}")
        if s.get("lu"):
            L.append(f'  GROUP= "{s["lu"]}"')
        line = f"  CONSOLE_TYPE= {s['type']}    RESPONSE= {'ON' if s.get('rsp') else 'OFF'}"
        if s.get("rto") is not None:
            line += f"    READ_TIMEOUT= {s['rto']}"
        L.append(line)
        if s.get("dhd") is not None:
            L.append(f"  DEFER_HOST_DISCONNECT= {s['dhd']}")
        if s.get("client_ip"):
            L.append(f"  CLIENT_IP= {s['client_ip']}")
            L.append(f"  IP_FILTER= {s.get('ip_filter') or '255.255.255.255'}")
        L.append(f"</SESSION{s['index']}>")
    L += ["</CONFIG_SESSION>", ""]
    return "\n".join(L)


PORT_KEYS = {  # key: (outside card area, outside a port, duplicate, no value)
    "HOST_IP": (1041, 1043, 1039, 1040), "NAME": (1047, 1049, 1048, 1045), "PORT": (1051, 1054, 1053, 1050),
    "SUBNET_MASK": (1071, 1074, 1073, 1070), "ETHERNET_FRAME": (1081, 1084, 1083, 1080), "MTU": (1091, 1095, 1094, 1090)}
SESSION_KEYS = {  # key: (outside the session area, outside a session, duplicate, no value)
    "CSS": (1130, 1131, 1134, 1133), "IID": (1140, 1141, 1144, 1143), "MIFID": (1140, 1141, 1144, 1143),
    "DEVICE": (1150, 1151, 1154, 1153), "GROUP": (1160, 1161, 1165, 1164), "CLIENT_IP": (1170, 1171, 1174, 1173),
    "IP_FILTER": (1300, 1302, 1305, 1304), "CONSOLE_TYPE": (1180, 1181, 1184, 1183),
    "DEFER_HOST_DISCONNECT": (1190, 1191, 1195, 1194), "RESPONSE": (1200, 1201, 1204, 1203),
    "READ_TIMEOUT": (1210, 1211, 1216, 1214)}
ALL_KEYS = list(PORT_KEYS) + list(SESSION_KEYS) + ["DEFAULT_GATEWAY"]
MSG_LINE = re.compile(r"^\s*// @@@ (error|warning)\b")
TOKEN = re.compile(r'\s*(<[^<>\s]*>?|[A-Za-z_]+\s*=|"[^"]*"?|[“”][^"“”]*[“”"]?|[^\s<>"=]+)')


def full_key(word):
    """Tags may be abbreviated to at least four characters."""
    w = word.upper()
    if w in ALL_KEYS:
        return w
    if len(w) >= 4:
        hits = [k for k in ALL_KEYS if k.startswith(w)]
        if len(hits) == 1:
            return hits[0]
    return None


def parse_source(text: str):
    """The source file as a configuration, and the messages (line numbers
    from 1), stopping at the first error."""
    cfg = empty_config()
    msgs = []
    toks = []
    for n, raw in enumerate(text.split("\n"), 1):
        line = raw.split("//", 1)[0]
        pos = 0
        while pos < len(line):
            m = TOKEN.match(line, pos)
            if not m or m.end() == pos:
                break
            pos = m.end()
            t = m.group(1)
            if t:
                toks.append((n, t))

    def err(code, n, **kw):
        msgs.append(msg(code, panel=False, line=n, **kw))
        return cfg, msgs

    area = None            # None, "server", "session"
    port = sess = None     # the open <OSC_PHYSICAL_PORTn> / <SESSIONn>
    seen_server = seen_sessions = seen_gateway = False
    port_seen, sess_seen = set(), set()
    keys_here = set()
    i = 0
    while i < len(toks):
        n, t = toks[i]
        i += 1
        up = t.upper()
        if t.startswith("<"):
            if not t.endswith(">"):
                code = 1314 if up.startswith("</OSC_P") else 1310 if up.startswith("<OSC_P") else 1124 if up.startswith("</SESS") else 1120 if up.startswith("<SESS") else 1290
                return err(code, n)
            tag = up[1:-1]
            if tag == "OSC_SERVER":
                if area == "session":
                    return err(1021, n)
                if seen_server:
                    return err(1020, n)
                area, seen_server = "server", True
            elif tag == "/OSC_SERVER":
                if area != "server" or port is not None:
                    return err(1030, n)
                area = None
            elif tag.startswith("OSC_PHYSICAL_PORT"):
                num = tag[len("OSC_PHYSICAL_PORT"):]
                if area != "server":
                    return err(1311, n)
                if port is not None:
                    return err(1313, n)
                if not num.isdigit():
                    return err(1317, n)
                if num not in ("0", "1"):
                    return err(1312, n)
                if num in port_seen:
                    return err(1316, n)
                port, keys_here = num, set()
                port_seen.add(num)
                cfg["server"]["ports"][num] = {"name": "", "host_ip": "", "port": None, "subnet": "", "frame": "DIX", "mtu": 1492, "line": n}
            elif tag.startswith("/OSC_PHYSICAL_PORT"):
                num = tag[len("/OSC_PHYSICAL_PORT"):]
                if port is None or num != port:
                    return err(1315, n)
                p = cfg["server"]["ports"][port]
                if "HOST_IP" not in keys_here:
                    return err(1032, n, port=int(port))
                if "PORT" not in keys_here:
                    return err(1033, n, port=int(port))
                if "NAME" not in keys_here:
                    return err(1037, n, port=int(port))
                if not port_configured(p):
                    del cfg["server"]["ports"][port]   # a port left in its default state
                port = None
            elif tag == "CONFIG_SESSION":
                if area == "server":
                    return err(1100, n)
                if seen_sessions:
                    return err(1101, n)
                area, seen_sessions = "session", True
            elif tag == "/CONFIG_SESSION":
                if area != "session" or sess is not None:
                    return err(1110, n)
                area = None
            elif tag.startswith("SESSION"):
                num = tag[len("SESSION"):]
                if area != "session":
                    return err(1121, n)
                if sess is not None:
                    return err(1123, n)
                if not num.isdigit():
                    return err(1127, n)
                if not 1 <= int(num) <= MAX_SESSIONS:
                    return err(1122, n)
                if int(num) in sess_seen:
                    return err(1126, n)
                sess, keys_here = int(num), set()
                sess_seen.add(sess)
                s = session_defaults(sess)
                s.update(device=None, css=None, iid=None, type=1, rsp=False, rto=60, ip_filter="", line=n)
                cfg["sessions"].append(s)
            elif tag.startswith("/SESSION"):
                num = tag[len("/SESSION"):]
                if sess is None or num != str(sess):
                    return err(1125, n)
                s = cfg["sessions"][-1]
                if s["css"] is None or s["iid"] is None or s["device"] is None:
                    return err(1128, n, session=sess)
                if s["ip_filter"] and not s["client_ip"]:
                    return err(1301, n, session=sess)
                s["ip_filter"] = s["ip_filter"] or "255.255.255.255"
                sess = None
            else:
                return err(1290, n)
            continue
        if t.endswith("="):
            key = full_key(t[:-1].strip())
            if key is None:
                return err(1290, n)
            val = None
            if i < len(toks) and not toks[i][1].startswith("<") and not toks[i][1].endswith("=") and toks[i][0] == n:
                val = toks[i][1]
                i += 1
            if key == "DEFAULT_GATEWAY":
                if area != "server":
                    return err(1061, n)
                if seen_gateway:
                    return err(1063, n)
                seen_gateway = True
                if val is None:
                    return err(1060, n)
                if not ip_ok(val):
                    return err(1062, n)
                cfg["server"]["gateway"] = val
                continue
            if key in PORT_KEYS:
                outside, between, dup, none = PORT_KEYS[key]
                if area != "server":
                    return err(outside, n)
                if port is None:
                    return err(between, n)
                if key in keys_here:
                    return err(dup, n, port=int(port))
                keys_here.add(key)
                if val is None:
                    return err(none, n, port=int(port))
                p = cfg["server"]["ports"][port]
                w = dict(port=int(port))
                if key == "HOST_IP":
                    if not ip_ok(val):
                        return err(1042, n, **w)
                    p["host_ip"] = val
                elif key == "NAME":
                    if len(val) > 15:
                        return err(1044, n, **w)
                    if not NAME_RE.match(val):
                        return err(1046, n, **w)
                    p["name"] = val
                elif key == "PORT":
                    if not val.isdigit() or not 0 <= int(val) <= 65535:
                        return err(1052, n, **w)
                    p["port"] = int(val)
                elif key == "SUBNET_MASK":
                    if not ip_ok(val):
                        return err(1072, n, **w)
                    p["subnet"] = val
                elif key == "ETHERNET_FRAME":
                    if val.upper() not in ("DIX", "SNAP"):
                        return err(1082, n, **w)
                    p["frame"] = val.upper()
                elif key == "MTU":
                    if not val.isdigit():
                        return err(1093, n, **w)
                    if not 256 <= int(val) <= 1492:
                        return err(1092, n, **w)
                    p["mtu"] = int(val)
                continue
            outside, between, dup, none = SESSION_KEYS[key]
            if area != "session":
                return err(outside, n)
            if sess is None:
                return err(between, n)
            k = "IID" if key == "MIFID" else key
            if k in keys_here:
                return err(dup, n, session=sess)
            keys_here.add(k)
            s = cfg["sessions"][-1]
            w = dict(session=sess, x=sess)
            if val is None:
                return err(none, n, **w)
            if key == "CSS":
                if not re.fullmatch(r"[0-9A-Fa-f]{1,2}", val) or int(val, 16) > 3:
                    return err(1132, n, **w)
                s["css"] = int(val, 16)
            elif k == "IID":
                if not re.fullmatch(r"[0-9A-Fa-f]{1,2}", val) or not 1 <= int(val, 16) <= 15:
                    return err(1142, n, **w)
                s["iid"] = int(val, 16)
            elif key == "DEVICE":
                if not re.fullmatch(r"[0-9A-Fa-f]{1,4}", val):
                    return err(1152, n, **w)
                s["device"] = f"{int(val, 16):04X}"
            elif key == "GROUP":
                q = val.replace("“", '"').replace("”", '"')
                if len(q) < 2 or not (q.startswith('"') and q.endswith('"')):
                    return err(1164, n, **w)
                name = q[1:-1]
                if not name:
                    return err(1163, n, **w)
                if len(name) > 8:
                    return err(1162, n, **w)
                s["lu"] = name
            elif key == "CLIENT_IP":
                if not ip_ok(val):
                    return err(1172, n, **w)
                s["client_ip"] = val
            elif key == "IP_FILTER":
                if not ip_ok(val):
                    return err(1303, n, **w)
                if not mask_ok(val):
                    return err(1175, n, **w)
                s["ip_filter"] = val
            elif key == "CONSOLE_TYPE":
                if val not in ("1", "2", "3"):
                    return err(1182, n, **w)
                s["type"] = int(val)
            elif key == "DEFER_HOST_DISCONNECT":
                if not val.isdigit():
                    return err(1192, n, **w)
                if int(val) > 86400:
                    return err(1193, n, **w)
                s["dhd"] = int(val)
            elif key == "RESPONSE":
                if val.upper() not in ("ON", "OFF"):
                    return err(1202, n, **w)
                s["rsp"] = val.upper() == "ON"
            elif key == "READ_TIMEOUT":
                if not val.isdigit():
                    return err(1215, n, **w)
                if int(val) > 300:
                    return err(1213, n, **w)
                if int(val) < 5:
                    return err(1212, n, **w)
                s["rto"] = int(val)
            continue
        return err(1290, n)
    if area == "server" or port is not None:
        return err(1031, toks[-1][0] if toks else 1)
    if not seen_server:
        return err(1283, 1)
    return cfg, msgs


def annotate(text: str, msgs) -> str:
    """Put the messages in the file as comments: a message about a session
    after its <SESSION#> line, others before the line they are about."""
    lines = [ln for ln in text.split("\n") if not MSG_LINE.match(ln)]
    # line numbers in msgs are of the text without old messages
    at = {}
    for m in msgs:
        n = m.get("line") or 0
        after = bool(m.get("session_line"))
        key = (n, after)
        at.setdefault(key, []).append(
            f"// @@@ {'error' if m['code'] >= 1000 else 'warning'}: {m['code']} {m['text']}")
    out = at.get((0, False), []) + at.get((0, True), [])
    for n, ln in enumerate(lines, 1):
        out += at.get((n, False), [])
        out.append(ln)
        out += at.get((n, True), [])
    return "\n".join(out)


def strip_messages(text: str) -> str:
    return "\n".join(ln for ln in text.split("\n") if not MSG_LINE.match(ln))


def clean_session(s: dict) -> dict:
    def num(v, base=10, default=None):
        if v is None or v == "":
            return default
        try:
            return int(str(v), base)
        except (TypeError, ValueError):
            return -1
    dev = str(s.get("device", "")).strip().upper()
    return {"index": num(s.get("index"), 10, -1), "css": num(s.get("css", 0), 16, 0), "iid": num(s.get("iid", 1), 16, -1),
            "device": f"{int(dev, 16):04X}" if re.fullmatch(r"[0-9A-F]{1,4}", dev) else dev,
            "lu": str(s.get("lu") or "").strip(), "client_ip": "" if str(s.get("client_ip") or "").strip() in ("", "0.0.0.0") else str(s["client_ip"]).strip(),
            "ip_filter": str(s.get("ip_filter") or "255.255.255.255").strip(), "type": num(s.get("type", 1), 10, 1),
            "dhd": num(s.get("dhd"), 10, None), "rsp": s.get("rsp") is True or str(s.get("rsp")).upper() in ("ON", "TRUE", "ENABLED"),
            # a missing read timeout is the default (60 seconds), null is Disable
            "rto": num(s.get("rto"), 10, None) if "rto" in s else 60}


def clean_port(p: dict) -> dict:
    try:
        port = int(p.get("port") or 0)
    except (TypeError, ValueError):
        port = -1
    try:
        mtu = int(p.get("mtu") or 1492)
    except (TypeError, ValueError):
        mtu = -1
    return {"name": str(p.get("name") or "").strip(), "host_ip": str(p.get("host_ip") or "0.0.0.0").strip(), "port": port,
            "subnet": str(p.get("subnet") or "0.0.0.0").strip(), "frame": str(p.get("frame") or "DIX").upper(), "mtu": mtu}


def local_addresses() -> set:
    """IPv4 addresses of the SE host's interfaces."""
    out = {"127.0.0.1"}
    try:
        names = os.listdir("/sys/class/net")
    except OSError:
        names = []
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for name in names:
            try:
                r = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name[:15].encode()))  # SIOCGIFADDR
                out.add(socket.inet_ntoa(r[20:24]))
            except OSError:
                pass
    return out


def interface_of(ip: str) -> str:
    try:
        names = os.listdir("/sys/class/net")
    except OSError:
        return ""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        for name in names:
            try:
                r = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", name[:15].encode()))
                if socket.inet_ntoa(r[20:24]) == ip:
                    return name
            except OSError:
                pass
    return ""


def arp_mac(ip: str) -> str:
    try:
        for line in open("/proc/net/arp").read().splitlines()[1:]:
            f = line.split()
            if f and f[0] == ip:
                return f[3].upper()
    except OSError:
        pass
    return "00:00:00:00:00:00"


def bad(status, text):
    return web.json_response({"error": text}, status=status)


# ------------------------------------------------------------ 3270 logo

SIX = bytes([0x40, 0xC1, 0xC2, 0xC3, 0xC4, 0xC5, 0xC6, 0xC7, 0xC8, 0xC9, 0x4A, 0x4B, 0x4C, 0x4D, 0x4E, 0x4F,
             0x50, 0xD1, 0xD2, 0xD3, 0xD4, 0xD5, 0xD6, 0xD7, 0xD8, 0xD9, 0x5A, 0x5B, 0x5C, 0x5D, 0x5E, 0x5F,
             0x60, 0x61, 0xE2, 0xE3, 0xE4, 0xE5, 0xE6, 0xE7, 0xE8, 0xE9, 0x6A, 0x6B, 0x6C, 0x6D, 0x6E, 0x6F,
             0xF0, 0xF1, 0xF2, 0xF3, 0xF4, 0xF5, 0xF6, 0xF7, 0xF8, 0xF9, 0x7A, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F])


def sba(addr: int) -> bytes:
    return bytes([0x11, SIX[(addr >> 6) & 0x3F], SIX[addr & 0x3F]])


def logo_record(lines) -> bytes:
    """Erase/Write of the logo lines at the top of the screen; keyboard unlocked."""
    data = bytearray([0xF5, 0xC2])
    for row, text in enumerate(lines):
        data += sba(row * 80) + text[:79].encode("cp037", errors="replace")
    return bytes(data)


def is_hercules_logo(rec: bytes) -> bool:
    try:
        return "HERCULES" in rec.decode("cp037", errors="ignore").upper()
    except Exception:
        return False


ERASE_CMDS = {0xF5, 0x7E, 0x05, 0x0D}


# -------------------------------------------------------- the client link

class ClientLink:
    """The TN3270E (RFC 2355) or TN3270 server side of one client connection."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.buf = bytearray()
        self.tn3270e = False
        self.seq = 0
        self.ttype = ""
        self.lu = ""
        self._events = []
        self._record = bytearray()

    def write(self, b: bytes):
        self.writer.write(b)

    def sb(self, *parts) -> bytes:
        body = b"".join(p if isinstance(p, bytes) else bytes([p]) for p in parts)
        return bytes([IAC, SB]) + body.replace(bytes([IAC]), bytes([IAC, IAC])) + bytes([IAC, SE])

    async def _fill(self, timeout=None):
        chunk = await asyncio.wait_for(self.reader.read(4096), timeout) if timeout else await self.reader.read(4096)
        if not chunk:
            raise ConnectionResetError("client closed")
        self.buf += chunk
        self._parse()

    def _parse(self):
        b = self.buf
        i = 0
        while i < len(b):
            c = b[i]
            if c != IAC:
                self._record.append(c)
                i += 1
                continue
            if i + 1 >= len(b):
                break
            cmd = b[i + 1]
            if cmd == IAC:
                self._record.append(IAC)
                i += 2
            elif cmd in (DO, DONT, WILL, WONT):
                if i + 2 >= len(b):
                    break
                self._events.append(("opt", cmd, b[i + 2]))
                i += 3
            elif cmd == SB:
                j = i + 2
                body = bytearray()
                done = False
                while j < len(b):
                    if b[j] == IAC and j + 1 < len(b):
                        if b[j + 1] == SE:
                            done = True
                            j += 2
                            break
                        if b[j + 1] == IAC:
                            body.append(IAC)
                            j += 2
                            continue
                    elif b[j] == IAC:
                        break
                    body.append(b[j])
                    j += 1
                if not done:
                    break
                self._events.append(("sb", bytes(body)))
                i = j
            elif cmd == EOR:
                self._events.append(("rec", bytes(self._record)))
                self._record = bytearray()
                i += 2
            else:
                i += 2
        del self.buf[:i]

    async def event(self, timeout=None):
        while not self._events:
            await self._fill(timeout)
        return self._events.pop(0)

    async def expect(self, pred, timeout):
        """Events until one matches; option requests are answered on the way."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError()
            ev = await self.event(left)
            if pred(ev):
                return ev
            self.answer(ev)

    def answer(self, ev):
        if ev[0] != "opt":
            return
        _, cmd, opt = ev
        ok = {OPT_BINARY, OPT_EOR} if not self.tn3270e else set()
        if cmd == DO and opt not in ok | {OPT_TN3270E}:
            self.write(bytes([IAC, WONT, opt]))
        elif cmd == WILL and opt not in ok | {OPT_TTYPE, OPT_TN3270E}:
            self.write(bytes([IAC, DONT, opt]))

    async def negotiate(self):
        """Returns (terminal type, LU name asked for).  TN3270E clients send
        the LU name in DEVICE-TYPE REQUEST ... CONNECT; plain TN3270 clients
        may add it to the terminal type ("IBM-3278-2@LU"), as with Hercules."""
        self.write(bytes([IAC, DO, OPT_TN3270E]))
        await self.writer.drain()
        try:
            ev = await self.expect(lambda e: e[0] == "opt" and e[2] == OPT_TN3270E and e[1] in (WILL, WONT), 5)
        except asyncio.TimeoutError:
            ev = ("opt", WONT, OPT_TN3270E)
        if ev[1] == WILL:
            self.tn3270e = True
            self.write(self.sb(OPT_TN3270E, E_SEND, E_DEVICE_TYPE))
            await self.writer.drain()
            ev = await self.expect(lambda e: e[0] == "sb" and e[1][:3] == bytes([OPT_TN3270E, E_DEVICE_TYPE, E_REQUEST]), 10)
            body = ev[1][3:]
            if E_CONNECT in body:
                k = body.index(E_CONNECT)
                self.ttype, self.lu = body[:k].decode("ascii", "replace"), body[k + 1:].decode("ascii", "replace")
            elif E_ASSOCIATE in body:
                k = body.index(E_ASSOCIATE)
                self.ttype = body[:k].decode("ascii", "replace")
            else:
                self.ttype = body.decode("ascii", "replace")
            if self.ttype and not TTYPE_RE.fullmatch(self.ttype):
                await self.reject(R_INV_DEVICE_TYPE)
                raise ConnectionResetError("not a 3270 terminal type")
            return self.ttype, self.lu
        self.write(bytes([IAC, DO, OPT_TTYPE]))
        await self.writer.drain()
        await self.expect(lambda e: e[0] == "opt" and e[2] == OPT_TTYPE and e[1] in (WILL, WONT), 10)
        self.write(self.sb(OPT_TTYPE, 1))
        await self.writer.drain()
        ev = await self.expect(lambda e: e[0] == "sb" and e[1][:2] == bytes([OPT_TTYPE, 0]), 10)
        t = ev[1][2:].decode("ascii", "replace")
        self.ttype, _, self.lu = t.partition("@")
        if not TTYPE_RE.fullmatch(self.ttype):
            raise ConnectionResetError("not a 3270 client")
        self.write(bytes([IAC, DO, OPT_EOR, IAC, WILL, OPT_EOR, IAC, DO, OPT_BINARY, IAC, WILL, OPT_BINARY]))
        await self.writer.drain()
        return self.ttype, self.lu

    async def accept(self, device_name: str):
        """DEVICE-TYPE IS, then the FUNCTIONS exchange.  RFC 2355 starts the
        session only once FUNCTIONS is settled, and x3270-family clients drop
        a record that comes before ("EOR received when not in 3270 mode"):
        the logo, with its keyboard restore, was lost and the keyboard stayed
        locked.  A client that sends no FUNCTIONS REQUEST gets the session
        after FUNCTIONS_WAIT seconds."""
        if self.tn3270e:
            self.write(self.sb(OPT_TN3270E, E_DEVICE_TYPE, E_IS, self.ttype.encode(), E_CONNECT, device_name.encode()))
            await self.writer.drain()
            try:
                await self.expect(lambda e: e[0] == "sb" and e[1][:3] == bytes([OPT_TN3270E, E_FUNCTIONS, E_REQUEST]),
                                  FUNCTIONS_WAIT)
            except asyncio.TimeoutError:
                return
            self.write(self.sb(OPT_TN3270E, E_FUNCTIONS, E_IS))   # no functions
            await self.writer.drain()

    async def reject(self, reason):
        if self.tn3270e:
            self.write(self.sb(OPT_TN3270E, E_DEVICE_TYPE, E_REJECT, E_REASON, reason))
            await self.writer.drain()

    async def records(self):
        """3270 data from the client."""
        while True:
            ev = await self.event()
            if ev[0] == "rec":
                data = ev[1]
                if self.tn3270e:
                    if len(data) < 5 or data[0] != 0:   # only 3270-DATA
                        continue
                    data = data[5:]
                yield data
            elif ev[0] == "sb" and ev[1][:3] == bytes([OPT_TN3270E, E_FUNCTIONS, E_REQUEST]):
                self.write(self.sb(OPT_TN3270E, E_FUNCTIONS, E_IS))   # no functions
                await self.writer.drain()
            else:
                self.answer(ev)

    async def send(self, rec: bytes):
        head = b""
        if self.tn3270e:
            head = bytes([0, 0, 0]) + struct.pack("!H", self.seq & 0xFFFF)
            self.seq += 1
        self.write(head + rec.replace(bytes([IAC]), bytes([IAC, IAC])) + bytes([IAC, EOR]))
        await self.writer.drain()

    def close(self):
        try:
            self.writer.close()
        except Exception:
            pass


class HerculesLeg(TelnetConsole):
    """The connection to the session's device on Hercules' console port,
    with the client's own terminal type."""

    def __init__(self, port, devnum, ttype):
        super().__init__(port, "3270", devnum)
        self._ttype = ttype

    @property
    def ttype(self) -> bytes:
        return f"{self._ttype}@{self.devnum}".encode()


# ---------------------------------------------------------- the OSA-ICC card

class Session:
    def __init__(self, cfg):
        self.cfg = cfg
        self.link = None          # ClientLink
        self.leg = None           # HerculesLeg
        self.state = "Available"
        self.port_id = None
        self.client_ip = ""
        self.client_port = 0
        self.socket = 0
        self.rule = "Unknown"
        self.pump = None
        self.dhd_task = None
        self.screen = []          # host records since the last erase, replayed after DHD
        self.connected_at = 0
        self.img = None           # the image the session is connected to


class OscCard:
    """One OSC channel of an active image: its listeners and sessions."""

    def __init__(self, osc, img, chpid, cfg, store):
        self.osc, self.se, self.img, self.chpid = osc, osc.se, img, chpid
        self.cfg = cfg
        self.store = store
        self.servers = {}
        self.errors = []
        self.sessions = {}
        self.devices = {}
        self.ctx = None
        self.share = None         # osc.share() of a shared channel

    def where(self):
        if self.share:
            return f"{self.se.cpc['name']} shared channel {self.share['key']}"
        return f"{self.se.cpc['name']}.{self.img.name} channel {self.chpid}"

    def image_of(self, s):
        """The active image a session's CSS and IID name, with the channel
        online in it; None if it is not active."""
        if self.share is None:
            img = self.img
        else:
            part = partitions(self.ctx).get((s.get("css"), s.get("iid")))
            img = self.se.images.get(part["name"]) if part else None
        if img is None or not img.running or not img.cnslport or self.chpid in img.offline_chpids:
            return None
        return img

    async def detach(self, img):
        """A partition of a shared channel was deactivated or configured the
        channel off: its sessions end."""
        for ss in list(self.sessions.values()):
            if ss.img is img:
                await self.drop(ss)

    async def start(self, devs):
        self.ctx = self.osc.ctx(self.img, devs)
        self.devices = self.ctx["devices"]
        msgs = validate(self.cfg, dict(self.ctx, local=None))
        bad = {m["session"] for m in msgs if m["code"] in (506, 507, 508, 509) or (m["code"] >= 1000 and m["session"])}
        for s in self.cfg["sessions"]:
            ss = Session(s)
            if s["index"] in bad:
                ss.state = "Definition error"
            self.sessions[s["index"]] = ss
        self.errors = [f"{m['code']} {m['where']}: {m['text']}" for m in msgs if m["severity"] == "E" or m["code"] in (506, 507, 508, 509)]
        for pid, p in sorted(self.cfg["server"]["ports"].items()):
            if not port_configured(p):
                continue
            try:
                srv = await asyncio.start_server(lambda r, w, pid=pid: self.client(r, w, pid), p["host_ip"], int(p["port"]),
                                                 reuse_address=True)
                self.servers[pid] = srv
            except OSError as e:
                self.errors.append(f"Physical port {pid}: cannot listen on {p['host_ip']}:{p['port']}: {e.strerror or e}")
        return self.errors

    async def stop(self):
        for srv in self.servers.values():
            srv.close()
        self.servers = {}
        for ss in list(self.sessions.values()):
            await self.drop(ss)

    async def drop(self, ss, keep_host=False):
        if ss.link:
            ss.link.close()
            ss.link = None
        if keep_host:
            return
        if ss.dhd_task:
            ss.dhd_task.cancel()
            ss.dhd_task = None
        if ss.pump:
            ss.pump.cancel()
            ss.pump = None
        if ss.leg:
            ss.leg.close()
            ss.leg = None
        ss.screen = []
        if ss.state in ("Connected", "DHD pending"):
            ss.state = "Available"
        ss.client_ip, ss.client_port, ss.socket, ss.port_id, ss.rule = "", 0, 0, None, "Unknown"
        ss.img = None

    @staticmethod
    def ip_match(s, ip):
        if not s.get("client_ip"):
            return True
        try:
            m = ip_int(s.get("ip_filter") or "255.255.255.255")
            return ip_int(ip) & m == ip_int(s["client_ip"]) & m
        except OSError:
            return False

    def choose(self, lu, ip):
        """Chapter 2: an LU name picks the first available session with that
        LU name (and, if the session has a client IP, a matching address);
        without one, the first available session without an LU name whose
        client IP matches.  A session whose client left while Defer Host
        Disconnect holds it can be taken again."""
        for ss in sorted(self.sessions.values(), key=lambda x: x.cfg["index"]):
            s = ss.cfg
            if ss.state not in ("Available", "DHD pending"):
                continue
            if self.share and self.image_of(s) is None:
                continue          # its partition is not active
            if lu:
                if (s.get("lu") or "").upper() != lu.upper():
                    continue
                if s.get("client_ip") and not self.ip_match(s, ip):
                    continue
                rule = "IP & LU" if s.get("client_ip") else "LU only"
            else:
                if s.get("lu") or not s.get("client_ip") or not self.ip_match(s, ip):
                    continue
                rule = "IP only"
            if ss.state == "DHD pending" and ss.client_ip != ip:
                continue
            return ss, rule
        return None, ""

    async def client(self, reader, writer, pid):
        peer = writer.get_extra_info("peername") or ("0.0.0.0", 0)
        link = ClientLink(reader, writer)
        ss = None
        try:
            if not self.osc.users(self):
                writer.close()
                return
            ttype, lu = await link.negotiate()
            ss, rule = self.choose(lu.strip(), peer[0])
            if ss is None:
                busy = any((x.cfg.get("lu") or "").upper() == lu.upper() for x in self.sessions.values()) if lu else False
                await link.reject(R_DEVICE_IN_USE if busy else R_INV_NAME)
                await self.img._hw("SE0030I", f"OSA-ICC channel {self.chpid}: connection from {peer[0]}"
                                   + (f" for LU {lu}" if lu else "") + " refused: no session available")
                return
            s = ss.cfg
            img = self.image_of(s)
            if img is None:
                await link.reject(R_INV_NAME)
                ss = None
                return
            resumed = ss.state == "DHD pending" and ss.leg is not None
            if ss.dhd_task:
                ss.dhd_task.cancel()
                ss.dhd_task = None
            ss.link, ss.state, ss.port_id, ss.rule, ss.img = link, "Connected", pid, rule, img
            ss.client_ip, ss.client_port = peer[0], peer[1]
            sock = writer.get_extra_info("socket")
            ss.socket = sock.fileno() if sock else 0
            ss.connected_at = time.time()
            await link.accept(s.get("lu") or f"{self.chpid}S{s['index']:03d}")
            logo = self.osc.load(self.img, self.chpid).get("logo", {}).get(str(s["index"]), True) and s["type"] != 3
            if logo and not (resumed and ss.screen):
                await link.send(logo_record(self.logo_lines(ss, pid)))
            if not resumed:
                ss.leg = HerculesLeg(img.cnslport, s["device"], "IBM-3287-1" if s["type"] == 3 else (ttype or "IBM-3278-2"))
                try:
                    await ss.leg.connect()
                except Exception as e:
                    await img._hw("SE0031E", f"OSA-ICC channel {self.chpid} session {s['index']}: device {s['device']} "
                                       f"cannot be reached: {e}")
                    ss.leg = None
                    return
                ss.pump = asyncio.create_task(self.from_host(ss, time.monotonic()))
            else:
                for rec in ss.screen:
                    await link.send(rec)
            await img._hw("SE0032I", f"OSA-ICC channel {self.chpid} session {s['index']} ({s['device']}): "
                               f"{'reconnected' if resumed else 'connected'} from {peer[0]} ({rule})")
            async for rec in link.records():
                if ss.leg is None:
                    break
                await ss.leg.send(rec)
        except (ConnectionError, asyncio.TimeoutError, asyncio.IncompleteReadError, OSError):
            pass
        finally:
            link.close()
            if ss is not None and ss.link is link:
                await self.client_gone(ss)

    def logo_lines(self, ss, pid):
        """The three-line logo (chapter 6): server name and address; session
        index, LCSS, LPAR number, logical CU, unit address, LU name; and the
        processor."""
        p = self.cfg["server"]["ports"][pid]
        s = ss.cfg
        cpc = self.se.cpc
        return [f"{p.get('name', '')} {p['host_ip']}:{p['port']}",
                f"{s['index']:03d} {s['css']:X} {s['iid']:02X} 0 {s['device'][-2:]} {s.get('lu') or ''}".rstrip(),
                f"{cpc.get('name', '')} {cpc.get('type', '')}-{cpc.get('model', '')} {cpc.get('serial', '')} {(ss.img or self.img).name}"]

    async def from_host(self, ss, start):
        first = True
        try:
            async for rec in ss.leg.read():
                if first and time.monotonic() - start < 3 and is_hercules_logo(rec):
                    first = False
                    continue          # the card's logo is shown instead of Hercules' own
                first = False
                if rec and rec[0] in ERASE_CMDS:
                    ss.screen = []
                ss.screen.append(rec)
                if len(ss.screen) > 200:
                    ss.screen = ss.screen[-200:]
                if ss.link:
                    try:
                        await ss.link.send(rec)
                    except (ConnectionError, OSError):
                        pass
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        except asyncio.CancelledError:
            raise
        # the image ended the session (deactivated, device detached)
        if ss.link:
            ss.link.close()
        ss.leg = None
        if ss.state == "DHD pending":
            await self.drop(ss)

    async def client_gone(self, ss):
        dhd = ss.cfg.get("dhd")
        if dhd is not None and ss.leg is not None:
            ss.link = None
            ss.state = "DHD pending"
            await (ss.img or self.img)._hw("SE0033I", f"OSA-ICC channel {self.chpid} session {ss.cfg['index']}: client disconnected, "
                               f"host disconnect deferred {'without time limit' if dhd == 0 else f'{dhd} seconds'}")
            if dhd:
                async def later():
                    await asyncio.sleep(dhd)
                    ss.dhd_task = None
                    await self.drop(ss)
                ss.dhd_task = asyncio.create_task(later())
            return
        img = ss.img or self.img
        await self.drop(ss)
        await img._hw("SE0034I", f"OSA-ICC channel {self.chpid} session {ss.cfg['index']}: client disconnected")


# ----------------------------------------------------------------- the task

class OscFacilities:
    """OSA Advanced Facilities for OSC channels.  OsaFacilities calls in here
    for an OSC channel's windows; this class also runs the cards."""

    def __init__(self, se):
        self.se = se
        self.cards = {}   # (image, chpid), or ("*", "css.chpid") for a shared channel -> OscCard

    # ---------------------------------------------------------- the channel
    def lparnum(self, name):
        try:
            return int(str(self.se.config.data["images"].get(name, {}).get("lparnum", "01")), 16)
        except ValueError:
            return 1

    def share(self, name, chpid):
        """A shared OSC channel (IOCP Mode: a TYPE=OSC channel path that more
        than one partition of its CSS can use): {key, css, chpid, parts
        {partition: MIF ID}}, or None for a channel of one image.  The MIF ID
        is the one RESOURCE gives the partition, else its partition number."""
        cfg = self.se.io_config.active()
        if cfg is None or name not in cfg["partitions"] or not chpid:
            return None
        css = cfg["partitions"][name]["css"]
        c = cfg["chpids"].get(f"{css}.{chpid}")
        if not c or c["type"] != "OSC":
            return None
        names = sorted(n for n in set(c["access"]) | set(c["candidate"]) if cfg["partitions"].get(n, {}).get("css") == css)
        if len(names) < 2 or name not in names:
            return None
        parts = {}
        for n in names:
            mif = cfg["partitions"][n].get("mif")
            parts[n] = int(mif, 16) if mif else self.lparnum(n)
        return {"key": f"{css}.{chpid}", "css": css, "chpid": chpid, "parts": parts}

    def ctx(self, img, devs):
        """The channel's partitions: iid and devices of this image, and parts
        {(css, iid): {name, devices}} of each partition that can use it."""
        chpid = devs[0]["chpid"] if devs else None
        sh = self.share(img.name, chpid)
        devices = {d["devnum"]: d["type"].upper() for d in devs}
        if sh is None:
            iid = self.lparnum(img.name)
            return {"iid": iid, "css": 0, "devices": devices, "share": None,
                    "parts": {(0, iid): {"name": img.name, "devices": devices}}}
        parts = {}
        for n, iid in sh["parts"].items():
            own = devices if n == img.name else {d["devnum"]: d["type"].upper() for d in self.se.image_devices(n)
                                                 if d["chpid"] == chpid}
            parts.setdefault((sh["css"], iid), {"name": n, "devices": own})
        return {"iid": sh["parts"][img.name], "css": sh["css"], "devices": devices, "share": sh, "parts": parts}

    def _key(self, name, chpid):
        sh = self.share(name, chpid)
        return ("*", sh["key"]) if sh else (name, chpid)

    def store_path(self, img, chpid):
        sh = self.share(img.name, chpid)
        return os.path.join(self.se.data_dir, "osc", f"shared-{sh['key']}.json" if sh else f"{img.name}-{chpid}.json")

    def users(self, card):
        """The active images a shared card serves (the channel online in each)."""
        if card.share is None:
            return [card.img] if card.img.running else []
        out = []
        for n in card.share["parts"]:
            i = self.se.images.get(n)
            if i is not None and i.running and card.chpid not in i.offline_chpids:
                out.append(i)
        return out

    def load(self, img, chpid):
        try:
            with open(self.store_path(img, chpid)) as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
        # a card in the default state: no server defined and no sessions
        return {"panel": m15().empty_config() if self.mode(img, chpid) == "3215" else empty_config(), "panel_messages": None, "source": None, "source_messages": None,
                "validated": None, "validated_from": "", "active": None, "activate_errors": [], "logo": {}, "modes": {}}

    def save(self, img, chpid, store):
        path = self.store_path(img, chpid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "w") as f:
            json.dump(store, f, indent=1)
        os.replace(path + ".part", path)

    def channels(self, img):
        profile = self.se.config.data["images"].get(img.name, {})
        chans = {}
        for d in self.se.image_devices(img.name):
            chans.setdefault(d["chpid"], []).append(d)
        return {c: ds for c, ds in chans.items() if osc_mode(ds)}

    def mode(self, img, chpid):
        return osc_mode(self.channels(img).get(chpid, [])) or "3270"

    # ------------------------------------------------------ the card runs
    async def start(self, img, chpid=None):
        """Start the cards (listeners) of an image's online OSC channels that
        have an active configuration."""
        for c, devs in self.channels(img).items():
            if chpid is not None and c != chpid:
                continue
            key = self._key(img.name, c)
            if c in img.offline_chpids or key in self.cards:
                continue        # a shared card already running serves this partition's sessions too
            store = self.load(img, c)
            if not store.get("active"):
                continue
            card = (m15().Card3215 if osc_mode(devs) == "3215" else OscCard)(self, img, c, store["active"], store)
            card.share = self.share(img.name, c)
            self.cards[key] = card
            errors = await card.start(devs)
            if errors != store.get("activate_errors"):
                store["activate_errors"] = errors
                self.save(img, c, store)

    async def stop(self, img, chpid=None, everyone=False):
        """Stop an image's cards.  A shared card goes on for the other active
        partitions, with this partition's sessions dropped, unless everyone
        (a new configuration, a reset) or no other partition is left."""
        for key, card in list(self.cards.items()):
            if chpid is not None and card.chpid != chpid:
                continue
            if card.share is None:
                if key[0] != img.name:
                    continue
            elif img.name not in card.share["parts"]:
                continue
            else:
                others = [i for i in self.users(card) if i is not img]
                if others and not everyone:
                    await card.detach(img)
                    if card.img is img:
                        card.img = others[0]
                    continue
            self.cards.pop(key, None)
            await card.stop()

    async def restart(self, img, chpid):
        """Start a channel's card again after its configuration changed: for
        a shared channel, if any partition that can use it is active."""
        sh = self.share(img.name, chpid)
        for n in (sh["parts"] if sh else [img.name]):
            i = self.se.images.get(n)
            if i is not None and i.running and chpid not in i.offline_chpids:
                await self.start(i, chpid)
                return True
        return False

    def card(self, img, chpid):
        return self.cards.get(self._key(img.name, chpid))

    # -------------------------------------------------------------- windows
    async def card_info(self, img, chpid, devs, profile):
        if not hasattr(self.se, "_hercules_version"):
            await self.se._load_hercules_version()
        store = self.load(img, chpid)
        card = self.card(img, chpid)
        if self.mode(img, chpid) == "3215":
            return self.card_info_3215(img, chpid, devs, store, card)
        active = store.get("active") or empty_config()
        ports = []
        for pid in ("0", "1"):
            p = active["server"]["ports"].get(pid)
            configured = port_configured(p)
            name = interface_of(p["host_ip"]) if configured else ""
            net = self.se.osa.netstat(name)
            listening = bool(card and pid in card.servers)
            ports.append({
                "id": int(pid), "configured": configured, "listening": listening,
                "state": "Enabled" if listening else ("Definition error" if configured else "Not configured"),
                "local_mac": net["mac"] or "Not available", "universal_mac": net["mac"] or "Not available",
                "configured_mode": store.get("modes", {}).get(pid, "Auto negotiate"),
                "active_mode": "Auto negotiate (host interface)" if net["mac"] else "Unknown",
                "tcp_port_name": p.get("name", "") if configured else "",
                "owner_id": "", "owner_mac": "000000000000",
                "tx_packets": net["tx_packets"], "rx_packets": net["rx_packets"],
                "tx_octets": net["tx_bytes"], "rx_octets": net["rx_bytes"],
                "iface": name, "address": f"{p['host_ip']}:{p['port']}" if configured else ""})
        return {
            "chpid": chpid, "type": "OSC", "devices": [d["devnum"] for d in devs],
            "description": "OSA-ICC 3270 console controller (Hercules 3270 devices)" + self.shared_text(img, chpid),
            "lan_port_type": "OSC-ICC 3270",
            "code_level": self.se._hercules_version[:2], "started": bool(card and card.servers),
            "hercules": [], "trace": chpid in img.osa_debug,
            "osc_ports": ports, "port": {"id": 0, "state": ports[0]["state"]},
            "params": {}, "mac_override": "", "card_mode": store.get("modes", {}).get("0", "Auto negotiate"),
            "card_modes": CARD_MODES, "active": bool(store.get("active")), "mode": "3270"}

    def card_info_3215(self, img, chpid, devs, store, card):
        M = m15()
        s = (store.get("active") or M.empty_config())["server"]
        configured = M.server_configured(s)
        name = interface_of(s["host_ip"]) if configured else ""
        net = self.se.osa.netstat(name)
        listening = bool(card and card.servers)
        port = {"id": 0, "configured": configured, "listening": listening,
                "state": "Enabled" if listening else ("Definition error" if configured else "Not configured"),
                "local_mac": net["mac"] or "Not available", "universal_mac": net["mac"] or "Not available",
                "configured_mode": store.get("modes", {}).get("0", "Auto negotiate"),
                "active_mode": "Auto negotiate (host interface)" if net["mac"] else "Unknown",
                "tcp_port_name": s.get("name", "") if configured else "", "owner_id": "", "owner_mac": "000000000000",
                "tx_packets": net["tx_packets"], "rx_packets": net["rx_packets"],
                "tx_octets": net["tx_bytes"], "rx_octets": net["rx_bytes"],
                "iface": name, "address": f"{s['host_ip']}:{s['port']}" if configured else ""}
        return {
            "chpid": chpid, "type": "OSC", "mode": "3215", "devices": [d["devnum"] for d in devs],
            "description": "OSA-ICC 3215 console controller (Hercules 3215 devices)" + self.shared_text(img, chpid),
            "lan_port_type": "OSC-ICC 3215 for TPF",
            "code_level": self.se._hercules_version[:2], "started": listening,
            "hercules": [], "trace": chpid in img.osa_debug, "osc_ports": [port], "port": {"id": 0, "state": port["state"]},
            "params": {}, "mac_override": "", "card_mode": port["configured_mode"],
            "card_modes": M.CARD_MODES, "active": bool(store.get("active"))}

    async def clients(self, img, chpid):
        """Display client connections: every session of the active table."""
        store = self.load(img, chpid)
        card = self.card(img, chpid)
        rows = []
        if self.mode(img, chpid) == "3215":
            for s in sorted((store.get("active") or m15().empty_config())["sessions"], key=lambda s: s["index"]):
                ss = card.sessions.get(s["index"]) if card else None
                rows.append({"index": s["index"], "status": ss.state if ss else "Not configured",
                             "mac": arp_mac(ss.client_ip) if ss and ss.client_ip else "00:00:00:00:00:00",
                             "client_ip": ss.client_ip if ss and ss.client_ip else "0.0.0.0",
                             "tcp_port": ss.client_port if ss else 0, "socket": ss.socket if ss else 0,
                             "rule": ss.rule if ss else "Unknown", "device": s["device"], "name": s.get("name", ""),
                             "partition": ss.img.name if card and card.share and ss and ss.img else ""})
            return rows
        for s in sorted((store.get("active") or empty_config())["sessions"], key=lambda s: s["index"]):
            ss = card.sessions.get(s["index"]) if card else None
            st = ss.state if ss else "Available" if card else "Not configured"
            rows.append({"index": s["index"], "status": st,
                         "port": ss.port_id if ss and ss.port_id is not None else (0 if ss is None else ""),
                         "mac": arp_mac(ss.client_ip) if ss and ss.client_ip else "00:00:00:00:00:00",
                         "client_ip": ss.client_ip if ss and ss.client_ip else "0.0.0.0",
                         "tcp_port": ss.client_port if ss else 0, "socket": ss.socket if ss else 0,
                         "lt_index": s["index"] - 1, "rule": ss.rule if ss else "Unknown",
                         "logo_disabled": "No" if store.get("logo", {}).get(str(s["index"]), True) else "Yes",
                         "device": s["device"], "lu": s.get("lu", ""),
                         "partition": ss.img.name if card and card.share and ss and ss.img else ""})
        return rows

    def active_sessions(self, img, chpid):
        store = self.load(img, chpid)
        card = self.card(img, chpid)
        out = []
        for s in sorted((store.get("active") or {"sessions": []})["sessions"], key=lambda s: s["index"]):
            ss = card.sessions.get(s["index"]) if card else None
            state = "Definition error" if ss and ss.state == "Definition error" else "Available"
            out.append(dict(s, state=state))
        return out

    def shared_text(self, img, chpid):
        sh = self.share(img.name, chpid)
        return f", shared by {', '.join(sh['parts'])}" if sh else ""

    def shared_view(self, ctx):
        """The partitions of a shared channel, for the windows (None if not shared)."""
        if not ctx["share"]:
            return None
        out = []
        for (css, iid), p in sorted(ctx["parts"].items()):
            i = self.se.images.get(p["name"])
            out.append({"name": p["name"], "css": f"{css:02X}", "iid": f"{iid:02X}", "devices": sorted(p["devices"]),
                        "active": bool(i and i.running and ctx["share"]["chpid"] not in i.offline_chpids)})
        return out

    def config_view(self, img, chpid, devs):
        store = self.load(img, chpid)
        ctx = self.ctx(img, devs)
        return {"chpid": chpid, "mode": osc_mode(devs), "iid": f"{ctx['iid']:02X}", "lpar": img.name, "css": f"{ctx['css']:02X}",
                "devices": [{"device": d["devnum"], "type": d["type"].upper()} for d in devs],
                "shared": self.shared_view(ctx),
                "panel": store["panel"], "panel_messages": store["panel_messages"],
                "validated_from": store["validated_from"] if store["validated"] else "",
                "active": store["active"], "activate_errors": store["activate_errors"],
                "sessions_active": self.active_sessions(img, chpid)}

    def put_config(self, img, chpid, devs, body):
        store = self.load(img, chpid)
        cfg = copy.deepcopy(store["panel"])
        M = m15() if osc_mode(devs) == "3215" else None
        if M and "sessions" in body:
            cfg["sessions"] = [M.clean_session(s) for s in body["sessions"]]
        elif "sessions" in body:
            cfg["sessions"] = [clean_session(s) for s in body["sessions"]]
        if M and "server" in body:
            cfg["server"] = M.clean_server(body["server"] or {})
        elif "server" in body:
            srv = body["server"] or {}
            cfg["server"] = {"ports": {str(k): clean_port(v) for k, v in (srv.get("ports") or {}).items() if str(k) in ("0", "1")},
                             "gateway": str(srv.get("gateway") or "0.0.0.0").strip()}
        if cfg != store["panel"]:
            store["panel"] = cfg
            store["panel_messages"] = None
            if store["validated_from"] == "panel":
                store["validated"] = None
        result = {"ok": True}
        if body.get("validate"):
            msgs = (M.validate if M else validate)(cfg, dict(self.ctx(img, devs), local=local_addresses()))
            store["panel_messages"] = msgs
            if not has_errors(msgs):
                store["validated"], store["validated_from"] = copy.deepcopy(cfg), "panel"
            rc = next((m["code"] for m in msgs if m["code"] >= 1000), msgs[0]["code"] if msgs else 0)
            result = {"ok": not has_errors(msgs), "messages": msgs, "rc": rc}
        self.save(img, chpid, store)
        return result

    def title(self, img, chpid):
        sh = self.share(img.name, chpid)
        return f"{self.se.cpc['name']} shared channel {sh['key']}" if sh else f"{self.se.cpc['name']}.{img.name} channel {chpid}"

    def get_source(self, img, chpid):
        store = self.load(img, chpid)
        text = store["source"]
        if text is None:
            text = (m15().to_source if self.mode(img, chpid) == "3215" else to_source)(
                store.get("active") or store["panel"], self.title(img, chpid))
        return {"text": text, "messages": store["source_messages"], "file": f"IQZC{img.name[:4]}{chpid}.trm"}

    def put_source(self, img, chpid, devs, body):
        text = str(body.get("text", ""))
        if len(text) > 200_000:
            return None
        store = self.load(img, chpid)
        if text != store["source"]:
            store["source"] = text
            store["source_messages"] = None
            if store["validated_from"] == "source":
                store["validated"] = None
        result = {"ok": True}
        if body.get("validate"):
            clean = strip_messages(text)
            M = m15() if osc_mode(devs) == "3215" else None
            cfg, msgs = (M.parse_source if M else parse_source)(clean)
            if not has_errors(msgs):
                line_of = {s["index"]: s.pop("line", 0) for s in cfg["sessions"]}
                if M:
                    port_line = {}
                    server_line = cfg["server"].pop("line", 0)
                else:
                    port_line = {int(k): p.pop("line", 0) for k, p in cfg["server"]["ports"].items()}
                    server_line = 0
                for m in first_error((M.validate if M else validate)(cfg, dict(self.ctx(img, devs), local=local_addresses()), panel=False)):
                    if m["session"] is not None:
                        m["line"], m["session_line"] = line_of.get(m["session"], 0), True
                    elif m["port"] is not None:
                        m["line"], m["session_line"] = port_line.get(m["port"], 0), True
                    elif server_line:
                        m["line"], m["session_line"] = server_line, True
                    msgs.append(m)
                msgs = first_error(msgs)
            text = annotate(clean, msgs)
            store["source"], store["source_messages"] = text, msgs
            if not has_errors(msgs):
                for s in cfg["sessions"]:
                    s.pop("line", None)
                for p in ([] if M else cfg["server"]["ports"].values()):
                    p.pop("line", None)
                store["validated"], store["validated_from"] = cfg, "source"
            rc = next((m["code"] for m in msgs if m["code"] >= 1000), msgs[0]["code"] if msgs else 0)
            result = {"ok": not has_errors(msgs), "messages": msgs, "text": text, "rc": rc}
        self.save(img, chpid, store)
        return result

    # -------------------------------------------------------------- actions
    async def action(self, user, img, profile, action, chpid, devs, body):
        se = self.se
        sh = self.share(img.name, chpid)
        where = (f"{se.cpc['name']} shared channel {sh['key']} (from {img.name})" if sh
                 else f"{se.cpc['name']}.{img.name} channel {chpid}")
        store = self.load(img, chpid)
        card = self.card(img, chpid)
        M = m15() if osc_mode(devs) == "3215" else None
        live = ("Connected", "Active") if M else ("Connected", "DHD pending")
        if action == "osa_activate":
            if not store["validated"]:
                return bad(409, "There is no validated configuration to activate. Validate the panel values (Panel configuration "
                                "options) or the source file (Manual configuration options) first.")
            cfg = copy.deepcopy(store["validated"])
            await self.stop(img, chpid, everyone=True)
            store.update(active=cfg, panel=copy.deepcopy(cfg), panel_messages=None,
                         source=(M.to_source if M else to_source)(cfg, where), source_messages=None, activate_errors=[])
            self.save(img, chpid, store)
            restarted = await self.restart(img, chpid)
            if restarted:
                store = self.load(img, chpid)
            await img._hw("SE0035I", f"OSA-ICC: configuration of channel {chpid} activated ({len(cfg['sessions'])} sessions)"
                          + ("" if not store["activate_errors"] else ", with errors"))
            se.console.log_event(user, f"OSA-ICC: {where}: configuration activated")
            return {"restarted": restarted, "errors": store["activate_errors"]}
        if action == "osa_reset":
            await self.stop(img, chpid, everyone=True)
            try:
                os.remove(self.store_path(img, chpid))
            except OSError:
                pass
            img.osa_debug.discard(chpid)
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: reset to defaults")
            return {"reset": True}
        if action == "osa_trace":
            on = bool(body.get("on"))
            for d in devs:
                await img.command(f"t{'+' if on else '-'}{d['devnum']}")
            (img.osa_debug.add if on else img.osa_debug.discard)(chpid)
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: trace mask set {'on' if on else 'off'}")
            return {"trace": on}
        if action == "osa_mode":
            mode = str(body.get("mode", ""))
            pid = str(body.get("port", 0))
            if M:
                pid = "0"     # "Since there is only one port ... This field is not used."
                if mode not in M.CARD_MODES:
                    return bad(400, "Choose one of: " + ", ".join(M.CARD_MODES))
            elif mode not in CARD_MODES or pid not in ("0", "1"):
                return bad(400, "Choose a physical port (0 or 1) and one of: " + ", ".join(CARD_MODES))
            store.setdefault("modes", {})[pid] = mode
            self.save(img, chpid, store)
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: port {pid} card mode set to {mode}")
            return {"mode": mode}
        if action == "osa_diag":
            pid = "0" if M else str(body.get("port", 0))
            if M:
                port = (store.get("active") or M.empty_config())["server"]
                port = port if M.server_configured(port) else None
            else:
                port = ((store.get("active") or empty_config())["server"]["ports"]).get(pid)
            if not port_configured(port) if not M else port is None:
                return bad(409, f"Physical port {pid} is not configured: the command was rejected (reason code A9).")
            dropped = 0
            if card:
                for ss in list(card.sessions.values()):
                    if (M or (ss.port_id is not None and str(ss.port_id) == pid)) and ss.state in live:
                        await card.drop(ss)
                        dropped += 1
            problems = []
            if port["host_ip"] not in local_addresses():
                problems.append(f"Host IP {port['host_ip']} is not an address of the Support Element.")
            if not card or (("0" if M else pid) not in card.servers):
                problems.append(f"The port is not listening on {port['host_ip']}:{port['port']}.")
            if not img.cnslport:
                problems.append("The image's console port is not open.")
            else:
                try:
                    _, w = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", img.cnslport), 3)
                    w.close()
                except (OSError, asyncio.TimeoutError):
                    problems.append("The image's console port does not answer.")
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: port {pid} diagnostics {'failed' if problems else 'completed'}")
            return {"passed": not problems, "problems": problems, "dropped": dropped}
        if action == "osc_drop":
            try:
                idx = int(body.get("session"))
            except (TypeError, ValueError):
                return bad(400, f"Enter a session index from the session table (1-{32 if M else 120}).")
            ss = card.sessions.get(idx) if card else None
            if ss is None:
                return bad(409, f"Session {idx} is not in the active session configuration.")
            if ss.state not in live and not (M and ss.leg):
                return bad(409, f"Session {idx} is not connected (status: {ss.state}).")
            await card.drop(ss)
            await img._hw("SE0036I", f"OSA-ICC channel {chpid} session {idx} dropped by {user}")
            se.console.log_event(user, f"OSA-ICC: {where}: session {idx} dropped")
            return {"dropped": idx}
        if action == "osc_logo" and M:
            return bad(409, "The 3215 mode has no logo: a client is asked for its session name instead.")
        if action == "osc_logo":
            try:
                idx = int(body.get("session"))
            except (TypeError, ValueError):
                return bad(400, "Enter a session index from the session table (1-120).")
            if not any(s["index"] == idx for s in (store.get("active") or empty_config())["sessions"]):
                return bad(409, f"Session {idx} is not in the active session configuration.")
            store.setdefault("logo", {})[str(idx)] = bool(body.get("enable"))
            self.save(img, chpid, store)
            se.console.log_event(user, f"OSA-ICC: {where}: logo of session {idx} {'enabled' if body.get('enable') else 'disabled'}")
            return {"logo": bool(body.get("enable"))}
        if action == "osc_ping":
            ip = str(body.get("ip", "")).strip()
            if not ip_ok(ip):
                return bad(400, "Enter the client's IP address in dotted decimal format.")
            try:
                length = int(body.get("length", 256)); count = int(body.get("count", 1)); timeout = int(body.get("timeout", 10))
            except (TypeError, ValueError):
                return bad(400, "The length, count and timeout are whole numbers.")
            if not (8 <= length <= 32000 and 1 <= count <= 10 and 1 <= timeout <= 60):
                return bad(400, "Length 8-32000 bytes, count 1-10, timeout 1-60 seconds.")
            ping = shutil.which("ping")
            if not ping:
                return {"output": "Ping is not available: the Support Element's host has no ping command."}
            proc = await asyncio.create_subprocess_exec(ping, "-n", "-c", str(count), "-s", str(length), "-W", str(timeout), ip,
                                                        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), count * (timeout + 1) + 5)
            except asyncio.TimeoutError:
                proc.kill()
                out = b"Timed out.\n"
            se.console.log_event(user, f"OSA-ICC: {where}: ping {ip}")
            return {"output": out.decode(errors="replace")}
        if action == "osc_query":
            return {"output": self.query(img, chpid, str(body.get("command", "")).strip())}
        return bad(404, f"Unknown task {action}")

    def query(self, img, chpid, command):
        words = command.lower().split()
        if not words or words[0] == "help":
            topic = words[1] if len(words) > 1 else ""
            helps = {"arp": "arp - the ARP cache of the card's network: IP address, MAC address, interface.",
                     "route": "route - the routing table of the card's network.",
                     "sessions": "sessions - the sessions of the active configuration and their state.",
                     "server": "server - the physical ports and whether they are listening."}
            if topic in helps:
                return helps[topic] + "\n"
            return "Supported commands: arp, route, sessions, server, help. Enter help <command> for more.\n"
        if words[0] == "arp":
            try:
                lines = open("/proc/net/arp").read().splitlines()[1:]
            except OSError:
                lines = []
            return "IP address       MAC address        Interface\n" + "".join(
                f"{f[0]:<16} {f[3].upper():<18} {f[5]}\n" for f in (ln.split() for ln in lines) if len(f) >= 6)
        if words[0] == "route":
            out = "Destination      Gateway          Mask             Interface\n"
            try:
                for ln in open("/proc/net/route").read().splitlines()[1:]:
                    f = ln.split()
                    h = lambda x: socket.inet_ntoa(struct.pack("<I", int(x, 16)))
                    out += f"{h(f[1]):<16} {h(f[2]):<16} {h(f[7]):<16} {f[0]}\n"
            except (OSError, IndexError, ValueError):
                pass
            return out
        card = self.card(img, chpid)
        if words[0] == "sessions":
            if not card:
                return "The card has no active configuration, or the channel is not online.\n"
            return "".join(f"{i:3d} {ss.cfg['device']} {ss.state:<17} {ss.client_ip or '-'}\n" for i, ss in sorted(card.sessions.items()))
        if words[0] == "server":
            if not card:
                return "The card has no active configuration, or the channel is not online.\n"
            if "ports" not in card.cfg["server"]:
                p = card.cfg["server"]
                return f"Server {p.get('name', '')}: {p['host_ip']}:{p['port']} {'listening' if card.servers else 'not listening'}\n"
            return "".join(f"Physical port {pid}: {p['host_ip']}:{p['port']} {'listening' if pid in card.servers else 'not listening'}\n"
                           for pid, p in sorted(card.cfg["server"]["ports"].items()) if port_configured(p))
        return f"{words[0]}: unknown command. Enter help for a list of commands.\n"
