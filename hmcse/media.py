"""The Support Element's media library: the tape, DASD and card image files
its images use, kept in one folder on the SE (<data>/media).

Files are uploaded from the browser, created here with the Hercules
utilities (dasdinit, hetinit), downloaded, and deleted.  Images name them in
their activation profiles' I/O configuration, and the Mount Media task
mounts them on a running image's devices with Hercules' devinit command.
"""

import asyncio
import os
import re
import shutil
import time

from aiohttp import web

from .common import permits
from .hercules import HERCULES_BIN

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
OPTION_RE = re.compile(r"^[A-Za-z0-9=._:+-]{1,40}$")

KINDS = {
    "dasd": (".cckd", ".cckd64", ".ckd", ".ckd64", ".cfba", ".cfba64", ".fba", ".fba64", ".dasd",
             ".3390", ".3380", ".3350", ".3330", ".9345", ".dsk"),
    "tape": (".aws", ".het", ".fkt", ".tdf", ".tap", ".tape"),
    "card": (".txt", ".ebc", ".jcl", ".deck", ".crd", ".card", ".rdr"),
    "print": (".prt", ".lst", ".lis", ".print"),
}

# Device types and the media they use.
TAPE_TYPES = {"3410", "3411", "3420", "3422", "3430", "3480", "3490", "3590", "8809", "9347", "9348"}
DASD_TYPES = {"2305", "2311", "2314", "3330", "3340", "3350", "3375", "3380", "3390", "9345",
              "0671", "3310", "3370", "9313", "9332", "9335", "9336"}
CARD_TYPES = {"1442", "2501", "3505", "3525"}
PRINT_TYPES = {"1403", "3203", "3211"}

DASD_MODELS = {"3390": ["1", "2", "3", "9", "27"], "3380": ["J", "E", "K"]}

DEVLIST_LINE = re.compile(r"HHC02279I \d+:([0-9A-F]{4}) (\S+) (.*)$")


def kind_of(name: str) -> str:
    low = name.lower()
    for kind, exts in KINDS.items():
        if low.endswith(exts):
            return kind
    return "other"


def device_class(devtype: str) -> str:
    t = devtype.split("-")[0].upper()
    if t in TAPE_TYPES:
        return "tape"
    if t in DASD_TYPES:
        return "dasd"
    if t in CARD_TYPES:
        return "card"
    if t in PRINT_TYPES:
        return "print"
    return "other"


def utility(name: str) -> str:
    """A Hercules utility (dasdinit, hetinit) next to the Hercules program."""
    path = os.path.join(os.path.dirname(HERCULES_BIN), name)
    if os.access(path, os.X_OK):
        return path
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"The Hercules utility {name} is not installed on this Support Element")
    return found


IO_COUNT = re.compile(r"IO\[(\d+)\]")


def parse_devlist(lines) -> list:
    """Hercules devlist output -> [{devnum, type, file, info, io}]."""
    out = []
    for line in lines:
        m = DEVLIST_LINE.search(line)
        if not m:
            continue
        devnum, devtype, rest = m.groups()
        first = rest.split()[0].rstrip(",") if rest.split() else ""
        looks_like_file = first.startswith("/") or first == "*"
        out.append({"devnum": devnum, "type": devtype,
                    "file": "" if first == "*" or not looks_like_file else first,
                    "info": rest.strip(),
                    "io": int(IO_COUNT.search(rest).group(1)) if IO_COUNT.search(rest) else None})
    return out


def profile_devices(devices) -> list:
    """An activation profile's device statements -> [{devnum, type, file, options}]."""
    out = []
    for line in devices:
        parts = line.split()
        if len(parts) < 2 or line.lstrip().startswith("#"):
            continue
        devnums, devtype, args = parts[0], parts[1], parts[2:]
        first = args[0] if args else ""
        for devnum in expand_devnums(devnums):
            out.append({"devnum": devnum, "type": devtype, "args": args,
                        "file": first if first.startswith("/") else "",
                        "options": " ".join(args[1:] if first.startswith("/") or first == "*" else args)})
    return out


def expand_devnums(spec: str) -> list:
    """'0580' or '0580-0583' or '0580.4' (Hercules ranges); others as given."""
    try:
        if "-" in spec:
            a, b = spec.split("-", 1)
            return [f"{n:04X}" for n in range(int(a.split(":")[-1], 16), int(b, 16) + 1)][:256]
        if "." in spec:
            a, n = spec.split(".", 1)
            start = int(a.split(":")[-1], 16)
            return [f"{start + i:04X}" for i in range(int(n))][:256]
        return [f"{int(spec.split(':')[-1], 16):04X}"]
    except ValueError:
        return [spec.upper()]


class MediaLibrary:
    def __init__(self, se):
        self.se = se
        self.dir = os.path.join(se.data_dir, "media")
        os.makedirs(self.dir, exist_ok=True)

    # ------------------------------------------------------------ helpers

    def path(self, name: str) -> str:
        if not NAME_RE.match(name or "") or ".." in name:
            raise web.HTTPBadRequest(text='{"error":"A file name is 1-100 letters, digits, dots, dashes or underscores"}',
                                     content_type="application/json")
        return os.path.join(self.dir, name)

    def in_use(self) -> dict:
        """path -> ["IMAGE 0580", ...] for files on the devices of active images."""
        use = {}
        for name, img in self.se.images.items():
            if not img.running:
                continue
            for devnum, path in self.se.device_files(name).items():
                if path:
                    use.setdefault(path, []).append(f"{name} {devnum}")
        return use

    def entry(self, name: str, use: dict) -> dict:
        p = os.path.join(self.dir, name)
        st = os.stat(p)
        return {"name": name, "path": p, "kind": kind_of(name), "size": st.st_size,
                "modified": st.st_mtime, "in_use": use.get(p, [])}

    def check_cpc(self, request):
        if request.match_info["cpc"] != self.se.cpc.get("name"):
            raise web.HTTPNotFound(text='{"error":"No such CPC on this Support Element"}',
                                   content_type="application/json")

    # ------------------------------------------------------------- routes

    def add_routes(self, app):
        r = app.router
        r.add_get("/api/cpcs/{cpc}/media", self.list)
        r.add_post("/api/cpcs/{cpc}/media", self.create)
        r.add_put("/api/cpcs/{cpc}/media/{name}", self.upload)
        r.add_get("/api/cpcs/{cpc}/media/{name}", self.download)
        r.add_delete("/api/cpcs/{cpc}/media/{name}", self.delete)

    async def list(self, request):
        user, roles = self.se.console.require(request)
        if not (permits(roles, "media_library") or permits(roles, "mount_media")):
            raise web.HTTPForbidden(text='{"error":"Your user ID is not authorized for the media library"}',
                                    content_type="application/json")
        self.check_cpc(request)
        use = self.in_use()
        files = sorted(n for n in os.listdir(self.dir) if NAME_RE.match(n) and os.path.isfile(os.path.join(self.dir, n)))
        st = shutil.disk_usage(self.dir)
        return web.json_response({"dir": self.dir, "free": st.free, "files": [self.entry(n, use) for n in files],
                                  "dasd_models": DASD_MODELS})

    async def upload(self, request):
        """The request body is the file, sent as it is (not a form)."""
        user, _ = self.se.console.require(request, "media_library")
        self.check_cpc(request)
        name = request.match_info["name"]
        path = self.path(name)
        if os.path.exists(path):
            if request.query.get("replace") != "1":
                return web.json_response({"error": f"{name} is already in the media library"}, status=409)
            if path in self.in_use():
                return web.json_response({"error": f"{name} is in use by an active image"}, status=409)
        tmp = path + ".part"
        size = 0
        try:
            with open(tmp, "wb") as f:
                async for chunk in request.content.iter_chunked(1 << 20):
                    f.write(chunk)
                    size += len(chunk)
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        self.se.console.log_event(user, f"Uploaded {name} ({size} bytes) to the media library")
        return web.json_response({"ok": True, "name": name, "size": size})

    async def download(self, request):
        self.se.console.require(request, "media_library")
        self.check_cpc(request)
        path = self.path(request.match_info["name"])
        if not os.path.isfile(path):
            raise web.HTTPNotFound(text='{"error":"No such file"}', content_type="application/json")
        return web.FileResponse(path, headers={
            "Content-Type": "application/octet-stream",
            "Content-Disposition": f'attachment; filename="{os.path.basename(path)}"'})

    async def delete(self, request):
        user, _ = self.se.console.require(request, "media_library")
        self.check_cpc(request)
        name = request.match_info["name"]
        path = self.path(name)
        if not os.path.isfile(path):
            raise web.HTTPNotFound(text='{"error":"No such file"}', content_type="application/json")
        use = self.in_use().get(path)
        if use:
            return web.json_response({"error": f"{name} is in use by {', '.join(use)}. Unload it or deactivate the image first."}, status=409)
        os.remove(path)
        self.se.console.log_event(user, f"Deleted {name} from the media library")
        return web.json_response({"ok": True})

    async def create(self, request):
        """New DASD volume (dasdinit) or tape (hetinit, or an empty file)."""
        user, _ = self.se.console.require(request, "media_library")
        self.check_cpc(request)
        body = await request.json()
        name = str(body.get("name", "")).strip()
        path = self.path(name)
        if os.path.exists(path):
            return web.json_response({"error": f"{name} is already in the media library"}, status=409)
        volser = str(body.get("volser", "")).strip().upper()
        if volser and not re.match(r"^[A-Z0-9#@$]{1,6}$", volser):
            return web.json_response({"error": "A volume serial is 1-6 letters or digits"}, status=400)
        what = body.get("type")
        if what == "dasd":
            devtype = str(body.get("devtype", "3390"))
            model = str(body.get("model", "3")).upper()
            if model not in DASD_MODELS.get(devtype, []):
                return web.json_response({"error": f"Choose a {devtype} model: {', '.join(DASD_MODELS.get(devtype, []))}"}, status=400)
            args = ["-z" if body.get("compressed", True) else "-lfs"]
            if body.get("linux") and devtype == "3390":
                args.append("-linux")
            cmd = [utility("dasdinit"), *args, path, f"{devtype}-{model}", volser or "VOL001"]
            label = f"{devtype}-{model} volume {volser or 'VOL001'}"
        elif what == "tape":
            if body.get("labels", True):
                args = [] if name.lower().endswith(".het") else ["-d"]
                cmd = [utility("hetinit"), *args, path, volser or "SCRTCH"]
                label = f"labelled tape {volser or 'SCRTCH'}"
            else:
                open(path, "wb").close()
                self.se.console.log_event(user, f"Created empty tape {name} in the media library")
                return web.json_response({"ok": True})
        else:
            return web.json_response({"error": "Create a dasd or tape file"}, status=400)
        started = time.monotonic()
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT, cwd=self.dir)
        out, _ = await proc.communicate()
        if proc.returncode != 0 or not os.path.exists(path):
            if os.path.exists(path):
                os.remove(path)
            msgs = [l for l in out.decode(errors="replace").splitlines() if re.search(r"HHC\d{5}[EW]", l)]
            return web.json_response({"error": "Could not create the file: " + (" ".join(msgs[-2:]) or f"exit code {proc.returncode}")}, status=400)
        self.se.console.log_event(user, f"Created {label} {name} in the media library ({time.monotonic() - started:.1f}s)")
        return web.json_response({"ok": True})
