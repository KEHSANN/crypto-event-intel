"""News screen: every number on a button opens that event, or is not there."""
import unittest

from bot_fakes import ctx

from app.telegram import keyboards as kb
from app.telegram import views
from app.telegram.callbacks import CallbackCodec

CARDS = [
    {'event_id': 24, 'title': 'Nasdaq, BlackRock file for a new spot product',
     'event_type': 'REGULATION', 'importance': 5.0, 'alert_priority': 'NORMAL',
     'created_at': '2026-09-10T09:00:00'},
    {'event_id': 29, 'title': 'Bitcoin spot ETFs post third day of inflows',
     'event_type': 'ETF_FLOWS', 'importance': 6.0, 'alert_priority': 'HIGH',
     'created_at': '2026-09-10T08:00:00'},
    {'event_id': 28, 'title': 'Uniswap governance vote clears quorum',
     'event_type': 'REGULATION', 'importance': 4.0, 'alert_priority': 'LOW',
     'created_at': '2026-09-10T07:00:00'},
]
LOCKED = {'event_id': None, 'locked': True}


def flat(rows):
    return [(label, action, args) for row in rows for (label, action, args) in row]


class ButtonTests(unittest.TestCase):
    def test_every_event_button_opens_its_own_event(self):
        rows = kb.news_events(CARDS)
        self.assertEqual(len(rows), 3)
        for card, (button,) in zip(CARDS, rows):
            label, action, args = button
            self.assertEqual(action, 'ev')
            self.assertEqual(args, (str(card['event_id']),))
            self.assertIn(f'#{card["event_id"]}', label)

    def test_labels_are_meaningful_not_bare_numbers(self):
        for (label, _a, _g) in flat(kb.news_events(CARDS)):
            self.assertNotEqual(label.strip(), label.strip().split(' ')[0])
            self.assertTrue(len(label.strip()) > 4, label)
        self.assertIn('Nasdaq', kb.event_label(CARDS[0]))

    def test_no_event_button_without_an_event_to_open(self):
        rows = kb.news_events([LOCKED, dict(CARDS[0])])
        self.assertEqual(len(rows), 1)
        self.assertEqual(flat(rows)[0][2], ('24',))

    def test_missing_title_falls_back_to_the_event_class(self):
        label = kb.event_label({'event_id': 29, 'title': '', 'event_type': 'ETF_FLOWS'})
        self.assertIn('#29', label)
        self.assertNotEqual(label.strip(), '#29')

    def test_pagination_buttons_stay_pagination(self):
        rows = kb.news_pager(2, True)
        actions = flat(rows)
        self.assertEqual([(a, g) for _l, a, g in actions],
                         [('news', ('1',)), ('news', ('3',)), ('menu', ())])
        self.assertIn('Previous', actions[0][0])
        self.assertIn('Next', actions[1][0])

    def test_first_page_has_no_previous(self):
        labels = [label for label, _a, _g in flat(kb.news_pager(0, True))]
        self.assertFalse(any('Previous' in label for label in labels))

    def test_three_distinct_groups_event_pagination_dashboard(self):
        rows = kb.news_screen(CARDS, 1, True)
        self.assertEqual([len(row) for row in rows], [1, 1, 1, 2, 1])
        self.assertEqual([a for _l, a, _g in flat(rows)],
                         ['ev', 'ev', 'ev', 'news', 'news', 'menu'])
        # Event buttons first, navigation last: nothing is mixed into one row.
        for row in rows:
            actions = {a for _l, a, _g in row}
            self.assertEqual(len(actions), 1)

    def test_dashboard_button_is_always_present(self):
        for rows in (kb.news_screen(CARDS, 0, False), kb.news_screen([], 0, False),
                     kb.news_screen(CARDS, 3, True, action='crit')):
            self.assertIn('menu', [a for _l, a, _g in flat(rows)])

    def test_critical_screen_pages_with_its_own_action(self):
        rows = kb.news_screen(CARDS, 1, True, action='crit')
        self.assertEqual([(a, g) for _l, a, g in flat(rows)][3:5],
                         [('crit', ('0',)), ('crit', ('2',))])

    def test_buttons_fit_the_telegram_callback_limit(self):
        codec = CallbackCodec('test-token')
        for (_label, action, args) in flat(kb.news_screen(CARDS, 1, True)):
            self.assertLessEqual(len(codec.encode(action, *args).encode()), 64)

    def test_list_numbering_matches_the_page(self):
        text = views.news_page(CARDS, 'PRO', page=2, page_size=5)
        self.assertIn('11. ', text)
        self.assertIn('13. ', text)
        self.assertIn('Tap an event button', text)

    def test_locked_rows_are_counted_not_titled(self):
        text = views.news_page([LOCKED], 'NORMAL', page=0, locked_count=4, page_size=5)
        self.assertIn('4 important event(s)', text)
        self.assertNotIn('Nasdaq', text)


if __name__ == '__main__':
    unittest.main()
