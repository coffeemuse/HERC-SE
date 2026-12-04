"""OSA Advanced Facilities and OSA/SF, after "OSA/SF on the Hardware Management
Console" (SC14-7580-02, HMC 2.13.0 and later) and the OSA-Express Implementation
Guide (SG24-5948, appendix C).

Hercules emulates two OSA-Express cards: QETH device groups are channel type
OSD (QDIO) and LCS device groups are channel type OSE (non-QDIO).  An OSE
card's OSA Address Table (OAT) is configured here, as with OSA/SF:

* the panel configuration (Edit OAT entries, Edit SNA timers) and the manual
  configuration (an ASCII source file in the <OSE> format of the manual) are
  edited separately, and each must pass validation, which reports the manual's
  warning (1-999) and error (1000 and up) codes;
* Activate configuration puts the last validated configuration on the card:
  it is converted to a Hercules LCS OAT file, the LCS statement's -o option
  names it, and an online card is restarted (its devices detached and
  attached again);
* after an activation the panel values and the source file are both set from
  the active configuration, as on the HMC.

A unit address (UNITADD) is the low byte of a device number; the image ID
(IID) is the image's LPAR number and the CSS is 0.
"""

import asyncio
import copy
import json
import os
import re
import time

from aiohttp import web

from .osc import OscFacilities, osc_mode

from .media import (IP_RE, lcs_options, mac_error, option, parse_devlist, parse_oat, profile_devices,
                    set_lcs_option)

OSA_TYPES = {"QETH", "OSA", "OSD", "LCS"}
TIMER_DEFAULTS = {"inactivity": 90.0, "response": 10.0, "ack": 1.04, "max_i_frame": 1, "max_xmit_win": 8}
TIMER_KEYS = {"INACTIVITY_TIMER": "inactivity", "RESPONSE_TIMER": "response", "ACK_TIMER": "ack",
              "MAX_I_FRAME": "max_i_frame", "MAX_XMIT_WIN": "max_xmit_win"}
CARD_MODES = ["Auto negotiate", "10 Mbps half duplex", "10 Mbps full duplex", "100 Mbps half duplex",
              "100 Mbps full duplex", "1000 Mbps full duplex"]

# Chapter 4, table 4 (the codes this console can detect), plus two codes of
# its own (990, 3990) for what Hercules' LCS card needs.
CODES = {
    176: "This IP address is already in use.",
    212: "The Inactivity Timer has been rounded off to the nearest 0.12 seconds.",
    214: "It is recommended that the Inactivity timer is set to a value at least 5 times greater than the response timer.",
    222: "The Response Timer has been rounded off to the nearest 0.20 seconds.",
    224: "It is recommended that the Response timer is set to a value greater than or equal to the Acknowledgement Timer.",
    232: "The Acknowledgement Timer has been rounded off to nearest 0.08 seconds.",
    318: "SNA tags which are not present in the configuration file will be generated and set to the specified default values.",
    320: "Adding default <OSE_PORT#> section since at least one SNA OAT entry was defined for this port.",
    506: "The OAT entry cannot be brought on-line because CSS is not defined in the active IOCDS.",
    507: "The OAT entry cannot be brought on-line because IID is not defined for CSS in the active IOCDS.",
    508: "The OAT entry cannot be brought on-line because Device is not defined for IID in the active IOCDS.",
    600: "This warning is generated because the I/O definitions were not found in the Configuration file examined by the validation tool. "
         "The most likely reason for this warning is this is the first invocation of the SE based OSA/SF.",
    990: "Hercules uses only the first home IP address of an OAT entry; the others are kept in the configuration.",
    3010: "Duplicate CSS/IID/UNIT Address combination.",
    3020: "Cannot have multiple <OSE> tags in a file.",
    3021: "Cannot have <OSE> tag within a <OAT_TABLE> section.",
    3023: "<OSE> tag not valid within a <OSE_PORT#> section.",
    3030: "</OSE> tag position not valid.",
    3031: "<OSE> section must be closed by the </OSE> tag.",
    3032: "<OAT_TABLE> section has to be closed by a </OAT_TABLE> tag.",
    3061: "<CSS_IID> section must be closed by a </CSS_IID> tag.",
    3063: "<CSS_IID> tag not valid outside <OAT_TABLE> section.",
    3064: "</CSS_IID> section must be opened by a <CSS_IID> tag.",
    3065: "<CSS_IID> tag not valid inside a <OATENTRY> section.",
    3066: "Duplicate CSS/IID combination within <CSS_IID> section.",
    3067: "CSS keyword value missing from <CSS_IID> section.",
    3068: "IID keyword value missing from <CSS_IID> section.",
    3070: "Missing <OATENTRY> tag in <CSS_IID> section.",
    3071: "CSS keyword value missing before <OATENTRY> section.",
    3072: "IID keyword value missing before <OATENTRY> section.",
    3100: "</OAT_TABLE> tag must be within <OSE>,</OSE> tags.",
    3101: "Duplicate <OAT_TABLE> tags.",
    3110: "Incorrect </OAT_TABLE> position.",
    3121: "<OATENTRY> tag not valid outside of <OAT_TABLE> section.",
    3122: "<OAT_TABLE> section maximum limit reached. (240 maximum)",
    3123: "<OATENTRY> must be closed by a </OATENTRY> tag.",
    3125: "</OATENTRY> section must be opened with a <OATENTRY> tag.",
    3126: "At least one <OATENTRY> tag must be defined in <OAT_TABLE> section.",
    3127: "<OATENTRY> tag not valid outside <CSS_IID> section.",
    3128: "Missing keyword (RECORD_TYPE, PORT_NUM, or UNIT_ADDR) in <OATENTRY> section.",
    3132: "Incorrect CSS keyword value. Range is [0 - 3].",
    3134: "Only 1 CSS keyword allowed in <CSS_IID> section.",
    3135: "CSS keyword not valid outside of <CSS_IID> section.",
    3136: "<CSS_IID> sections need to be ordered in ascending order of CSS.",
    3142: "Incorrect IID keyword value. Range is [0 - F].",
    3144: "Only 1 IID keyword allowed in <CSS_IID> section.",
    3145: "IID keyword not valid outside <CSS_IID> section.",
    3146: "<CSS_IID> sections not in proper ascending order of IID.",
    3147: "IID keyword should follow CSS keyword in <CSS_IID> section.",
    3151: "UNIT_ADDR keyword only valid inside <OATENTRY> section.",
    3152: "Incorrect UNIT_ADDR keyword value. Range is [00 - FD].",
    3154: "Only 1 UNIT_ADDR keyword allowed in <OATENTRY> section.",
    3155: "UNIT_ADDR keyword value must be even for a TCP/IP record entry.",
    3156: "RECORD_TYPE keyword must be specified before UNIT_ADDR keyword.",
    3157: "RECORD_TYPE keyword must be specified before ROUTER_PARM keyword.",
    3158: "RECORD_TYPE keyword must be specified before IP_ADDRESS keyword.",
    3159: "PORT_NUM keyword must be specified before IP_ADDRESS keyword.",
    3160: "PORT_NUM keyword must be specified before ROUTER_PARM keyword.",
    3171: "IP_ADDRESS keyword only valid inside <OATENTRY> section.",
    3172: "IP address is not valid. Must be n.n.n.n where 0 >= n <= 255 and not equal to 0.0.0.0 and 255.255.255.255.",
    3174: "Only 8 IP_ADDRESS keywords may be specified per <OATENTRY> section.",
    3175: "Router keyword value cannot be PRIMARY/SECONDARY since no IP_ADDRESS tag is defined.",
    3177: "Duplicate IP_ADDRESS keyword value within the <OATENTRY> section.",
    3178: "TCP <OATENTRY> section has invalid group size.",
    3181: "RECORD_TYPE keyword only valid inside <OATENTRY> section.",
    3182: "Incorrect RECORD_TYPE keyword value.",
    3184: "Only 1 RECORD_TYPE keyword allowed in <OATENTRY> section.",
    3191: "PORT_NUM keyword only valid inside <OATENTRY> section.",
    3192: "PORT_NUM keyword value must be 0 or 1.",
    3194: "Only 1 PORT_NUM keyword allowed in <OATENTRY> section.",
    3211: "SNA timer keywords are only valid inside an <OSE_PORT#> section.",
    3212: "INACTIVITY_TIMER keyword value must be in the range of [.24 - 90 seconds] - set to 0 to disable.",
    3214: "Only 1 of each SNA timer keyword allowed in <OSE_PORT#> section.",
    3222: "RESPONSE_TIMER keyword value must be in the range of [.20 - 51 seconds].",
    3232: "ACK_TIMER keyword value must be in the range of [.08 - 20.40 seconds].",
    3242: "MAX_I_FRAME keyword value must be in the range of [1 - 4].",
    3252: "MAX_XMIT_WIN keyword value must be in the range of [1 - 16].",
    3261: "ROUTER_PARM keyword only valid inside <OATENTRY> section.",
    3262: "Incorrect ROUTER_PARM keyword value. Valid values are NONE/PRIMARY/SECONDARY.",
    3264: "Only 1 ROUTER_PARM keyword allowed in <OATENTRY>.",
    3265: "Duplicate PRIMARY Router defined for a single port.",
    3266: "Duplicate SECONDARY Router defined for a single port.",
    3270: "ROUTER_PARM keyword is not valid in a SNA OAT entry.",
    3271: "IP_ADDRESS keyword is not valid in a SNA OAT entry.",
    3311: "<OSE_PORT#> tag not valid outside <OSE> section.",
    3312: "Incorrect <OSE_PORT#> section value. Must be 0 or 1.",
    3313: "<OSE_PORT#> sections not ended with </OSE_PORT#>.",
    3315: "Incorrect </OSE_PORT#> section value. Must match value in <OSE_PORT#>.",
    3316: "Only one instance of a specific <OSE_PORT#> tag may appear in the configuration.",
    3320: "</OSE_PORT#> tag must be opened by the <OSE_PORT#> tag.",
    3321: "Missing <OSE_PORT#> section and/or <OATENTRY> section in configuration file.",
    3323: "<OSE_PORT#> tag not valid inside <OAT_TABLE> section.",
    3490: "Unrecognized configuration parameter.",
    3990: "Hercules starts an LCS card only when each of its devices is in exactly one OAT entry of its image "
          "(a TCP/IP entry takes an even/odd pair, an SNA entry one device). Add entries for the devices not used, "
          "or change the number of devices in the image's device statement.",
}


def msg(code, where="", extra=""):
    return {"code": code, "severity": "W" if code < 1000 else "E",
            "text": CODES.get(code, "") + (f" {extra}" if extra else ""), "where": where}


def ip_ok(ip: str) -> bool:
    return bool(IP_RE.match(ip)) and ip not in ("0.0.0.0", "255.255.255.255")


def empty_config():
    return {"entries": [], "ports": {}, "routes": []}


def entry_name(e):
    return f"CSS {e['css']:X} IID {e['iid']:X} unit address {e['ua']}"


# ---------------------------------------------------------------- validation

def validate(cfg: dict, ctx: dict) -> list:
    """Check a configuration for this image's card.  ctx: {iid, uas: {ua:
    devnum}, first: no configuration activated yet, parts: {(css, iid):
    {name, uas}} of every partition that can use the channel}."""
    parts = ctx.get("parts") or {(ctx.get("css", 0), ctx["iid"]): {"name": "", "uas": ctx["uas"]}}
    out = []
    entries = cfg.get("entries", [])
    if ctx.get("first"):
        out.append(msg(600))
    if not entries:
        out.append(msg(3126))
    used, ips, routers = {}, {}, set()
    for e in entries:
        w = entry_name(e)
        if not 0 <= e["css"] <= 3:
            out.append(msg(3132, w)); continue
        if not 0 <= e["iid"] <= 15:
            out.append(msg(3142, w)); continue
        try:
            ua = int(e["ua"], 16)
        except (TypeError, ValueError):
            out.append(msg(3152, w)); continue
        if not 0 <= ua <= 0xFD:
            out.append(msg(3152, w)); continue
        if e["port"] not in (0, 1):
            out.append(msg(3192, w))
        if e["type"] not in ("TCPIP", "SNA"):
            out.append(msg(3182, w)); continue
        uas = [ua, ua + 1] if e["type"] == "TCPIP" else [ua]
        if e["type"] == "TCPIP":
            if ua % 2:
                out.append(msg(3155, w))
            if e.get("router", "NONE") not in ("NONE", "PRIMARY", "SECONDARY"):
                out.append(msg(3262, w))
            if len(e.get("ips", [])) > 8:
                out.append(msg(3174, w))
            if e.get("router", "NONE") != "NONE" and not e.get("ips"):
                out.append(msg(3175, w))
            seen = set()
            for ip in e.get("ips", []):
                if not ip_ok(ip):
                    out.append(msg(3172, w, ip))
                elif ip in seen:
                    out.append(msg(3177, w, ip))
                else:
                    if ip in ips:
                        out.append(msg(176, w, f"{ip} ({ips[ip]})"))
                    ips.setdefault(ip, w)
                seen.add(ip)
            if len(e.get("ips", [])) > 1:
                out.append(msg(990, w))
            r = e.get("router", "NONE")
            if r in ("PRIMARY", "SECONDARY"):
                if (e["port"], r) in routers:
                    out.append(msg(3265 if r == "PRIMARY" else 3266, w))
                routers.add((e["port"], r))
        else:
            if e.get("router", "NONE") not in ("NONE", "", None):
                out.append(msg(3270, w))
            if e.get("ips"):
                out.append(msg(3271, w))
        for u in uas:
            key = (e["css"], e["iid"], u)
            if key in used:
                out.append(msg(3010, w, f"(unit address {u:02X} is also in {used[key]})"))
            used[key] = w
        # does the entry fit the channel's I/O definition?
        part = parts.get((e["css"], e["iid"]))
        if not any(c == e["css"] for c, _ in parts):
            out.append(msg(506, w))
        elif part is None:
            out.append(msg(507, w))
        elif f"{ua:02X}" not in part["uas"]:
            out.append(msg(508, w))
        elif e["type"] == "TCPIP" and f"{ua + 1:02X}" not in part["uas"]:
            out.append(msg(3178, w, f"Unit address {ua + 1:02X} is not a device of this channel."))
        if e["type"] == "SNA" and str(e["port"]) not in cfg.get("ports", {}):
            out.append(msg(320, w))
    for p, t in sorted(cfg.get("ports", {}).items()):
        w = f"port {p}"
        if p not in ("0", "1"):
            out.append(msg(3312, w)); continue
        out += check_timers(t, w)
    # Hercules: every device of the group in exactly one entry of its image
    for (pcss, piid), part in sorted(parts.items()):
        mine = {f"{u:02X}" for (css, iid, u) in used if css == pcss and iid == piid}
        missing = sorted(set(part["uas"]) - mine)
        if entries and missing:
            who = f" ({part['name']})" if len(parts) > 1 else ""
            out.append(msg(3990, "", f"Not in any entry{who}: " + ", ".join(part["uas"][u] for u in missing) + "."))
    return out


def check_timers(t, w):
    out = []
    ina, rsp, ack = float(t.get("inactivity", 90.0)), float(t.get("response", 10.0)), float(t.get("ack", 1.04))
    if ina != 0 and not .24 <= ina <= 90:
        out.append(msg(3212, w))
    elif ina and abs(round(ina / .12) * .12 - ina) > 1e-6:
        out.append(msg(212, w))
    if not .2 <= rsp <= 51:
        out.append(msg(3222, w))
    elif abs(round(rsp / .2) * .2 - rsp) > 1e-6:
        out.append(msg(222, w))
    if not .08 <= ack <= 20.4:
        out.append(msg(3232, w))
    elif abs(round(ack / .08) * .08 - ack) > 1e-6:
        out.append(msg(232, w))
    if ina and ina < 5 * rsp:
        out.append(msg(214, w))
    if rsp < ack:
        out.append(msg(224, w))
    if not 1 <= int(t.get("max_i_frame", 1)) <= 4:
        out.append(msg(3242, w))
    if not 1 <= int(t.get("max_xmit_win", 8)) <= 16:
        out.append(msg(3252, w))
    return out


def complete(cfg: dict) -> dict:
    """The configuration with a default <OSE_PORT#> section for each port with
    an SNA entry (warning 320)."""
    cfg = copy.deepcopy(cfg)
    for e in cfg.get("entries", []):
        if e["type"] == "SNA" and e["port"] in (0, 1):
            cfg.setdefault("ports", {}).setdefault(str(e["port"]), dict(TIMER_DEFAULTS))
    return cfg


def has_errors(msgs) -> bool:
    return any(m["code"] >= 1000 for m in msgs)


# ------------------------------------------------------ manual configuration

def to_source(cfg: dict, title: str) -> str:
    """The configuration as the manual's ASCII file (chapter 3, table 3)."""
    L = [f"// OSE configuration of {title}",
         f"// Generated by OSA/SF on the Hercules SE/HMC console on {time.strftime('%m/%d/%Y %H:%M:%S')}",
         "//",
         "// Anything between <OSE_PORT#> and </OSE_PORT#> tags is port specific configuration:",
         "// the SNA timers, and HERCULES_ROUTE= <network> <mask> (routes for Hercules' host interface).",
         "// Anything between <OAT_TABLE> and </OAT_TABLE> tags is OAT entry specific.",
         "<OSE>"]
    for p, t in sorted(cfg.get("ports", {}).items()):
        L.append(f"  <OSE_PORT{p}>")
        for key, name in TIMER_KEYS.items():
            v = t.get(name, TIMER_DEFAULTS[name])
            L.append(f"    {key}= {v:g}" if isinstance(v, float) else f"    {key}= {v}")
        L += [f"    HERCULES_ROUTE= {r['net']} {r['mask']}" for r in cfg.get("routes", []) if str(r["port"]) == p]
        L.append(f"  </OSE_PORT{p}>")
    routed = {str(r["port"]) for r in cfg.get("routes", [])} - set(cfg.get("ports", {}))
    for p in sorted(routed):
        L.append(f"  <OSE_PORT{p}>")
        L += [f"    HERCULES_ROUTE= {r['net']} {r['mask']}" for r in cfg["routes"] if str(r["port"]) == p]
        L.append(f"  </OSE_PORT{p}>")
    L.append("<OAT_TABLE>")
    groups = {}
    for e in cfg.get("entries", []):
        groups.setdefault((e["css"], e["iid"]), []).append(e)
    for (css, iid), es in sorted(groups.items()):
        L += ["<CSS_IID>", f"CSS= {css:02X}", f"IID= {iid:02X}"]
        for e in sorted(es, key=lambda x: int(x["ua"], 16)):
            L += ["   <OATENTRY>", f"    RECORD_TYPE= {e['type']}", f"    PORT_NUM= {e['port']}", f"    UNIT_ADDR= {e['ua']}"]
            if e["type"] == "TCPIP":
                L.append(f"    ROUTER_PARM= {e.get('router') or 'NONE'}")
                L += [f"    IP_ADDRESS= {ip}" for ip in e.get("ips", [])]
            L.append("   </OATENTRY>")
        L.append("</CSS_IID>")
    L += ["</OAT_TABLE>", "</OSE>"]
    return "\n".join(L) + "\n"


MSG_LINE = re.compile(r"^\s*// OSA/SF \d+ [EW]:")


def parse_source(text: str):
    """Parse the ASCII file -> (cfg, [message with line])."""
    cfg, out = empty_config(), []
    stack, seen_ose, seen_table, ports_seen = [], False, False, set()
    css = iid = None
    group_keys, last_group = set(), None
    entry = None
    port = None
    entries_count = entries_in_group = 0

    def add(code, line, extra=""):
        m = msg(code, f"line {line}", extra)
        m["line"] = line
        out.append(m)

    def close_entry(line):
        nonlocal entry
        if entry is None:
            return
        e = entry
        entry = None
        if e["type"] is None or e["port"] is None or e["ua"] is None:
            add(3128, e["line"])
            return
        cfg["entries"].append({"css": e["css"], "iid": e["iid"], "ua": e["ua"], "type": e["type"],
                               "port": e["port"], "router": e["router"] or ("NONE" if e["type"] == "TCPIP" else ""),
                               "ips": e["ips"], "line": e["line"]})

    for n, raw in enumerate(text.splitlines(), 1):
        if MSG_LINE.match(raw):
            continue
        line = raw.split("//", 1)[0].strip()
        if not line:
            continue
        top = stack[-1] if stack else None
        m = re.fullmatch(r"<(/?)([A-Z_]+?)(\d*)>", line)
        if m:
            close, tag, num = m.group(1) == "/", m.group(2), m.group(3)
            if tag == "OSE" and not num:
                if not close:
                    if seen_ose:
                        add(3020, n)
                    elif top == "OAT_TABLE":
                        add(3021, n)
                    elif top == "OSE_PORT":
                        add(3023, n)
                    else:
                        seen_ose = True
                        stack.append("OSE")
                elif top != "OSE":
                    add(3030, n)
                else:
                    stack.pop()
            elif tag == "OSE_PORT":
                if not close:
                    if top == "OAT_TABLE" or "OAT_TABLE" in stack:
                        add(3323, n)
                    elif top != "OSE":
                        add(3311, n)
                    elif num not in ("0", "1"):
                        add(3312, n)
                    elif num in ports_seen:
                        add(3316, n)
                    else:
                        ports_seen.add(num)
                        port = num
                        stack.append("OSE_PORT")
                elif top != "OSE_PORT":
                    add(3320, n)
                elif num != port:
                    add(3315, n)
                else:
                    stack.pop()
                    port = None
            elif tag == "OAT_TABLE" and not num:
                if not close:
                    if seen_table:
                        add(3101, n)
                    elif top != "OSE":
                        add(3121, n) if top else add(3100, n)
                    else:
                        seen_table = True
                        stack.append("OAT_TABLE")
                elif top != "OAT_TABLE":
                    add(3110, n)
                else:
                    stack.pop()
            elif tag == "CSS_IID" and not num:
                if not close:
                    if top == "OATENTRY":
                        add(3065, n)
                    elif top != "OAT_TABLE":
                        add(3063, n)
                    else:
                        stack.append("CSS_IID")
                        css = iid = None
                elif top == "OATENTRY":
                    add(3123, n); close_entry(n); stack.pop(); stack.pop()
                elif top != "CSS_IID":
                    add(3064, n)
                else:
                    if not entries_in_group:
                        add(3070, n)
                    stack.pop()
            elif tag == "OATENTRY" and not num:
                if not close:
                    if top == "OATENTRY":
                        add(3123, n); close_entry(n); stack.pop(); top = stack[-1] if stack else None
                    if top == "OAT_TABLE":
                        add(3127, n); continue
                    if top != "CSS_IID":
                        add(3121, n); continue
                    if css is None:
                        add(3071, n); continue
                    if iid is None:
                        add(3072, n); continue
                    entries_count += 1
                    entries_in_group += 1
                    if entries_count > 240:
                        add(3122, n)
                    stack.append("OATENTRY")
                    entry = {"css": css, "iid": iid, "ua": None, "type": None, "port": None, "router": None,
                             "ips": [], "line": n}
                elif top != "OATENTRY":
                    add(3125, n)
                else:
                    close_entry(n)
                    stack.pop()
            else:
                add(3490, n, line)
            continue
        m = re.fullmatch(r"([A-Z_]+)= (.*)", line)
        if not m:
            add(3490, n, line)
            continue
        key, val = m.group(1), m.group(2).strip()
        if key in ("CSS", "IID"):
            if top != "CSS_IID":
                add(3135 if key == "CSS" else 3145, n); continue
            try:
                v = int(val, 16)
            except ValueError:
                v = -1
            if key == "CSS":
                if css is not None:
                    add(3134, n)
                elif not 0 <= v <= 3:
                    add(3132, n)
                else:
                    css = v
            else:
                if css is None:
                    add(3147, n)
                elif iid is not None:
                    add(3144, n)
                elif not 0 <= v <= 15:
                    add(3142, n)
                else:
                    iid = v
                    if (css, iid) in group_keys:
                        add(3066, n)
                    if last_group and (css, iid) < last_group:
                        add(3136 if css < last_group[0] else 3146, n)
                    group_keys.add((css, iid))
                    last_group = (css, iid)
                    entries_in_group = 0
        elif key in ("RECORD_TYPE", "PORT_NUM", "UNIT_ADDR", "ROUTER_PARM", "IP_ADDRESS"):
            if top != "OATENTRY":
                add({"RECORD_TYPE": 3181, "PORT_NUM": 3191, "UNIT_ADDR": 3151, "ROUTER_PARM": 3261,
                     "IP_ADDRESS": 3171}[key], n)
                continue
            e = entry
            if key == "RECORD_TYPE":
                if e["type"] is not None:
                    add(3184, n)
                elif val not in ("TCPIP", "SNA"):
                    add(3182, n)
                else:
                    e["type"] = val
            elif key == "PORT_NUM":
                if e["port"] is not None:
                    add(3194, n)
                elif val not in ("0", "1"):
                    add(3192, n)
                else:
                    e["port"] = int(val)
            elif key == "UNIT_ADDR":
                if e["type"] is None:
                    add(3156, n)
                elif e["ua"] is not None:
                    add(3154, n)
                elif not re.fullmatch(r"[0-9A-F]{1,2}", val) or int(val, 16) > 0xFD:
                    add(3152, n)
                else:
                    e["ua"] = f"{int(val, 16):02X}"
            elif key == "ROUTER_PARM":
                if e["type"] is None:
                    add(3157, n)
                elif e["port"] is None:
                    add(3160, n)
                elif e["type"] == "SNA":
                    add(3270, n)
                elif e["router"] is not None:
                    add(3264, n)
                elif val not in ("NONE", "PRIMARY", "SECONDARY"):
                    add(3262, n)
                else:
                    e["router"] = val
            else:
                if e["type"] is None:
                    add(3158, n)
                elif e["port"] is None:
                    add(3159, n)
                elif e["type"] == "SNA":
                    add(3271, n)
                else:
                    e["ips"].append(val)
        elif key in TIMER_KEYS:
            if top != "OSE_PORT":
                add(3211, n); continue
            t = cfg["ports"].setdefault(port, {})
            name = TIMER_KEYS[key]
            if name in t:
                add(3214, n); continue
            try:
                t[name] = int(val) if name in ("max_i_frame", "max_xmit_win") else float(val)
            except ValueError:
                add({"inactivity": 3212, "response": 3222, "ack": 3232, "max_i_frame": 3242, "max_xmit_win": 3252}[name], n)
        elif key == "HERCULES_ROUTE":
            parts = val.split()
            if top != "OSE_PORT" or len(parts) != 2 or not all(IP_RE.match(x) for x in parts):
                add(3490, n, line); continue
            cfg["routes"].append({"port": int(port), "net": parts[0], "mask": parts[1]})
        else:
            add(3490, n, line)
    if entry is not None:
        add(3123, entry["line"]); close_entry(0)
    if "CSS_IID" in stack:
        add(3061, len(text.splitlines()))
    if "OAT_TABLE" in stack:
        add(3032, len(text.splitlines()))
    if "OSE_PORT" in stack:
        add(3313, len(text.splitlines()))
    if "OSE" in stack or not seen_ose:
        add(3031, len(text.splitlines()))
    if not cfg["entries"] and not cfg["ports"]:
        add(3321, len(text.splitlines()))
    # SNA ports without a port section get the defaults (318/320 in validate)
    for p in {str(e["port"]) for e in cfg["entries"] if e["type"] == "SNA"}:
        if p in cfg["ports"]:
            missing = [k for k in TIMER_DEFAULTS if k not in cfg["ports"][p]]
            if missing:
                cfg["ports"][p].update({k: TIMER_DEFAULTS[k] for k in missing})
                add(318, 0, f"Port {p}: " + ", ".join(missing))
    return cfg, out


def annotate(text: str, msgs) -> str:
    """The source with each message put just before the statement it is
    about, as the manual's Validate source file does."""
    lines = [l for l in text.splitlines() if not MSG_LINE.match(l)]
    # line numbers in msgs count the lines as they were, message lines included
    orig = text.splitlines()
    keep_index, j = {}, 0
    for i, l in enumerate(orig, 1):
        if not MSG_LINE.match(l):
            j += 1
            keep_index[i] = j
    by_line = {}
    for m in msgs:
        k = keep_index.get(m.get("line", 0), 0)
        by_line.setdefault(k, []).append(f"// OSA/SF {m['code']} {m['severity']}: {m['text']}")
    res = by_line.get(0, [])
    for i, l in enumerate(lines, 1):
        res += by_line.get(i, [])
        res.append(l)
    return "\n".join(res) + "\n"


# ------------------------------------------------------------------ helpers

def hercules_oat(cfg: dict, ctx: dict, title: str) -> str:
    """The configuration as a Hercules LCS OAT file, for this image."""
    L = [f"* OSA Address Table for {title}", "* Activated by OSA/SF on the Hercules SE/HMC console.", "*"]
    L += [f"ROUTE {r['port']:02d} {r['net']} {r['mask']}" for r in cfg.get("routes", [])]
    for e in sorted(cfg["entries"], key=lambda x: int(x["ua"], 16)):
        if e["css"] != ctx.get("css", 0) or e["iid"] != ctx["iid"] or e["ua"] not in ctx["uas"]:
            continue
        dev = ctx["uas"][e["ua"]]
        if e["type"] == "TCPIP":
            router = {"PRIMARY": "PRI", "SECONDARY": "SEC"}.get(e.get("router"), "NO")
            L.append(" ".join(x for x in (dev, "IP", f"{e['port']:02d}", router, (e.get("ips") or [""])[0]) if x))
        else:
            L.append(f"{dev} SNA {e['port']:02d}")
    return "\n".join(L) + "\n"


def from_hercules_oat(text: str, ctx: dict) -> dict:
    """A Hercules OAT file (written by hand or by an earlier version) as a configuration."""
    o = parse_oat(text)
    cfg = empty_config()
    for e in o["entries"]:
        cfg["entries"].append({"css": ctx.get("css", 0), "iid": ctx["iid"], "ua": e["devnum"][-2:], "port": e["port"],
                               "type": "TCPIP" if e["mode"] == "IP" else "SNA",
                               "router": {"PRI": "PRIMARY", "SEC": "SECONDARY"}.get(e["type"], "NONE") if e["mode"] == "IP" else "",
                               "ips": [e["ip"]] if e["ip"] else []})
    cfg["routes"] = o["routes"]
    return cfg


def clean_entry(e: dict) -> dict:
    """An entry from the client, normalised (validation reports what is wrong)."""
    def num(v, base=10, default=-1):
        try:
            return int(str(v), base)
        except (TypeError, ValueError):
            return default
    t = str(e.get("type", "")).upper().replace("/", "")
    ips = [str(x).strip() for x in (e.get("ips") or []) if str(x).strip()]
    return {"css": num(e.get("css", 0), 16), "iid": num(e.get("iid", 0), 16),
            "ua": f"{num(e.get('ua'), 16, 0xFFF):02X}", "port": num(e.get("port", 0)), "type": t,
            "router": str(e.get("router") or ("NONE" if t == "TCPIP" else "")).upper() if t == "TCPIP" else "",
            "ips": ips if t == "TCPIP" else []}


def bad(status, text):
    return web.json_response({"error": text}, status=status)


# ----------------------------------------------------------------- the task

class OsaFacilities:
    """The SE side of OSA Advanced Facilities."""

    def __init__(self, se):
        self.se = se
        self.osc = OscFacilities(se)

    def routes(self, r):
        base = "/api/cpcs/{cpc}/images/{image}/osa/{chpid}"
        r.add_get(base, self.card)
        r.add_get(base + "/ports", self.ports)
        r.add_get(base + "/oat", self.display_oat)
        r.add_get(base + "/config", self.get_config)
        r.add_put(base + "/config", self.put_config)
        r.add_get(base + "/source", self.get_source)
        r.add_put(base + "/source", self.put_source)
        r.add_get(base + "/clients", self.clients)
        r.add_get(base + "/active", self.active)
        r.add_get(base + "/shared", self.shared_port)
        r.add_get("/api/cpcs/{cpc}/osa-status", self.global_status)
        r.add_get("/api/cpcs/{cpc}/osa-status/{image}/{chpid}", self.global_details)

    # --------------------------------------------------- Global OSA Status
    def networking(self):
        """(image, chpid, devices, profile) of every networking OSA channel
        (OSD and OSE; OSC channels are consoles) on the CPC."""
        for name, img in sorted(self.se.images.items()):
            profile = self.se.config.data["images"].get(name, {})
            paths = {}
            for d in self.se.image_devices(name):
                paths.setdefault(d["chpid"], []).append(d)
            for chpid, path in sorted(paths.items()):
                if osc_mode(path):
                    continue
                devs = [d for d in path if d["type"].upper() in OSA_TYPES]
                if devs:
                    yield img, chpid, devs, profile

    @staticmethod
    def pchid(profile, chpid):
        # as the I/O Configuration Analyzer numbers them: partition and CHPID
        try:
            lpar = int(str(profile.get("lparnum", "01")), 16)
        except ValueError:
            lpar = 1
        return f"{lpar & 0xFF:02X}{chpid}"

    def channel_status(self, img, chpid):
        if not img.running or img.state == "activating":
            return "Not activated"
        return "Stopped" if chpid in img.offline_chpids else "Operating"

    async def global_status(self, request):
        """Global OSA Status: every networking OSA channel on the CPC with
        its PCHID, status, CHPID, partition, type and port."""
        self.se.console.require(request, "global_osa")
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")
        rows = []
        for img, chpid, devs, profile in self.networking():
            status = self.channel_status(img, chpid)
            lcs = self.lcs(devs)
            port, mac, iface = "-", "", ""
            if status == "Operating":
                live = await self.live(img, devs)
                first = live.get(devs[0]["devnum"])
                started = bool(first) and "Uninitialized" not in first["info"]
                port = "Disabled" if chpid in img.osa_disabled else ("Enabled" if started else "Not started")
                iface = self.iface(devs, live)
                mac = self.netstat(iface)["mac"]
            local = (lcs_options(devs[0]["args"]).get("mac") if lcs else option(devs[0]["args"], "hwaddr")) or ""
            sh = self.share(img, chpid)
            rows.append({"pchid": f"F{sh['css']:X}{chpid}" if sh else self.pchid(profile, chpid), "status": status,
                         "css_chpid": f"{sh['css'] if sh else 0}.{chpid}", "chpid": chpid,
                         "shared": len(sh["parts"]) if sh else 0,
                         "partition": img.name, "type": "OSE" if lcs else "OSD",
                         "card": "OSA-Express Ethernet (Hercules " + ("LCS)" if lcs else "QETH)"),
                         "devices": f"{devs[0]['devnum']}-{devs[-1]['devnum']}" if len(devs) > 1 else devs[0]["devnum"],
                         "port": port, "mac": (local or mac).upper(), "iface": iface})
        return web.json_response({"cpc": self.se.cpc.get("name"), "rows": rows})

    async def global_details(self, request):
        """Details of one channel in Global OSA Status."""
        self.se.console.require(request, "global_osa")
        img = self.se.image(request)
        chpid = str(request.match_info["chpid"]).upper().zfill(2)
        found = next(((d, p) for i, c, d, p in self.networking() if i is img and c == chpid), None)
        if not found:
            return bad(404, f"Channel path {chpid} of {img.name} is not a networking OSA channel")
        devs, profile = found
        status = self.channel_status(img, chpid)
        sh = self.share(img, chpid)
        out = {"pchid": f"F{sh['css']:X}{chpid}" if sh else self.pchid(profile, chpid), "partition": img.name, "status": status}
        if status == "Operating":
            out.update(await self.card_data(img, chpid, devs, profile))
        else:
            out.update({"chpid": chpid, "type": "OSE" if self.lcs(devs) else "OSD", "devices": [d["devnum"] for d in devs],
                        "statement": " ".join([devs[0]["devnum"], devs[0]["type"], *devs[0]["args"]])})
        return web.json_response(out)

    # ---------------------------------------------------------- the channel
    def channel(self, img, chpid, online=True):
        profile = self.se.config.data["images"][img.name]
        chpid = str(chpid).upper().zfill(2)
        path = [d for d in self.se.image_devices(img.name) if d["chpid"] == chpid]
        if path and osc_mode(path):
            devs = path            # an OSC (OSA-ICC) channel
        else:
            devs = [d for d in path if d["type"].upper() in OSA_TYPES]
        if not devs:
            raise web.HTTPBadRequest(text=json.dumps({"error": f"Channel path {chpid} is not an OSA channel"}),
                                     content_type="application/json")
        if online and (not img.running or chpid in img.offline_chpids):
            raise web.HTTPConflict(text=json.dumps({"error": f"OSA advanced facilities can be used only on OSA channels that are "
                                                             f"online. Channel {chpid} is not online."}),
                                   content_type="application/json")
        return chpid, devs, profile

    def ctx(self, img, devs, store=None):
        """{css, iid, uas {ua: devnum}} of this image on the channel, first (no
        configuration activated yet), share (osaport.share) and parts
        {(css, iid): {name, uas}} of every partition that can use it."""
        first = store is not None and store.get("active") is None
        uas = {d["devnum"][-2:]: d["devnum"] for d in devs}
        sh = self.se.osaport.share(img.name, devs[0]["chpid"]) if devs else None
        if sh is None:
            iid = self.se.osa.osc.lparnum(img.name)
            return {"iid": iid, "css": 0, "uas": uas, "first": first, "share": None,
                    "parts": {(0, iid): {"name": img.name, "uas": uas}}}
        parts = {}
        for n, mif in sh["parts"].items():
            own = devs if n == img.name else [d for d in self.se.image_devices(n)
                                              if d["chpid"] == sh["chpid"] and d["type"].upper() in OSA_TYPES]
            parts[(sh["css"], mif)] = {"name": n, "uas": {d["devnum"][-2:]: d["devnum"] for d in own}}
        return {"iid": sh["parts"][img.name], "css": sh["css"], "uas": uas, "first": first, "share": sh, "parts": parts}

    def share(self, img, chpid):
        return self.se.osaport.share(img.name, chpid)

    @staticmethod
    def is_osc(devs):
        return bool(osc_mode(devs))

    @staticmethod
    def lcs(devs):
        return devs[0]["type"].upper() == "LCS"

    def req(self, request, online=True):
        self.se.console.require(request, "osa_facilities")
        img = self.se.image(request)
        chpid, devs, profile = self.channel(img, request.match_info["chpid"], online)
        return img, chpid, devs, profile

    # ------------------------------------------------------------ the store
    def store_path(self, img, chpid):
        sh = self.share(img, chpid)
        return os.path.join(self.se.data_dir, "oat", f"shared-{sh['key']}.json" if sh else f"{img.name}-{chpid}.json")

    def oat_path(self, img, chpid):
        sh = self.share(img, chpid)
        return os.path.join(self.se.data_dir, "oat", f"shared-{sh['key']}-{img.name}.oat" if sh else f"{img.name}-{chpid}.oat")

    def load(self, img, chpid, devs):
        try:
            with open(self.store_path(img, chpid)) as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
        # never configured here: what the card runs now is the "active"
        # configuration, from the Hercules OAT file the statement names, or
        # the single TCP/IP entry Hercules builds without one.
        ctx = self.ctx(img, devs)
        if ctx["share"]:
            return dict(self.empty_store(), panel=self.shared_default(ctx))
        o = lcs_options(devs[0]["args"])
        cfg = None
        if o.get("oat") and os.path.isfile(o["oat"]):
            try:
                with open(o["oat"], encoding="utf-8", errors="replace") as f:
                    cfg = from_hercules_oat(f.read(), ctx)
            except OSError:
                cfg = None
        if cfg is None:
            cfg = empty_config()
            ip = o.get("ip", "")
            cfg["entries"].append({"css": 0, "iid": ctx["iid"], "ua": devs[0]["devnum"][-2:], "port": 0, "type": "TCPIP",
                                   "router": "NONE" if ip else "PRIMARY", "ips": [ip] if ip else []})
        return dict(self.empty_store(), panel=cfg)

    @staticmethod
    def empty_store():
        return {"panel": empty_config(), "panel_messages": None, "source": None, "source_messages": None,
                "validated": None, "validated_from": "", "active": None, "default": True,
                "activate_errors": [], "activated": 0}

    def shared_default(self, ctx):
        """A shared OSE channel never configured here: each partition's
        entries, from the OAT file or the guest IP address its device
        statement named."""
        cfg = empty_config()
        for (css, iid), part in sorted(ctx["parts"].items()):
            if not part["uas"]:
                continue
            first = sorted(part["uas"].values())[0]
            o = self.se.osaport._orig.get((part["name"], first), {})
            sub = None
            if o.get("oat") and os.path.isfile(o["oat"]):
                try:
                    with open(o["oat"], encoding="utf-8", errors="replace") as f:
                        sub = from_hercules_oat(f.read(), {"css": css, "iid": iid})
                except OSError:
                    sub = None
            if sub and sub["entries"]:
                cfg["entries"] += sub["entries"]
                cfg["routes"] += [r for r in sub["routes"] if r not in cfg["routes"]]
            else:
                ip = o.get("ip", "")
                cfg["entries"].append({"css": css, "iid": iid, "ua": first[-2:], "port": 0, "type": "TCPIP",
                                       "router": "NONE", "ips": [ip] if ip else []})
        return cfg

    def save(self, img, chpid, store):
        path = self.store_path(img, chpid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".part", "w") as f:
            json.dump(store, f, indent=1)
        os.replace(path + ".part", path)

    def card_settings(self, profile, chpid, img=None):
        """The card's settings (mode, SE control): the image profile's, or for
        a shared channel the channel's."""
        sh = self.share(img, chpid) if img is not None else None
        if sh:
            return self.se.osaport.settings(sh["key"])
        return profile.setdefault("osa", {}).setdefault(chpid, {})

    # ----------------------------------------------------------- live state
    async def live(self, img, devs):
        return {d["devnum"]: d for d in parse_devlist(await img.query(f"devlist {devs[0]['devnum']}"))} if img.running else {}

    async def started(self, img, devs):
        live = await self.live(img, devs)
        first = live.get(devs[0]["devnum"])
        return bool(first) and "Uninitialized" not in first["info"]

    def iface(self, devs, live):
        args = devs[0]["args"]
        if self.lcs(devs):
            m = re.search(r"\((\w+)\)", (live.get(devs[0]["devnum"]) or {}).get("info", ""))
            return lcs_options(args).get("if") or (m.group(1) if m else "")
        return option(args, "iface") or option(args, "ifname")

    @staticmethod
    def netstat(name):
        out = {"mac": "", "tx_packets": None, "rx_packets": None, "tx_bytes": None, "rx_bytes": None, "up": None}
        if not name or not re.fullmatch(r"[\w.-]{1,15}", name):
            return out
        base = f"/sys/class/net/{name}"
        try:
            out["mac"] = open(f"{base}/address").read().strip().upper()
            out["up"] = open(f"{base}/operstate").read().strip()
            for k in ("tx_packets", "rx_packets", "tx_bytes", "rx_bytes"):
                out[k] = int(open(f"{base}/statistics/{k}").read())
        except (OSError, ValueError):
            pass
        return out

    async def registered(self, img, devs):
        regs = []
        if img.running and not self.lcs(devs):
            for line in await img.query(f"qeth addr {devs[0]['devnum']}"):
                m = re.search(r"registered (MAC|IP) address (\S+)", line)
                if m:
                    regs.append({"type": m.group(1), "address": m.group(2)})
        return regs

    # -------------------------------------------------------------- windows
    async def card(self, request):
        """The Advanced Facilities header, code level, and what the card-specific
        windows show: port status, port parameters, MAC address."""
        img, chpid, devs, profile = self.req(request)
        if self.is_osc(devs):
            return web.json_response(await self.osc.card_info(img, chpid, devs, profile))
        return web.json_response(await self.card_data(img, chpid, devs, profile))

    async def card_data(self, img, chpid, devs, profile) -> dict:
        """An OSD or OSE card: its port, parameters and MAC address."""
        live = await self.live(img, devs)
        lcs = self.lcs(devs)
        name = self.iface(devs, live)
        net = self.netstat(name)
        st = self.card_settings(profile, chpid, img)
        sh = self.share(img, chpid)
        local = (lcs_options(devs[0]["args"]).get("mac") if lcs else option(devs[0]["args"], "hwaddr")) or ""
        if not hasattr(self.se, "_hercules_version"):
            await self.se._load_hercules_version()
        started = await self.started(img, devs)
        disabled = chpid in img.osa_disabled
        return {
            "chpid": chpid, "type": "OSE" if lcs else "OSD", "devices": [d["devnum"] for d in devs],
            "description": "OSA-Express Ethernet (Hercules " + ("LCS)" if lcs else "QETH)"),
            "lan_port_type": "Ethernet (host interface " + (name or "not started") + ")"
                             + (f", shared port {sh['bridge']}" if sh else ""),
            "shared": {"key": sh["key"], "bridge": sh["bridge"], "partitions": sorted(sh["parts"])} if sh else None,
            "code_level": self.se._hercules_version[:2], "started": started,
            "hercules": [live[d["devnum"]]["info"] for d in devs if d["devnum"] in live],
            "trace": chpid in img.osa_debug,
            "port": {"id": 0, "type": "Ethernet", "state": "Disabled" if disabled else ("Enabled" if started else "Not started"),
                     "disabled": "Yes" if disabled else "No", "external_disable": "No", "host_disabled": "No",
                     "se_control": "Yes" if st.get("se_control") else "No", "config_change": "No",
                     "failure": "No" if started or disabled else "Yes", "link_threshold": "No", "link_monitor_error": "0000"},
            "params": {"local_mac": (local or net["mac"] or "Not available").upper(), "universal_mac": net["mac"] or "Not available",
                       "configured_mode": st.get("mode", "Auto negotiate"), "active_mode": "Auto negotiate (host interface)" if net["mac"] else "Unknown",
                       "tcp_port_name": option(devs[0]["args"], "portname") or "........",
                       "owner_id": "........", "owner_mac": "000000000000",
                       # the card transmits what the guest sends: the host interface receives it
                       "tx_packets": net["rx_packets"], "rx_packets": net["tx_packets"],
                       "tx_octets": net["rx_bytes"], "rx_octets": net["tx_bytes"],
                       "iface": name or "", "statement": " ".join([devs[0]["devnum"], devs[0]["type"], *devs[0]["args"]])},
            "mac_override": (self.se.osaport.settings(sh["key"]).get("macs", {}).get(img.name, "") if sh else local).upper(),
            "card_mode": st.get("mode", "Auto negotiate"), "card_modes": CARD_MODES}

    async def ports(self, request):
        img, chpid, devs, profile = self.req(request)
        return web.json_response({"ports": [0, 1] if osc_mode(devs) == "3270" else [0]})

    async def clients(self, request):
        """OSC: Display client connections."""
        img, chpid, devs, profile = self.osc_req(request)
        return web.json_response({"chpid": chpid, "rows": await self.osc.clients(img, chpid),
                                  "shared": bool(self.osc.share(img.name, chpid))})

    async def active(self, request):
        """OSC: Display active sessions configuration and active server configuration."""
        img, chpid, devs, profile = self.osc_req(request)
        return web.json_response(self.osc.config_view(img, chpid, devs))

    def osc_req(self, request, online=True):
        img, chpid, devs, profile = self.req(request, online)
        if not self.is_osc(devs):
            raise web.HTTPConflict(text=json.dumps({"error": f"Channel {chpid} is not an OSC channel."}),
                                   content_type="application/json")
        return img, chpid, devs, profile

    async def display_oat(self, request):
        """Display OAT Entries (OSD, OSE): rows with an S (defined) or SIU
        (defined, and started by the operating system) entry state.  A shared
        channel's table has the entries of every partition that uses it."""
        img, chpid, devs, profile = self.req(request)
        if self.is_osc(devs):
            return bad(409, f"Channel {chpid} is an OSC channel: it has no OAT. Use Display client connections.")
        ctx = self.ctx(img, devs)
        lives = {}
        for part in ctx["parts"].values():
            other = img if part["name"] == img.name else self.se.images.get(part["name"])
            lives[part["name"]] = {}
            if other is not None and other.running and part["uas"]:
                for dev in sorted(part["uas"].values()):
                    lives[part["name"]].update(await self.live(other, [{"devnum": dev}]))
        siu = lambda name, dev: "SIU" if (lives.get(name, {}).get(dev) or {}).get("io") else "S"
        rows = []
        if self.lcs(devs):
            store = self.load(img, chpid, devs)
            cfg = store.get("active") or store["panel"]
            for e in sorted(cfg["entries"], key=lambda x: (x["css"], x["iid"], int(x["ua"], 16))):
                u = int(e["ua"], 16)
                uas = [f"{u:02X}", f"{u + 1:02X}"] if e["type"] == "TCPIP" else [f"{u:02X}"]
                part = ctx["parts"].get((e["css"], e["iid"]))
                devices = [part["uas"].get(x, "----") for x in uas] if part else ["----"]
                ips = e.get("ips", [])
                name = part["name"] if part else ""
                rows.append({"css": f"{e['css']:02X}", "iid": f"{e['iid']:02X}", "ua": ", ".join(uas),
                             "device": ", ".join(devices), "lpar": name or "UNKNOWN", "port": e["port"],
                             "session": e["type"], "ip": "N/A" if e["type"] == "SNA" else ("NONE" if not ips else ips[0] if len(ips) == 1 else "MULTIPLE"),
                             "ips": ips, "vmacs": [],
                             "router": "N/A" if e["type"] == "SNA" else {"PRIMARY": "PRI", "SECONDARY": "SEC"}.get(e.get("router"), "NONE"),
                             "entry": siu(name, devices[0]) if part else "S"})
        else:
            for (css, iid), part in sorted(ctx["parts"].items()):
                other = img if part["name"] == img.name else self.se.images.get(part["name"])
                if other is None or not other.running or not part["uas"]:
                    continue
                pdevs = [{"devnum": d, "type": "QETH"} for d in sorted(part["uas"].values())]
                regs = await self.registered(other, pdevs)
                ips = [r["address"] for r in regs if r["type"] == "IP"]
                macs = [r["address"] for r in regs if r["type"] == "MAC"]
                for i, d in enumerate(pdevs):
                    data = i >= 2
                    rows.append({"css": f"{css:02X}", "iid": f"{iid:02X}", "ua": d["devnum"][-2:], "device": d["devnum"],
                                 "lpar": part["name"], "port": 0, "session": "QDIO DATA" if data else "QDIO CONTROL",
                                 "ip": ("NONE" if not ips else ips[0] if len(ips) == 1 else "MULTIPLE") if data else "NONE",
                                 "ips": ips if data else [], "vmacs": macs if data else [], "router": "NONE",
                                 "entry": siu(part["name"], d["devnum"])})
        return web.json_response({"chpid": chpid, "type": "OSE" if self.lcs(devs) else "OSD", "rows": rows,
                                  "shared": bool(ctx["share"])})

    # ---------------------------------------- panel and manual configuration
    def ose(self, request, online=False):
        img, chpid, devs, profile = self.req(request, online)
        if not self.lcs(devs) and not self.is_osc(devs):
            raise web.HTTPConflict(text=json.dumps({"error": f"Channel {chpid} is an OSD (QDIO) channel. Only channel type OSE "
                                                             "is configured with OSA/SF; the OAT of an OSD channel is built as the "
                                                             "operating system registers addresses."}), content_type="application/json")
        return img, chpid, devs, profile

    async def get_config(self, request):
        img, chpid, devs, profile = self.ose(request)
        if self.is_osc(devs):
            return web.json_response(self.osc.config_view(img, chpid, devs))
        store = self.load(img, chpid, devs)
        ctx = self.ctx(img, devs, store)
        return web.json_response({
            "chpid": chpid, "iid": f"{ctx['iid']:02X}", "lpar": img.name, "css": f"{ctx['css']:02X}",
            "units": [{"ua": ua, "device": dev} for ua, dev in sorted(ctx["uas"].items())],
            "shared": bool(ctx["share"]),
            "parts": [{"css": css, "iid": iid, "lpar": p["name"],
                       "units": [{"ua": ua, "device": dev} for ua, dev in sorted(p["uas"].items())]}
                      for (css, iid), p in sorted(ctx["parts"].items())],
            "panel": store["panel"], "panel_messages": store["panel_messages"],
            "validated_from": store["validated_from"] if store["validated"] else "",
            "active": store["active"], "default": store.get("default", False),
            "activate_errors": store["activate_errors"], "timer_defaults": TIMER_DEFAULTS})

    async def put_config(self, request):
        """Save the panel values (Edit OAT entries, Edit SNA timers), and with
        "validate", validate them."""
        img, chpid, devs, profile = self.ose(request)
        body = await request.json()
        if self.is_osc(devs):
            return web.json_response(self.osc.put_config(img, chpid, devs, body))
        store = self.load(img, chpid, devs)
        cfg = copy.deepcopy(store["panel"])
        if "entries" in body:
            cfg["entries"] = [clean_entry(e) for e in body["entries"]]
        if "ports" in body:
            cfg["ports"] = {str(p): {k: (int(v) if k in ("max_i_frame", "max_xmit_win") else float(v))
                                     for k, v in t.items() if k in TIMER_DEFAULTS}
                            for p, t in body["ports"].items()}
        if cfg != store["panel"]:
            store["panel"] = cfg
            store["panel_messages"] = None
            if store["validated_from"] == "panel":
                store["validated"] = None
        result = {"ok": True}
        if body.get("validate"):
            msgs = validate(cfg, self.ctx(img, devs, store))
            store["panel_messages"] = msgs
            if not has_errors(msgs):
                store["validated"], store["validated_from"] = complete(cfg), "panel"
            result = {"ok": not has_errors(msgs), "messages": msgs}
        self.save(img, chpid, store)
        return web.json_response(result)

    async def get_source(self, request):
        img, chpid, devs, profile = self.ose(request)
        if self.is_osc(devs):
            return web.json_response(self.osc.get_source(img, chpid))
        store = self.load(img, chpid, devs)
        text = store["source"]
        if text is None:
            text = to_source(store.get("active") or store["panel"], self.where(img, chpid))
        sh = self.share(img, chpid)
        return web.json_response({"text": text, "messages": store["source_messages"],
                                  "file": f"shared-{sh['css']}-{chpid}-ose.txt" if sh else f"{img.name}-{chpid}-ose.txt"})

    def where(self, img, chpid):
        sh = self.share(img, chpid)
        if sh:
            return f"{self.se.cpc['name']} shared channel {sh['css']}.{chpid} ({', '.join(sorted(sh['parts']))})"
        return f"{self.se.cpc['name']}.{img.name} channel {chpid}"

    async def put_source(self, request):
        """Edit source file (save the text), Import source file (the same with
        a file's text), and with "validate", Validate source file: the
        messages are put in the text before the statements they are about."""
        img, chpid, devs, profile = self.ose(request)
        body = await request.json()
        if self.is_osc(devs):
            r = self.osc.put_source(img, chpid, devs, body)
            return web.json_response(r) if r is not None else bad(400, "The source file is too large")
        text = str(body.get("text", ""))
        if len(text) > 200_000:
            return bad(400, "The source file is too large")
        store = self.load(img, chpid, devs)
        if text != store["source"]:
            store["source"] = text
            store["source_messages"] = None
            if store["validated_from"] == "source":
                store["validated"] = None
        result = {"ok": True}
        if body.get("validate"):
            cfg, msgs = parse_source(text)
            line_of = {entry_name(e): e.get("line", 0) for e in cfg["entries"]}
            for m in validate(cfg, self.ctx(img, devs, store)):
                m["line"] = line_of.get(m["where"], 0)
                msgs.append(m)
            for e in cfg["entries"]:
                e.pop("line", None)
            text = annotate(text, msgs)
            store["source"], store["source_messages"] = text, msgs
            if not has_errors(msgs):
                store["validated"], store["validated_from"] = complete(cfg), "source"
            result = {"ok": not has_errors(msgs), "messages": msgs, "text": text}
        self.save(img, chpid, store)
        return web.json_response(result)

    # -------------------------------------------------------------- actions
    async def action(self, user, img, profile, action, body):
        """osa_* image actions; returns a dict for the response, or a Response."""
        se = self.se
        chpid, devs, _ = self.channel(img, body.get("chpid", ""), online=action not in ("osa_activate", "osa_reset", "osa_shared"))
        where = f"{se.cpc['name']}.{img.name} channel {chpid}"
        st = self.card_settings(profile, chpid, img)
        sh = None if self.is_osc(devs) else self.share(img, chpid)
        if self.is_osc(devs) and action != "osa_read_trace":
            return await self.osc.action(user, img, profile, action, chpid, devs, body)
        if action == "osa_trace":
            on = bool(body.get("on"))
            if not await self.started(img, devs):
                return bad(409, f"The card on channel {chpid} is not started: Hercules did not accept its definition. "
                                "See Display activate configuration errors or the Hardware Messages.")
            cmd = "ctc" if self.lcs(devs) else "qeth"
            await img.command(f"{cmd} debug {'on' if on else 'off'} {devs[0]['devnum']}")
            (img.osa_debug.add if on else img.osa_debug.discard)(chpid)
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: trace mask set {'on' if on else 'off'}")
            return {"trace": on}
        if action == "osa_read_trace":
            ids = tuple(d["devnum"] for d in devs)
            lines = [f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(m['time']))} {m['id']} {m['text']}"
                     for m in list(img.hw_messages) if any(x in m["text"] for x in ids) or m["id"].startswith(("HHC009", "HHC038", "HHC039"))]
            name = f"osa-trace-{img.name}-{chpid}-{time.strftime('%Y%m%d%H%M%S')}.txt"
            path = os.path.join(se.data_dir, "oat", name)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as f:
                f.write("\n".join(lines) + "\n")
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: read trace buffer ({len(lines)} records)")
            return {"file": name, "text": "\n".join(lines) + "\n", "records": len(lines)}
        if action == "osa_mac":
            mac = str(body.get("hwaddr", "")).strip().upper().replace("-", ":")
            if mac and mac_error(mac):
                return bad(400, mac_error(mac))
            if sh:
                # each partition of a shared port has its own MAC address
                macs = self.se.osaport.settings(sh["key"]).setdefault("macs", {})
                other = next((n for n, m in macs.items() if n != img.name and m and m == mac), None)
                if other:
                    return bad(409, f"{mac} is the MAC address of {other} on this shared port; give each partition its own.")
                macs[img.name] = mac
                se.config.save()
                se.console.log_event(user, f"OSA Advanced Facilities: {where}: MAC address set to {mac or 'the default'}")
                return {"mac": mac}
            self.set_statement(profile, devs, mac=mac)
            se.config.save()
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: MAC address set to {mac or 'the default'}")
            return {"mac": mac}
        if action == "osa_port":
            enable, ctl = body.get("enable"), body.get("se_control")
            if ctl is not None:
                st["se_control"] = bool(ctl)
                se.config.save()
            if enable is not None and sh:
                # the port is the channel's: every partition using it is affected
                changed = []
                for n in sorted(sh["parts"]):
                    other = se.images.get(n)
                    if other is None or not other.running or chpid in other.offline_chpids \
                            or bool(enable) == (chpid not in other.osa_disabled):
                        continue
                    odevs = self.channel(other, chpid, online=False)[1]
                    await se._configure(other, chpid, odevs, bool(enable), track=False)
                    (other.osa_disabled.discard if enable else other.osa_disabled.add)(chpid)
                    await other._hw("SE0022I", f"OSA channel {chpid} port 0 {'enabled' if enable else 'disabled'} "
                                               f"(shared port, from {img.name})")
                    changed.append(n)
                se.osaport.poke()
                if not changed:
                    return {"unchanged": True}
                se.console.log_event(user, f"OSA Advanced Facilities: {where}: shared port 0 {'enabled' if enable else 'disabled'} "
                                           f"in {', '.join(changed)}")
                return {"disabled": not enable, "partitions": changed}
            if enable is not None:
                if bool(enable) == (chpid not in img.osa_disabled):
                    return {"unchanged": True}
                # a disabled port: the card's devices are detached, the channel stays online
                await se._configure(img, chpid, devs, bool(enable), track=False)
                (img.osa_disabled.discard if enable else img.osa_disabled.add)(chpid)
                await img._hw("SE0022I", f"OSA channel {chpid} port 0 {'enabled' if enable else 'disabled'}")
                se.console.log_event(user, f"OSA Advanced Facilities: {where}: port 0 {'enabled' if enable else 'disabled'}")
            return {"disabled": chpid in img.osa_disabled}
        if action == "osa_diag":
            if chpid not in img.osa_disabled:
                return bad(409, "You can run port diagnostics only if the port is disabled. Use Enable or disable ports first.")
            problems = []
            if not os.path.exists("/dev/net/tun"):
                problems.append("The host has no /dev/net/tun, which the card's interface needs.")
            elif not os.access("/dev/net/tun", os.R_OK | os.W_OK):
                problems.append("The console cannot open /dev/net/tun.")
            name = self.iface(devs, {})
            if self.lcs(devs) and lcs_options(devs[0]["args"]).get("oat") and not os.path.isfile(lcs_options(devs[0]["args"])["oat"]):
                problems.append("The OAT file named in the device statement does not exist.")
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: port diagnostics {'failed' if problems else 'completed'}")
            return {"passed": not problems, "problems": problems, "iface": name}
        if action == "osa_mode":
            mode = str(body.get("mode", ""))
            if mode not in CARD_MODES:
                return bad(400, "Choose one of: " + ", ".join(CARD_MODES))
            st["mode"] = mode
            se.config.save()
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: card mode set to {mode}")
            return {"mode": mode}
        if action == "osa_activate":
            if not self.lcs(devs):
                return bad(409, f"Channel {chpid} is an OSD channel; only OSE channels are configured.")
            store = self.load(img, chpid, devs)
            if not store["validated"]:
                return bad(409, "There is no validated configuration to activate. Validate the panel values (Panel configuration "
                                "options) or the source file (Manual configuration options) first.")
            cfg = store["validated"]
            ctx = self.ctx(img, devs, store)
            if sh:
                return await self.activate_shared(user, img, chpid, sh, store, cfg, ctx)
            path = self.oat_path(img, chpid)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".part", "w") as f:
                f.write(hercules_oat(cfg, ctx, where))
            os.replace(path + ".part", path)
            self.set_statement(profile, devs, oat=path)
            se.config.save()
            store.update(active=copy.deepcopy(cfg), default=False, panel=copy.deepcopy(cfg), panel_messages=None,
                         source=to_source(cfg, where), source_messages=None, activate_errors=[], activated=time.time())
            restarted = False
            if img.running and chpid not in img.offline_chpids and chpid not in img.osa_disabled:
                mark = img.hw_messages[-1]["seq"] if img.hw_messages else 0
                devs = self.channel(img, chpid, online=False)[1]
                await se._configure(img, chpid, devs, False, track=False)
                await se._configure(img, chpid, devs, True, track=False)
                restarted = True
                if not await self.started(img, devs):
                    await asyncio.sleep(0.5)
                    store["activate_errors"] = [f"{m['id']} {m['text']}" for m in list(img.hw_messages)
                                                if m["seq"] > mark and m["severity"] in "EW"] or \
                                               ["The card did not start. See the Hardware Messages."]
            self.save(img, chpid, store)
            await img._hw("SE0021I", f"OSA/SF: configuration of channel {chpid} activated ({len(cfg['entries'])} OAT entries)"
                          + ("" if not store["activate_errors"] else ", with errors"))
            se.console.log_event(user, f"OSA/SF: {where}: configuration activated")
            return {"restarted": restarted, "errors": store["activate_errors"]}
        if action == "osa_reset" and sh:
            # the whole channel: its OAT, each partition's MAC address, the mode
            sset = self.se.osaport.settings(sh["key"])
            for k in ("macs", "oats", "mode", "se_control"):
                sset.pop(k, None)
            se.config.save()
            paths = [self.store_path(img, chpid)] + [
                os.path.join(se.data_dir, "oat", f"shared-{sh['key']}-{n}.oat") for n in sh["parts"]]
            for p in paths:
                try:
                    os.remove(p)
                except OSError:
                    pass
            for n in sorted(sh["parts"]):
                other = se.images.get(n)
                if other is not None and other.running and chpid not in other.offline_chpids:
                    odevs = self.channel(other, chpid, online=False)[1]
                    await se._configure(other, chpid, odevs, False, track=False)
                    await se._configure(other, chpid, odevs, True, track=False)
                    other.osa_disabled.discard(chpid)
                    other.osa_debug.discard(chpid)
            se.console.log_event(user, f"OSA Advanced Facilities: {self.where(img, chpid)}: reset to defaults")
            return {"reset": True}
        if action == "osa_shared":
            if not sh:
                return bad(409, f"Channel {chpid} is not shared: only a channel that more than one partition uses "
                                "(IOCP Mode, CHPID ... SHARED) has a shared port.")
            try:
                se.osaport.set_settings(sh, ip=body.get("ip"), uplink=body.get("uplink"))
            except ValueError as e:
                return bad(400, str(e))
            sset = se.osaport.settings(sh["key"])
            se.console.log_event(user, f"OSA Advanced Facilities: {self.where(img, chpid)}: shared port settings: "
                                       f"host address {sset.get('ip') or 'none'}, uplink {sset.get('uplink') or 'none'}")
            return await se.osaport.status(sh)
        if action == "osa_reset":
            # Reset to defaults: the card's own default configuration (no OAT
            # file: one TCP/IP entry), no MAC override, auto-negotiate.
            self.set_statement(profile, devs, mac="", oat="")
            profile.get("osa", {}).pop(chpid, None)
            se.config.save()
            for p in (self.store_path(img, chpid), self.oat_path(img, chpid)):
                try:
                    os.remove(p)
                except OSError:
                    pass
            if img.running and chpid not in img.offline_chpids:
                devs = self.channel(img, chpid, online=False)[1]
                await se._configure(img, chpid, devs, False, track=False)
                await se._configure(img, chpid, devs, True, track=False)
                img.osa_disabled.discard(chpid)
                img.osa_debug.discard(chpid)
            se.console.log_event(user, f"OSA Advanced Facilities: {where}: reset to defaults")
            return {"reset": True}
        return bad(404, f"Unknown task {action}")

    async def activate_shared(self, user, img, chpid, sh, store, cfg, ctx):
        """Activate configuration on a shared OSE channel: each partition's
        part of the OAT goes to its own Hercules OAT file, and the card is
        restarted in every partition that uses it."""
        se = self.se
        oats = se.osaport.settings(sh["key"]).setdefault("oats", {})
        for (css, iid), part in sorted(ctx["parts"].items()):
            path = os.path.join(se.data_dir, "oat", f"shared-{sh['key']}-{part['name']}.oat")
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path + ".part", "w") as f:
                f.write(hercules_oat(cfg, {"css": css, "iid": iid, "uas": part["uas"]},
                                     f"{se.cpc['name']}.{part['name']} shared channel {sh['key']}"))
            os.replace(path + ".part", path)
            oats[part["name"]] = path
        se.config.save()
        store.update(active=copy.deepcopy(cfg), default=False, panel=copy.deepcopy(cfg), panel_messages=None,
                     source=to_source(cfg, self.where(img, chpid)), source_messages=None, activate_errors=[],
                     activated=time.time())
        restarted = []
        for n in sorted(sh["parts"]):
            other = se.images.get(n)
            if other is None or not other.running or chpid in other.offline_chpids or chpid in other.osa_disabled:
                continue
            mark = other.hw_messages[-1]["seq"] if other.hw_messages else 0
            odevs = self.channel(other, chpid, online=False)[1]
            await se._configure(other, chpid, odevs, False, track=False)
            await se._configure(other, chpid, odevs, True, track=False)
            restarted.append(n)
            if not await self.started(other, odevs):
                await asyncio.sleep(0.5)
                store["activate_errors"] += [f"{n}: {m['id']} {m['text']}" for m in list(other.hw_messages)
                                             if m["seq"] > mark and m["severity"] in "EW"] or \
                                            [f"{n}: the card did not start. See the Hardware Messages of {n}."]
        self.save(img, chpid, store)
        for n in restarted:
            await se.images[n]._hw("SE0021I", f"OSA/SF: configuration of shared channel {chpid} activated "
                                              f"({len(cfg['entries'])} OAT entries, from {img.name})"
                                              + ("" if not store["activate_errors"] else ", with errors"))
        se.console.log_event(user, f"OSA/SF: {self.where(img, chpid)}: configuration activated")
        return {"restarted": bool(restarted), "partitions": restarted, "errors": store["activate_errors"]}

    async def shared_port(self, request):
        """Shared port settings: the port (a host bridge), its settings and
        each partition's interface on it."""
        img, chpid, devs, profile = self.req(request, online=False)
        sh = None if self.is_osc(devs) else self.share(img, chpid)
        if not sh:
            return bad(409, f"Channel {chpid} is not shared: only a channel that more than one partition uses "
                            "(IOCP Mode, CHPID ... SHARED) has a shared port.")
        return web.json_response(await self.se.osaport.status(sh))

    def set_statement(self, profile, devs, mac=None, oat=None):
        """Change the MAC address (mac) or OAT file (oat) options of a card's
        device statement; "" removes the option.  In IOCP Mode the options
        are the card's entry in the device map."""
        lcs = devs[0]["type"].upper() == "LCS"
        if self.se.io_config.active() is not None:
            dm = self.se.io_config.devmap
            entry = dm.setdefault(devs[0]["devnum"], {"file": "", "options": ""})
            entry["options"] = " ".join(self.edit_args(entry.get("options", "").split(), lcs, mac, oat))
            return
        for i, line in enumerate(profile["devices"]):
            if devs[0]["devnum"] not in [x["devnum"] for x in profile_devices([line])]:
                continue
            parts = line.split()
            profile["devices"][i] = " ".join(parts[:2] + self.edit_args(parts[2:], lcs, mac, oat))
            return

    @staticmethod
    def edit_args(args, lcs, mac=None, oat=None):
        args = list(args)
        if mac is not None:
            if lcs:
                args = set_lcs_option(args, "mac", mac)
            else:
                low = [a.lower() for a in args]
                if "hwaddr" in low:
                    j = low.index("hwaddr")
                    del args[j:j + 2]
                if mac:
                    args += ["hwaddr", mac]
        if oat is not None and lcs:
            args = set_lcs_option(args, "oat", oat)
        return args
