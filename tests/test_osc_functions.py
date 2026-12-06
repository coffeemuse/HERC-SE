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
        self.ttypes = []          # the terminal types the card connected with
        self.server = await asyncio.start_server(self.terminal, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def terminal(self, reader, writer):
        buf = bytearray()
        writer.write(bytes([IAC, DO, TTYPE]))
        await until(reader, bytes([IAC, WILL, TTYPE]), buf)
        writer.write(bytes([IAC, SB, TTYPE, 1, IAC, SE]))
        await until(reader, bytes([IAC, SE]), buf)
        self.ttypes.append(bytes(buf[buf.index(bytes([IAC, SB, TTYPE, 0])) + 4:buf.index(bytes([IAC, SE]))]))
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

    async def tn3270e(self, lu, functions_after=None, ttype=b"IBM-3278-2-E", rejected=False):
        """Negotiates TN3270E for the LU; sends FUNCTIONS REQUEST after a
        pause, or never (None).  rejected: the card's answer is not DEVICE-TYPE IS."""
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        await until(self.reader, bytes([IAC, DO, TN3270E]), self.buf)
        self.writer.write(bytes([IAC, WILL, TN3270E]))
        await until(self.reader, bytes([IAC, SB, TN3270E, E_SEND, E_DEVICE_TYPE, IAC, SE]), self.buf)
        self.buf.clear()
        self.writer.write(bytes([IAC, SB, TN3270E, E_DEVICE_TYPE, E_REQUEST]) + ttype
                          + bytes([E_CONNECT]) + lu.encode() + bytes([IAC, SE]))
        if rejected:
            await until(self.reader, bytes([IAC, SE]), self.buf)
            return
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
        self.writer.write(bytes([IAC, SB, TTYPE, 0]) + (ttype if isinstance(ttype, bytes) else ttype.encode())
                          + bytes([IAC, SE]))

    async def first_record(self):
        """Everything received up to and including the end of the first data record."""
        return await until(self.reader, END_OF_RECORD, self.buf)

    def close(self):
        self.writer.close()


class CardTest(unittest.IsolatedAsyncioTestCase):
    """One card with one session (LU1, device 0400) and a client for it."""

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


class FunctionsBeforeDataTest(CardTest):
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


class TerminalTypeTest(CardTest):
    """The client's terminal type goes on to Hercules in front of the
    session's device number ("IBM-3278-2-E@0400").  Hercules takes the device
    from what follows the first "@" and reads the type as a C string, so a
    type with an "@" and a NUL in it named another device of the image.  The
    card refuses a type that is not a plain IBM-... name."""

    REJECT_INV_DEVICE_TYPE = bytes([IAC, SB, TN3270E, E_DEVICE_TYPE, 6, 5, 4, IAC, SE])   # REJECT REASON INV-DEVICE-TYPE

    async def refused(self, c):
        """The card closes the connection, and never connected to Hercules."""
        with self.assertRaises(ConnectionError):
            await until(c.reader, END_OF_RECORD, c.buf)
        self.assertEqual(self.herc.ttypes, [])

    async def test_tn3270e_type_naming_another_device_is_rejected(self):
        c = await self.client()
        await c.tn3270e("LU1", ttype=b"IBM-3278-2@0403\x00", rejected=True)
        self.assertIn(self.REJECT_INV_DEVICE_TYPE, c.buf)
        await self.refused(c)

    async def test_tn3270e_type_with_a_device_suffix_is_rejected(self):
        c = await self.client()
        await c.tn3270e("LU1", ttype=b"IBM-3278-2@0403", rejected=True)
        await self.refused(c)

    async def test_tn3270_type_cut_short_by_a_nul_is_refused(self):
        c = await self.client()
        await c.tn3270(b"IBM-3278-2\x00x@LU1")
        await self.refused(c)

    async def test_usual_types_reach_hercules_with_the_session_device(self):
        c = await self.client(logo=False)
        types = [b"IBM-3278-2-E", b"IBM-3279-5-E", b"IBM-DYNAMIC", b"ibm-3278-4"]
        for ttype in types:
            c.buf.clear()
            await c.tn3270e("LU1", functions_after=0, ttype=ttype)
            self.assertIn(HOST_SCREEN, await c.first_record())
            c.close()
            for _ in range(100):                    # the session is free again
                if self.card.sessions[1].state == "Available":
                    break
                await asyncio.sleep(0.01)
        self.assertEqual(self.herc.ttypes, [t + b"@0400" for t in types])


if __name__ == "__main__":
    unittest.main()
