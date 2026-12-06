"""The console Operating System Messages uses for an image.

On a z/Architecture or ESA/390 machine the HMC talks to the operating system
through the SCLP console: Hercules' "." (and "!" for a priority message)
commands.  Operating systems of the S/370 era (MVS 3.8j, VM/370, DOS/VS) have
no SCLP console; they talk to an integrated console, a 3215-C or 1052-C
device, whose input Hercules takes from commands that begin with the
device's command prefix (the device statement's argument, "/" by default).

The image profile's os_console setting chooses:
  ""      automatic: an S/370 image's lowest-numbered 3215-C or 1052-C, if
          it has one; SCLP otherwise (and always for ESA/390 and z/Arch),
  "sclp"  the SCLP console,
  "0009"  that integrated console, in any architecture mode.
"""

import re

TYPES = ("3215-C", "1052-C")
_DEVNUM = re.compile(r"^[0-9A-F]{1,4}$")
# devlist: "HHC02279I 0:0009 3215-C *syscons cmdpref '/' prompt IO[125] open"
_CMDPREF = re.compile(r"\b\d+:([0-9A-Fa-f]{4})\s+\S+\s+\*syscons\s+cmdpref\s+'(.+?)'\s+(?:no)?prompt\b")


def check_setting(value) -> str:
    """The profile's os_console setting, checked; ValueError says what is wrong."""
    v = str(value or "").strip().upper()
    if v in ("", "SCLP"):
        return v.lower()
    if not _DEVNUM.match(v):
        raise ValueError("The operating system console is automatic, SCLP, or the device number of a 3215-C or 1052-C")
    return v.zfill(4)


def device(setting: str, archmode: str, devices: list) -> str:
    """The integrated console (device number) an image's operating system
    commands go to, or "" for the SCLP console.  devices: the image's
    devices ({devnum, type}), as profile_devices gives them."""
    consoles = sorted(d["devnum"].upper() for d in devices if d["type"].upper() in TYPES)
    if setting == "sclp":
        return ""
    if setting:
        return setting if setting in consoles else ""
    return consoles[0] if archmode == "S/370" and consoles else ""


def prefix(devlist_lines: list, devnum: str) -> str:
    """The command prefix Hercules gave an integrated console, from devlist
    output; "" if the device is not listed as one."""
    for line in devlist_lines:
        m = _CMDPREF.search(line)
        if m and m.group(1).upper() == devnum.upper():
            return m.group(2)
    return ""
