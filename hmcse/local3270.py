"""Local 3270 devices: 3270 displays and 3287 printers on any channel path,
served by the Support Element to TN3270 clients.

On a System/370 the operator's consoles and local terminals hung off a local
(non-SNA) 3274 control unit, usually on channel 0 beside the card readers and
printers; the console's device number is fixed in the operating system's
sysgen.  HERC-SE otherwise lets clients reach a 3270 only through an OSA-ICC
(OSC) channel, whose devices must all be 3270s and 3287s, so such a console
could not be reached.

The image profile names the devices (I/O page, *Local 3270 devices*) and the
port the SE listens on while the image is active (*Local 3270 port*).  A
client names its device with its LU name, which is the device number
(TN3270E CONNECT, or "IBM-3278-2@0010" as the terminal type, as with plain
Hercules); without one it gets the first free device that suits it.  The SE
connects it to that device on Hercules' console port (CNSLPORT, loopback
only) with the client's terminal type, and ends that connection when the
client leaves.  Devices on an OSC channel are left to the OSA-ICC.
"""

import asyncio
import ipaddress
import re
import time

from .media import expand_devnums
from .osc import (ClientLink, HerculesLeg, osc_mode, OPT_TN3270E, E_FUNCTIONS, E_IS, E_REQUEST,
                  R_DEVICE_IN_USE, R_INV_NAME)

TYPES = ("3270", "3287")
FUNCTIONS_WAIT = 2.0        # seconds a TN3270E client has to ask for its functions

_DEVSPEC = re.compile(r"^([0-9A-F]{1,4})(?:-([0-9A-F]{1,4}))?$")


def check_devices(value) -> list:
    """The profile's Local 3270 devices: device numbers or ranges, as text
    or a list -> 4-digit device numbers, in order, without repeats."""
    words = value if isinstance(value, list) else str(value or "").replace(",", " ").split()
    out = []
    for w in words:
        w = str(w).strip().upper()
        m = _DEVSPEC.match(w)
        if not m or (m.group(2) and int(m.group(2), 16) < int(m.group(1), 16)):
            raise ValueError(f"Local 3270 devices are device numbers or ranges (0010, 00C0-00C3), not {w}")
        for d in expand_devnums(w):
            if d not in out:
                out.append(d)
    return out


def check_listen(value) -> str:
    """The profile's Local 3270 port: "", "port" or "address:port"."""
    v = str(value or "").strip()
    if not v:
        return ""
    host, _, port = v.rpartition(":")
    if host:
        try:
            ipaddress.IPv4Address(host)
        except ValueError:
            raise ValueError(f"The local 3270 port's address {host} is not an IPv4 address")
    if not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError("The local 3270 port is a port number 1-65535, or address:port")
    return v


def listen_address(value: str) -> tuple:
    """A checked Local 3270 port -> (address, port); every address when the
    setting has none."""
    host, _, port = value.rpartition(":")
    return host or "0.0.0.0", int(port)


def lu_device(lu: str):
    """The device an LU name names (the LU name is the device number), or None."""
    lu = (lu or "").strip()
    return f"{int(lu, 16):04X}" if re.fullmatch(r"[0-9A-Fa-f]{1,4}", lu) else None


def eligible(wanted, devs) -> tuple:
    """The devices of the list that can be served: ({devnum: {type, chpid}},
    [why each other one cannot]).  devs: the image's devices (the SE's
    image_devices(): devnum, type, chpid)."""
    chans = {}
    for d in devs:
        chans.setdefault(d["chpid"], []).append(d)
    osc = {c for c, ds in chans.items() if osc_mode(ds)}
    by = {d["devnum"]: d for d in devs}
    served, problems = {}, []
    for w in wanted:
        d = by.get(w)
        if d is None:
            problems.append(f"{w} is not a device of the image")
        elif d["type"].upper() not in TYPES:
            problems.append(f"{w} is a {d['type']}, not a 3270 or 3287")
        elif d["chpid"] in osc:
            problems.append(f"{w} is on OSA-ICC channel path {d['chpid']}, whose sessions the OSA-ICC configuration defines")
        else:
            served[w] = {"type": d["type"].upper(), "chpid": d["chpid"]}
    return served, problems


class LocalServer:
    """The TN3270 listener for one active image's local 3270 devices."""

    def __init__(self, img, listen: tuple, devices: dict):
        self.img = img
        self.listen = listen            # (address, port)
        self.devices = devices          # {devnum: {type, chpid}}
        self.sessions = {}              # devnum -> {ip, link, leg, pump, since}
        self.server = None

    @property
    def port(self) -> int:
        return self.server.sockets[0].getsockname()[1] if self.server else 0

    async def start(self) -> str:
        """Listen; "" or why the SE cannot."""
        host, port = self.listen
        try:
            self.server = await asyncio.start_server(self.client, host, port, reuse_address=True)
        except OSError as e:
            return f"cannot listen on {host}:{port}: {e.strerror or e}"
        return ""

    async def stop(self):
        if self.server:
            self.server.close()
            self.server = None
        for s in list(self.sessions.values()):
            self._end(s)
        self.sessions = {}

    @staticmethod
    def _end(s):
        if s.get("pump"):
            s["pump"].cancel()
        if s.get("leg"):
            s["leg"].close()
        s["link"].close()

    def choose(self, lu: str, ttype: str) -> tuple:
        """(devnum, None, "") for the device a client gets, or (None, TN3270E
        reject reason, why)."""
        if not self.img.running or not self.img.cnslport:
            return None, R_INV_NAME, "the image is not active"
        if lu:
            d = lu_device(lu)
            if d not in self.devices:
                return None, R_INV_NAME, "it is not a local 3270 device of the image"
            chpid = self.devices[d]["chpid"]
            if chpid in self.img.offline_chpids:
                return None, R_INV_NAME, f"channel path {chpid} is configured off"
            if d in self.sessions:
                return None, R_DEVICE_IN_USE, "the device is in use"
            return d, None, ""
        want = "3287" if ttype.upper().startswith("IBM-3287") else "3270"
        for d, info in self.devices.items():
            if info["type"] == want and info["chpid"] not in self.img.offline_chpids and d not in self.sessions:
                return d, None, ""
        return None, R_DEVICE_IN_USE, f"no local {want} device is free"

    async def client(self, reader, writer):
        ip = (writer.get_extra_info("peername") or ("0.0.0.0", 0))[0]
        link = ClientLink(reader, writer)
        devnum, s = None, None
        try:
            ttype, lu = await link.negotiate()
            lu = lu.strip()
            devnum, reason, why = self.choose(lu, ttype)
            if devnum is None:
                await self.img._hw("SE0086I", f"Local 3270: connection from {ip}" + (f" for {lu}" if lu else "")
                                   + f" refused: {why}")
                await link.reject(reason)
                return
            s = self.sessions[devnum] = {"ip": ip, "link": link, "leg": None, "pump": None, "since": time.time()}
            await link.accept(devnum)
            if link.tn3270e:
                await self._functions(link)
            leg_type = "IBM-3287-1" if self.devices[devnum]["type"] == "3287" else (ttype or "IBM-3278-2")
            s["leg"] = HerculesLeg(self.img.cnslport, devnum, leg_type)
            try:
                await s["leg"].connect()
            except (OSError, asyncio.TimeoutError) as e:
                s["leg"] = None
                await self.img._hw("SE0087W", f"Local 3270 {devnum}: Hercules' console port cannot be reached: {e}")
                return
            await self.img._hw("SE0086I", f"Local 3270 {devnum} connected from {ip}")
            s["pump"] = asyncio.create_task(self._from_host(s))
            async for rec in link.records():
                await s["leg"].send(rec)
        except (ConnectionError, asyncio.TimeoutError, asyncio.IncompleteReadError, OSError):
            pass
        finally:
            link.close()
            if s is not None and self.sessions.get(devnum) is s:
                del self.sessions[devnum]
                connected = s["pump"] is not None
                self._end(s)
                if connected:
                    await self.img._hw("SE0086I", f"Local 3270 {devnum}: client at {ip} disconnected")

    @staticmethod
    async def _functions(link):
        """Answer the client's TN3270E FUNCTIONS REQUEST (with no functions)
        before any host data, so that the client does not drop the first
        screen as arriving before the session began (RFC 2355)."""
        try:
            await link.expect(lambda e: e[0] == "sb" and e[1][:3] == bytes([OPT_TN3270E, E_FUNCTIONS, E_REQUEST]),
                              FUNCTIONS_WAIT)
        except asyncio.TimeoutError:
            return
        link.write(link.sb(OPT_TN3270E, E_FUNCTIONS, E_IS))
        await link.writer.drain()

    @staticmethod
    async def _from_host(s):
        try:
            async for rec in s["leg"].read():
                await s["link"].send(rec)
        except (ConnectionError, OSError, asyncio.IncompleteReadError):
            pass
        s["link"].close()         # Hercules ended the terminal's connection (the image ended)
