import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from main import configuration_report, stars_mode


class StarsModeTests(unittest.TestCase):
    def test_default_and_supported_modes(self):
        for env, expected in [
            ({}, "off"), ({"STARS_MODE": "off"}, "off"),
            ({"STARS_MODE": "test"}, "test"),
            ({"STARS_MODE": " ON "}, "on"),
            ({"STARS_MODE": "live"}, "on"),
        ]:
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                self.assertEqual(stars_mode(), expected)

    def test_on_and_live_require_production_variables(self):
        for mode in ("on", "live"):
            out = io.StringIO()
            with self.subTest(mode=mode), patch.dict(os.environ, {"STARS_MODE": mode}, clear=True), patch("main.Path.exists", return_value=False), redirect_stdout(out):
                with self.assertRaises(SystemExit):
                    configuration_report()
            self.assertIn("PASS_SALES_APPROVED", out.getvalue())
            self.assertIn("PASS_PRICE_STARS", out.getvalue())
            self.assertIn("ROBLOX_OAUTH_CLIENT_ID", out.getvalue())

    def test_off_does_not_require_sales_settings(self):
        env = {"BOT_TOKEN": "dummy-token", "ROBLOX_GROUP_ID": "123", "ROBLOX_API_KEY": "dummy-key"}
        out = io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch("main.Path.exists", return_value=False), redirect_stdout(out):
            configuration_report()
        self.assertIn("Все обязательные переменные присутствуют", out.getvalue())
        self.assertNotIn("dummy-token", out.getvalue())
        self.assertNotIn("dummy-key", out.getvalue())


if __name__ == "__main__":
    unittest.main()
