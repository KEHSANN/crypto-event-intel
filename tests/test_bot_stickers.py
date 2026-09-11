"""Sticker system: conservative, configurable, crash-free."""
import os
import unittest

from app.telegram import stickers
from app.telegram.config import BotConfig


def config(**env):
    for key, value in env.items():
        os.environ[key] = value
    cfg = BotConfig.load(None)
    for key in env:
        os.environ.pop(key, None)
    return cfg


class SlotTests(unittest.TestCase):
    def test_only_major_events_get_a_slot(self):
        self.assertIsNone(stickers.choose_slot({'priority': 'NORMAL'}))
        self.assertIsNone(stickers.choose_slot({'priority': 'HIGH'}))
        self.assertIsNone(stickers.choose_slot({}))

    def test_semantic_slot_selection(self):
        self.assertEqual(stickers.choose_slot({'priority': 'CRITICAL',
                                               'event_type': 'EXCHANGE_HACK'}),
                         stickers.SLOT_CRITICAL_SECURITY)
        self.assertEqual(stickers.choose_slot({'priority': 'CRITICAL', 'event_type': 'MACRO',
                                               'direction': 'BULLISH', 'price_impact': 'HIGH'}),
                         stickers.SLOT_MAJOR_BULLISH)
        self.assertEqual(stickers.choose_slot({'priority': 'CRITICAL', 'event_type': 'MACRO',
                                               'direction': 'BEARISH', 'price_impact': 'EXTREME'}),
                         stickers.SLOT_MAJOR_BEARISH)
        self.assertEqual(stickers.choose_slot({'priority': 'CRITICAL', 'event_type': 'MACRO'}),
                         stickers.SLOT_BREAKING)


class ConfigTests(unittest.TestCase):
    def test_disabled_by_default(self):
        cfg = config()
        self.assertIsNone(stickers.sticker_for({'priority': 'CRITICAL',
                                                'event_type': 'EXCHANGE_HACK'}, cfg))

    def test_enabled_with_configured_file_id(self):
        cfg = config(BOT_STICKERS_ENABLED='true', BOT_STICKER_CRITICAL_SECURITY='CAACfileid')
        self.assertEqual(stickers.sticker_for({'priority': 'CRITICAL',
                                               'event_type': 'EXCHANGE_HACK'}, cfg), 'CAACfileid')

    def test_missing_file_id_returns_none_instead_of_crashing(self):
        cfg = config(BOT_STICKERS_ENABLED='true', BOT_STICKER_BREAKING='X')
        self.assertIsNone(stickers.sticker_for({'priority': 'CRITICAL',
                                                'event_type': 'EXCHANGE_HACK'}, cfg))
        self.assertIsNone(stickers.sticker_for({'priority': 'CRITICAL'}, None))

    def test_bulk_mapping_env(self):
        cfg = config(BOT_STICKERS_ENABLED='yes', BOT_STICKERS='breaking=AAA,major_bullish=BBB')
        self.assertEqual(cfg.sticker('breaking'), 'AAA')
        self.assertEqual(cfg.sticker('major_bullish'), 'BBB')

    def test_no_sticker_id_is_hardcoded(self):
        source = open('app/telegram/stickers.py', encoding='utf-8').read()
        self.assertNotIn('CAAC', source)


if __name__ == '__main__':
    unittest.main()
