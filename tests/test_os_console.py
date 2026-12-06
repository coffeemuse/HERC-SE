"""Which console Operating System Messages uses: SCLP, or an integrated
console (3215-C or 1052-C) for operating systems that have no SCLP console,
such as MVS 3.8j, VM/370 and DOS/VS.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import unittest

from hmcse import os_console


def dev(devnum, devtype):
    return {"devnum": devnum, "type": devtype}


MVSCE = [dev("0009", "3215-C"), dev("0010", "3270"), dev("0150", "3350")]


class SettingTest(unittest.TestCase):
    def test_blank_is_automatic(self):
        self.assertEqual(os_console.check_setting(""), "")

    def test_sclp_in_any_case(self):
        self.assertEqual(os_console.check_setting("SCLP"), "sclp")

    def test_device_number_is_padded_to_four_digits(self):
        self.assertEqual(os_console.check_setting("9"), "0009")
        self.assertEqual(os_console.check_setting("01f"), "001F")

    def test_anything_else_is_refused(self):
        for bad in ("XYZ", "12345", "0009 3215-C"):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    os_console.check_setting(bad)


class DeviceTest(unittest.TestCase):
    def test_automatic_s370_image_uses_its_integrated_console(self):
        self.assertEqual(os_console.device("", "S/370", MVSCE), "0009")

    def test_automatic_takes_the_lowest_numbered_console(self):
        devs = [dev("001F", "1052-C"), dev("0009", "3215-C")]
        self.assertEqual(os_console.device("", "S/370", devs), "0009")

    def test_device_type_case_does_not_matter(self):
        self.assertEqual(os_console.device("", "S/370", [dev("0009", "3215-c")]), "0009")

    def test_automatic_s370_image_without_a_console_uses_sclp(self):
        self.assertEqual(os_console.device("", "S/370", [dev("0010", "3270")]), "")

    def test_automatic_esa390_and_zarch_images_use_sclp(self):
        for archmode in ("ESA/390", "z/Arch"):
            with self.subTest(archmode=archmode):
                self.assertEqual(os_console.device("", archmode, MVSCE), "")

    def test_sclp_setting_wins_on_s370(self):
        self.assertEqual(os_console.device("sclp", "S/370", MVSCE), "")

    def test_named_console_is_used_in_any_mode(self):
        devs = [dev("001F", "1052-C")]
        self.assertEqual(os_console.device("001F", "ESA/390", devs), "001F")

    def test_named_device_that_is_not_a_console_means_sclp(self):
        self.assertEqual(os_console.device("0010", "S/370", MVSCE), "")


class PrefixTest(unittest.TestCase):
    DEVLIST = ["HHC02279I 0:0009 3215-C *syscons cmdpref '/' prompt IO[125] open ",
               "HHC02279I 0:001F 1052-C *syscons cmdpref '//' noprompt IO[0] open "]

    def test_prefix_from_devlist(self):
        self.assertEqual(os_console.prefix(self.DEVLIST, "0009"), "/")

    def test_prefix_of_several_characters_and_noprompt(self):
        self.assertEqual(os_console.prefix(self.DEVLIST, "001F"), "//")

    def test_device_not_listed(self):
        self.assertEqual(os_console.prefix(self.DEVLIST, "0010"), "")


if __name__ == "__main__":
    unittest.main()
