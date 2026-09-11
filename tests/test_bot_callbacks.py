"""Callback data: namespacing, validation and stale/malformed rejection."""
import unittest

from app.telegram import callbacks as cb


class PackParseTests(unittest.TestCase):
    def test_roundtrip(self):
        data = cb.pack(cb.NS_EVENT, 'view', 123)
        self.assertEqual(data, 'event:view:123')
        parsed = cb.parse(data)
        self.assertEqual(parsed.key, ('event', 'view'))
        self.assertEqual(parsed.arg_int(0), 123)

    def test_namespaced_actions_do_not_collide(self):
        self.assertNotEqual(cb.pack(cb.NS_ALERTS, 'latest', 1), cb.pack(cb.NS_ADMIN, 'latest', 1))

    def test_length_never_exceeds_telegram_limit(self):
        data = cb.pack(cb.NS_ADMIN, 'ulist', 'a' * 32, 'b' * 32, 'c' * 32)
        self.assertLessEqual(len(data.encode()), cb.MAX_BYTES)
        self.assertIsNotNone(cb.parse(data))

    def test_arguments_are_sanitised(self):
        self.assertEqual(cb.pack(cb.NS_EVENT, 'view', '12/3 drop table'), 'event:view:123droptable')

    def test_bad_namespace_or_action_rejected(self):
        with self.assertRaises(ValueError):
            cb.pack('Admin', 'home')
        with self.assertRaises(ValueError):
            cb.pack(cb.NS_ADMIN, 'HOME')

    def test_malformed_data_returns_none(self):
        for value in (None, '', 'x', 'unknown:home', 'admin', 'admin:HOME', 'a' * 80,
                      'event:view:' + 'x' * 40, 'event:view:1:2:3:4:5'):
            self.assertIsNone(cb.parse(value), value)

    def test_admin_namespace_flagged(self):
        self.assertTrue(cb.is_admin_namespace(cb.parse('admin:users').ns))
        self.assertFalse(cb.is_admin_namespace(cb.parse('alerts:latest:1').ns))

    def test_arg_int_clamped(self):
        parsed = cb.parse('alerts:latest:9999')
        self.assertEqual(parsed.arg_int(0, 1, minimum=1, maximum=500), 500)
        self.assertEqual(cb.parse('alerts:latest:abc').arg_int(0, 7), 7)
        self.assertEqual(cb.parse('alerts:latest').arg_int(0, 3), 3)


if __name__ == '__main__':
    unittest.main()
