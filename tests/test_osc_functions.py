"""OSA-ICC sessions: a TN3270E client's FUNCTIONS negotiation ends before the
first data record (RFC 2355), so the card's logo (or the host's first
screen) is not sent while the client is still negotiating.  x3270, c3270
and s3270 drop a record that comes before it ("EOR received when not in 3270
mode, ignored"), and the logo carried the keyboard restore: their keyboard
stayed locked.  Gap 4 of docs/S370-SUPPORT.md (on the s370-support branch).

Run from the repository root:  python3 -m unittest discover -s tests
"""

import asyncio
import types
import unittest

from hmcse import osc

IAC, DONT, DO, WONT, WILL, SB, SE, EOR = 255, 254, 253, 252, 251, 250, 240, 239
BINARY, TTYPE, OPT_EOR, TN3270E = 0, 24, 25, 40
E_CONNECT, E_DEVICE_TYPE, E_FUNCTIONS, E_IS, E_REQUEST, E_SEND = 1, 2, 3, 4, 7, 8

HOST_SCREEN = bytes([0xF5, 0xC3]) + b"HOST SCREEN"
FUNCTIONS_IS = bytes([IAC, SB, TN3270E, E_FUNCTIONS, E_IS])
END_OF_RECORD = bytes([IAC, EOR])


async def until(reader, marker, buf, timeout=5):
    while marker not in buf:
        chunk = await asyncio.wait_for(reader.read(4096), timeout)
        if not chunk:
            raise ConnectionResetError("closed")
        buf += chunk
    return bytes(buf)


class FakeHercules:
    """Hercules' console port: asks for the terminal type, then sends a
    screen as soon as the terminal is connected."""

    async def start(self):
        self.server = await asyncio.start_server(self.terminal, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def terminal(self, reader, writer):
        buf = bytearray()
        writer.write(bytes([IAC, DO, TTYPE]))
        await until(reader, bytes([IAC, WILL, TTYPE]), buf)
        writer.write(bytes([IAC, SB, TTYPE, 1, IAC, SE]))
        await until(reader, bytes([IAC, SE]), buf)
        writer.write(bytes([IAC, DO, OPT_EOR, IAC, WILL, OPT_EOR, IAC, DO, BINARY, IAC, WILL, BINARY]))
        writer.write(HOST_SCREEN + END_OF_RECORD)
        await writer.drain()
        while await reader.read(4096):
            pass
        writer.close()

    def close(self):
        self.server.close()


class FakeImage:
    def __init__(self, cnslport):
        self.name = "MVSCE"
        self.running = True
        self.cnslport = cnslport
        self.offline_chpids = set()

    async def _hw(self, msgid, text):
        pass


class FakeOsc:
    def __init__(self, logo):
        self.se = types.SimpleNamespace(cpc={"name": "CPC1", "type": "2818", "model": "M05", "serial": "03E5DE"},
                                        images={})
        self.logo = logo

    def users(self, card):
        return [card.img]

    def load(self, img, chpid):
        return {"logo": {} if self.logo else {"1": False}}


class Client:
    def __init__(self, port):
        self.port = port
        self.buf = bytearray()

    async def tn3270e(self, lu, functions_after=None):
        """Negotiates TN3270E for the LU; sends FUNCTIONS REQUEST after a
        pause, or never (None)."""
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        await until(self.reader, bytes([IAC, DO, TN3270E]), self.buf)
        self.writer.write(bytes([IAC, WILL, TN3270E]))
        await until(self.reader, bytes([IAC, SB, TN3270E, E_SEND, E_DEVICE_TYPE, IAC, SE]), self.buf)
        self.buf.clear()
        self.writer.write(bytes([IAC, SB, TN3270E, E_DEVICE_TYPE, E_REQUEST]) + b"IBM-3278-2-E"
                          + bytes([E_CONNECT]) + lu.encode() + bytes([IAC, SE]))
        await until(self.reader, bytes([IAC, SB, TN3270E, E_DEVICE_TYPE, E_IS]), self.buf)
        if functions_after is not None:
            await asyncio.sleep(functions_after)
            self.writer.write(bytes([IAC, SB, TN3270E, E_FUNCTIONS, E_REQUEST, 0, 2, 4, IAC, SE]))

    async def tn3270(self, ttype):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        await until(self.reader, bytes([IAC, DO, TN3270E]), self.buf)
        self.writer.write(bytes([IAC, WONT, TN3270E]))
        await until(self.reader, bytes([IAC, DO, TTYPE]), self.buf)
        self.writer.write(bytes([IAC, WILL, TTYPE]))
        await until(self.reader, bytes([IAC, SB, TTYPE, 1, IAC, SE]), self.buf)
        self.buf.clear()
        self.writer.write(bytes([IAC, SB, TTYPE, 0]) + ttype.encode() + bytes([IAC, SE]))

    async def first_record(self):
        """Everything received up to and including the end of the first data record."""
        return await until(self.reader, END_OF_RECORD, self.buf)

    def close(self):
        self.writer.close()


class FunctionsBeforeDataTest(unittest.IsolatedAsyncioTestCase):
    async def start_card(self, logo=True):
        self.herc = FakeHercules()
        self.img = FakeImage(await self.herc.start())
        cfg = {"server": {"ports": {"0": {"name": "OSC1", "host_ip": "127.0.0.1", "port": 0}}},
               "sessions": []}
        self.card = osc.OscCard(FakeOsc(logo), self.img, "04", cfg, {})
        s = {"index": 1, "css": 0, "iid": 2, "device": "0400", "lu": "LU1", "type": 2, "client_ip": "", "dhd": None}
        self.card.sessions = {1: osc.Session(s)}
        self.server = await asyncio.start_server(lambda r, w: self.card.client(r, w, "0"), "127.0.0.1", 0)
        self.addAsyncCleanup(self.stop_card)
        return Client(self.server.sockets[0].getsockname()[1])

    async def stop_card(self):
        for c in getattr(self, "clients", []):
            c.close()
        self.server.close()
        await self.card.stop()
        self.herc.close()

    async def client(self, logo=True):
        c = await self.start_card(logo)
        self.clients = [c]
        return c

    async def test_functions_are_answered_before_the_logo(self):
        c = await self.client()
        await c.tn3270e("LU1", functions_after=0.3)
        got = await c.first_record()
        self.assertIn(FUNCTIONS_IS, got)
        self.assertLess(got.index(FUNCTIONS_IS), got.index(END_OF_RECORD))
        self.assertIn("CPC1".encode("cp037"), got)          # the first record is the logo

    async def test_functions_are_answered_before_the_first_host_screen_without_logo(self):
        c = await self.client(logo=False)
        await c.tn3270e("LU1", functions_after=0.3)
        got = await c.first_record()
        self.assertIn(FUNCTIONS_IS, got)
        self.assertLess(got.index(FUNCTIONS_IS), got.index(END_OF_RECORD))
        self.assertIn(HOST_SCREEN, got)

    async def test_a_client_that_never_sends_functions_still_gets_the_logo(self):
        wait, osc.FUNCTIONS_WAIT = getattr(osc, "FUNCTIONS_WAIT", None), 0.2
        self.addCleanup(setattr, osc, "FUNCTIONS_WAIT", wait)
        c = await self.client()
        await c.tn3270e("LU1", functions_after=None)
        got = await c.first_record()
        self.assertNotIn(FUNCTIONS_IS, got)
        self.assertIn("CPC1".encode("cp037"), got)

    async def test_plain_tn3270_client_gets_the_logo(self):
        c = await self.client()
        await c.tn3270("IBM-3278-2@LU1")
        got = await c.first_record()
        self.assertIn("CPC1".encode("cp037"), got)


if __name__ == "__main__":
    unittest.main()
