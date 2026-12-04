"""OSA-ICC 3215 support: OSC channels of 3215 devices, after "Open Systems
Adapter-Express Integrated Console Controller 3215 Support" (SA23-2247-00).

An OSC channel whose devices are all 3215 consoles (CHPARM=40 on a real
machine; here a channel path of 3215 devices) carries the 3215 line-mode data
stream instead of 3270.  It has one physical port, up to 32 sessions, and its
own session table (session name, client IP, attention delay), server
configuration (session reconnect time, Telnet NOP interval, MTU default 576),
source file tags and messages.  A client (the TPF Operations Server, or any
telnet client) connects, is asked for a session name ("OSAC1002I Send Session
Name +"), and is then relayed to the session's 3215 on Hercules' console port.
"""

import asyncio
import re
import time

from .console import TelnetConsole, IAC, DO, DONT, WILL, WONT, SB, SE
from .osc import (CODES as CODES3270, MSG_LINE, NAME_RE, TOKEN, OscCard, definition_error, has_errors, ip_int, ip_ok, mask_ok)

MAX_SESSIONS = 32
TYPES = {"3215"}
CARD_MODES = ["Auto negotiate", "10 Mb, half duplex", "10 Mb, full duplex", "100 Mb, half duplex", "100 Mb, full duplex",
              "1000 Mb, full duplex"]
NOP = 241

# Chapter 4, tables 4 to 6: the codes that differ from the 3270 guide's.
CODES = dict(CODES3270)
CODES.update({
    1034: "Missing DEFAULT_GATEWAY tag",
    1035: "Missing SUBNET_MASK tag",
    1036: "Missing ETHERNET tag",
    1038: "Missing MTU tag",
    1122: "Session # is not between [1 and 32]",
    1128: "This session is missing one of the mandatory tags: css, iid, device or attn_delay",
    1240: "No Session Reconnect Timeout value",
    1241: "Can't define Session Reconnect Timeout outside of card configuration",
    1242: "Session Reconnect value is outside of 0-86400 range",
    1243: "Session Reconnect value has to be a decimal number in seconds (s)",
    1250: "No Telnet Noop Time Interval value",
    1251: "Can't define Telnet Noop Time Interval outside of card configuration",
    1252: "Telnet Noop Time Interval outside of range 0 - 180 range",
    1253: "Telnet Noop Time Interval has to be a decimal number in seconds (s)",
    1260: "Can't define session name outside of session configuration area",
    1261: "Have to define session name between <SESSION#> and </SESSION#> tags",
    1262: "Unsupported session name length",
    1263: "Session name value not present",
    1270: "Can't define attention delay outside of session configuration area",
    1271: "Have to define attention delay between <SESSION#> and </SESSION#> tags",
    1272: "Attention delay value is outside 3-60 range",
    1273: "Attention delay value not present",
    1280: "1280: Session name must be unique per session. Sessions {x} and {y} are in conflict.",
    1281: "1281: Session name is not specified for session {x}",
    506: "The session is in Definition Error state because CSS is not defined in IOCDS",
    509: "This session is in Definition Error state because device is not defined for IOCDS",
})
PANEL_TEXT = {
    1010: "Session #{x} and session #{y} are defining same device; i.e. same css/mifid/device",
    1042: "Invalid server IP value: {v}", 1046: "Unsupported name format", 1052: "Invalid server port value: {v}",
    1062: "Invalid server gateway value: {v}", 1072: "Invalid server subnetMask value: {v}",
    1082: "Invalid server LAN PARM value", 1092: "Invalid server MTU value: {v}",
    1132: "Session #{x} has out of range CSS value", 1142: "Session #{x} has out of range IID value.",
    1152: "Session #{x} has out of range device number value", 1172: "Session #{x} has invalid session IP value",
    1242: "Invalid session reconnection value: {v}", 1252: "Invalid Telnet Noop Time Interval value: {v}",
    1262: "Session #{x} has an invalid session name", 1272: "Session #{x} has out of range attention delay",
    1280: "Session name has to be unique per session. Sessions {x} and {y} are in conflict.",
    1281: "Session name is not specified for session #{x}",
    506: "Session {x} is in Definition Error state because CSS is not defined in IOCDS",
    507: "Session {x} is in Definition Error state because IID is not defined for CSS in IOCDS",
    509: "Session {x} is in Definition Error state because device is not defined for IOCDS",
}
# Messages to the client (table 3).
CLIENT = {1002: "OSAC1002I Send Session Name +", 2001: "OSAC2001E Bad syntax for session name +",
          2002: "OSAC2002E IP not matching +", 2003: "OSAC2003E Session name not defined +",
          2004: "OSAC2004E Timeout waiting for session info +", 2005: "OSAC2005E Session name already in use +",
          2010: "OSAC2010E Disconnecting because of the configuration mismatch +",
          2011: "OSAC2011E Disconnecting because OSA-ICC reset +"}


def msg(code, *, x="", y="", v="", panel=False, session=None, line=0):
    text = (PANEL_TEXT.get(code) if panel else None) or CODES.get(code, "")
    return {"code": code, "severity": "W" if code < 1000 else "E", "text": text.format(x=x, y=y, v=v),
            "where": f"Session {session}" if session is not None else "", "session": session, "port": None, "line": line}


SESSION_NAME_RE = re.compile(r"^[\x21-\x7E]{1,25}$")


def empty_config():
    return {"server": {"name": "", "host_ip": "0.0.0.0", "port": 0, "gateway": "0.0.0.0", "subnet": "0.0.0.0",
                       "frame": "DIX", "mtu": 576, "reconnect": 180, "noop": 180}, "sessions": []}


def server_configured(s) -> bool:
    return bool(s) and (s.get("host_ip") not in ("", "0.0.0.0") or int(s.get("port") or 0) != 0)


def clean_session(s: dict) -> dict:
    def num(v, base=10, default=None):
        if v is None or v == "":
            return default
        try:
            return int(str(v), base)
        except (TypeError, ValueError):
            return -1
    dev = str(s.get("device", "")).strip().upper()
    ip = str(s.get("client_ip") or "").strip()
    return {"index": num(s.get("index"), 10, -1), "css": num(s.get("css", 0), 16, 0), "iid": num(s.get("iid", 1), 16, -1),
            "device": f"{int(dev, 16):04X}" if re.fullmatch(r"[0-9A-F]{1,4}", dev) else dev,
            "name": str(s.get("name") or "").strip(), "client_ip": "" if ip in ("", "0.0.0.0") else ip,
            "attn": num(s.get("attn"), 10, 3)}


def clean_server(p: dict) -> dict:
    def num(v, default):
        try:
            return int(str(v).strip()) if str(v).strip() != "" else default
        except (TypeError, ValueError):
            return -1
    return {"name": str(p.get("name") or "").strip(), "host_ip": str(p.get("host_ip") or "0.0.0.0").strip(),
            "port": num(p.get("port"), 0), "gateway": str(p.get("gateway") or "0.0.0.0").strip(),
            "subnet": str(p.get("subnet") or "0.0.0.0").strip(), "frame": str(p.get("frame") or "DIX").upper(),
            "mtu": num(p.get("mtu"), 576), "reconnect": num(p.get("reconnect"), 180), "noop": num(p.get("noop"), 180)}


def validate(cfg: dict, ctx: dict, panel=True) -> list:
    """The 3215 guide's checks; ctx as for the 3270 mode."""
    out = []
    P = dict(panel=panel)
    s = cfg["server"]
    if not server_configured(s):
        out.append(msg(1283, **P))
    else:
        if not ip_ok(s.get("host_ip", "")) or s["host_ip"] == "0.0.0.0":
            out.append(msg(1042, v=s.get("host_ip"), **P))
        elif ctx.get("local") is not None and s["host_ip"] not in ctx["local"]:
            out.append(msg(991, v=s["host_ip"], **P))
        if not 1 <= int(s.get("port") or 0) <= 65535:
            out.append(msg(1052, v=s.get("port"), **P))
        name = str(s.get("name") or "")
        if not name and not panel:
            out.append(msg(1045, **P))
        elif name and (len(name) > 15 or not NAME_RE.match(name)):
            out.append(msg(1044 if len(name) > 15 and not panel else 1046, v=name, **P))
    if not ip_ok(s.get("gateway") or "0.0.0.0"):
        out.append(msg(1062, v=s.get("gateway"), **P))
    if not mask_ok(s.get("subnet") or "0.0.0.0"):
        out.append(msg(1072, v=s.get("subnet"), **P))
    if str(s.get("frame", "DIX")).upper() not in ("DIX", "SNAP"):
        out.append(msg(1082, v=s.get("frame"), **P))
    if not isinstance(s.get("mtu"), int) or not 256 <= s["mtu"] <= 1492:
        out.append(msg(1092, v=s.get("mtu"), **P))
    if not isinstance(s.get("reconnect"), int) or not 0 <= s["reconnect"] <= 86400:
        out.append(msg(1242, v=s.get("reconnect"), **P))
    if not isinstance(s.get("noop"), int) or not 0 <= s["noop"] <= 180:
        out.append(msg(1252, v=s.get("noop"), **P))
    seen_dev, seen_name, seen_index = {}, {}, set()
    for x in cfg["sessions"]:
        i = x["index"]
        w = dict(session=i, x=i, **P)
        if not 1 <= i <= MAX_SESSIONS:
            out.append(msg(1122, **w))
        if i in seen_index:
            out.append(msg(1126, **w))
        seen_index.add(i)
        bad = False
        if x.get("css") not in (0, 1, 2, 3):
            out.append(msg(1132, **w)); bad = True
        if not isinstance(x.get("iid"), int) or not 1 <= x["iid"] <= 15:
            out.append(msg(1142, **w)); bad = True
        try:
            dev = int(str(x.get("device")), 16)
            if not 1 <= dev <= 0xFFFF:
                raise ValueError
        except (TypeError, ValueError):
            out.append(msg(1152, **w)); bad = True
            dev = None
        name = x.get("name") or ""
        if not name:
            out.append(msg(1281, **w))
        elif not SESSION_NAME_RE.match(name):
            out.append(msg(1262, **w))
        elif name.upper() in seen_name:
            out.append(msg(1280, session=i, x=seen_name[name.upper()], y=i, panel=panel))
        else:
            seen_name[name.upper()] = i
        if x.get("client_ip") and not ip_ok(x["client_ip"]):
            out.append(msg(1172, **w))
        if not isinstance(x.get("attn"), int) or not 3 <= x["attn"] <= 60:
            out.append(msg(1272, **w))
        if bad or dev is None:
            continue
        key = (x["css"], x["iid"], dev)
        if key in seen_dev:
            out.append(msg(1010, session=i, x=seen_dev[key], y=i, panel=panel))
        seen_dev[key] = i
        devnum = f"{dev:04X}"
        code, _ = definition_error(ctx, x["css"], x["iid"], devnum)
        if code:
            out.append(msg(code, **w))
    return out


def to_source(cfg: dict, title: str) -> str:
    s = cfg["server"]
    L = [f"// OSA-ICC 3215 configuration of {title}",
         f"// Generated by the Hercules SE/HMC console on {time.strftime('%m/%d/%Y %H:%M:%S')}",
         "<OSC_SERVER>",
         f"  HOST_IP= {s.get('host_ip', '0.0.0.0')}",
         f"  PORT= {s.get('port', 0)}",
         f"  DEFAULT_GATEWAY= {s.get('gateway') or '0.0.0.0'}",
         f"  SUBNET_MASK= {s.get('subnet') or '0.0.0.0'}",
         f"  ETHERNET_FRAME= {s.get('frame', 'DIX')}",
         f"  NAME= {s.get('name') or 'OSC_3215'}",
         f"  MTU= {s.get('mtu', 576)}",
         f"  SESSION_RECONNECTION_TIMEOUT= {s.get('reconnect', 180)}",
         f"  TELNET_NOOP_TIME_INTERVAL= {s.get('noop', 180)}",
         "</OSC_SERVER>", "<CONFIG_SESSION>"]
    for x in sorted(cfg["sessions"], key=lambda x: x["index"]):
        L += [f"<SESSION{x['index']}>",
              f"  CSS= {x['css']:02X} IID= {x['iid']:02X} DEVICE= {str(x['device']).upper()}",
              f"  SESSION_NAME= {x.get('name', '')}"]
        if x.get("client_ip"):
            L.append(f"  CLIENT_IP= {x['client_ip']}")
        L += [f"  ATTN_DELAY= {x.get('attn', 3)}", f"</SESSION{x['index']}>"]
    L += ["</CONFIG_SESSION>", ""]
    return "\n".join(L)


SERVER_KEYS = {  # key: (outside the card area, duplicate, no value), missing
    "HOST_IP": ((1041, 1039, 1040), 1032), "PORT": ((1051, 1053, 1050), 1033),
    "DEFAULT_GATEWAY": ((1061, 1063, 1060), 1034), "SUBNET_MASK": ((1071, 1073, 1070), 1035),
    "ETHERNET_FRAME": ((1081, 1083, 1080), 1036), "NAME": ((1047, 1048, 1045), 1037), "MTU": ((1091, 1094, 1090), 1038),
    "SESSION_RECONNECTION_TIMEOUT": ((1241, 1241, 1240), None), "TELNET_NOOP_TIME_INTERVAL": ((1251, 1251, 1250), None)}
SESSION_KEYS = {  # key: (outside the session area, outside a session, duplicate, no value)
    "CSS": (1130, 1131, 1134, 1133), "IID": (1140, 1141, 1144, 1143), "MIFID": (1140, 1141, 1144, 1143),
    "DEVICE": (1150, 1151, 1154, 1153), "CLIENT_IP": (1170, 1171, 1174, 1173),
    "SESSION_NAME": (1260, 1261, 1261, 1263), "ATTN_DELAY": (1270, 1271, 1271, 1273)}
ALL_KEYS = list(SERVER_KEYS) + list(SESSION_KEYS)


def full_key(word):
    w = word.upper().replace(" ", "")
    if w in ALL_KEYS:
        return w
    if len(w) >= 4:
        hits = [k for k in ALL_KEYS if k.startswith(w)]
        if len(hits) == 1:
            return hits[0]
    return None


def parse_source(text: str):
    """The source file as a configuration and the messages, stopping at the
    first error (as parse_source of the 3270 mode)."""
    cfg = empty_config()
    srv = cfg["server"]
    msgs = []
    toks = []
    for n, raw in enumerate(text.split("\n"), 1):
        line = re.sub(r"([A-Za-z_]+)\s+=", r"\1=", raw.split("//", 1)[0])   # "TAG =" as "TAG="
        pos = 0
        while pos < len(line):
            m = TOKEN.match(line, pos)
            if not m or m.end() == pos:
                break
            pos = m.end()
            if m.group(1):
                toks.append((n, m.group(1)))

    def err(code, n, **kw):
        msgs.append(msg(code, panel=False, line=n, **kw))
        return cfg, msgs

    area, sess = None, None
    seen_server = seen_sessions = False
    server_keys, keys_here, seen_index = set(), set(), set()
    server_line = 1
    i = 0
    while i < len(toks):
        n, t = toks[i]
        i += 1
        up = t.upper()
        if t.startswith("<"):
            if not t.endswith(">"):
                return err(1124 if up.startswith("</SESS") else 1120 if up.startswith("<SESS") else 1290, n)
            tag = up[1:-1]
            if tag == "OSC_SERVER":
                if area == "session":
                    return err(1021, n)
                if seen_server:
                    return err(1020, n)
                area, seen_server, server_line = "server", True, n
            elif tag == "/OSC_SERVER":
                if area != "server":
                    return err(1030, n)
                for k, (_, missing) in SERVER_KEYS.items():
                    if missing and k not in server_keys:
                        return err(missing, n)
                area = None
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
                if int(num) in seen_index:
                    return err(1126, n)
                sess, keys_here = int(num), set()
                seen_index.add(sess)
                cfg["sessions"].append({"index": sess, "css": None, "iid": None, "device": None, "name": "", "client_ip": "",
                                        "attn": None, "line": n})
            elif tag.startswith("/SESSION"):
                if sess is None or tag[len("/SESSION"):] != str(sess):
                    return err(1125, n)
                x = cfg["sessions"][-1]
                if x["css"] is None or x["iid"] is None or x["device"] is None or x["attn"] is None:
                    return err(1128, n, session=sess)
                sess = None
            else:
                return err(1290, n)
            continue
        if not t.endswith("="):
            return err(1290, n)
        key = full_key(t[:-1].strip())
        if key is None:
            return err(1290, n)
        val = None
        if i < len(toks) and toks[i][0] == n and not toks[i][1].startswith("<") and not toks[i][1].endswith("="):
            val = toks[i][1]
            i += 1
        if key in SERVER_KEYS:
            (outside, dup, none), _ = SERVER_KEYS[key]
            if area != "server":
                return err(outside, n)
            if key in server_keys:
                return err(dup, n)
            server_keys.add(key)
            if val is None:
                return err(none, n)
            if key == "HOST_IP":
                if not ip_ok(val):
                    return err(1042, n)
                srv["host_ip"] = val
            elif key == "PORT":
                if not val.isdigit() or not 1 <= int(val) <= 65535:
                    return err(1052, n)
                srv["port"] = int(val)
            elif key == "DEFAULT_GATEWAY":
                if not ip_ok(val):
                    return err(1062, n)
                srv["gateway"] = val
            elif key == "SUBNET_MASK":
                if not ip_ok(val):
                    return err(1072, n)
                srv["subnet"] = val
            elif key == "ETHERNET_FRAME":
                if val.upper() not in ("DIX", "SNAP"):
                    return err(1082, n)
                srv["frame"] = val.upper()
            elif key == "NAME":
                if len(val) > 15:
                    return err(1044, n)
                if not NAME_RE.match(val):
                    return err(1046, n)
                srv["name"] = val
            elif key == "MTU":
                if not val.isdigit():
                    return err(1093, n)
                if not 256 <= int(val) <= 1492:
                    return err(1092, n)
                srv["mtu"] = int(val)
            elif key == "SESSION_RECONNECTION_TIMEOUT":
                if not val.isdigit():
                    return err(1243, n)
                if int(val) > 86400:
                    return err(1242, n)
                srv["reconnect"] = int(val)
            elif key == "TELNET_NOOP_TIME_INTERVAL":
                if not val.isdigit():
                    return err(1253, n)
                if int(val) > 180:
                    return err(1252, n)
                srv["noop"] = int(val)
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
        x = cfg["sessions"][-1]
        w = dict(session=sess, x=sess)
        if val is None:
            return err(none, n, **w)
        if key == "CSS":
            if not re.fullmatch(r"[0-9A-Fa-f]{1,2}", val) or int(val, 16) > 3:
                return err(1132, n, **w)
            x["css"] = int(val, 16)
        elif k == "IID":
            if not re.fullmatch(r"[0-9A-Fa-f]{1,2}", val) or not 1 <= int(val, 16) <= 15:
                return err(1142, n, **w)
            x["iid"] = int(val, 16)
        elif key == "DEVICE":
            if not re.fullmatch(r"[0-9A-Fa-f]{1,4}", val) or int(val, 16) == 0:
                return err(1152, n, **w)
            x["device"] = f"{int(val, 16):04X}"
        elif key == "CLIENT_IP":
            if not ip_ok(val):
                return err(1172, n, **w)
            x["client_ip"] = "" if val == "0.0.0.0" else val
        elif key == "SESSION_NAME":
            if not SESSION_NAME_RE.match(val):
                return err(1262, n, **w)
            x["name"] = val
        elif key == "ATTN_DELAY":
            if not val.isdigit() or not 3 <= int(val) <= 60:
                return err(1272, n, **w)
            x["attn"] = int(val)
    if area == "server":
        return err(1031, toks[-1][0] if toks else 1)
    if not seen_server:
        return err(1283, 1)
    srv["line"] = server_line
    return cfg, msgs


# ---------------------------------------------------------------- the card

class Session3215:
    def __init__(self, cfg):
        self.cfg = cfg
        self.state = "Available"
        self.writer = None
        self.leg = None
        self.pump = None
        self.noop = None
        self.reconnect = None
        self.client_ip, self.client_port, self.socket = "", 0, 0
        self.rule = "Unknown"
        self.img = None           # the image the session is connected to


class Card3215:
    """One OSC channel in 3215 mode: its listener and sessions."""

    def __init__(self, osc, img, chpid, cfg, store):
        self.osc, self.se, self.img, self.chpid = osc, osc.se, img, chpid
        self.cfg, self.store = cfg, store
        self.servers, self.sessions, self.errors = {}, {}, []
        self.ctx, self.share = None, None

    # a shared channel's sessions go to their partitions as in 3270 mode
    where, image_of, detach = OscCard.where, OscCard.image_of, OscCard.detach

    async def start(self, devs):
        ctx = self.ctx = self.osc.ctx(self.img, devs)
        msgs = validate(self.cfg, dict(ctx, local=None))
        bad = {m["session"] for m in msgs if m["code"] in (506, 507, 508, 509) or (m["code"] >= 1000 and m["session"])}
        for x in self.cfg["sessions"]:
            ss = Session3215(x)
            if x["index"] in bad:
                ss.state = "Definition error"
            self.sessions[x["index"]] = ss
        self.errors = [f"{m['code']} {m['where']}: {m['text']}" for m in msgs if m["severity"] == "E" or m["code"] in (506, 507, 508, 509)]
        s = self.cfg["server"]
        if server_configured(s):
            try:
                self.servers["0"] = await asyncio.start_server(self.client, s["host_ip"], int(s["port"]), reuse_address=True)
            except OSError as e:
                self.errors.append(f"Cannot listen on {s['host_ip']}:{s['port']}: {e.strerror or e}")
        return self.errors

    async def stop(self):
        for srv in self.servers.values():
            srv.close()
        self.servers = {}
        for ss in self.sessions.values():
            if ss.writer:
                await self.say(ss.writer, 2011)
            await self.drop(ss)

    @staticmethod
    async def say(writer, code_or_text):
        text = CLIENT.get(code_or_text, code_or_text) if isinstance(code_or_text, int) else code_or_text
        try:
            writer.write(text.encode("ascii", "replace") + b"\r\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass

    async def drop(self, ss):
        for t in ("pump", "noop", "reconnect"):
            task = getattr(ss, t)
            if task and task is not asyncio.current_task():
                task.cancel()
            setattr(ss, t, None)
        if ss.writer:
            try:
                ss.writer.close()
            except Exception:
                pass
            ss.writer = None
        if ss.leg:
            ss.leg.close()
            ss.leg = None
        if ss.state in ("Connected", "Active"):
            ss.state = "Available"
        ss.client_ip, ss.client_port, ss.socket, ss.rule = "", 0, 0, "Unknown"
        ss.img = None

    async def read_line(self, reader, writer, timeout):
        """A line from a telnet client; options are refused."""
        buf = bytearray()
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise asyncio.TimeoutError()
            b = await asyncio.wait_for(reader.read(1), left)
            if not b:
                raise ConnectionResetError()
            c = b[0]
            if c == IAC:
                cmd = (await reader.read(1))[:1]
                if cmd and cmd[0] in (DO, DONT, WILL, WONT):
                    opt = (await reader.read(1))[0]
                    if cmd[0] == DO:
                        writer.write(bytes([IAC, WONT, opt]))
                    elif cmd[0] == WILL:
                        writer.write(bytes([IAC, DONT, opt]))
                elif cmd and cmd[0] == SB:
                    while True:
                        x = await reader.read(1)
                        if not x or (x[0] == IAC and (await reader.read(1))[:1] == bytes([SE])):
                            break
                continue
            if c in (10, 13):
                if buf:
                    return buf.decode("ascii", "replace")
                continue
            if c != 0:
                buf.append(c)
            if len(buf) > 200:
                return buf.decode("ascii", "replace")

    async def client(self, reader, writer):
        peer = writer.get_extra_info("peername") or ("0.0.0.0", 0)
        ss = None
        try:
            if not self.osc.users(self):
                writer.close()
                return
            await self.say(writer, 1002)
            try:
                name = (await self.read_line(reader, writer, 60)).strip()
            except asyncio.TimeoutError:
                await self.say(writer, 2004)
                return
            if not SESSION_NAME_RE.match(name):
                await self.say(writer, 2001)
                return
            ss = next((x for x in self.sessions.values() if (x.cfg.get("name") or "").upper() == name.upper()), None)
            if ss is None:
                await self.say(writer, 2003)
                return
            if ss.state == "Definition error":
                await self.say(writer, 2010)
                ss = None
                return
            if ss.cfg.get("client_ip") and ss.cfg["client_ip"] != peer[0]:
                await self.say(writer, 2002)
                ss = None
                return
            if ss.writer is not None:
                await self.say(writer, 2005)
                ss = None
                return
            img = ss.img if ss.leg is not None and ss.img else self.image_of(ss.cfg)
            if img is None:
                await self.say(writer, f"The partition of session {ss.cfg['name']} is not active +")
                ss = None
                return
            if ss.reconnect:
                ss.reconnect.cancel()
                ss.reconnect = None
            ss.writer, ss.state, ss.img = writer, "Connected", img
            ss.client_ip, ss.client_port = peer[0], peer[1]
            sock = writer.get_extra_info("socket")
            ss.socket = sock.fileno() if sock else 0
            ss.rule = "Session name and IP" if ss.cfg.get("client_ip") else "Session name only"
            srv = self.cfg["server"]
            await self.say(writer, f"OSAC1001I connected to OSA-ICC {srv.get('name') or ''} via IP address {srv['host_ip']} "
                                   f"session name {ss.cfg['name']} session index {ss.cfg['index']} +")
            if ss.leg is None:
                ss.leg = TelnetConsole(img.cnslport, "ascii", ss.cfg["device"])
                try:
                    await ss.leg.connect()
                except Exception as e:
                    ss.leg = None
                    await img._hw("SE0031E", f"OSA-ICC channel {self.chpid} 3215 session {ss.cfg['index']}: device "
                                                  f"{ss.cfg['device']} cannot be reached: {e}")
                    return
                ss.pump = asyncio.create_task(self.from_host(ss, time.monotonic()))
            ss.state = "Active"
            if srv.get("noop"):
                ss.noop = asyncio.create_task(self.nop(ss, writer, srv["noop"]))
            await img._hw("SE0032I", f"OSA-ICC channel {self.chpid} 3215 session {ss.cfg['index']} ({ss.cfg['device']}): "
                                          f"connected from {peer[0]}, session name {ss.cfg['name']}")
            while True:
                line = await self.read_line(reader, writer, 10 ** 9)
                if ss.leg is None:
                    break
                await ss.leg.send(line.encode("ascii", "replace") + b"\r\n")
        except (ConnectionError, OSError, asyncio.IncompleteReadError, IndexError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass
            if ss is not None and ss.writer is writer:
                await self.client_gone(ss)

    async def nop(self, ss, writer, every):
        """Telnet NOP every so often, to find clients that have gone."""
        try:
            while True:
                await asyncio.sleep(every)
                writer.write(bytes([IAC, NOP]))
                await writer.drain()
        except (ConnectionError, OSError):
            writer.close()

    async def from_host(self, ss, start):
        try:
            async for data in ss.leg.read():
                if time.monotonic() - start < 2:
                    # Hercules' own greeting (HHC... lines): the card's message was sent instead
                    data = b"".join(ln for ln in data.splitlines(keepends=True) if not ln.lstrip().startswith(b"HHC"))
                    if not data.strip():
                        continue
                if ss.writer:
                    try:
                        ss.writer.write(data.replace(bytes([IAC]), bytes([IAC, IAC])))
                        await ss.writer.drain()
                    except (ConnectionError, OSError):
                        pass
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        ss.pump = None
        if ss.writer:
            await self.say(ss.writer, 2011)
        await self.drop(ss)

    async def client_gone(self, ss):
        """The client left: the host is told after the session reconnect time,
        unless the session is taken again before that."""
        ss.writer = None
        wait = self.cfg["server"].get("reconnect", 180)
        if ss.noop:
            ss.noop.cancel()
            ss.noop = None
        if wait and ss.leg is not None:
            ss.state = "Available"
            async def later():
                await asyncio.sleep(wait)
                ss.reconnect = None
                await self.drop(ss)
            ss.reconnect = asyncio.create_task(later())
            await (ss.img or self.img)._hw("SE0033I", f"OSA-ICC channel {self.chpid} 3215 session {ss.cfg['index']}: client disconnected, "
                                          f"the host is told in {wait} seconds unless it reconnects")
            return
        img = ss.img or self.img
        await self.drop(ss)
        await img._hw("SE0034I", f"OSA-ICC channel {self.chpid} 3215 session {ss.cfg['index']}: client disconnected")
