"""System activity profiles and peak rates (SE Operations Guide, System
Activity and Customize Activity Profiles).

A system activity profile chooses what System Activity shows for the CPC:
which partitions (and whether their logical processors are listed one by
one), which channel paths, and the thresholds above which a bar is shown as
high usage.  The CPC has a DEFAULT profile, which cannot be deleted, and the
profile assigned to it is the one System Activity opens with; the window can
switch to any other.

Peaks come from Hercules itself (maxrates): the highest MIPS and I/O rate it
observed in its reporting interval, per partition.
"""

import re
import time

from aiohttp import web

NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_]{0,15}$")
CHPID_RE = re.compile(r"^[0-9A-F]{2}$")
DEFAULT = {"description": "All partitions and channel paths", "partitions": [], "cps": True,
           "chpids": [], "proc_threshold": 90, "chan_threshold": 0}


def _err(status, text):
    return web.json_response({"error": text}, status=status)


def check(body: dict) -> tuple[dict | None, str]:
    """A profile from a request body, checked; (profile, "") or (None, error)."""
    out = {"description": str(body.get("description", ""))[:50]}
    parts = body.get("partitions", [])
    if not isinstance(parts, list) or not all(isinstance(p, str) and re.match(r"^[A-Z0-9][A-Z0-9_]{0,7}$", p.upper()) for p in parts):
        return None, "Partitions must be a list of partition names (empty for all)"
    out["partitions"] = sorted({p.upper() for p in parts})
    chp = body.get("chpids", [])
    if not isinstance(chp, list) or not all(isinstance(c, str) and CHPID_RE.match(c.upper()) for c in chp):
        return None, "Channel paths must be a list of two-digit hexadecimal CHPIDs (empty for all)"
    out["chpids"] = sorted({c.upper() for c in chp})
    out["cps"] = bool(body.get("cps", True))
    for k, hi in (("proc_threshold", 100), ("chan_threshold", 1000000)):
        v = body.get(k, 0)
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= hi:
            return None, f"{'Processor' if k[0] == 'p' else 'Channel'} threshold must be a whole number from 0 (none) to {hi}"
        out[k] = v
    return out, ""


def parse_maxrates(lines: list[str]) -> dict:
    """Hercules maxrates output (HHC02268I): the intervals it reports, each
    with its start, end, MIPS and I/O rate, and the interval length."""
    out, cur = {"intervals": [], "interval_minutes": None}, None
    for line in lines:
        m = re.search(r"HHC02268I\s+(.*)$", line)
        if not m:
            continue
        text = m.group(1).strip()
        if text.startswith("From "):
            f = re.match(r"From (.+) to (.+)$", text)
            cur = {"from": f.group(1) if f else "", "to": f.group(2) if f else "", "mips": 0.0, "sios": 0}
            out["intervals"].append(cur)
        elif text.startswith("MIPS:") and cur is not None:
            cur["mips"] = float(text.split(":", 1)[1])
        elif text.startswith("IO/s:") and cur is not None:
            cur["sios"] = int(float(text.split(":", 1)[1]))
        elif text.startswith("Current interval is"):
            n = re.search(r"(\d+)", text)
            out["interval_minutes"] = int(n.group(1)) if n else None
    # Hercules starts its first interval at the epoch when it has no earlier one
    for i in out["intervals"]:
        if i["from"].endswith(" 1970"):
            i["from"] = ""
    return out


class ActivityProfiles:
    def __init__(self, se):
        self.se = se

    # ------------------------------------------------------------- the data
    def profiles(self) -> dict:
        cpc = self.se.cpc
        profs = cpc.setdefault("activity_profiles", {})
        if "DEFAULT" not in profs:
            profs["DEFAULT"] = dict(DEFAULT)
        return profs

    @property
    def assigned(self) -> str:
        name = self.se.cpc.get("activity_profile", "DEFAULT")
        return name if name in self.profiles() else "DEFAULT"

    def _cpc(self, request):
        if not self.se.cpc.get("name") or request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")

    def info(self) -> dict:
        return {"profiles": self.profiles(), "assigned": self.assigned,
                "partitions": sorted(self.se.config.data.get("images", {})),
                "chpids": sorted({d["chpid"] for n in self.se.config.data.get("images", {})
                                  for d in self.se.image_devices(n) if d.get("chpid")})}

    # --------------------------------------------------------------- routes
    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/activity_profiles", self.get)
        r.add_put("/api/cpcs/{cpc}/activity_profiles/{name}", self.put)
        r.add_delete("/api/cpcs/{cpc}/activity_profiles/{name}", self.delete)
        r.add_post("/api/cpcs/{cpc}/activity_profiles/assign", self.assign)
        r.add_get("/api/cpcs/{cpc}/maxrates", self.maxrates)

    async def get(self, request):
        self.se.console.require(request, "activity")
        self._cpc(request)
        return web.json_response(self.info())

    async def put(self, request):
        user, _ = self.se.console.require(request, "customize_profiles")
        self._cpc(request)
        name = request.match_info["name"].upper()
        if not NAME_RE.match(name):
            return _err(400, "A profile name is 1-16 letters, digits or underscores, starting with a letter or digit")
        prof, why = check(await request.json())
        if not prof:
            return _err(400, why)
        new = name not in self.profiles()
        self.profiles()[name] = prof
        self.se.config.save()
        self.se.console.log_event(user, f"{'Created' if new else 'Changed'} system activity profile {name}")
        return web.json_response(self.info())

    async def delete(self, request):
        user, _ = self.se.console.require(request, "customize_profiles")
        self._cpc(request)
        name = request.match_info["name"].upper()
        if name == "DEFAULT":
            return _err(400, "The DEFAULT system activity profile cannot be deleted")
        if name not in self.profiles():
            return _err(404, f"There is no system activity profile {name}")
        del self.profiles()[name]
        if self.se.cpc.get("activity_profile") == name:
            self.se.cpc.pop("activity_profile")
        self.se.config.save()
        self.se.console.log_event(user, f"Deleted system activity profile {name}")
        return web.json_response(self.info())

    async def assign(self, request):
        user, _ = self.se.console.require(request, "customize_profiles")
        self._cpc(request)
        name = str((await request.json()).get("name", "")).upper()
        if name not in self.profiles():
            return _err(404, f"There is no system activity profile {name}")
        self.se.cpc["activity_profile"] = name
        self.se.config.save()
        self.se.console.log_event(user, f"Assigned system activity profile {name} to CPC {self.se.cpc['name']}")
        return web.json_response(self.info())

    async def maxrates(self, request):
        """The highest MIPS and I/O rate of each active partition, from
        Hercules' maxrates: its current and its previous interval."""
        self.se.console.require(request, "activity")
        self._cpc(request)
        out = {}
        for name, img in sorted(self.se.images.items()):
            if not img.running or img.state == "activating":
                continue
            try:
                out[name] = parse_maxrates(await img.query("maxrates", quiet=0.2, limit=2))
            except (RuntimeError, AttributeError, OSError):
                continue
        return web.json_response({"time": time.time(), "partitions": out})
