"""Partition modes and processor types; the S/370 mode follows the S/370
architecture mode.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import unittest

from hmcse import processors

CP2 = {"CP": [2, 0], "zAAP": [0, 0], "zIIP": [0, 0], "IFL": [0, 0], "ICF": [0, 0]}


class S370ModeTest(unittest.TestCase):
    def test_s370_partition_has_cps_only(self):
        self.assertEqual(processors.allowed("S/370", "2818"), ["CP"])

    def test_s370_partition_with_cps(self):
        self.assertIsNone(processors.check("S/370", CP2, "3906"))

    def test_s370_partition_refuses_ziips(self):
        procs = dict(CP2, zIIP=[1, 0])
        self.assertEqual(processors.check("S/370", procs, "3906"), "A partition in S/370 mode cannot have zIIPs")


class ModeOfTest(unittest.TestCase):
    def test_s370_architecture_means_s370_mode(self):
        # A profile saved before the S/370 mode existed has mode ESA/390.
        self.assertEqual(processors.mode_of({"archmode": "S/370", "mode": "ESA/390"}), "S/370")

    def test_other_architectures_keep_their_mode(self):
        self.assertEqual(processors.mode_of({"archmode": "z/Arch", "mode": "LINUX Only"}), "LINUX Only")

    def test_default_mode(self):
        self.assertEqual(processors.mode_of({}), "ESA/390")

    def test_s370_mode_without_s370_architecture_is_the_default(self):
        self.assertEqual(processors.mode_of({"archmode": "ESA/390", "mode": "S/370"}), "ESA/390")


class PartitionModeTest(unittest.TestCase):
    def test_s370_architecture_sets_s370_mode(self):
        self.assertEqual(processors.partition_mode("S/370", "ESA/390"), "S/370")

    def test_other_architecture_keeps_the_mode_chosen(self):
        self.assertEqual(processors.partition_mode("ESA/390", "LINUX Only"), "LINUX Only")

    def test_s370_mode_needs_s370_architecture(self):
        with self.assertRaises(ValueError):
            processors.partition_mode("z/Arch", "S/370")


if __name__ == "__main__":
    unittest.main()
