"""Secrets must never reach a message, a log row or an admin panel."""
import unittest

from app.telegram import logbus
from app.telegram.security import REDACTED, redact, safe_error, scrub_mapping


class RedactionTests(unittest.TestCase):
    def test_telegram_token(self):
        self.assertNotIn('AAH', redact('token 123456789:AAHkq2Yd8_ZzzzzzzzzzzzzzzzzzzzzzzzzzzX'))

    def test_provider_key_shapes(self):
        for value in ('gsk_abcdefghijklmnopqrst', 'nvapi-abcdefghijklmnop',
                      'sk-abcdefghijklmnopqrst', 'AIzaSyAbcdefghijklmnopqrstuvwx'):
            self.assertIn(REDACTED, redact('key=' + value), value)

    def test_configured_keys_removed_even_without_pattern(self):
        self.assertNotIn('weirdkey123', redact('using weirdkey123 now', ['weirdkey123']))

    def test_keyvalue_forms(self):
        self.assertIn(REDACTED, redact('Authorization: Bearer abcdef123456'))
        self.assertIn(REDACTED, redact('api_key=abcdef123456'))

    def test_mapping_scrub_drops_sensitive_keys(self):
        out = scrub_mapping({'api_key': 'abc123456', 'model': 'kimi'})
        self.assertEqual(out['api_key'], REDACTED)
        self.assertEqual(out['model'], 'kimi')

    def test_safe_error_is_short_and_typed(self):
        text = safe_error(ValueError('token=abcdef123456 broke'))
        self.assertTrue(text.startswith('ValueError'))
        self.assertIn(REDACTED, text)

    def test_never_raises(self):
        class Bad:
            def __str__(self):
                raise RuntimeError('nope')
        self.assertEqual(redact(Bad()), REDACTED)


class LogBusTests(unittest.TestCase):
    def test_category_mapping(self):
        self.assertEqual(logbus.category_for('app.providers.router'), 'ai')
        self.assertEqual(logbus.category_for('app.telegram.bot'), 'telegram')
        self.assertEqual(logbus.category_for('app.sources.rss'), 'sources')
        self.assertEqual(logbus.category_for('random'), 'system')

    def test_handler_redacts_and_is_bounded(self):
        import logging
        handler = logbus.BotLogHandler(capacity=50, secrets=('supersecretvalue',))
        logger = logging.getLogger('app.providers.test')
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        try:
            logger.info('using supersecretvalue for request')
            for index in range(120):
                logger.info('line %d', index)
        finally:
            logger.removeHandler(handler)
        rows = handler.drain()
        self.assertLessEqual(len(rows), 50)
        self.assertTrue(all('supersecretvalue' not in row['message'] for row in rows))
        self.assertEqual(handler.drain(), [])

    def test_sqlalchemy_records_are_ignored(self):
        import logging
        handler = logbus.BotLogHandler()
        record = logging.LogRecord('sqlalchemy.engine', logging.INFO, __file__, 1,
                                   'SELECT 1', None, None)
        handler.emit(record)
        self.assertEqual(handler.drain(), [])

    def test_direct_event_capture(self):
        handler = logbus.BotLogHandler()
        handler.event('WARNING', 'admin banned user #4')
        rows = handler.drain()
        self.assertEqual(rows[0]['level'], 'WARNING')
        self.assertIn('banned', rows[0]['message'])


if __name__ == '__main__':
    unittest.main()
