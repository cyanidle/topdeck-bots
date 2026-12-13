from __future__ import annotations

import unittest

from collectbot.config import Settings


class SettingsFromEnvTest(unittest.TestCase):
    def test_defaults(self):
        settings = Settings.from_env(env_file="/nonexistent/.env", environ={})
        self.assertEqual(settings.scan_stride, 2)
        self.assertEqual(settings.media_max_mb, 20)
        self.assertFalse(settings.remote)
        self.assertTrue(settings.cards_db_path.endswith("api/data/cards.sqlite3"))

    def test_api_url_switches_to_remote(self):
        settings = Settings.from_env(env_file="/nonexistent/.env",
                                     environ={"CARDS_API_URL": "https://mtg.example",
                                              "CARDS_API_TOKEN": "secret"})
        self.assertTrue(settings.remote)
        self.assertEqual(settings.source(), "https://mtg.example")

    def test_scan_stride_override(self):
        settings = Settings.from_env(env_file="/nonexistent/.env", environ={"SCAN_STRIDE": "1"})
        self.assertEqual(settings.scan_stride, 1)

    def test_bad_stride_fails_loudly(self):
        with self.assertRaises(ValueError):
            Settings.from_env(env_file="/nonexistent/.env", environ={"SCAN_STRIDE": "x"})
        with self.assertRaises(ValueError):
            Settings.from_env(env_file="/nonexistent/.env", environ={"SCAN_STRIDE": "0"})

    def test_secrets_are_redacted(self):
        settings = Settings.from_env(env_file="/nonexistent/.env",
                                     environ={"BOT_TOKEN": "secret", "CARDS_API_TOKEN": "api"})
        shown = settings.redacted()
        self.assertEqual(shown["bot_token"], "***")
        self.assertEqual(shown["cards_api_token"], "***")
