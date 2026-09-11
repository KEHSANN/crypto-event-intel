"""Search UX: a state, not a syntax. No angle brackets anywhere."""
import unittest

from bot_fakes import FakeRepo, Settings, ctx

from app.telegram import search_input, ui_state, views
from app.telegram import keyboards as kb
from app.telegram.service import (SCREEN_CANCELLED, SCREEN_HINT, SCREEN_IGNORED, SCREEN_LOCKED,
                                  SCREEN_RESULTS, SCREEN_SEARCH, BotService)


def service(repo=None):
    return BotService(Settings(), repo or FakeRepo())


class ParseTests(unittest.TestCase):
    def test_plain_text_is_a_query(self):
        for text in ('BTC', 'Ethereum ETF approval', 'Bitcoin hack', 'Solana', 'BlackRock ETF'):
            parsed = search_input.parse(text)
            self.assertTrue(parsed.is_search, text)
            self.assertEqual(parsed.query, text)

    def test_no_angle_brackets_are_required_or_taught(self):
        self.assertTrue(search_input.parse('BTC').is_search)
        # Still tolerated, never demanded.
        self.assertEqual(search_input.parse('<BTC>').query, 'BTC')
        for text in (views.search_prompt(), views.search_hint(), views.search_locked(),
                     views.chat_nudge(), views.help_text('PRO'), views.help_text('NORMAL'),
                     views.dashboard(ctx('PRO')), views.upgrade()):
            self.assertNotIn('&lt;', text)
            self.assertNotIn('your query', text)

    def test_empty_and_oversized_are_rejected(self):
        self.assertEqual(search_input.parse('   ').status, search_input.EMPTY)
        self.assertEqual(search_input.parse('\n\t ').status, search_input.EMPTY)
        self.assertEqual(search_input.parse('x'*(search_input.MAX_LENGTH+1)).status,
                         search_input.TOO_LONG)
        self.assertTrue(search_input.parse('x'*search_input.MAX_LENGTH).is_search)

    def test_commands_are_never_queries(self):
        self.assertFalse(search_input.parse('/start').is_search)


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.repo = FakeRepo()
        self.svc = service(self.repo)
        self.user = ctx('PRO')

    def test_button_opens_the_input_state(self):
        screen = self.svc.search_open(self.user)
        self.assertEqual(screen.kind, SCREEN_SEARCH)
        self.assertTrue(self.svc.awaiting_search(self.user))
        self.assertEqual(self.repo.search_calls, [])

    def test_next_message_becomes_the_query(self):
        self.svc.search_open(self.user)
        screen = self.svc.search_message(self.user, 'BTC')
        self.assertEqual(screen.kind, SCREEN_RESULTS)
        self.assertEqual([c['term'] for c in self.repo.search_calls], ['BTC'])

    def test_multiword_query_reaches_the_backend_verbatim(self):
        for term in ('Ethereum ETF approval', 'Bitcoin hack'):
            self.svc.search_open(self.user)
            self.svc.search_message(self.user, term)
        self.assertEqual([c['term'] for c in self.repo.search_calls],
                         ['Ethereum ETF approval', 'Bitcoin hack'])

    def test_text_without_the_state_never_searches(self):
        for text in ('BTC', 'hello', 'thanks!', 'is bitcoin up today?', '<BTC>'):
            self.assertEqual(self.svc.search_message(self.user, text).kind, SCREEN_IGNORED)
        self.assertEqual(self.repo.search_calls, [])

    def test_state_is_cleared_after_one_search(self):
        self.svc.search_open(self.user)
        self.svc.search_message(self.user, 'BTC')
        self.assertFalse(self.svc.awaiting_search(self.user))
        self.assertEqual(self.svc.search_message(self.user, 'ETH').kind, SCREEN_IGNORED)
        self.assertEqual(len(self.repo.search_calls), 1)

    def test_empty_message_asks_again_and_keeps_the_state(self):
        self.svc.search_open(self.user)
        screen = self.svc.search_message(self.user, '   ')
        self.assertEqual(screen.kind, SCREEN_HINT)
        self.assertTrue(self.svc.awaiting_search(self.user))
        self.assertEqual(self.repo.search_calls, [])
        self.assertEqual(self.svc.search_message(self.user, 'BTC').kind, SCREEN_RESULTS)

    def test_oversized_message_asks_again(self):
        self.svc.search_open(self.user)
        screen = self.svc.search_message(self.user, 'x'*500)
        self.assertEqual(screen.kind, SCREEN_HINT)
        self.assertTrue(self.svc.awaiting_search(self.user))
        self.assertEqual(self.repo.search_calls, [])

    def test_cancel_clears_the_state(self):
        self.svc.search_open(self.user)
        screen = self.svc.search_cancel(self.user)
        self.assertEqual(screen.kind, SCREEN_CANCELLED)
        self.assertFalse(self.svc.awaiting_search(self.user))
        self.assertEqual(self.svc.search_message(self.user, 'BTC').kind, SCREEN_IGNORED)
        self.assertEqual(self.repo.search_calls, [])

    def test_cancel_button_is_offered_while_waiting(self):
        rows = self.svc.search_open(self.user).keyboard
        actions = [(label, action, args) for row in rows for (label, action, args) in row]
        self.assertIn(('search', ('cancel',)), [(a, g) for _l, a, g in actions])

    def test_state_expires_instead_of_swallowing_a_later_message(self):
        clock = [0.0]
        svc = BotService(Settings(), self.repo,
                         states=ui_state.UiStateStore(ttl_seconds=60, clock=lambda: clock[0]))
        svc.search_open(self.user)
        clock[0] = 3600.0
        self.assertEqual(svc.search_message(self.user, 'BTC').kind, SCREEN_IGNORED)
        self.assertEqual(self.repo.search_calls, [])

    def test_search_state_is_per_user(self):
        other = ctx('PRO', user_id=2)
        self.svc.search_open(self.user)
        self.assertEqual(self.svc.search_message(other, 'BTC').kind, SCREEN_IGNORED)
        self.assertTrue(self.svc.awaiting_search(self.user))

    def test_normal_plan_is_never_searched_for(self):
        normal = ctx('NORMAL', user_id=3)
        self.assertEqual(self.svc.search_open(normal).kind, SCREEN_LOCKED)
        self.assertFalse(self.svc.awaiting_search(normal))
        self.assertEqual(self.svc.search_message(normal, 'BTC').kind, SCREEN_IGNORED)
        self.assertEqual(self.repo.search_calls, [])

    def test_backend_contract_is_unchanged(self):
        self.svc.search_open(self.user)
        self.svc.search_message(self.user, 'BTC')
        call = self.repo.search_calls[0]
        self.assertEqual(call['tiers'], ('PUBLIC', 'PRO_ONLY'))
        self.assertEqual(call['limit'], self.svc.page_size)
        self.assertEqual(call['days'], Settings.bot_search_max_age_days)

    def test_slash_search_with_argument_still_works(self):
        screen = self.svc.run_search(self.user, 'BTC')
        self.assertEqual(screen.kind, SCREEN_RESULTS)
        self.assertEqual(self.repo.search_calls[0]['term'], 'BTC')


if __name__ == '__main__':
    unittest.main()
