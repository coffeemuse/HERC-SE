"""Media Library: what kind of medium a file is, from its name.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import unittest

from hmcse.media import DASD_TYPES, kind_of


class KindTest(unittest.TestCase):
    def test_s370_era_volumes_are_dasd(self):
        # MVS/CE ships its SORTWK volumes as .2314 files.
        for name in ("sortw1.2314", "sys1.2311", "drum.2305", "work.3340", "vol.3375"):
            with self.subTest(name=name):
                self.assertEqual(kind_of(name), "dasd")

    def test_every_dasd_device_type_is_a_dasd_extension(self):
        for devtype in DASD_TYPES:
            with self.subTest(devtype=devtype):
                self.assertEqual(kind_of("vol." + devtype), "dasd")

    def test_case_does_not_matter(self):
        self.assertEqual(kind_of("SORTW1.2314"), "dasd")

    def test_other_kinds_unchanged(self):
        for name, kind in (("mvsres.3350", "dasd"), ("vol.cckd", "dasd"), ("t.aws", "tape"),
                           ("hello.jcl", "card"), ("prt00e.prt", "print"), ("z.iso", "software"),
                           ("notes.md", "other")):
            with self.subTest(name=name):
                self.assertEqual(kind_of(name), kind)


if __name__ == "__main__":
    unittest.main()
