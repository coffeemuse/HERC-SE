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
import tarfile
import time
import zipfile

from aiohttp import web

from .common import permits
from .hercules import HERCULES_BIN

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
OPTION_RE = re.compile(r"^[A-Za-z0-9=._:+-]{1,40}$")

DASD_TYPES = {"2305", "2311", "2314", "3330", "3340", "3350", "3375", "3380", "3390", "9345",
              "0671", "3310", "3370", "9313", "9332", "9335", "9336"}

KINDS = {
    # Hercules' image formats, and a file named for its device type (mvsres.3350, sortw1.2314)
    "dasd": (".cckd", ".cckd64", ".ckd", ".ckd64", ".cfba", ".cfba64", ".fba", ".fba64", ".dasd", ".dsk",
             *("." + t for t in sorted(DASD_TYPES))),
    "tape": (".aws", ".het", ".fkt", ".tdf", ".tap", ".tape"),
    "card": (".txt", ".ebc", ".jcl", ".deck", ".crd", ".card", ".rdr"),
    "print": (".prt", ".lst", ".lis", ".print"),
    # Software for Load from Removable Media or Server: the contents of a
    # CD/DVD (an ISO image) or an archive, with one or more .ins files.
    "software": (".iso", ".tar", ".tgz", ".tar.gz", ".tar.xz", ".zip"),
}

# Device types and the media they use.
TAPE_TYPES = {"3410", "3411", "3420", "3422", "3430", "3480", "3490", "3590", "8809", "9347", "9348"}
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


def profile_devices(devices, osc3215=()) -> list:
    """An activation profile's device statements -> [{devnum, type, file, options}].
    osc3215: the profile's OSA-ICC 3215 channels (CHPARM=40); their 3215s are
    marked "osc3215"."""
    osc3215 = {str(c).upper().zfill(2) for c in osc3215 or ()}
    out = []
    for line in devices:
        parts = line.split()
        if len(parts) < 2 or line.lstrip().startswith("#"):
            continue
        devnums, devtype, args = parts[0], parts[1], parts[2:]
        first = args[0] if args else ""
        # QETH (OSA) and some network devices name their own channel path;
        # otherwise Hercules uses the device number's high byte.
        low = [a.lower() for a in args]
        chpid = args[low.index("chpid") + 1].upper().zfill(2)[-2:] if "chpid" in low and low.index("chpid") + 1 < len(args) else ""
        for devnum in expand_devnums(devnums):
            c = chpid or devnum[:2]
            out.append({"devnum": devnum, "type": devtype, "args": args, "chpid": c,
                        "osc3215": c in osc3215 and devtype.upper() == "3215",
                        "file": first if first.startswith("/") else "",
                        "options": " ".join(args[1:] if first.startswith("/") or first == "*" else args)})
    return out


# Channel path types, as the SE shows them: OSA-Express (QETH) is OSD, an
# LCS adapter OSE, a group of 3270 displays and 3287 printers OSC (OSA-ICC),
# and so is a channel of 3215 consoles named in the profile as an OSA-ICC 3215
# channel (CHPARM=40, SA23-2247; "3215/40" here),
# channel-to-channel adapters CTC, anything else FICON.
def chpid_type(devtypes) -> str:
    t = {d.upper() for d in devtypes}
    if t and (t <= {"3270", "3287"} or t == {"3215/40"}):
        return "OSC"
    if t & {"QETH", "OSA", "OSD"}:
        return "OSD"
    if "LCS" in t:
        return "OSE"
    if t & {"CTCI", "CTCE", "CTCT", "3088", "PTP"}:
        return "CTC"
    return "FC"


def option(args, name: str) -> str:
    """The value after a keyword option in a device statement ("mtu 1500")."""
    low = [a.lower() for a in args]
    return args[low.index(name) + 1] if name in low and low.index(name) + 1 < len(args) else ""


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
        r.add_get("/api/cpcs/{cpc}/media/{name}/ins", self.ins_list)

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
        shutil.rmtree(os.path.join(self.se.data_dir, "software", name), ignore_errors=True)
        self.se.console.log_event(user, f"Deleted {name} from the media library")
        return web.json_response({"ok": True})

    # --------------------------------------------- Load from Removable Media

    async def software_dir(self, name: str) -> str:
        """Unpack a software file (ISO image or archive) of the library into
        its own directory, once per version of the file, and return it.
        Symbolic links are removed: the directory can be given to the guest
        (sclproot), which must not reach the SE's other files through it."""
        src = self.path(name)
        if not os.path.isfile(src) or kind_of(name) != "software":
            raise ValueError(f"{name} is not software in the media library (an .iso image or an archive)")
        dest = os.path.join(self.se.data_dir, "software", name)
        st = os.stat(src)
        key = f"{st.st_mtime_ns} {st.st_size}"
        stamp = os.path.join(dest, ".hmcse-source")
        try:
            with open(stamp) as f:
                if f.read() == key:
                    return dest
        except OSError:
            pass
        shutil.rmtree(dest, ignore_errors=True)
        os.makedirs(dest)
        bsdtar = shutil.which("bsdtar")
        if bsdtar:
            proc = await asyncio.create_subprocess_exec(
                bsdtar, "-x", "--no-same-owner", "--no-same-permissions", "-f", src, "-C", dest,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
            out, _ = await proc.communicate()
            if proc.returncode != 0:
                shutil.rmtree(dest, ignore_errors=True)
                raise ValueError(f"Could not read {name}: {out.decode(errors='replace').strip()[-200:]}")
        elif name.lower().endswith(".zip"):
            await asyncio.to_thread(self._unzip, src, dest)
        elif name.lower().endswith(".iso"):
            shutil.rmtree(dest, ignore_errors=True)
            raise ValueError("Reading an ISO image needs bsdtar (libarchive-tools) on the Support Element")
        else:
            def untar():
                with tarfile.open(src) as t:
                    t.extractall(dest, filter="data")
            await asyncio.to_thread(untar)
        for root, dirs, files in os.walk(dest):
            for n in dirs + files:
                p = os.path.join(root, n)
                if os.path.islink(p):
                    os.unlink(p)
                else:
                    os.chmod(p, 0o755 if os.path.isdir(p) else 0o644)
        with open(stamp, "w") as f:
            f.write(key)
        return dest

    @staticmethod
    def _unzip(src, dest):
        with zipfile.ZipFile(src) as z:
            for info in z.infolist():
                target = os.path.realpath(os.path.join(dest, info.filename))
                if not target.startswith(os.path.realpath(dest) + os.sep):
                    raise ValueError(f"{info.filename} would be written outside the media")
            z.extractall(dest)

    @staticmethod
    def ins_files(dest: str) -> list:
        """The .ins files of unpacked software, as paths relative to it."""
        out = []
        for root, dirs, files in os.walk(dest):
            dirs.sort()
            if root[len(dest):].count(os.sep) >= 4:
                dirs[:] = []
            for n in sorted(files):
                if n.lower().endswith(".ins"):
                    out.append(os.path.relpath(os.path.join(root, n), dest))
        return out

    async def ins_list(self, request):
        """The software (.ins files) on a software file, for the second
        window of Load from Removable Media or Server."""
        self.se.console.require(request, "load_media")
        self.check_cpc(request)
        name = request.match_info["name"]
        dest = await self.software_dir(name)
        files = self.ins_files(dest)
        if not files:
            return web.json_response({"error": f"{name} has no software to load (no .ins file)"}, status=400)
        return web.json_response({"name": name, "ins": files})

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


# ------------------------------------------------------------- OSA (OSE) OAT
# Hercules' LCS device is the OSA in non-QDIO (OSE) mode.  Its OSA Address
# Table comes from the file named by its --oat option, the table OSA/SF
# customizes on a real OSA.
OSA_TYPES = {"QETH", "OSA", "OSD", "LCS"}
LCS_OPTS = {"-n": "dev", "--dev": "dev", "-x": "if", "--if": "if", "-m": "mac", "--mac": "mac",
            "-o": "oat", "--oat": "oat", "-e": "mode", "--mode": "mode",
            "-s": "distrc", "--distrc": "distrc", "-t": "maxtrc", "--maxtrc": "maxtrc"}
LCS_MAX_PORTS = 4
MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$")
IP_RE = re.compile(r"^(25[0-5]|2[0-4]\d|1?\d?\d)(\.(25[0-5]|2[0-4]\d|1?\d?\d)){3}$")


def lcs_options(args) -> dict:
    """An LCS statement's options: {dev, if, mac, oat, mode, ip, debug}."""
    out, i = {"debug": False}, 0
    while i < len(args):
        a = args[i]
        if a in ("-d", "--debug"):
            out["debug"] = True
        elif a in LCS_OPTS and i + 1 < len(args):
            out[LCS_OPTS[a]] = args[i + 1]
            i += 1
        elif not a.startswith("-"):
            out["ip"] = a
        i += 1
    return out


def set_lcs_option(args, name: str, value: str) -> list:
    """args with every spelling of option `name` replaced by `value` (removed if empty)."""
    out, i = [], 0
    while i < len(args):
        if LCS_OPTS.get(args[i]) == name and i + 1 < len(args):
            i += 2
            continue
        out.append(args[i])
        i += 1
    if value:
        flag = {"mac": "-m", "oat": "-o"}.get(name, "--" + name)
        # options go before the guest IP address (a trailing positional operand)
        at = len(out) - 1 if out and not out[-1].startswith("-") and IP_RE.match(out[-1]) and \
            (len(out) < 2 or out[-2] not in LCS_OPTS) else len(out)
        out[at:at] = [flag, value]
    return out


def mac_error(mac: str) -> str:
    if not MAC_RE.match(mac):
        return f"{mac} is not a MAC address: six hexadecimal bytes, e.g. 02:00:00:00:00:01"
    first = int(mac[:2], 16)
    if first & 1:
        return f"{mac} is a multicast address; the first byte must be even"
    if not first & 2:
        return f"{mac} is not locally administered; the first byte must have bit 02 on, e.g. 02 or 0A"
    return ""


def parse_oat(text: str) -> dict:
    """An LCS OAT file -> {entries, hwadd, routes, errors}."""
    oat = {"entries": [], "hwadd": [], "routes": [], "errors": []}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("*"):
            continue
        w = line.split()
        kw = w[0].upper()
        try:
            if kw == "HWADD":
                oat["hwadd"].append({"port": int(w[1], 0), "mac": w[2].upper()})
            elif kw == "ROUTE":
                oat["routes"].append({"port": int(w[1], 0), "net": w[2], "mask": w[3]})
            else:
                e = {"devnum": f"{int(w[0], 16):04X}", "mode": w[1].upper(), "port": int(w[2], 0),
                     "type": "", "ip": ""}
                if e["mode"] == "IP":
                    e["type"] = w[3].upper() if len(w) > 3 else "NO"
                    e["ip"] = w[4] if len(w) > 4 else ""
                oat["entries"].append(e)
        except (IndexError, ValueError):
            oat["errors"].append(f"Line {n} not understood: {raw.strip()}")
    return oat
