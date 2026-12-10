import unittest
from stats_messages import format_session_stats


class FormatSessionStatsTests(unittest.TestCase):
    def test_formats_and_escapes_player_and_optional_sections(self):
        result = format_session_stats({
            "player": "A<&>", "session_honey": 0,
            "planters": [{"name": "<Planter>", "field": "Rose & Field", "growth": "25%"}],
            "nectars": {"Comforting": "01:20:00"},
        })
        self.assertIn("A&lt;&amp;&gt;", result)
        self.assertIn("За сессию:</b> 0", result)
        self.assertIn("&lt;Planter&gt;", result)
        self.assertIn("Rose &amp; Field", result)
        self.assertIn("Comforting: 01:20:00", result)

    def test_empty_sections_are_omitted(self):
        result = format_session_stats({})
        self.assertNotIn("Плантеры", result)
        self.assertNotIn("Нектары", result)


if __name__ == "__main__":
    unittest.main()
