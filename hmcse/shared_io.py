"""Shared I/O: DASD shared by several logical partitions of the CPC.

On a real CPC the IOCDS can give a device to more than one partition (its
candidate list), and each partition's operating system serializes access
with RESERVE/RELEASE.  Here each partition is its own Hercules process, so
a shared device is served by a device controller: a Hercules process with no
CPs that owns the DASD image files and runs Hercules' Shared Device Server
(SHRDPORT).  Each partition in a device's candidate list gets a client
device statement (devnum type localhost:port:devnum), so its I/O, RESERVE
and RELEASE go through the controller, as a zPDT group's shared DASD do.

The devices are part of the reset profile (its Shared I/O page), like the
IOCDS a power-on reset loads: the controller is started by a power-on reset
with a profile that has shared devices, ends with the CPC's Deactivate, and
is restarted on demand when a partition is activated while it is down.

Hercules' server listens on every interface with no authentication; the
Hercules built by build-hercules.sh (and the container's) is patched to
listen on 127.0.0.1 only, and partitions reach it through its Unix socket.
After a start the SE checks where it listens and posts a hardware message
when a stock Hercules exposes the DASD to the network.
"""

import asyncio
import collections
import os
import re
import signal
import socket
import time

from aiohttp import web

from .hercules import HERCULES_BIN, build_config
from .media import DASD_TYPES, profile_devices

DEFAULT_PORT = 3990
MAX_DEVICES = 64
DEVNUM_RE = re.compile(r"^[0-9A-Fa-f]{1,4}$")
# options the client statement must repeat (the control unit type)
CLIENT_OPTS = re.compile(r"^cu=\S+$", re.I)


def parse(body, images: dict) -> dict | None:
    """The Shared I/O page of a reset profile, checked; None if it has no
    devices.  ValueError says what is wrong."""
    if body in (None, {}, []):
        return None
    if not isinstance(body, dict):
        raise ValueError("Shared I/O is a set of values")
    try:
        port = int(body.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        raise ValueError("The shared device server port is a number")
    if not 1024 <= port <= 65535:
        raise ValueError("The shared device server port is 1024-65535")
    devs = body.get("devices") or []
    if not isinstance(devs, list):
        raise ValueError("Shared devices must be a list")
    if len(devs) > MAX_DEVICES:
        raise ValueError(f"At most {MAX_DEVICES} shared devices")
    out, seen = [], set()
    for d in devs:
        if not isinstance(d, dict):
            raise ValueError("A shared device is a statement and its candidate list")
        stmt = " ".join(str(d.get("statement", "")).split())
        if re.search(r"[\x00-\x1f\x7f#]", stmt):
            raise ValueError(f"The statement {stmt!r} has characters that are not allowed")
        parts = stmt.split()
        if len(parts) < 3:
            raise ValueError(f"Shared device {stmt!r}: give a device number, a DASD type and the image file")
        devnum, devtype, path = parts[0], parts[1], parts[2]
        if not DEVNUM_RE.match(devnum):
            raise ValueError(f"Shared device {stmt!r}: one device number (1-4 hex digits) per statement")
        devnum = devnum.upper().zfill(4)
        if devtype.upper() not in DASD_TYPES:
            raise ValueError(f"Shared device {devnum}: only DASD can be shared (the type {devtype} is not a DASD)")
        if not path.startswith("/"):
            raise ValueError(f"Shared device {devnum}: give the image file's full path")
        if devnum in seen:
            raise ValueError(f"Shared device {devnum} is listed twice")
        seen.add(devnum)
        cands = d.get("partitions")
        if cands is not None:
            if not isinstance(cands, list):
                raise ValueError(f"Shared device {devnum}: the candidate list must be a list")
            cands = sorted({str(p).upper() for p in cands})
            for p in cands:
                if p not in images:
                    raise ValueError(f"Shared device {devnum}: there is no image profile {p}")
            if len(cands) < 1:
                raise ValueError(f"Shared device {devnum}: choose the partitions that may use it")
        for name in (cands if cands is not None else images):
            own = {x["devnum"] for x in profile_devices(images[name].get("devices", []))}
            if devnum in own:
                raise ValueError(f"Shared device {devnum}: the image profile {name} defines device {devnum} itself")
        out.append({"statement": " ".join([devnum, devtype.upper(), path] + parts[3:]), "partitions": cands})
    if not out:
        return None
    return {"port": port, "devices": out}


def listen_addresses(port: int) -> list[str]:
    """The addresses a TCP port listens on, from /proc/net."""
    from .netdiag import tcp
    return [r["local"].rsplit(":", 1)[0] for r in tcp()
            if r["state"] == "LISTEN" and r["local"].rsplit(":", 1)[1] == str(port)]


class SharedIO:
    """The CPC's device controller for shared DASD."""

    def __init__(self, se):
        self.se = se
        self.workdir = os.path.join(se.data_dir, "sharedio")
        self.proc = None
        self.config = None          # the Shared I/O page it was started with
        self.profile = ""           # the reset profile
        self.started_at = None
        self.exposed = []           # addresses other than loopback it listens on
        self.log = collections.deque(maxlen=300)
        self._stopping = False
        self._lock = asyncio.Lock()
        self._tasks = []

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def current(self) -> tuple[str, dict | None]:
        """The reset profile the CPC was last reset with, and the Shared I/O
        it had then: like an IOCDS, a changed Shared I/O page takes effect
        at the next power-on reset."""
        name = self.se.cpc.get("last_reset_profile") or ""
        return name, self.se.cpc.get("shared_io") if self.se.cpc.get("operating") else None

    def pending(self) -> bool:
        """The reset profile's Shared I/O page was changed since the reset."""
        name = self.se.cpc.get("last_reset_profile") or ""
        prof = self.se.reset.profiles().get(name) or {}
        if not self.se.cpc.get("operating"):
            return False
        slot = self.se.cpc.get("iocds_active")
        if slot:        # IOCP Mode: the IOCDS was rebuilt since the reset
            built = self.se.io_config.slots.get(slot, {}).get("built_at") or 0
            return built > (self.se.cpc.get("last_reset_at") or 0)
        return prof.get("shared_io") != self.se.cpc.get("shared_io")

    def for_image(self, image: str) -> list[dict]:
        """The shared devices an image is in the candidate list of."""
        _, cfg = self.current()
        if not cfg:
            return []
        return [d for d in cfg["devices"] if d["partitions"] is None or image in d["partitions"]]

    def client_lines(self, image: str) -> list[str]:
        _, cfg = self.current()
        out = []
        for d in self.for_image(image):
            parts = d["statement"].split()
            opts = [o for o in parts[3:] if CLIENT_OPTS.match(o)]
            out.append(" ".join([parts[0], parts[1], f"localhost:{cfg['port']}:{parts[0]}"] + opts))
        return out

    # ------------------------------------------------------------ lifecycle

    async def ensure(self, image: str | None = None):
        """Start the controller if the current reset profile has shared
        devices (for an image: devices in its candidate list) and it is not
        running with them.  RuntimeError if it cannot start."""
        name, cfg = self.current()
        if not cfg or (image and not self.for_image(image)):
            return
        async with self._lock:
            if self.running and self.config == cfg:
                return
            if self.running:
                users = [n for n, img in self.se.images.items() if img.running and n != image]
                if users:
                    raise RuntimeError(f"The device controller serves {', '.join(users)} with other devices")
                await self._stop()
            await self._start(name, cfg)

    async def _start(self, name: str, cfg: dict):
        port = cfg["port"]
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                raise RuntimeError(f"The shared device server port {port} is in use")
        for d in cfg["devices"]:
            path = d["statement"].split()[2]
            if not os.path.isfile(path):
                raise RuntimeError(f"Shared device {d['statement'].split()[0]}: there is no file {path}")
        from .se_server import free_port
        os.makedirs(self.workdir, exist_ok=True)
        cfg_path = os.path.join(self.workdir, "hercules.cnf")
        with open(cfg_path, "w") as f:
            f.write(build_config({
                "archmode": "z/Arch", "mainsize": 2, "numcpu": 0, "maxcpu": 0,
                "cpumodel": self.se.cpc.get("type", "3906"), "cpuserial": self.se.cpc.get("serial", "000001"),
                "lparname": "SHAREDIO", "lparnum": "FF", "cnslport": free_port(),
                "statements": [f"SHRDPORT  {port}"],
                "devices": [d["statement"] for d in cfg["devices"]],
            }))
        self.log.clear()
        self._stopping = False
        self.proc = await asyncio.create_subprocess_exec(
            HERCULES_BIN, "-f", cfg_path, "EXTERNALGUI", cwd=self.workdir,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            start_new_session=True)
        self.config, self.profile, self.started_at = cfg, name, time.time()
        self._tasks = [asyncio.create_task(self._read(self.proc.stdout, True)),
                       asyncio.create_task(self._read(self.proc.stderr, False))]
        asyncio.create_task(self._watch(self.proc))
        for _ in range(100):
            if not self.running:
                break
            addrs = listen_addresses(port)
            if addrs:
                break
            await asyncio.sleep(0.1)
        else:
            addrs = []
        if not self.running or not addrs:
            tail = [l for l in self.log if re.match(r"HHC\d+[ES]", l)][-3:]
            await self._stop()
            raise RuntimeError(f"The shared device server did not start on port {port}"
                               + (": " + " ".join(tail) if tail else ""))
        self.exposed = [a for a in addrs if a not in ("127.0.0.1", "::1")]
        await self.se.console.console_message(
            "SE0060I", f"Shared I/O: device controller started for reset profile {name}, "
                       f"{len(cfg['devices'])} shared device{'s' if len(cfg['devices']) != 1 else ''}, port {port}")
        if self.exposed:
            await self.se.console.console_message(
                "SE0063W", f"Shared I/O: the shared device server listens on {', '.join(self.exposed)} port {port}, "
                           "so any host that reaches this one can read and write the shared DASD without a password. "
                           "Build Hercules with build-hercules.sh, which patches it to listen on 127.0.0.1 only.")
        await self.se._emit({"type": "sharedio"})

    async def stop(self):
        async with self._lock:
            await self._stop()

    async def _stop(self):
        if not self.running:
            return
        self._stopping = True
        try:
            self.proc.stdin.write(b"quit\n")
            await self.proc.stdin.drain()
            await asyncio.wait_for(self.proc.wait(), 20)
        except (asyncio.TimeoutError, OSError, ConnectionError):
            self.proc.kill()
            await self.proc.wait()
        await asyncio.sleep(0.3)

    async def _read(self, stream, log: bool):
        while True:
            line = await stream.readline()
            if not line:
                return
            if log:
                text = line.decode(errors="replace").rstrip()
                if text:
                    self.log.append(text)

    async def _watch(self, proc):
        rc = await proc.wait()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        await asyncio.sleep(0.2)
        for t in self._tasks:
            t.cancel()
        if proc is not self.proc:
            return
        self.started_at = None
        users = [n for n, img in self.se.images.items() if img.running and self.for_image(n)]
        if self._stopping:
            await self.se.console.console_message("SE0061I", "Shared I/O: device controller ended")
        else:
            await self.se.console.console_message(
                "SE0062E", f"Shared I/O: the device controller ended unexpectedly (rc={rc})"
                           + (f"; the shared DASD of {', '.join(users)} are not available until it is restarted"
                              if users else ""))
        self.config = None
        await self.se._emit({"type": "sharedio"})

    # ---------------------------------------------------------------- API

    def status(self) -> dict:
        name, cfg = self.current()
        running_cfg = self.config if self.running else None
        devs = []
        for d in (running_cfg or cfg or {}).get("devices", []):
            parts = d["statement"].split()
            cands = d["partitions"] if d["partitions"] is not None else sorted(self.se.config.data.get("images", {}))
            devs.append({"devnum": parts[0], "type": parts[1], "file": parts[2], "options": " ".join(parts[3:]),
                         "partitions": d["partitions"],
                         "using": [n for n in cands if n in self.se.images and self.se.images[n].running]})
        return {"running": self.running, "profile": self.profile if self.running else name,
                "port": (running_cfg or cfg or {}).get("port"), "started": self.started_at if self.running else None,
                "pending": self.pending(),
                "exposed": self.exposed if self.running else [], "devices": devs,
                "log": list(self.log)[-100:]}

    def routes(self, r):
        async def get(request):
            self.se.console.require(request, "shared_io")
            if request.match_info["cpc"] != self.se.cpc.get("name"):
                return web.json_response({"error": "No such CPC on this Support Element"}, status=404)
            return web.json_response(self.status())

        async def action(request):
            user, _ = self.se.console.require(request, "shared_io")
            if request.match_info["cpc"] != self.se.cpc.get("name"):
                return web.json_response({"error": "No such CPC on this Support Element"}, status=404)
            what = request.match_info["action"]
            if what == "start":
                name, cfg = self.current()
                if not cfg:
                    return web.json_response({"error": "The CPC's reset profile has no shared devices, or the CPC is not operating"}, status=409)
                try:
                    await self.ensure()
                except RuntimeError as e:
                    return web.json_response({"error": str(e)}, status=409)
            elif what == "stop":
                users = [n for n, img in self.se.images.items() if img.running and self.for_image(n)]
                if users:
                    return web.json_response({"error": f"{', '.join(users)} use the shared devices. Deactivate them first."}, status=409)
                await self.stop()
            else:
                return web.json_response({"error": f"Unknown action {what}"}, status=404)
            self.se.console.log_event(user, f"Shared I/O device controller: {what}")
            return web.json_response(self.status())

        r.add_get("/api/cpcs/{cpc}/shared-io", get)
        r.add_post("/api/cpcs/{cpc}/shared-io/{action}", action)
