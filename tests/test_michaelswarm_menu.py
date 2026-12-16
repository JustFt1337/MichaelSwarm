import unittest

from menu import screen


def actions(markup):
    return [button.callback_data for row in markup.inline_keyboard for button in row]


class MichaelSwarmMenuTests(unittest.TestCase):
    def test_home(self):
        text, markup = screen("home")
        self.assertIn("Michael Swarm", text)
        self.assertNotIn("HYBRIDS", text)
        self.assertEqual(actions(markup), ["hy:shop", "hy:stats", "hy:profile", "hy:help"])

    def test_optional_onboarding(self):
        _, markup = screen("welcome")
        self.assertEqual(actions(markup), ["hy:link", "hy:home"])

    def test_shop_and_test_payment(self):
        _, markup = screen("shop")
        self.assertEqual(actions(markup), ["hy:pass", "hy:purchases", "hy:home"])
        text, markup = screen("pass")
        self.assertIn("закрыты", text)
        self.assertNotIn("hy:invoice", actions(markup))
        text, markup = screen("pass", test_checkout=True)
        self.assertIn("не даёт доступ", text)
        self.assertIn("hy:invoice", actions(markup))

    def test_statistics(self):
        _, markup = screen("stats")
        self.assertEqual(actions(markup), ["hy:stats_game", "hy:stats_macro", "hy:home"])
        text, _ = screen("stats", kk_enabled=True)
        self.assertIn("Konturnaya Karta", text)
        self.assertIn("Michael Swarm", text)
        self.assertIn("в разработке", text)
        self.assertNotIn("Оба раздела находятся", text)
        for name in ("stats_game", "stats_macro"):
            text, markup = screen(name)
            self.assertIn("в разработке", text)
            self.assertEqual(actions(markup), ["hy:stats"])

    def test_profile_and_settings(self):
        _, markup = screen("profile")
        self.assertIn("hy:link", actions(markup))
        self.assertIn("hy:purchases_profile", actions(markup))
        _, markup = screen("profile", linked="123")
        self.assertNotIn("hy:link", actions(markup))
        _, markup = screen("settings", linked="123")
        self.assertIn("hy:unlink", actions(markup))
        self.assertIn("hy:data", actions(markup))
        self.assertEqual(actions(screen("purchases_profile")[1]), ["hy:profile"])

    def test_help_and_documents(self):
        _, markup = screen("help")
        self.assertEqual(actions(markup), ["hy:help_contact", "hy:faq", "hy:documents", "hy:home"])
        self.assertEqual(actions(screen("documents")[1]), ["hy:help"])


if __name__ == "__main__":
    unittest.main()
