import unittest
from types import SimpleNamespace

from glorpinia_bot.features.eight_ball import EightBall
from glorpinia_bot.features.tarot import TarotReader


class IsolatedOraclePromptTests(unittest.TestCase):
    def test_eight_ball_prompt_only_requests_magic_8_ball_style(self):
        prompt = EightBall(SimpleNamespace())._build_prompt({
            "author": "ana",
            "text": "Vou conseguir?",
        })

        self.assertIn("Magic 8-Ball", prompt)
        self.assertNotIn("IDENTIDADE RPG", prompt)
        self.assertNotIn("classe", prompt.lower())
        self.assertNotIn("nível", prompt.lower())
        self.assertNotIn("tags persistentes", prompt.lower())

    def test_tarot_prompt_uses_only_card_and_orientation(self):
        prompt = TarotReader._build_prompt("ana", "A Lua (INVERTIDO)")

        self.assertIn("A Lua (INVERTIDO)", prompt)
        self.assertIn("simbolismo tradicional", prompt)
        self.assertNotIn("IDENTIDADE RPG", prompt)
        self.assertNotIn("classe", prompt.lower())
        self.assertNotIn("tags persistentes", prompt.lower())

    def test_eight_ball_uses_isolated_generation_without_chat_context(self):
        calls = []
        bot = SimpleNamespace(
            training_logger=SimpleNamespace(log_interaction=lambda *args: None),
            gemini_client=SimpleNamespace(get_response=lambda **kwargs: calls.append(kwargs) or "@ana, É certo."),
            send_long_message=lambda *args: None,
            send_message=lambda *args: None,
        )

        EightBall(bot)._generate_response_thread("Vou conseguir?", "canal", "ana")

        self.assertTrue(calls[0].get("isolated_prompt"))
        self.assertNotIn("memory_mgr", calls[0])
        self.assertNotIn("live_context", calls[0])

    def test_tarot_uses_isolated_generation_without_chat_context(self):
        from unittest.mock import patch

        calls = []
        bot = SimpleNamespace(
            cookie_system=None,
            gemini_client=SimpleNamespace(get_response=lambda **kwargs: calls.append(kwargs) or "A mudança se aproxima."),
            send_message=lambda *args: None,
            send_long_message=lambda *args: None,
        )

        with patch("glorpinia_bot.features.tarot.time.sleep"), patch(
            "glorpinia_bot.features.tarot.random.choice",
            side_effect=["O Louco (0)", False],
        ):
            TarotReader(bot).read_fate("canal", "ana")

        self.assertTrue(calls[0].get("isolated_prompt"))
        self.assertNotIn("memory_mgr", calls[0])
        self.assertNotIn("live_context", calls[0])


if __name__ == "__main__":
    unittest.main()
