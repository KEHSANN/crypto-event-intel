"""Alert presentation contract and UI rendering safety."""
import unittest
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

from app.telegram import formatters as fmt
from app.telegram.config import BotConfig
from app.telegram.subscription import subscription_state

NOW = datetime(2026, 9, 9, 12, 0, 0)


def event(**kw):
    base = dict(id=88, title='$320M Liquid Network Hack', event_type='SECURITY_INCIDENT',
                article_count=3, assets=['BTC'], importance=9.0, status='REPORTED',
                created_at=NOW, updated_at=NOW, sources=['coindesk', 'decrypt'])
    base.update(kw)
    return NS(**base)


def heavy(**kw):
    base = {
        'assets': {'BTC': {'direction': 'BEARISH', 'price_impact': 'HIGH', 'confidence': 0.62,
                           'horizon_minutes': 180, 'model_count': 1,
                           'mechanism': 'Forced selling of recovered collateral.',
                           'market_impact': 'Short term pressure on spot liquidity.',
                           'risks': 'Funds may be returned.'}},
        'verdict_summary': 'A bridge exploit removed a large amount of collateral.',
        'key_risks': ['Attribution is unconfirmed.'],
        'reported_facts': [{'article_id': 3, 'quote': 'Blockstream confirmed the incident.'}],
        'source_coverage': {'context_articles': 3, 'context_publishers': 2,
                            'context_urls': ['https://coindesk.com/story', 'https://decrypt.co/story']},
        'is_critical': True,
        'alert': {'priority': 'CRITICAL', 'score': 8.4,
                  'breakdown': {'importance': 9.0, 'novelty': 'NEW', 'price_impact': 'HIGH',
                                'event_type': 'SECURITY_INCIDENT'}},
    }
    base.update(kw)
    return base


def alert_text(data=None, raw=None):
    data = data or heavy()
    raw = raw or NS(title='<unsafe & title>', source='A', url='https://coindesk.com/story',
                    published_at=NOW - timedelta(hours=1))
    return fmt.format_alert(raw, event(), 'NEW', 'heavy', data, None, data,
                           {'importance': 9.0}, alert=data.get('alert'))


class AlertContractTests(unittest.TestCase):
    def test_severity_hierarchy_and_event_class_markers(self):
        text = alert_text()
        self.assertIn('🚨', text)
        self.assertIn('CRITICAL EVENT', text)
        self.assertIn('🔐', text)
        self.assertIn(fmt.HR, text)

    def test_importance_impact_and_priority_are_separate_lines(self):
        text = alert_text()
        self.assertIn('🔥 Importance: 9.0/10', text)
        self.assertIn('Alert: CRITICAL', text)
        self.assertIn('Price impact: HIGH', text)
        self.assertIn('Novelty: NEW', text)

    def test_no_fake_agreement_or_expected_number(self):
        text = alert_text()
        self.assertIn('Model Agreement: N/A (single model)', text)
        self.assertIn('Expected return: N/A', text)

    def test_fact_inference_separation_kept(self):
        text = alert_text()
        for label in ('Reported evidence', 'Hypothesized mechanism', 'model inference',
                      'Counter-risk'):
            self.assertIn(label, text)

    def test_percent_forecast_cannot_leak_into_prose(self):
        data = heavy()
        data['assets']['BTC']['mechanism'] = 'We predict -12% tomorrow.'
        self.assertNotIn('-12%', alert_text(data))

    def test_html_escaped_and_utf16_bounded(self):
        data = heavy()
        data['assets']['BTC']['mechanism'] = '<b>fake</b> & 🐻' * 200
        text = alert_text(data)
        self.assertLessEqual(fmt.units(text), 3850)
        self.assertNotIn('<b>fake</b>', text)
        raw = NS(title='<unsafe & title>', source='A', url='https://coindesk.com/story',
                 published_at=NOW)
        escaped = fmt.format_alert(raw, event(title=''), 'NEW', 'heavy', heavy(), None,
                                   heavy(), {'importance': 9.0})
        self.assertIn('&amp;', escaped)
        self.assertNotIn('<unsafe', escaped)

    def test_source_links_rendered(self):
        text = alert_text()
        self.assertIn('https://coindesk.com/story', text)
        self.assertIn('https://decrypt.co/story', text)

    def test_unknown_asset_scope_never_silences_the_event(self):
        data = heavy(assets={}, asset_scope='UNKNOWN')
        text = alert_text(data)
        self.assertIn('UNKNOWN', text)
        self.assertIn('Importance', text)

    def test_envelope_for_routing(self):
        data = heavy()
        envelope = fmt.build_envelope(event(), data, data['alert'], analysis_id=7, importance=9.0)
        self.assertEqual(envelope['priority'], 'CRITICAL')
        self.assertEqual(envelope['event_id'], 88)
        self.assertEqual(envelope['assets'], ['BTC'])
        self.assertEqual(envelope['direction'], 'BEARISH')
        self.assertEqual(envelope['analysis_id'], 7)
        self.assertTrue(envelope['is_critical'])

    def test_shorten_keeps_message_sendable(self):
        text, html_ok = fmt.shorten_for_telegram('<b>x</b>' + 'y' * 9000, 3900)
        self.assertFalse(html_ok)
        self.assertLessEqual(fmt.units(text), 3900)
        self.assertNotIn('<b>', text)


class PaginationTests(unittest.TestCase):
    def test_bounds(self):
        info = fmt.paginate(11, 1, 5)
        self.assertEqual((info.pages, info.offset, info.has_prev, info.has_next), (3, 0, False, True))
        self.assertEqual(fmt.paginate(11, 99, 5).page, 3)
        self.assertEqual(fmt.paginate(0, 1, 5).pages, 1)
        self.assertEqual(fmt.paginate(11, 'x', 5).page, 1)

    def test_read_more_split_is_lossless_enough(self):
        pages = fmt.split_pages('word ' * 2000, 1000)
        self.assertGreater(len(pages), 1)
        self.assertTrue(all(fmt.units(p) <= 1100 for p in pages))


class ScreenTests(unittest.TestCase):
    def test_dashboard_and_help(self):
        cfg = BotConfig.load(None)
        state = subscription_state({'plan': 'PRO', 'subscription_expires_at': NOW + timedelta(days=3)}, NOW)
        text = fmt.render_dashboard({'badge': 'PRO', 'alerts_today': 4, 'last_update': '2m ago'})
        self.assertIn('NeuroPulse', text)
        self.assertIn('Alerts today', text)
        self.assertIn('Importance ≠ Price Impact', fmt.render_help())
        self.assertIn('PRO', fmt.render_subscription(state, cfg.plan('PRO'),
                                                     list(cfg.plans.values())))

    def test_admin_screens_survive_empty_data(self):
        empty_page = fmt.paginate(0, 1, 5)
        self.assertIn('Admin', fmt.render_admin_home({}))
        self.assertIn('Users', fmt.render_admin_users({}))
        self.assertIn('No user', fmt.render_admin_user_list('All', [], empty_page))
        self.assertIn('LIVE SYSTEM', fmt.render_admin_live({}))
        self.assertIn('MODEL STATUS', fmt.render_admin_models([]))
        self.assertIn('No provider', fmt.render_admin_keys({}))
        self.assertIn('Nothing logged', fmt.render_admin_logs([], empty_page))
        self.assertIn('EVENTS', fmt.render_admin_events([], empty_page))
        self.assertIn('ALERT MONITOR', fmt.render_admin_alert_monitor({}))
        self.assertIn('Analytics', fmt.render_admin_analytics({}))
        self.assertIn('System', fmt.render_admin_system({}))

    def test_user_supplied_text_is_escaped_in_search_and_watchlist(self):
        text = fmt.render_search_results('<script>x</script>', [], fmt.paginate(0, 1, 5))
        self.assertNotIn('<script>', text)
        watch = fmt.render_watchlist([{'kind': 'KEYWORD', 'value': '<b>hack</b>', 'hits': 2}])
        self.assertNotIn('<b>hack</b>', watch)

    def test_log_rows_render_with_level_dots(self):
        rows = [{'created_at': NOW, 'level': 'ERROR', 'category': 'ai', 'message': 'provider HTTP 400'}]
        text = fmt.render_admin_logs(rows, fmt.paginate(1, 1, 5), level='ERRORS')
        self.assertIn('🔴', text)
        self.assertIn('provider HTTP 400', text)

    def test_relative_time(self):
        self.assertEqual(fmt.ago(NOW - timedelta(minutes=3), NOW), '3m ago')
        self.assertEqual(fmt.ago(None), '—')


if __name__ == '__main__':
    unittest.main()
