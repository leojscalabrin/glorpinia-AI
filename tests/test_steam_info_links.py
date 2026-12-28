import unittest

from glorpinia_bot.features.steam_info import SteamInfo


class DummyBot:
    def __init__(self, can_send_link):
        self._can_send_link = can_send_link
        self.messages = []

    def can_send_steam_link(self, channel):
        return self._can_send_link

    def send_message(self, channel, message):
        self.messages.append((channel, message))


class SteamInfoLinkTests(unittest.TestCase):
    def test_appends_full_store_url_when_bot_is_vip(self):
        bot = DummyBot(True)
        feature = SteamInfo(bot)

        feature._send_result("channel", "glorp The Witcher 3", 292030)

        self.assertEqual(
            bot.messages,
            [("channel", "glorp The Witcher 3 | https://store.steampowered.com/app/292030/")],
        )

    def test_appends_full_store_url_when_non_vip_and_live_is_off(self):
        bot = DummyBot(True)
        feature = SteamInfo(bot)

        feature._send_result("channel", "glorp The Witcher 3", 292030)

        self.assertIn("https://store.steampowered.com/app/292030/", bot.messages[0][1])

    def test_omits_store_url_when_non_vip_and_live_is_on(self):
        bot = DummyBot(False)
        feature = SteamInfo(bot)

        feature._send_result("channel", "glorp The Witcher 3", 292030)

        self.assertEqual(bot.messages, [("channel", "glorp The Witcher 3")])

    def test_omits_store_url_when_permission_state_is_unknown(self):
        bot = DummyBot(False)
        feature = SteamInfo(bot)

        feature._send_result("channel", "glorp The Witcher 3", 292030)

        self.assertNotIn("https://store.steampowered.com/", bot.messages[0][1])


if __name__ == "__main__":
    unittest.main()
