"""The readers of Hercules' log (stdout) and status (stderr) go on past a line
longer than the stream's limit (64 KiB).

StreamReader.readline() raises ValueError for such a line.  A reader that
stopped there left the pipe unread: the image's status stopped changing, and
once Hercules had written enough more the transport stopped reading, so
Hercules' exit was never seen and Deactivate waited for ever (from gh-100133
until gh-119710, asyncio's Process.wait() also waits for the pipes to close).  MVS/CE under the SE was enough
to make Hercules write one.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import asyncio
import tempfile
import unittest

from hmcse.hercules import HerculesImage

LONG = b"x" * 70000          # more than the 64 KiB limit, no newline


async def ignore(event):
    pass


class FakeProc:
    returncode = None

    def __init__(self):
        self.stdout = asyncio.StreamReader()
        self.stderr = asyncio.StreamReader()


class ReaderTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.img = HerculesImage("T", tempfile.mkdtemp(), ignore)
        self.img.proc = FakeProc()

    async def test_status_reader_goes_on_after_an_overlong_line(self):
        self.img.proc.stderr.feed_data(LONG + b"\nMIPS=12.50\n")
        self.img.proc.stderr.feed_eof()
        await asyncio.wait_for(self.img._read_status(), 5)
        self.assertEqual(self.img.mips, 12.5)

    async def test_status_reader_goes_on_when_the_newline_comes_later(self):
        async def hercules():
            self.img.proc.stderr.feed_data(LONG)
            await asyncio.sleep(0.05)
            self.img.proc.stderr.feed_data(b"tail of the long line\nSIOS=7\n")
            self.img.proc.stderr.feed_eof()
        await asyncio.gather(hercules(), asyncio.wait_for(self.img._read_status(), 5))
        self.assertEqual(self.img.sios, 7)

    async def test_log_reader_goes_on_after_an_overlong_line(self):
        self.img.proc.stdout.feed_data(LONG + b"\nIEE136I LOCAL: TIME=05.30.00 DATE=26.340\n")
        self.img.proc.stdout.feed_eof()
        await asyncio.wait_for(self.img._read_log(), 5)
        self.assertIn("IEE136I LOCAL: TIME=05.30.00 DATE=26.340", [m["text"] for m in self.img.os_messages])


if __name__ == "__main__":
    unittest.main()
