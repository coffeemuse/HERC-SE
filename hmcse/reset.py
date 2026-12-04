"""Reset profiles, CPC Activate/Deactivate and Power-on reset.

After the Support Element Operations Guide (SC28-6920), appendix A: "A reset
profile is used to activate a central processor complex (CPC) and its
images."  Its Partitions page lists the logical partitions to activate, each
with an order number; a partition without one is not activated (and not
kept in the profile).  The CPC is activated with its assigned activation
profile.  A power-on reset is performed during CPC activation "only if it is
necessary to make one or more of the reset profile's power-on reset settings
take effect".

Here an image profile stands in for the IOCDS's partition definition, so a
power-on reset ends every image (each is its own Hercules process); its only
power-on reset setting is which reset profile was used.  So Activate does a
power-on reset when the CPC is not operational, or when it was last reset
with another profile; otherwise it activates only the profile's partitions
that are not active yet.

Automatic activation (SE guide, CPC Operational Customization) "is a CPC
setting that controls whether the CPC is activated automatically when power
is restored following a utility power failure ... using the same reset
profile used most recently to activate the CPC".  Here the SE starting is
power being restored: if the setting is enabled and the CPC was operating
when the SE stopped (not deactivated with the CPC Deactivate task), the SE
activates it with the reset profile it was last reset with, loading the
images whose profiles say Load during activation.
"""

import asyncio
import json
import re
import time

from aiohttp import web

NAME_RE = re.compile(r"^[A-Z0-9][A-Z0-9_]{0,7}$")
DEFAULT = "DEFAULT"
MAX_LOAD_DELAY = 100 * 60       # "0 to 59 seconds or 1 to 100 minutes"


def _json_error(status, text):
    return web.json_response({"error": text}, status=status)


class ResetProfiles:
    def __init__(self, se):
        self.se = se
        self.seq = 0
        self.busy = None            # the CPC task running now, if any
        self.tasks = set()

    # ----------------------------------------------------------- profiles

    @property
    def data(self) -> dict:
        return self.se.config.data

    def image_order(self) -> list:
        """Image profiles in partition number order (the default activation
        order of the partitions the IOCDS defines)."""
        imgs = self.data.get("images", {})
        return sorted(imgs, key=lambda n: (str(imgs[n].get("lparnum", "")).zfill(2), n))

    def profiles(self) -> dict:
        prof = self.data.setdefault("reset_profiles", {})
        if DEFAULT not in prof:
            prof[DEFAULT] = {"description": "This is the default reset profile.", "partitions": None, "load_delay": 0}
        return prof

    def partitions(self, name: str) -> list:
        """The partitions a reset profile activates, in order.  DEFAULT lists
        every image profile until it is customized."""
        p = self.profiles()[name]
        if p.get("partitions") is None:
            return self.image_order()
        return [n for n in p["partitions"] if n in self.data.get("images", {})]

    @property
    def assigned(self) -> str:
        name = self.se.cpc.get("activation_profile") or DEFAULT
        return name if name in self.profiles() else DEFAULT

    def summary(self) -> dict:
        imgs = self.data.get("images", {})
        return {
            "assigned": self.assigned,
            "last_reset": self.se.cpc.get("last_reset_profile", ""),
            "reset": [{"name": n, "description": p.get("description", ""), "partitions": self.partitions(n),
                       "load_delay": int(p.get("load_delay") or 0), "shared_io": p.get("shared_io"),
                       "iocds": p.get("iocds") or ""}
                      for n, p in sorted(self.profiles().items(), key=lambda kv: (kv[0] != DEFAULT, kv[0]))],
            "images": [{"name": n, "description": imgs[n].get("description", ""), "lparnum": imgs[n].get("lparnum", "")}
                       for n in self.image_order()],
        }

    def image_deleted(self, name: str):
        for p in self.profiles().values():
            if p.get("partitions") and name in p["partitions"]:
                p["partitions"].remove(name)
            for d in (p.get("shared_io") or {}).get("devices", []):
                if d.get("partitions") and name in d["partitions"]:
                    d["partitions"].remove(name)
            if p.get("shared_io"):
                p["shared_io"]["devices"] = [d for d in p["shared_io"]["devices"] if d.get("partitions") != []]
                if not p["shared_io"]["devices"]:
                    del p["shared_io"]

    def routes(self, r):
        r.add_get("/api/cpcs/{cpc}/profiles", self.get)
        r.add_put("/api/cpcs/{cpc}/profiles/reset/{name}", self.put)
        r.add_delete("/api/cpcs/{cpc}/profiles/reset/{name}", self.delete)
        r.add_post("/api/cpcs/{cpc}/profiles/assign", self.assign)
        r.add_post("/api/cpcs/{cpc}/actions/{action}", self.action)
        r.add_get("/api/cpcs/{cpc}/auto_activation", self.get_auto)
        r.add_put("/api/cpcs/{cpc}/auto_activation", self.put_auto)

    # ------------------------------------------------- automatic activation

    def auto_info(self) -> dict:
        cpc = self.se.cpc
        return {"name": cpc.get("name", ""), "enabled": bool(cpc.get("auto_activation")),
                "operating": bool(cpc.get("operating")),
                "profile": cpc.get("last_reset_profile") or self.assigned,
                "last": cpc.get("last_auto_activation", "")}

    async def get_auto(self, request):
        self.se.console.require(request, "auto_activation")
        self._cpc(request)
        return web.json_response(self.auto_info())

    async def put_auto(self, request):
        user, _ = self.se.console.require(request, "auto_activation")
        self._cpc(request)
        body = await request.json()
        if not isinstance(body.get("enabled"), bool):
            return _json_error(400, "enabled must be true or false")
        if body["enabled"] != bool(self.se.cpc.get("auto_activation")):
            self.se.cpc["auto_activation"] = body["enabled"]
            self.se.config.save()
            self.se.console.log_event(user, f"{'Enabled' if body['enabled'] else 'Disabled'} automatic activation "
                                            f"of CPC {self.se.cpc.get('name')}")
            await self.se._emit({"type": "inventory"})
        return web.json_response(self.auto_info())

    async def power_restored(self):
        """At SE start: activate the CPC if automatic activation is enabled
        and the CPC was operating when the SE stopped."""
        cpc = self.se.cpc
        if not cpc.get("name") or not cpc.get("auto_activation"):
            return None
        if not cpc.get("operating"):
            self.se.console.log_event("AUTO", f"Automatic activation of CPC {cpc['name']} not done: "
                                              "the CPC was not operating when power was lost")
            return None
        name = cpc.get("last_reset_profile") or self.assigned
        if name not in self.profiles():
            name = self.assigned
        cpc["last_auto_activation"] = time.time()
        self.se.config.save()
        self.se.console.log_event("AUTO", f"Power restored: automatic activation of CPC {cpc['name']} "
                                          f"with reset profile {name}")
        return self.start("activate", name, "AUTO")

    def _cpc(self, request):
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}', content_type="application/json")

    async def get(self, request):
        self.se.console.require(request, "profiles")
        self._cpc(request)
        return web.json_response(self.summary())

    async def put(self, request):
        user, _ = self.se.console.require(request, "customize_profiles")
        self._cpc(request)
        name = request.match_info["name"].upper()
        if not NAME_RE.match(name):
            return _json_error(400, "A profile name is 1-8 letters or digits")
        if name in self.data.get("images", {}):
            return _json_error(409, f"{name} is the name of an image profile. Activation profiles must have unique names.")
        try:
            entry = self.build(await request.json(), self.data.get("images", {}))
        except ValueError as e:
            return _json_error(400, str(e))
        new = name not in self.profiles()
        self.profiles()[name] = entry
        self.se.config.save()
        self.se.console.log_event(user, f"{'Created' if new else 'Changed'} reset profile {name}")
        await self.se._emit({"type": "inventory"})
        return web.json_response({"ok": True})

    @staticmethod
    def build(body: dict, images) -> dict:
        """A reset profile from the values given, checked against the image
        profiles' names; ValueError says what is wrong."""
        if not isinstance(body, dict):
            raise ValueError("A profile is a set of values")
        desc = str(body.get("description", ""))[:64]
        if re.search(r"[\x00-\x1f\x7f]", desc):
            raise ValueError("The description has control characters")
        parts = body.get("partitions", [])
        if parts is None and body.get("default"):
            parts = None                # DEFAULT: every image, until customized
        elif not isinstance(parts, list):
            raise ValueError("Partitions must be a list")
        seen = None if parts is None else []
        for p in parts or []:
            p = str(p).upper()
            if p not in images:
                raise ValueError(f"There is no image profile {p}")
            if p in seen:
                raise ValueError(f"Partition {p} is listed twice")
            seen.append(p)
        try:
            delay = int(body.get("load_delay", 0) or 0)
        except (TypeError, ValueError):
            raise ValueError("The load delay is a number of seconds")
        if not 0 <= delay <= MAX_LOAD_DELAY:
            raise ValueError("The load delay is 0 to 59 seconds or 1 to 100 minutes")
        entry = {"description": desc, "partitions": seen, "load_delay": delay}
        iocds = str(body.get("iocds") or "").upper()
        if iocds:
            if iocds not in ("A0", "A1", "A2", "A3", "ACTIVE"):
                raise ValueError("The IOCDS is A0-A3, or ACTIVE for the active IOCDS")
            entry["iocds"] = iocds
        from .shared_io import parse
        shared = parse(body.get("shared_io"), images)
        if shared:
            entry["shared_io"] = shared
        return entry

    async def delete(self, request):
        user, _ = self.se.console.require(request, "customize_profiles")
        self._cpc(request)
        name = request.match_info["name"].upper()
        if name == DEFAULT:
            return _json_error(409, "The default reset profile cannot be deleted")
        if name not in self.profiles():
            return _json_error(404, "No such reset profile")
        if name == self.assigned:
            return _json_error(409, f"{name} is the CPC's activation profile. Assign another profile to the CPC first.")
        del self.profiles()[name]
        self.se.config.save()
        self.se.console.log_event(user, f"Deleted reset profile {name}")
        await self.se._emit({"type": "inventory"})
        return web.json_response({"ok": True})

    async def assign(self, request):
        user, _ = self.se.console.require(request, "customize_profiles")
        self._cpc(request)
        name = str((await request.json()).get("name", "")).upper()
        if name not in self.profiles():
            return _json_error(404, "No such reset profile")
        self.se.cpc["activation_profile"] = name
        self.se.config.save()
        self.se.console.log_event(user, f"Assigned reset profile {name} to CPC {self.se.cpc.get('name')}")
        await self.se._emit({"type": "inventory"})
        return web.json_response({"ok": True})

    # ---------------------------------------------------------- CPC tasks

    async def action(self, request):
        action = request.match_info["action"]
        task = {"activate": "activate", "deactivate": "deactivate", "power_on_reset": "power_on_reset"}.get(action)
        if not task:
            return _json_error(404, f"Unknown task {action}")
        user, _ = self.se.console.require(request, task)
        self._cpc(request)
        body = await request.json() if request.can_read_body else {}
        name = str(body.get("profile") or (self.se.cpc.get("last_reset_profile") if action == "power_on_reset" else "")
                   or self.assigned).upper()
        if action != "deactivate" and name not in self.profiles():
            return _json_error(404, f"There is no reset profile {name}")
        if self.busy:
            return _json_error(409, f"{self.busy} of the CPC is in progress")
        return web.json_response({"task": self.start(action, name, user), "profile": name})

    def start(self, action, name, user, done=None) -> int:
        """Run a CPC task in the background; its steps and outcome are sent
        as cpctask events."""
        self.seq += 1
        tid = self.seq
        label = {"activate": "Activate", "deactivate": "Deactivate", "power_on_reset": "Power-on reset"}[action]
        self.busy = label
        run = {"activate": self._activate, "deactivate": self._deactivate, "power_on_reset": self._por}[action]

        async def go():
            try:
                ok, text = await run(tid, name, user)
            except Exception as e:      # report it as the task's outcome
                ok, text = False, str(e)
            finally:
                self.busy = None
            self.se.console.log_event(user, f"{label} of CPC {self.se.cpc.get('name')}: {text}")
            await self._event(tid, done=True, ok=ok, text=text)
            if done:
                await done(ok, text)

        t = asyncio.create_task(go())
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        return tid

    async def _event(self, tid, **kw):
        await self.se._emit(dict({"type": "cpctask", "id": tid}, **kw))

    def _running(self) -> list:
        return [img for img in self.se.images.values() if img.running]

    async def _end_all(self, tid) -> list:
        imgs = self._running()
        for img in imgs:
            await self._event(tid, step=f"Deactivating {img.name}")
        await asyncio.gather(*(self.se.deactivate_image(img) for img in imgs))
        return [i.name for i in imgs]

    def _iocds(self, name):
        """(IOCDS slot or None, its built configuration) for a reset profile;
        ValueError when it names one that cannot be used."""
        slot = self.profiles()[name].get("iocds") or None
        if slot == "ACTIVE":
            slot = self.se.cpc.get("iocds_active")
            if not slot:
                raise ValueError(f"Reset profile {name} uses the active IOCDS, but there is none: "
                                 "choose an IOCDS on its General page")
        if not slot:
            return None, None
        cfg = self.se.io_config.slots[slot].get("config")
        if not cfg:
            raise ValueError(f"IOCDS {slot} has no data set. Build it in the Input/Output (I/O) Configuration task.")
        return slot, cfg

    async def _por(self, tid, name, user):
        await self._event(tid, step=f"Power-on reset with reset profile {name}")
        try:
            slot, cfg = self._iocds(name)
        except ValueError as e:
            return False, str(e)
        if slot:
            await self._event(tid, step=f"Loading IOCDS {slot}")
        ended = await self._end_all(tid)
        if self.se.shared_io.running:
            await self._event(tid, step="Ending the shared I/O device controller")
            await self.se.shared_io.stop()
        shared = self.profiles()[name].get("shared_io")
        if slot:
            from .iocp import shared_io as iocds_shared
            shared = iocds_shared(cfg, self.se.io_config.devmap, (shared or {}).get("port") or 3990)
        self.se.cpc["iocds_active"] = slot
        self.se.cpc["iocp_config"] = json.loads(json.dumps(cfg)) if cfg else None
        self.se.cpc["last_reset_profile"] = name
        self.se.cpc["last_reset_at"] = time.time()
        self.se.cpc["operating"] = True
        self.se.cpc["shared_io"] = shared
        self.se.config.save()
        await self.se._emit({"type": "inventory"})
        note = ""
        if shared:
            await self._event(tid, step=f"Starting the shared I/O device controller ({len(shared['devices'])} devices)")
            try:
                await self.se.shared_io.ensure()
            except RuntimeError as e:
                return False, f"Power-on reset with reset profile {name} completed, but shared I/O did not start: {e}"
            note = f"; shared I/O: {len(shared['devices'])} devices on port {shared['port']}"
        if slot:
            note = f"; IOCDS {slot}" + note
        return True, (f"Power-on reset with reset profile {name} completed" +
                      (f"; images ended: {', '.join(ended)}" if ended else "") + note)

    async def _deactivate(self, tid, name, user):
        ended = await self._end_all(tid)
        if self.se.shared_io.running:
            await self._event(tid, step="Ending the shared I/O device controller")
            await self.se.shared_io.stop()
        self.se.cpc["operating"] = False
        self.se.config.save()
        await self.se._emit({"type": "inventory"})
        return True, ("Deactivate completed: " + ", ".join(ended) + " ended") if ended else "No image was active"

    async def _activate(self, tid, name, user):
        notes = []
        if not self._running() or self.se.cpc.get("last_reset_profile") != name:
            ok, text = await self._por(tid, name, user)
            notes.append(text)
            if not ok:
                return False, text
        parts = self.partitions(name)
        cfg = self.se.io_config.active()
        if cfg is not None:
            missing = [n for n in parts if n not in cfg["partitions"]]
            if missing:
                notes.append(f"Not in IOCDS {self.se.cpc.get('iocds_active')}, not activated: {', '.join(missing)}")
            parts = [n for n in parts if n in cfg["partitions"]]
        todo = [n for n in parts if not self.se.images[n].running]
        failed, loads, loaded = [], [], []
        for n in todo:
            await self._event(tid, step=f"Activating {n}")
            try:
                await self.se.activate_image(self.se.images[n], user, load=False)
            except Exception as e:
                failed.append(f"{n}: {e}")
        delay = int(self.profiles()[name].get("load_delay") or 0)
        want = [n for n in todo if self.se.images[n].running and self.se.config.data["images"][n].get("auto_load")
                and self.se.config.data["images"][n].get("load", {}).get("address")]
        if want:
            if delay:
                await self._event(tid, step=f"Load delay for power sequencing: {delay} seconds")
            await asyncio.sleep(max(delay, 1.5))
            for n in want:
                await self._event(tid, step=f"Loading {n}")
                img = self.se.images[n]
                lid = await self.se._start_load(img, self.se.config.data["images"][n]["load"], user)
                loads.append((n, lid))
            for n, lid in loads:
                ok, text = await self.se.load_result(lid)
                if ok:
                    loaded.append(n)
                else:
                    failed.append(f"{n}: {text}")
        if not parts:
            notes.append(f"Reset profile {name} activates no partitions")
        elif not todo:
            notes.append("Every partition of the profile was already active")
        else:
            notes.append(f"Activated {', '.join(n for n in todo if self.se.images[n].running)}"
                         + (f"; loaded {', '.join(loaded)}" if loaded else ""))
        if failed:
            return False, "; ".join(notes + ["Failed: " + "; ".join(failed)])
        return True, "; ".join(notes)
