import unittest

from roblox_login import page


class OAuthReturnTests(unittest.TestCase):
    def test_success_page_returns_to_telegram_with_fallback(self):
        target = "https://t.me/MichaelSwarm_game?start=link_" + "a" * 43
        response = page("Вход завершён.", link=target)
        self.assertEqual(response.status, 200)
        self.assertIn(f'<meta http-equiv="refresh" content="1;url={target}">', response.text)
        self.assertIn(f'href="{target}" rel="noreferrer"', response.text)
        self.assertEqual(response.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_error_page_does_not_redirect(self):
        response = page("Ошибка.", status=400)
        self.assertEqual(response.status, 400)
        self.assertNotIn('http-equiv="refresh"', response.text)
        self.assertNotIn("t.me/", response.text)


if __name__ == "__main__":
    unittest.main()
