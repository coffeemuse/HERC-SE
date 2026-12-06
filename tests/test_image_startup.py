"""Hercules' start-up output at activation: its errors are hardware messages.

The SE reads Hercules' start-up output (banner, configuration statements,
devices) with the query it runs right after activation, which keeps it out
of Hardware Messages; the errors in it must still be shown there.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import tempfile
import unittest

from hmcse.hercules import HerculesImage

# From Hercules 4.10 started with a bad statement and a missing volume.
STARTUP = [
    "HHC01413I Hercules version 4.10.0.11676-SDL-DEV-gad45f430",
    "HHC00017W Crash dumps NOT enabled",
    "HHC02204I ARCHLVL        set to S/370",
    "HHC01441E Config file[13] /data/BAD/hercules.cnf: error processing statement: BOGUSSTMT 1",
    "HHC00007I Previous message from function 'process_config' at script.c(431)",
    "HHC00401E 0:0150 CKD file /nonexistent/mvsres.3350: open error: not found",
    "HHC01463E 0:0150 device initialization failed",
    "HHC01603I devlist 0000",
    "HHC02312W Empty list",
]


async def ignore(event):
    pass


class StartupTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.img = HerculesImage("BAD", tempfile.mkdtemp(), ignore)

    def hw(self):
        return [(m["id"], m["text"]) for m in self.img.hw_messages]

    async def test_configuration_errors_are_hardware_messages(self):
        await self.img.report_startup(STARTUP)
        self.assertEqual(self.hw(), [
            ("HHC01441E", "Config file[13] /data/BAD/hercules.cnf: error processing statement: BOGUSSTMT 1"),
            ("HHC00401E", "0:0150 CKD file /nonexistent/mvsres.3350: open error: not found"),
            ("HHC01463E", "0:0150 device initialization failed"),
        ])

    async def test_severe_errors_too(self):
        await self.img.report_startup(["HHC01234S Something severe"])
        self.assertEqual(self.hw(), [("HHC01234S", "Something severe")])

    async def test_a_thread_priority_hercules_cannot_set_stays_out(self):
        # Hercules started without the privilege to raise its main thread's
        # priority (root or CAP_SYS_NICE) reports an error, then runs every
        # thread at the lowest one: routine with Hercules as build-hercules.sh
        # and the container build it.
        await self.img.report_startup([
            "HHC00109E set_thread_priority( 5 ) failed: Operation not permitted",
            "HHC00110W Defaulting all threads to priority 1",
        ])
        self.assertEqual(self.hw(), [])

    async def test_information_and_routine_warnings_stay_out(self):
        await self.img.report_startup([l for l in STARTUP if l[8] in "IW"])
        self.assertEqual(self.hw(), [])


if __name__ == "__main__":
    unittest.main()
