"""Automatic Operator rules as Hercules is given them.

Run from the repository root:  python3 -m unittest discover -s tests
"""

import unittest

from hmcse.hao import command, to_posix


def rule(action, text):
    return {"action": action, "text": text}


class CommandTest(unittest.TestCase):
    def test_reply_through_sclp(self):
        self.assertEqual(command(rule("reply", "r 0,noreq")), ".r 0,noreq")

    def test_priority_through_sclp(self):
        self.assertEqual(command(rule("priority", "V NET,INACT")), "!V NET,INACT")

    def test_reply_through_an_integrated_console(self):
        self.assertEqual(command(rule("reply", "r 0,noreq"), "/"), "/r 0,noreq")

    def test_priority_is_ordinary_input_on_an_integrated_console(self):
        self.assertEqual(command(rule("priority", "V NET,INACT"), "/"), "/V NET,INACT")

    def test_hercules_command_takes_no_prefix(self):
        self.assertEqual(command(rule("command", "devlist"), "/"), "devlist")


class TargetTest(unittest.TestCase):
    def test_sclp_target_is_unchanged(self):
        self.assertEqual(to_posix("^IEA101A"), "^IEA101A")

    def test_anchor_allows_for_the_console_prefix(self):
        # Hercules matches the logged line, "/IEA101A ..." or "/ IEE102I ...";
        # the operator writes the rule from what the window shows.
        self.assertEqual(to_posix("^IEA101A", "/"), "^/ *IEA101A")

    def test_every_anchor_in_an_alternation(self):
        self.assertEqual(to_posix("^IEA101A|^IEE102I", "/"), "^/ *IEA101A|^/ *IEE102I")

    def test_anchor_on_a_hercules_message_takes_no_prefix(self):
        # Hercules' own messages are logged without the console's prefix
        self.assertEqual(to_posix("^HHC00010A Enter", "/"), "^HHC00010A Enter")
        self.assertEqual(to_posix("^HHC01603I|^IEA101A", "/"), "^HHC01603I|^/ *IEA101A")

    def test_anchor_the_prefix_already_follows_is_unchanged(self):
        # a rule written with the prefix, as it had to be before the SE added it
        self.assertEqual(to_posix("^/ *IEA101A", "/"), "^/ *IEA101A")
        self.assertEqual(to_posix("^/IEA101A", "/"), "^/IEA101A")
        self.assertEqual(to_posix(r"^\. *IEA101A", "."), r"^\. *IEA101A")

    def test_unanchored_target_is_unchanged(self):
        self.assertEqual(to_posix("$HASP426 SPECIFY OPTIONS", "/"), "$HASP426 SPECIFY OPTIONS")

    def test_negated_bracket_is_not_an_anchor(self):
        self.assertEqual(to_posix("IEE[^0-9]", "/"), "IEE[^0-9]")

    def test_escaped_caret_is_not_an_anchor(self):
        self.assertEqual(to_posix(r"A\^B", "/"), r"A\^B")

    def test_prefix_special_to_regular_expressions_is_escaped(self):
        self.assertEqual(to_posix("^IEA101A", "."), r"^\. *IEA101A")

    def test_digit_classes_still_converted(self):
        self.assertEqual(to_posix(r"^\d+ IEE", "/"), "^/ *[0-9]+ IEE")


if __name__ == "__main__":
    unittest.main()
