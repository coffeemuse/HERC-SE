"""Local 3270 devices: 3270s and 3287s on any channel path, served by the SE
to TN3270 clients (gap 3 of docs/S370-SUPPORT.md).

The sessions are tested against a stand-in for Hercules' console port that
negotiates as Hercules does (TTYPE, then EOR and BINARY) and sends a screen
as soon as a terminal connects.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import asyncio
import unittest

from hmcse import local3270

IAC, DONT, DO, WONT, WILL, SB, SE, EOR = 255, 254, 253, 252, 251, 250, 240, 239
BINARY, TTYPE, OPT_EOR, TN3270E = 0, 24, 25, 40
E_CONNECT, E_DEVICE_TYPE, E_FUNCTIONS, E_IS, E_REASON, E_REJECT, E_REQUEST = 1, 2, 3, 4, 5, 6, 7

HOST_SCREEN = bytes([0xF5, 0xC3]) + b"HERCULES SCREEN"


class SettingsTest(unittest.TestCase):
    def test_devices_and_ranges(self):
        self.assertEqual(local3270.check_devices("10 00C0-00C1"), ["0010", "00C0", "00C1"])

    def test_devices_as_a_list_without_repeats(self):
        self.assertEqual(local3270.check_devices(["0010", "010", "0011"]), ["0010", "0011"])

    def test_devices_must_be_device_numbers(self):
        with self.assertRaises(ValueError):
            local3270.check_devices("0010 XYZ")

    def test_no_devices(self):
        self.assertEqual(local3270.check_devices(""), [])

    def test_port(self):
        self.assertEqual(local3270.check_listen("3271"), "3271")
        self.assertEqual(local3270.check_listen(" 192.168.1.5:3271 "), "192.168.1.5:3271")
        self.assertEqual(local3270.check_listen(""), "")

    def test_bad_ports(self):
        for v in ("0", "65536", "port", "1.2.3:3271", "1.2.3.4:", "1.2.3.400:3271"):
            with self.assertRaises(ValueError, msg=v):
                local3270.check_listen(v)

    def test_listen_address(self):
        self.assertEqual(local3270.listen_address("3271"), ("0.0.0.0", 3271))
        self.assertEqual(local3270.listen_address("127.0.0.1:3271"), ("127.0.0.1", 3271))

    def test_lu_name_is_the_device_number(self):
        self.assertEqual(local3270.lu_device("0010"), "0010")
        self.assertEqual(local3270.lu_device("10"), "0010")
        self.assertIsNone(local3270.lu_device("TSO001"))
        self.assertIsNone(local3270.lu_device(""))


# image_devices() entries of MVS/CE's devices, trimmed
DEVS = [
    {"devnum": "0009", "type": "3215-C", "chpid": "00"},
    {"devnum": "000C", "type": "3505", "chpid": "00"},
    {"devnum": "000E", "type": "1403", "chpid": "00"},
    {"devnum": "0010", "type": "3270", "chpid": "00"},
    {"devnum": "0015", "type": "3287", "chpid": "00"},
    {"devnum": "0400", "type": "3270", "chpid": "04"},
    {"devnum": "0401", "type": "3270", "chpid": "04"},
]


class EligibleTest(unittest.TestCase):
    def test_3270s_and_3287s_on_a_mixed_channel(self):
        served, problems = local3270.eligible(["0010", "0015"], DEVS)
        self.assertEqual(served, {"0010": {"type": "3270", "chpid": "00"}, "0015": {"type": "3287", "chpid": "00"}})
        self.assertEqual(problems, [])

    def test_other_devices_are_left_out(self):
        served, problems = local3270.eligible(["0010", "0009", "0400", "0099"], DEVS)
        self.assertEqual(list(served), ["0010"])
        self.assertEqual(problems, [
            "0009 is a 3215-C, not a 3270 or 3287",
            "0400 is on OSA-ICC channel path 04, whose sessions the OSA-ICC configuration defines",
            "0099 is not a device of the image",
        ])


class FakeImage:
    def __init__(self, cnslport):
        self.name = "MVSCE"
        self.running = True
        self.cnslport = cnslport
        self.offline_chpids = set()
        self.hw = []

    async def _hw(self, msgid, text):
        self.hw.append((msgid, text))


class FakeHercules:
    """Hercules' console port: asks for the terminal type, sends a screen,
    then records what the terminal sends."""

    def __init__(self):
        self.ttypes = []
        self.received = []
        self.closed = asyncio.Event()

    async def start(self):
        self.server = await asyncio.start_server(self.terminal, "127.0.0.1", 0)
        return self.server.sockets[0].getsockname()[1]

    async def terminal(self, reader, writer):
        writer.write(bytes([IAC, DO, TTYPE]))
        await until(reader, bytes([IAC, WILL, TTYPE]))
        writer.write(bytes([IAC, SB, TTYPE, 1, IAC, SE]))
        got = await until(reader, bytes([IAC, SE]))
        self.ttypes.append(got[got.index(bytes([IAC, SB, TTYPE, 0])) + 4:-2].decode())
        writer.write(bytes([IAC, DO, OPT_EOR, IAC, WILL, OPT_EOR, IAC, DO, BINARY, IAC, WILL, BINARY]))
        writer.write(HOST_SCREEN + bytes([IAC, EOR]))
        await writer.drain()
        while True:
            data = await reader.read(4096)
            if not data:
                break
            self.received.append(data)
        writer.close()
        self.closed.set()

    def close(self):
        self.server.close()


async def until(reader, marker, buf=None, timeout=5):
    buf = buf if buf is not None else bytearray()
    while marker not in buf:
        chunk = await asyncio.wait_for(reader.read(4096), timeout)
        if not chunk:
            raise ConnectionResetError("closed")
        buf += chunk
    return bytes(buf)


class Client:
    """A TN3270 or TN3270E client of the SE's local 3270 port."""

    def __init__(self, port):
        self.port = port
        self.buf = bytearray()

    async def open(self):
        self.reader, self.writer = await asyncio.open_connection("127.0.0.1", self.port)
        await until(self.reader, bytes([IAC, DO, TN3270E]), self.buf)
        self.buf.clear()

    async def tn3270(self, ttype):
        """Plain TN3270: the device is named in the terminal type."""
        await self.open()
        self.writer.write(bytes([IAC, WONT, TN3270E]))
        await until(self.reader, bytes([IAC, DO, TTYPE]), self.buf)
        self.writer.write(bytes([IAC, WILL, TTYPE]))
        await until(self.reader, bytes([IAC, SB, TTYPE, 1, IAC, SE]), self.buf)
        self.writer.write(bytes([IAC, SB, TTYPE, 0]) + ttype.encode() + bytes([IAC, SE]))
        self.buf.clear()

    async def tn3270e(self, ttype, lu="", functions_after=0.0):
        """TN3270E: returns the server's DEVICE-TYPE answer; sends FUNCTIONS
        REQUEST after a pause, as a slow client might."""
        await self.open()
        self.writer.write(bytes([IAC, WILL, TN3270E]))
        await until(self.reader, bytes([IAC, SB, TN3270E, 8, E_DEVICE_TYPE, IAC, SE]), self.buf)
        self.writer.write(bytes([IAC, SB, TN3270E, E_DEVICE_TYPE, E_REQUEST]) + ttype.encode()
                          + (bytes([E_CONNECT]) + lu.encode() if lu else b"") + bytes([IAC, SE]))
        self.buf.clear()
        got = await until(self.reader, bytes([IAC, SE]), self.buf)
        answer = got[:got.index(bytes([IAC, SE])) + 2]
        del self.buf[:len(answer)]
        if bytes([E_DEVICE_TYPE, E_IS]) in answer:
            await asyncio.sleep(functions_after)
            self.writer.write(bytes([IAC, SB, TN3270E, E_FUNCTIONS, E_REQUEST, 0, 2, 4, IAC, SE]))
        return answer

    async def until(self, marker):
        return await until(self.reader, marker, self.buf)

    def close(self):
        self.writer.close()


class SessionTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.herc = FakeHercules()
        self.img = FakeImage(await self.herc.start())
        devices = {"0010": {"type": "3270", "chpid": "00"}, "0011": {"type": "3270", "chpid": "00"},
                   "0015": {"type": "3287", "chpid": "00"}}
        self.srv = local3270.LocalServer(self.img, ("127.0.0.1", 0), devices)
        self.assertEqual(await self.srv.start(), "")
        self.clients = []

    async def asyncTearDown(self):
        for c in self.clients:
            c.close()
        await self.srv.stop()
        self.herc.close()

    def client(self):
        c = Client(self.srv.port)
        self.clients.append(c)
        return c

    async def test_tn3270_client_names_its_device_in_the_terminal_type(self):
        c = self.client()
        await c.tn3270("IBM-3278-2@0010")
        await c.until(HOST_SCREEN + bytes([IAC, EOR]))
        self.assertEqual(self.herc.ttypes, ["IBM-3278-2@0010"])
        enter = bytes([0x7D, 0x40, 0x40, IAC, EOR])
        c.writer.write(enter)
        for _ in range(50):
            if enter in b"".join(self.herc.received):     # after the option answers
                break
            await asyncio.sleep(0.05)
        self.assertIn(enter, b"".join(self.herc.received))

    async def test_tn3270e_client_gets_its_device_by_lu_name(self):
        c = self.client()
        answer = await c.tn3270e("IBM-3278-2-E", "10")
        self.assertIn(bytes([E_DEVICE_TYPE, E_IS]) + b"IBM-3278-2-E" + bytes([E_CONNECT]) + b"0010", answer)
        await c.until(HOST_SCREEN)
        self.assertEqual(self.herc.ttypes, ["IBM-3278-2-E@0010"])

    async def test_functions_are_answered_before_the_first_screen(self):
        c = self.client()
        await c.tn3270e("IBM-3278-2-E", "0010", functions_after=0.3)
        got = await c.until(HOST_SCREEN)
        functions_is = bytes([IAC, SB, TN3270E, E_FUNCTIONS, E_IS])
        self.assertIn(functions_is, got)
        self.assertLess(got.index(functions_is), got.index(HOST_SCREEN))

    async def test_the_first_screen_follows_functions_at_once(self):
        """FUNCTIONS is answered once, by ClientLink.accept(): a second wait
        for a FUNCTIONS REQUEST would hold every session for FUNCTIONS_WAIT."""
        c = self.client()
        await c.tn3270e("IBM-3278-2-E", "0010")
        t0 = asyncio.get_running_loop().time()
        await c.until(HOST_SCREEN)
        self.assertLess(asyncio.get_running_loop().time() - t0, 1.0)

    async def test_without_lu_name_the_first_free_display(self):
        a, b = self.client(), self.client()
        await a.tn3270e("IBM-3278-2-E")
        await a.until(HOST_SCREEN)
        answer = await b.tn3270e("IBM-3278-2-E")
        self.assertIn(bytes([E_CONNECT]) + b"0011", answer)
        await b.until(HOST_SCREEN)
        self.assertEqual(self.herc.ttypes, ["IBM-3278-2-E@0010", "IBM-3278-2-E@0011"])

    async def test_printer_gets_the_3287(self):
        c = self.client()
        answer = await c.tn3270e("IBM-3287-1")
        self.assertIn(bytes([E_CONNECT]) + b"0015", answer)

    async def test_device_in_use_is_refused(self):
        a, b = self.client(), self.client()
        await a.tn3270e("IBM-3278-2-E", "0010")
        await a.until(HOST_SCREEN)
        answer = await b.tn3270e("IBM-3278-2-E", "0010")
        self.assertIn(bytes([E_DEVICE_TYPE, E_REJECT, E_REASON, 1]), answer)     # DEVICE-IN-USE
        self.assertIn(("SE0086I", "Local 3270: connection from 127.0.0.1 for 0010 refused: the device is in use"), self.img.hw)

    async def test_unknown_device_is_refused(self):
        c = self.client()
        answer = await c.tn3270e("IBM-3278-2-E", "0400")
        self.assertIn(bytes([E_DEVICE_TYPE, E_REJECT, E_REASON, 3]), answer)     # INV-NAME
        self.assertEqual(self.herc.ttypes, [])

    async def test_terminal_type_naming_another_device_is_refused(self):
        # Hercules takes a device from "@..." in the terminal type and reads the
        # type as a C string: this one would have reached 0400, which is not served.
        c = self.client()
        answer = await c.tn3270e("IBM-3278-2@0400\x00", lu="0010")
        self.assertIn(bytes([E_DEVICE_TYPE, E_REJECT, E_REASON, 4]), answer)       # INV-DEVICE-TYPE
        with self.assertRaises(ConnectionError):
            await c.until(bytes([IAC, EOR]))
        self.assertEqual(self.herc.ttypes, [])
        self.assertEqual(self.srv.sessions, {})

    async def test_device_on_a_channel_path_configured_off_is_refused(self):
        self.img.offline_chpids.add("00")
        c = self.client()
        answer = await c.tn3270e("IBM-3278-2-E", "0010")
        self.assertIn(bytes([E_DEVICE_TYPE, E_REJECT]), answer)
        self.assertIn("channel path 00 is configured off", self.img.hw[-1][1])

    async def test_client_leaving_frees_the_device(self):
        a = self.client()
        await a.tn3270e("IBM-3278-2-E", "0010")
        await a.until(HOST_SCREEN)
        a.close()
        await asyncio.wait_for(self.herc.closed.wait(), 5)      # Hercules sees the terminal go
        for _ in range(50):
            if not self.srv.sessions:
                break
            await asyncio.sleep(0.05)
        b = self.client()
        answer = await b.tn3270e("IBM-3278-2-E", "0010")
        self.assertIn(bytes([E_DEVICE_TYPE, E_IS]), answer)
        await b.until(HOST_SCREEN)
        self.assertEqual([m for m, _ in self.img.hw], ["SE0086I", "SE0086I", "SE0086I"])
        self.assertIn("0010 connected from 127.0.0.1", self.img.hw[0][1])
        self.assertIn("0010: client at 127.0.0.1 disconnected", self.img.hw[1][1])

    async def test_hmc_3270_emulator_session_gets_the_first_free_display(self):
        # The HMC's 3270 emulator sessions are TN3270 clients with no LU name.
        from hmcse.console import TelnetConsole
        tel = TelnetConsole(self.srv.port, "3270", "")
        await tel.connect()
        try:
            got = await asyncio.wait_for(anext(tel.read()), 5)
            self.assertEqual(got, HOST_SCREEN)
            self.assertEqual(self.herc.ttypes, ["IBM-3278-2@0010"])
        finally:
            tel.close()

    async def test_inactive_image_refuses(self):
        self.img.running = False
        c = self.client()
        answer = await c.tn3270e("IBM-3278-2-E", "0010")
        self.assertIn(bytes([E_DEVICE_TYPE, E_REJECT]), answer)


class ListenTest(unittest.IsolatedAsyncioTestCase):
    async def test_port_in_use_is_reported(self):
        blocker = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
        port = blocker.sockets[0].getsockname()[1]
        try:
            srv = local3270.LocalServer(FakeImage(1), ("127.0.0.1", port), {"0010": {"type": "3270", "chpid": "00"}})
            err = await srv.start()
            self.assertTrue(err.startswith(f"cannot listen on 127.0.0.1:{port}: "), err)
            await srv.stop()
        finally:
            blocker.close()


if __name__ == "__main__":
    unittest.main()
