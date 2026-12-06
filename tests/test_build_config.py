"""Hercules configuration generated from an image activation profile.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import unittest

from hmcse.hercules import build_config


def statements(config: str) -> dict:
    """The configuration's statements, keyword -> operands; a later statement
    replaces an earlier one, as in Hercules."""
    out = {}
    for line in config.splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            keyword, _, operands = line.partition(" ")
            out[keyword.upper()] = operands.strip()
    return out


def profile(archmode: str) -> dict:
    return {"name": "MVSCE", "lparname": "MVSCE", "lparnum": "02", "archmode": archmode}


class PartitionModeTest(unittest.TestCase):
    def test_s370_image_runs_hercules_in_basic_mode(self):
        # No S/370 had LPAR mode: MVS 3.8j stops in wait 064 reason 005 under it.
        self.assertEqual(statements(build_config(profile("S/370")))["LPARNUM"], "BASIC")

    def test_s370_image_keeps_its_partition_name(self):
        self.assertEqual(statements(build_config(profile("S/370")))["LPARNAME"], "MVSCE")

    def test_esa390_and_zarch_images_keep_their_partition_number(self):
        for archmode in ("ESA/390", "z/Arch"):
            with self.subTest(archmode=archmode):
                self.assertEqual(statements(build_config(profile(archmode)))["LPARNUM"], "02")


if __name__ == "__main__":
    unittest.main()
