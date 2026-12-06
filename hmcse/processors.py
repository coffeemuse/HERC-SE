"""Processor types of a logical partition.

After the Support Element Operations Guide (SC28-6920), appendix A: besides
general purpose central processors (CPs), a partition can be given internal
coupling facility processors (ICFs), integrated facilities for Linux (IFLs),
zSeries application assist processors (zAAPs) and System z integrated
information processors (zIIPs), each with an initial and a reserved number.
Which types a partition can use depends on its mode (the image profile's
General page):

  ESA/390            CPs, zAAPs, zIIPs
  ESA/390 TPF        CPs
  Coupling facility  CPs, ICFs
  LINUX Only         CPs or IFLs
  z/VM               CPs, zAAPs, zIIPs, IFLs, ICFs
  S/370              CPs

The S/370 mode (as PR/SM had on the 3090 and ES/9000) goes with the S/370
architecture mode, both ways: an image of the S/370 architecture is in S/370
mode, whatever mode its profile was saved with, and only it can be.

zAAPs exist only up to the zEC12 and zBC12; later machines (z13 on) have
none.  Hercules has the same engine types (ENGINES statement and command:
CP, AP, IP, IL, CF); a processor's name shows its type (IP02 is a zIIP at
CPU address 2).  The initial processors are given the first CPU addresses,
by type, then the reserved ones.
"""

import re

# type name, Hercules engine code, description
TYPES = [
    ("CP", "CP", "Central processors"),
    ("zAAP", "AP", "zSeries application assist processors"),
    ("zIIP", "IP", "System z integrated information processors"),
    ("IFL", "IL", "Integrated facilities for Linux"),
    ("ICF", "CF", "Internal coupling facility processors"),
]
TYPE_NAMES = [t for t, _, _ in TYPES]
CODE = {t: c for t, c, _ in TYPES}
NAME = {c: t for t, c, _ in TYPES}

MODES = {
    "ESA/390": ["CP", "zAAP", "zIIP"],
    "ESA/390 TPF": ["CP"],
    "Coupling facility": ["CP", "ICF"],
    "LINUX Only": ["CP", "IFL"],
    "z/VM": ["CP", "zAAP", "zIIP", "IFL", "ICF"],
    "S/370": ["CP"],
}
DEFAULT_MODE = "ESA/390"
S370 = "S/370"          # the mode, and the architecture mode it goes with

# Machine types with zAAPs: z9 EC/BC, z10 EC/BC, z196, z114, zEC12, zBC12.
ZAAP_MACHINES = {"2094", "2096", "2097", "2098", "2817", "2818", "2827", "2828"}
MAX_PROCESSORS = 64


def allowed(mode: str, machine: str) -> list:
    types = MODES.get(mode, MODES[DEFAULT_MODE])
    if str(machine) not in ZAAP_MACHINES:
        types = [t for t in types if t != "zAAP"]
    return types


def mode_of(profile: dict) -> str:
    """An image profile's partition mode: S/370 for the S/370 architecture
    mode (a profile saved before that mode existed has ESA/390)."""
    if profile.get("archmode") == S370:
        return S370
    mode = profile.get("mode") or DEFAULT_MODE
    return DEFAULT_MODE if mode == S370 else mode


def partition_mode(archmode: str, mode: str) -> str:
    """The partition mode a profile is saved with: S/370 for the S/370
    architecture mode; ValueError for the S/370 mode with another one."""
    if archmode == S370:
        return S370
    if mode == S370:
        raise ValueError("The S/370 mode is for the S/370 architecture mode")
    return mode


def of_profile(profile: dict) -> dict:
    """{type: [initial, reserved]} for every type; an older profile has
    general CPs only (numcpu, maxcpu)."""
    out = {t: [0, 0] for t in TYPE_NAMES}
    procs = profile.get("processors")
    if procs:
        for t in TYPE_NAMES:
            v = procs.get(t) or [0, 0]
            out[t] = [int(v[0]), int(v[1])]
    else:
        n = int(profile.get("numcpu", 1) or 1)
        out["CP"] = [n, max(int(profile.get("maxcpu") or 0) - n, 0)]
    return out


def totals(procs: dict) -> tuple:
    return sum(v[0] for v in procs.values()), sum(v[0] + v[1] for v in procs.values())


def check(mode: str, procs: dict, machine: str):
    """Why these processors do not suit the mode, or None."""
    if mode not in MODES:
        return f"Mode must be one of {', '.join(MODES)}"
    ok = allowed(mode, machine)
    for t in TYPE_NAMES:
        i, r = procs[t]
        if i < 0 or r < 0:
            return "Numbers of processors cannot be negative"
        if (i or r) and t not in ok:
            why = (" (this machine type has no zAAPs)" if t == "zAAP" and t in MODES[mode] else "")
            return f"A partition in {mode} mode cannot have {t}s{why}"
    initial, total = totals(procs)
    if initial < 1:
        return "A partition needs at least one initial processor"
    if total > MAX_PROCESSORS:
        return f"Initial and reserved processors together are at most {MAX_PROCESSORS}"
    if mode == "LINUX Only" and sum(procs["CP"]) and sum(procs["IFL"]):
        return "A LINUX Only partition has either CPs or IFLs, not both"
    if mode == "ESA/390" and (sum(procs["zAAP"]) or sum(procs["zIIP"])) and not procs["CP"][0]:
        return "zAAPs and zIIPs need at least one initial CP"
    return None


def engines(procs: dict) -> list:
    """Hercules engine codes by CPU address: the initial processors first,
    then the reserved ones, each by type."""
    out = []
    for k in (0, 1):
        for t in TYPE_NAMES:
            out += [CODE[t]] * procs[t][k]
    return out


def engines_text(codes: list) -> str:
    """CP,CP,IP -> 2*CP,IP (the ENGINES statement)."""
    parts, i = [], 0
    while i < len(codes):
        j = i
        while j < len(codes) and codes[j] == codes[i]:
            j += 1
        parts.append(f"{j - i}*{codes[i]}" if j - i > 1 else codes[i])
        i = j
    return ",".join(parts)


def parse_engines(text: str) -> list:
    out = []
    for part in re.split(r"[,\s]+", text.strip()):
        if not part:
            continue
        n, _, code = part.rpartition("*")
        out += [code.upper()] * (int(n) if n else 1)
    return out


def running(codes: list, online: set, maxcpu: int) -> dict:
    """{type: [initial, reserved]} of a running image: online addresses are
    initial, the other addresses below MAXCPU reserved."""
    out = {t: [0, 0] for t in TYPE_NAMES}
    for a in range(maxcpu):
        t = NAME.get(codes[a] if a < len(codes) else "CP", "CP")
        out[t][0 if a in online else 1] += 1
    return out


def plan_add(codes: list, online: set, maxcpu: int, new: dict):
    """Logical Processor Add on a running image: (new MAXCPU, engine codes by
    address, addresses to configure online).  Processors already online
    keep their address and type; an offline (reserved) address of the right
    type is configured online first, and others are given a type as needed."""
    cur = running(codes, online, maxcpu)
    total = sum(v[0] + v[1] for v in new.values())
    out = [codes[a] if a < len(codes) else "CP" for a in range(maxcpu)] + [None] * max(total - maxcpu, 0)
    free = [a for a in range(len(out)) if a not in online]
    need_on = {t: new[t][0] - cur[t][0] for t in TYPE_NAMES}
    need_res = {t: new[t][1] for t in TYPE_NAMES}
    turn_on, taken = [], set()
    # reserved addresses of the type wanted online
    for t in TYPE_NAMES:
        for a in free:
            if need_on[t] and a not in taken and out[a] == CODE[t]:
                taken.add(a); turn_on.append(a); need_on[t] -= 1
    # keep reserved addresses whose type is still wanted as reserved
    for t in TYPE_NAMES:
        for a in free:
            if need_res[t] and a not in taken and out[a] == CODE[t]:
                taken.add(a); need_res[t] -= 1
    rest = [a for a in free if a not in taken]
    for t in TYPE_NAMES:
        while need_on[t]:
            a = rest.pop(0); out[a] = CODE[t]; turn_on.append(a); need_on[t] -= 1
    for t in TYPE_NAMES:
        while need_res[t]:
            a = rest.pop(0); out[a] = CODE[t]; need_res[t] -= 1
    return total, out, sorted(turn_on)


def describe(procs: dict, k: int = 0) -> str:
    """'2 CP, 1 zIIP' (k=0: initial; k=1: reserved)."""
    return ", ".join(f"{v[k]} {t}" for t, v in procs.items() if v[k]) or "none"
