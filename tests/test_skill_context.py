import unittest

from core import skill_context, tool_loop


class SkillContextTests(unittest.TestCase):
    def test_normalize(self):
        self.assertIsNone(skill_context.normalize(None))
        self.assertIsNone(skill_context.normalize({"name": "x"}))
        self.assertEqual(
            skill_context.normalize({"name": "5-Whys!", "text": " Anleitung "}),
            ("5-whys", "Anleitung"),
        )
        long = skill_context.normalize({"name": "a", "text": "x" * 9000})
        self.assertLessEqual(len(long[1]), skill_context.MAX_TEXT + 2)

    def test_role_carries_skill_only_inside_activate(self):
        base = tool_loop._role()
        self.assertNotIn("GEWÄHLTER ABLAUF", base)
        with skill_context.activate({"name": "5-whys", "text": "Fünfmal warum."}):
            role = tool_loop._role()
            self.assertIn("GEWÄHLTER ABLAUF /5-whys", role)
            self.assertIn("Fünfmal warum.", role)
        self.assertNotIn("GEWÄHLTER ABLAUF", tool_loop._role())

    def test_no_smalltalk_shortcut_with_skill(self):
        self.assertTrue(tool_loop._is_smalltalk("hallo"))
        with skill_context.activate({"name": "grilling", "text": "Frag nach."}):
            self.assertFalse(tool_loop._is_smalltalk("hallo"))


    def test_skill_flag(self):
        self.assertFalse(tool_loop._skill_active())
        with skill_context.activate({"name": "5-whys", "text": "x"}):
            self.assertTrue(tool_loop._skill_active())


    def test_trace_marks_searched(self):
        self.assertFalse(tool_loop._build_trace([], [])["searched"])
        hit = [{"tool": "WebSearch", "result": {"results": []}}]
        self.assertTrue(tool_loop._build_trace([], hit)["searched"])


if __name__ == "__main__":
    unittest.main()
