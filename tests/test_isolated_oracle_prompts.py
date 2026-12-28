import unittest
from types import SimpleNamespace

from glorpinia_bot.features.eight_ball import EightBall
from glorpinia_bot.features.tarot import TarotReader
from glorpinia_bot.gemini_client import GeminiClient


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

    def test_isolated_gemini_response_skips_regular_context_pipeline(self):
        calls = []
        client = SimpleNamespace(
            _generate_isolated_response=lambda channel, prompt: calls.append((channel, prompt)) or "Resposta isolada.",
            _clean_response=lambda text: text.strip(),
        )

        response = GeminiClient.get_response(
            client,
            query="Prompt fechado do comando.",
            channel="canal",
            author="ana",
            memory_mgr=object(),
            recent_history=[{"timestamp": 0, "author": "x", "content": "RPG"}],
            injection_context={"user_tags": ["tag RPG"]},
            economy_context={"balance": -999},
            live_context={"lore": "lore"},
            isolated_prompt=True,
        )

        self.assertEqual(response, "@ana, Resposta isolada.")
        self.assertEqual(calls, [("canal", "Prompt fechado do comando.")])

    def test_isolated_gemini_system_author_does_not_get_mention_prefix(self):
        client = SimpleNamespace(
            _generate_isolated_response=lambda channel, prompt: "Leitura de tarô.",
            _clean_response=lambda text: text.strip(),
        )

        response = GeminiClient.get_response(
            client,
            query="Prompt fechado.",
            channel="canal",
            author="system",
            isolated_prompt=True,
        )

        self.assertEqual(response, "Leitura de tarô.")


if __name__ == "__main__":
    unittest.main()
