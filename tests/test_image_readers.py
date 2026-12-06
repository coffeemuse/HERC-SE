"""The readers of Hercules' log (stdout) and status (stderr) go on past a line
longer than the stream's limit (64 KiB): the line is skipped whole, and
Hardware Messages says so once (SE0088W).

StreamReader.readline() raises ValueError for such a line.  A reader that
stopped there left the pipe unread: the image's status stopped changing, and
once Hercules had written enough more the transport stopped reading, so
Hercules' exit was never seen and Deactivate waited for ever (CPython from
3.11.2, gh-100133, until the fix for gh-119710 of July 2026 makes asyncio's
Process.wait() also wait for the pipes to close).  SDL Hyperion develop builds
of January to April 2026 write their whole status output as one such line.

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

    async def test_the_rest_of_an_overlong_line_is_not_read_as_a_line(self):
        async def hercules():
            self.img.proc.stderr.feed_data(LONG)
            await asyncio.sleep(0.05)
            self.img.proc.stderr.feed_data(LONG)                    # still the same line
            await asyncio.sleep(0.05)
            self.img.proc.stderr.feed_data(b"MIPS=99.00\nSIOS=7\n")
            self.img.proc.stderr.feed_eof()
        await asyncio.gather(hercules(), asyncio.wait_for(self.img._read_status(), 5))
        self.assertEqual(self.img.mips, 0.0)        # "MIPS=99.00" ended the over-long line
        self.assertEqual(self.img.sios, 7)

    async def test_the_rest_of_an_overlong_log_line_is_not_an_os_message(self):
        async def hercules():
            self.img.proc.stdout.feed_data(LONG)
            await asyncio.sleep(0.05)
            self.img.proc.stdout.feed_data(b"its tail\nIEE136I LOCAL: TIME=05.30.00 DATE=26.340\n")
            self.img.proc.stdout.feed_eof()
        await asyncio.gather(hercules(), asyncio.wait_for(self.img._read_log(), 5))
        self.assertEqual([m["text"] for m in self.img.os_messages], ["IEE136I LOCAL: TIME=05.30.00 DATE=26.340"])

    async def test_reader_ends_when_the_stream_ends_inside_an_overlong_line(self):
        self.img.proc.stderr.feed_data(b"SIOS=7\n" + LONG + LONG)
        self.img.proc.stderr.feed_eof()
        await asyncio.wait_for(self.img._read_status(), 5)
        self.assertEqual(self.img.sios, 7)

    async def test_a_last_line_without_line_end_is_still_read(self):
        self.img.proc.stderr.feed_data(b"SIOS=7")
        self.img.proc.stderr.feed_eof()
        await asyncio.wait_for(self.img._read_status(), 5)
        self.assertEqual(self.img.sios, 7)

    async def test_overlong_lines_are_reported_once_for_each_stream(self):
        self.img.proc.stderr.feed_data(LONG + b"\n" + LONG + b"\nSIOS=7\n")
        self.img.proc.stderr.feed_eof()
        self.img.proc.stdout.feed_data(LONG + b"\n")
        self.img.proc.stdout.feed_eof()
        await asyncio.wait_for(self.img._read_status(), 5)
        await asyncio.wait_for(self.img._read_log(), 5)
        texts = [m["text"] for m in self.img.hw_messages if m["id"] == "SE0088W"]
        self.assertEqual(texts, ["Hercules wrote a line longer than 64 KiB to its status output; the SE skips such lines",
                                 "Hercules wrote a line longer than 64 KiB to its log; the SE skips such lines"])

    async def test_log_reader_goes_on_after_an_overlong_line(self):
        self.img.proc.stdout.feed_data(LONG + b"\nIEE136I LOCAL: TIME=05.30.00 DATE=26.340\n")
        self.img.proc.stdout.feed_eof()
        await asyncio.wait_for(self.img._read_log(), 5)
        self.assertIn("IEE136I LOCAL: TIME=05.30.00 DATE=26.340", [m["text"] for m in self.img.os_messages])


if __name__ == "__main__":
    unittest.main()
