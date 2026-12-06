"""Operating System Messages on an image: commands to the operating system,
and the console output Hercules logs.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import tempfile
import unittest
from unittest import mock

from hmcse import hercules
from hmcse.hercules import HerculesImage


async def ignore(event):
    pass


class ImageTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.img = HerculesImage("MVSCE", tempfile.mkdtemp(), ignore)
        self.sent = []

        async def send(command):          # Hercules' stdin
            self.sent.append(command)
        self.img.send = send

    def integrated(self, devnum="0009", prefix="/"):
        self.img.os_console = {"devnum": devnum, "prefix": prefix}

    def shown(self):
        return [(m["text"], m["echo"]) for m in self.img.os_messages]


class CommandTest(ImageTest):
    async def test_command_goes_to_the_integrated_console(self):
        self.integrated()
        await self.img.os_command("D A,L")
        self.assertEqual(self.sent, ["/D A,L"])

    async def test_integrated_console_command_is_echoed_by_hercules_not_here(self):
        self.integrated()
        await self.img.os_command("D A,L")
        self.assertEqual(self.shown(), [])

    async def test_priority_is_ordinary_input_on_an_integrated_console(self):
        self.integrated()
        await self.img.os_command("D A,L", priority=True)
        self.assertEqual(self.sent, ["/D A,L"])

    async def test_command_goes_to_sclp_without_an_integrated_console(self):
        await self.img.os_command("D A,L")
        self.assertEqual(self.sent, [".D A,L"])
        self.assertEqual(self.shown(), [("> D A,L", True)])

    async def test_priority_message_through_sclp(self):
        await self.img.os_command("V NET,INACT", priority=True)
        self.assertEqual(self.sent, ["!V NET,INACT"])
        self.assertEqual(self.shown(), [("Priority message: V NET,INACT", True)])


class LogTest(ImageTest):
    INPUT = "HHC00013I '/' input entered for console 0:0009: \"D A,L\""

    async def test_input_echo_is_shown_once_as_an_echo(self):
        self.integrated()
        await self.img._log_line(self.INPUT)
        await self.img._log_line("D A,L")
        self.assertEqual(self.shown(), [("> D A,L", True)])

    async def test_console_output_is_shown_without_the_prefix(self):
        self.integrated()
        await self.img._log_line("/ IEE102I 19.46.52 26.339 ACTIVITY 260")
        await self.img._log_line("/IEA101A SPECIFY SYSTEM PARAMETERS FOR RELEASE 03.8 .VS2")
        self.assertEqual(self.shown(), [(" IEE102I 19.46.52 26.339 ACTIVITY 260", False),
                                        ("IEA101A SPECIFY SYSTEM PARAMETERS FOR RELEASE 03.8 .VS2", False)])

    async def test_input_to_another_console_is_not_taken_as_our_echo(self):
        self.integrated()
        await self.img._log_line("HHC00013I '@' input entered for console 0:001F: \"X\"")
        await self.img._log_line("X")
        self.assertEqual(self.shown(), [("X", False)])

    async def test_echo_is_only_the_line_after_the_input(self):
        self.integrated()
        await self.img._log_line(self.INPUT)
        await self.img._log_line("D A,L")
        await self.img._log_line("D A,L")
        self.assertEqual(self.shown(), [("> D A,L", True), ("D A,L", False)])

    async def test_sclp_image_shows_lines_as_hercules_logs_them(self):
        await self.img._log_line(self.INPUT)
        await self.img._log_line("D A,L")
        await self.img._log_line("/ IEE102I 19.46.52 26.339 ACTIVITY 260")
        self.assertEqual(self.shown(), [("D A,L", False), ("/ IEE102I 19.46.52 26.339 ACTIVITY 260", False)])


class HardwareMessagesTest(ImageTest):
    PROMPT = "HHC00010A Enter '/' input for console 0:0009"
    INPUT = "HHC00013I '/' input entered for console 0:0009: \"D A,L\""

    def hw(self):
        return [m["id"] for m in self.img.hw_messages]

    async def test_prompt_and_input_of_the_os_console_are_kept_out(self):
        self.integrated()
        await self.img._log_line(self.PROMPT)
        await self.img._log_line(self.INPUT)
        self.assertEqual(self.hw(), [])

    async def test_input_is_still_shown_in_os_messages_when_kept_out(self):
        self.integrated()
        await self.img._log_line(self.INPUT)
        await self.img._log_line("D A,L")
        self.assertEqual(self.shown(), [("> D A,L", True)])

    async def test_another_consoles_prompt_and_input_still_shown(self):
        self.integrated()
        await self.img._log_line("HHC00010A Enter '@' input for console 0:001F")
        await self.img._log_line("HHC00013I '@' input entered for console 0:001F: \"X\"")
        self.assertEqual(self.hw(), ["HHC00010A", "HHC00013I"])

    async def test_sclp_image_still_shows_them(self):
        await self.img._log_line(self.PROMPT)
        await self.img._log_line(self.INPUT)
        self.assertEqual(self.hw(), ["HHC00010A", "HHC00013I"])

    async def test_switch_shows_them_again(self):
        self.integrated()
        with mock.patch.object(hercules, "SHOW_OS_CONSOLE_PROMPTS", True):
            await self.img._log_line(self.PROMPT)
            await self.img._log_line(self.INPUT)
        self.assertEqual(self.hw(), ["HHC00010A", "HHC00013I"])


class SummaryTest(ImageTest):
    def test_summary_names_the_integrated_console(self):
        self.integrated()
        self.assertEqual(self.img.summary()["os_console"], "0009")

    def test_summary_of_an_sclp_image(self):
        self.assertEqual(self.img.summary()["os_console"], "")


if __name__ == "__main__":
    unittest.main()
