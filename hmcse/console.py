"""Telnet connection from the SE to an image's Hercules console port, used by
the HMC's Integrated 3270 Console and Integrated ASCII Console tasks.

Hercules serves 3270 (and SYSG), 3215 and 1052 devices on its console port (CNSLPORT).
A client picks a device with the terminal type it sends: "IBM-3278-2@0009"
asks for the 3270 at device 0009; "ANSI@001F" asks for a line-mode
(3215/1052) console at 001F.

For 3270 the data is split into records ending with IAC EOR; each record is
one 3270 data stream message.  For ASCII the bytes pass through as they are.
"""

import asyncio
import re

IAC, DONT, DO, WONT, WILL, SB, SE, EOR = 255, 254, 253, 252, 251, 250, 240, 239
OPT_BINARY, OPT_TTYPE, OPT_EOR = 0, 24, 25
TTYPE_IS, TTYPE_SEND = 0, 1

# Device types that Hercules serves on its console port.
TYPES_3270 = {"3270", "3287", "SYSG"}
TYPES_LINE = {"3215", "1052"}


def console_devices(device_lines: list[str]) -> dict:
    """The integrated consoles' devices in Hercules device statements.

    As on the HMC, the Integrated 3270 Console is the SCLP 3270 interface
    (Hercules' SYSG device) and the Integrated ASCII Console the SCLP ASCII
    (VT220) interface, here a SYSC device.  Hercules does not provide SYSC, so
    until it does the ASCII console uses a line-mode 3215 or 1052 device as a
    substitute.  3215-C and 1052-C are left out: they are attached to the
    Hercules panel, not to the console port.

    Returns {"3270": [SYSG devnums], "ascii": [SYSC devnums],
    "substitute": [3215/1052 devnums]}."""
    found = {"3270": [], "ascii": [], "substitute": []}
    for line in device_lines:
        parts = line.split()
        if len(parts) < 2 or parts[0].startswith("#"):
            continue
        devnum = re.split(r"[-,.]", parts[0].split(":")[-1])[0].upper()
        if not re.match(r"^[0-9A-F]{1,4}$", devnum):
            continue
        devnum = devnum.zfill(4)
        dtype = parts[1].upper()
        if dtype == "SYSG":
            found["3270"].append(devnum)
        elif dtype == "SYSC":
            found["ascii"].append(devnum)
        elif dtype in TYPES_LINE:
            found["substitute"].append(devnum)
    return found


class TelnetConsole:
    def __init__(self, port: int, kind: str, devnum: str, host: str = "127.0.0.1"):
        """devnum "" connects as a plain 3278 to any TN3270 server (the HMC's
        3270 emulator sessions); otherwise it picks a Hercules device."""
        self.host = host
        self.port = port
        self.kind = kind          # "3270" or "ascii"
        self.devnum = devnum
        self.reader = None
        self.writer = None
        self._sb = None           # bytes of a subnegotiation being read
        self._record = bytearray()

    @property
    def ttype(self) -> bytes:
        base = "IBM-3278-2" if self.kind == "3270" else "ANSI"
        return f"{base}@{self.devnum}".encode() if self.devnum else base.encode()

    async def connect(self):
        self.reader, self.writer = await asyncio.wait_for(
            asyncio.open_connection(self.host, self.port), timeout=10)

    def close(self):
        if self.writer:
            self.writer.close()

    def _reply(self, cmd: int, opt: int):
        """Answer one option request.  For 3270 we agree to BINARY, EOR and
        TTYPE; for line mode only TTYPE.  Everything else (TN3270E too) is
        refused."""
        wanted = {OPT_TTYPE} | ({OPT_BINARY, OPT_EOR} if self.kind == "3270" else set())
        if cmd == DO:
            self.writer.write(bytes([IAC, WILL if opt in wanted else WONT, opt]))
        elif cmd == WILL:
            self.writer.write(bytes([IAC, DO if opt in wanted and opt != OPT_TTYPE else DONT, opt]))

    async def read(self):
        """Yield ("data", bytes) items: 3270 records, or ASCII text."""
        state = 0
        cmd = 0
        while True:
            chunk = await self.reader.read(4096)
            if not chunk:
                return
            out = bytearray()
            for b in chunk:
                if state == 0:
                    if b == IAC:
                        state = 1
                    elif self._sb is not None:
                        self._sb.append(b)
                    else:
                        out.append(b)
                elif state == 1:  # after IAC
                    state = 0
                    if b == IAC:
                        (self._sb if self._sb is not None else out).append(IAC)
                    elif b in (DO, DONT, WILL, WONT):
                        cmd, state = b, 2
                    elif b == SB:
                        self._sb = bytearray()
                    elif b == SE and self._sb is not None:
                        sb, self._sb = bytes(self._sb), None
                        if sb[:2] == bytes([OPT_TTYPE, TTYPE_SEND]):
                            self.writer.write(bytes([IAC, SB, OPT_TTYPE, TTYPE_IS]) + self.ttype + bytes([IAC, SE]))
                    elif b == EOR and self.kind == "3270":
                        self._record += out
                        out = bytearray()
                        if self._record:
                            yield bytes(self._record)
                        self._record = bytearray()
                elif state == 2:  # option byte
                    state = 0
                    self._reply(cmd, b)
            await self.writer.drain()
            if out:
                if self.kind == "3270":
                    self._record += out
                else:
                    yield bytes(out)

    async def send(self, data: bytes):
        """Send one 3270 record (an AID and its data) or ASCII input."""
        data = data.replace(bytes([IAC]), bytes([IAC, IAC]))
        if self.kind == "3270":
            data += bytes([IAC, EOR])
        self.writer.write(data)
        await self.writer.drain()
