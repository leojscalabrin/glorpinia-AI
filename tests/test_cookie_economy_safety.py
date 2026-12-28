import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace

from glorpinia_bot.features.cookie_system import CookieSystem


class CookieEconomySafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self._cwd = os.getcwd()
        os.chdir(self.temp_dir.name)
        self.addCleanup(os.chdir, self._cwd)

        self.system = CookieSystem(None)
        self.system.bot = SimpleNamespace(
            auth=SimpleNamespace(bot_nick="glorpinia"),
            user_rpg=None,
        )

    def _set_balance(self, nick, amount):
        self.system._check_or_create_user(nick)
        with sqlite3.connect(self.system.db_path) as conn:
            conn.execute(
                "UPDATE user_cookies SET cookie_count = ? WHERE user_nick = ?",
                (amount, nick.lower()),
            )

    def test_remove_never_creates_negative_balance(self):
        self.system.add_cookies("ana", 12)
        removed = self.system.remove_cookies("ana", 500)

        self.assertEqual(removed, 12)
        self.assertEqual(self.system.get_cookies("ana"), 0)

    def test_remove_from_zero_or_negative_balance_is_blocked(self):
        self._set_balance("ana", -75)

        removed = self.system.remove_cookies("ana", 25)

        self.assertEqual(removed, 0)
        self.assertEqual(self.system.get_cookies("ana"), -75)

    def test_credits_allow_existing_negative_balance_to_recover(self):
        self._set_balance("ana", -75)

        self.assertTrue(self.system.add_cookies("ana", 20))
        self.assertEqual(self.system.get_cookies("ana"), -55)

        self.assertTrue(self.system.add_cookies("ana", 60))
        self.assertEqual(self.system.get_cookies("ana"), 5)

    def test_transfer_cannot_overdraw_or_transfer_from_negative_balance(self):
        self.system.add_cookies("ana", 30)

        self.assertFalse(self.system.transfer_cookies("ana", "bia", 31))
        self.assertEqual(self.system.get_cookies("ana"), 30)
        self.assertEqual(self.system.get_cookies("bia"), 0)

        self._set_balance("ana", -5)
        self.assertFalse(self.system.transfer_cookies("ana", "bia", 1))
        self.assertEqual(self.system.get_cookies("ana"), -5)

    def test_ai_take_is_limited_to_ten_percent_and_never_creates_debt(self):
        self.system.add_cookies("ana", 100)

        response = self.system.process_ai_response(
            "Uma pequena punição. [[COOKIE:TAKE:ana:999]]",
            current_user="ana",
        )

        self.assertEqual(self.system.get_cookies("ana"), 90)
        self.assertIn("(-10 🍪)", response)
        self.assertNotIn("999", response)

    def test_ai_take_is_blocked_when_ten_percent_is_less_than_one_cookie(self):
        self.system.add_cookies("ana", 9)

        response = self.system.process_ai_response(
            "Punição. [[COOKIE:TAKE:ana:1]]",
            current_user="ana",
        )

        self.assertEqual(self.system.get_cookies("ana"), 9)
        self.assertNotIn("🍪", response)

    def test_ai_take_is_blocked_when_balance_is_negative(self):
        self._set_balance("ana", -20)

        response = self.system.process_ai_response(
            "Punição. [[COOKIE:TAKE:ana:999]]",
            current_user="ana",
        )

        self.assertEqual(self.system.get_cookies("ana"), -20)
        self.assertNotIn("🍪", response)


if __name__ == "__main__":
    unittest.main()
