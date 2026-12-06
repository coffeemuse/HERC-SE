"""The image profile's Local 3270 devices and port (I/O page), as
Customize Activation Profiles saves them.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import types
import unittest

from hmcse.se_server import DEFAULT_PROFILE, SupportElement

SE = types.SimpleNamespace(cpc={"type": "2818"})


def build(body, base=None):
    return SupportElement.build_profile(SE, body, base or {})


class LocalProfileTest(unittest.TestCase):
    def test_off_by_default(self):
        prof = build({"archmode": "ESA/390"})
        self.assertEqual((prof["local3270"], prof["local3270_port"]), ([], ""))
        self.assertEqual((DEFAULT_PROFILE["local3270"], DEFAULT_PROFILE["local3270_port"]), ([], ""))

    def test_devices_and_port_are_saved(self):
        prof = build({"archmode": "S/370", "local3270": "10 0015", "local3270_port": "3271"})
        self.assertEqual((prof["local3270"], prof["local3270_port"]), (["0010", "0015"], "3271"))

    def test_kept_when_not_sent(self):
        prof = build({"description": "x"}, {"local3270": ["0010"], "local3270_port": "3271"})
        self.assertEqual((prof["local3270"], prof["local3270_port"]), (["0010"], "3271"))

    def test_devices_need_a_port(self):
        with self.assertRaisesRegex(ValueError, "local 3270 port"):
            build({"local3270": "0010"})

    def test_bad_values_are_refused(self):
        with self.assertRaises(ValueError):
            build({"local3270": "0010 XYZ", "local3270_port": "3271"})
        with self.assertRaises(ValueError):
            build({"local3270": "0010", "local3270_port": "70000"})


if __name__ == "__main__":
    unittest.main()
