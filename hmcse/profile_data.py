"""Export/Import Profile Data (SE Operations Guide, p. 88).

"This task allows you to export or import activation profiles ... for the
CPC to the hard drive or removable media."  Here the hard drive is a folder
of the SE's data directory (saved copies, listed by date), and removable
media is a file downloaded to, or uploaded from, the browser's computer.

An export holds the CPC's reset, image and system activity profiles, which
reset profile is assigned as its activation profile and which system
activity profile is assigned to it.  An import checks every profile as
Customize Activation Profiles would before it changes anything: either all
profiles in the file are imported or none.  Profiles in the file replace
those of the same name; other profiles are kept.
"""

import json
import os

from . import activity
import re
import time

from aiohttp import web

FORMAT = "HERC-SE profile data"
VERSION = 1
NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_]{0,7}$")
ID_RE = re.compile(r"^\d{8}-\d{6}$")
KEEP = 20                       # saved copies kept on the SE's disk


def _error(status, text):
    return web.json_response({"error": text}, status=status)


class ProfileData:
    def __init__(self, se):
        self.se = se

    @property
    def folder(self) -> str:
        return os.path.join(self.se.data_dir, "profile_data")

    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/profile_data", self.list)
        r.add_post("/api/cpcs/{cpc}/profile_data/export", self.export)
        r.add_post("/api/cpcs/{cpc}/profile_data/import", self.import_)
        r.add_delete("/api/cpcs/{cpc}/profile_data/{id}", self.delete)

    def _cpc(self, request):
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")

    # ------------------------------------------------------------ the data

    def data(self, user) -> dict:
        cfg = self.se.config.data
        cpc = self.se.cpc
        return {
            "format": FORMAT, "version": VERSION,
            "exported": time.time(), "exported_by": user,
            "cpc": {k: cpc.get(k, "") for k in ("name", "type", "model", "serial")},
            "activation_profile": self.se.reset.assigned,
            "reset_profiles": json.loads(json.dumps(self.se.reset.profiles())),
            "image_profiles": json.loads(json.dumps(cfg.get("images", {}))),
            "activity_profiles": json.loads(json.dumps(self.se.activity.profiles())),
            "activity_profile": self.se.activity.assigned,
        }

    @staticmethod
    def summary(d: dict) -> dict:
        return {"exported": d.get("exported", 0), "exported_by": d.get("exported_by", ""),
                "cpc": (d.get("cpc") or {}).get("name", ""), "machine": (d.get("cpc") or {}).get("type", ""),
                "reset": sorted(d.get("reset_profiles") or {}), "images": sorted(d.get("image_profiles") or {}),
                "activity": sorted(d.get("activity_profiles") or {}),
                "activation_profile": d.get("activation_profile", "")}

    def check(self, d) -> tuple:
        """(image profiles, reset profiles, activation profile, system
        activity profiles, assigned activity profile) to import,
        built and checked as the profile editor does; ValueError says what
        is wrong."""
        if not isinstance(d, dict) or d.get("format") != FORMAT:
            raise ValueError("This is not a HERC-SE profile data file")
        if int(d.get("version") or 0) > VERSION:
            raise ValueError("The file was written by a newer version of HERC-SE")
        imgs_in, resets_in = d.get("image_profiles") or {}, d.get("reset_profiles") or {}
        if not isinstance(imgs_in, dict) or not isinstance(resets_in, dict):
            raise ValueError("The file's profiles are not readable")
        acts_in = d.get("activity_profiles") or {}
        if not isinstance(acts_in, dict):
            raise ValueError("The file's system activity profiles are not readable")
        if not imgs_in and not resets_in and not acts_in:
            raise ValueError("The file holds no profiles")
        have_img = set(self.se.config.data.get("images", {}))
        have_reset = set(self.se.reset.profiles())
        images = {}
        for name, prof in imgs_in.items():
            name = str(name).upper()
            if not NAME_RE.match(name):
                raise ValueError(f"Image profile {name}: a profile name is 1-8 letters or digits")
            if name in resets_in or (name in have_reset and name not in resets_in):
                raise ValueError(f"Image profile {name}: a reset profile has the same name")
            try:
                c3270 = str((prof or {}).get("console3270") or "").upper()
                if c3270 and not re.match(r"^[0-9A-F]{1,4}$", c3270):
                    raise ValueError("a console device must be a hexadecimal device number")
                images[name] = self.se.build_profile(prof, {"console3270": c3270.zfill(4) if c3270 else ""})
            except (ValueError, TypeError, AttributeError, KeyError) as e:
                raise ValueError(f"Image profile {name}: {e}")
        names = have_img | set(images)
        resets = {}
        for name, prof in resets_in.items():
            name = str(name).upper()
            if not NAME_RE.match(name):
                raise ValueError(f"Reset profile {name}: a profile name is 1-8 letters or digits")
            if name in have_img and name not in images:
                raise ValueError(f"Reset profile {name}: an image profile has the same name")
            body = dict(prof or {}, default=prof is not None and (prof or {}).get("partitions") is None)
            try:
                resets[name] = self.se.reset.build(body, names)
            except ValueError as e:
                raise ValueError(f"Reset profile {name}: {e}")
        assign = str(d.get("activation_profile") or "").upper()
        if assign and assign not in resets and assign not in have_reset:
            assign = ""
        acts = {}
        for name, prof in acts_in.items():
            name = str(name).upper()
            if not activity.NAME_RE.match(name):
                raise ValueError(f"System activity profile {name}: a profile name is 1-16 letters, digits or underscores")
            acts[name], why = activity.check(prof if isinstance(prof, dict) else {})
            if not acts[name]:
                raise ValueError(f"System activity profile {name}: {why}")
        act_assign = str(d.get("activity_profile") or "").upper()
        if act_assign not in acts and act_assign not in self.se.activity.profiles():
            act_assign = ""
        return images, resets, assign, acts, act_assign

    # ------------------------------------------------------------- routes

    def _saved(self) -> list:
        out = []
        if os.path.isdir(self.folder):
            for f in sorted(os.listdir(self.folder), reverse=True):
                if f.endswith(".json") and ID_RE.match(f[:-5]):
                    try:
                        with open(os.path.join(self.folder, f)) as fh:
                            out.append(dict(self.summary(json.load(fh)), id=f[:-5]))
                    except (OSError, ValueError):
                        continue
        return out

    async def list(self, request):
        self.se.console.require(request, "profile_data")
        self._cpc(request)
        return web.json_response({"saved": self._saved(), "current": self.summary(self.data(""))})

    async def export(self, request):
        user, _ = self.se.console.require(request, "profile_data")
        self._cpc(request)
        body = await request.json() if request.can_read_body else {}
        d = self.data(user)
        cpc = self.se.cpc.get("name", "")
        if body.get("target") == "media":
            self.se.console.log_event(user, f"Exported the profiles of CPC {cpc} to removable media")
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(d["exported"]))
            return web.json_response({"filename": f"{cpc}-profiles-{stamp}.json", "data": d})
        os.makedirs(self.folder, exist_ok=True)
        pid = time.strftime("%Y%m%d-%H%M%S", time.localtime(d["exported"]))
        while os.path.exists(os.path.join(self.folder, pid + ".json")):
            d["exported"] += 1
            pid = time.strftime("%Y%m%d-%H%M%S", time.localtime(d["exported"]))
        tmp = os.path.join(self.folder, pid + ".tmp")
        with open(tmp, "w") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, os.path.join(self.folder, pid + ".json"))
        for old in self._saved()[KEEP:]:
            os.remove(os.path.join(self.folder, old["id"] + ".json"))
        self.se.console.log_event(user, f"Exported the profiles of CPC {cpc} to the hard drive ({pid})")
        return web.json_response({"id": pid, **self.summary(d)})

    async def import_(self, request):
        user, _ = self.se.console.require(request, "profile_data")
        self._cpc(request)
        body = await request.json()
        source = body.get("source")
        if source == "disk":
            pid = str(body.get("id", ""))
            if not ID_RE.match(pid):
                return _error(400, "Select a saved copy")
            try:
                with open(os.path.join(self.folder, pid + ".json")) as f:
                    d = json.load(f)
            except FileNotFoundError:
                return _error(404, "There is no such saved copy")
            except ValueError:
                return _error(400, "The saved copy is not readable")
            where = f"the hard drive ({pid})"
        elif source == "media":
            d = body.get("data")
            where = "removable media"
        else:
            return _error(400, "Import from the hard drive or from removable media")
        try:
            images, resets, assign, acts, act_assign = self.check(d)
        except ValueError as e:
            return _error(400, str(e))
        cfg = self.se.config.data
        for name, prof in images.items():
            cfg.setdefault("images", {})[name] = prof
            if name not in self.se.images:
                self.se._make_image(name)
        self.se.reset.profiles().update(resets)
        self.se.activity.profiles().update(acts)
        if assign and body.get("assign", True):
            self.se.cpc["activation_profile"] = assign
        if act_assign and body.get("assign", True):
            self.se.cpc["activity_profile"] = act_assign
        self.se.config.save()
        text = (f"Imported {len(resets)} reset, {len(images)} image and {len(acts)} system activity profile(s) from {where}"
                + (f"; activation profile {assign}" if assign and body.get("assign", True) else ""))
        self.se.console.log_event(user, f"{text} (CPC {self.se.cpc.get('name')})")
        await self.se._emit({"type": "inventory"})
        return web.json_response({"ok": True, "text": text, "reset": sorted(resets), "images": sorted(images),
                                  "machine": (d.get("cpc") or {}).get("type", "")})

    async def delete(self, request):
        user, _ = self.se.console.require(request, "profile_data")
        self._cpc(request)
        pid = request.match_info["id"]
        path = os.path.join(self.folder, pid + ".json")
        if not ID_RE.match(pid) or not os.path.exists(path):
            return _error(404, "There is no such saved copy")
        os.remove(path)
        self.se.console.log_event(user, f"Deleted the saved profile data {pid}")
        return web.json_response({"ok": True})
