"""News-side fixes: one incident is one Event, and alerts stop depending on magnitude.

Dependency free. No provider or database access.
"""
import ast
import json
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

from app.pipeline import alert_policy
from app.pipeline.event_identity import (article_novelty, compatible, material_changes,
                                         select_match, strong_identity)
from app.pipeline.impact_policy import apply_policy, source_coverage, validate_impact
from app.telegram.formatter import format_alert

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.utcnow()
ARTICLES = [{'id': 1, 'title': 'Liquid funds returned.', 'content': 'Most of the stolen BTC came back.',
             'source': 'CoinDesk', 'url': 'https://coindesk.com/liquid'}]


def standalone_function(name):
    tree = ast.parse((ROOT/'app/pipeline/orchestrator.py').read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    scope = {'json': json, 'NOVELTY_ORDER': ['DUPLICATE', 'INCREMENTAL', 'NEW']}
    exec(compile(ast.Module(body=[node], type_ignores=[]), 'orchestrator', 'exec'), scope)
    return scope[name]


# The two headlines from the review, as the extractor would see them.
NEWS_ONE = {'event_type': 'SECURITY_INCIDENT', 'entity': 'Blockstream', 'assets': ['BTC'],
            'action': 'security_incident', 'target': 'Liquid', 'status': 'REPORTED',
            'summary': 'Blockstream says hackers stole 4,000 BTC from Liquid; 3,400 BTC returned.',
            'state': {'affected_protocol': 'Liquid', 'native_asset': 'BTC',
                      'stolen_native': 4000, 'recovered_native': 3400, 'unrecovered_native': 600},
            'key_claims': ['Hackers stole 4,000 BTC from Liquid.', '3,400 BTC has been returned.']}
NEWS_TWO = {'event_type': 'SECURITY_INCIDENT', 'entity': 'hackers', 'assets': ['BTC'],
            'action': 'security_incident', 'target': 'Liquid', 'status': 'REPORTED',
            'summary': 'Hackers behind the $320M Liquid heist returned $270M; some BTC outstanding.',
            'state': {'affected_protocol': 'Liquid', 'stolen_usd': 320000000,
                      'recovered_usd': 270000000},
            'key_claims': ['$270 million has been returned.']}
NEWS_THREE = {'event_type': 'SECURITY_INCIDENT', 'entity': 'US DOJ', 'assets': ['BTC'],
              'action': 'security_incident', 'target': 'Liquid heist suspects', 'status': 'REPORTED',
              'summary': 'DOJ charges two suspects over the Liquid exchange hack.',
              'state': {'affected_protocol': 'Liquid', 'stolen_usd': 318000000},
              'key_claims': ['Two suspects were charged.']}


MERGED = dict(NEWS_ONE, state=dict(NEWS_ONE['state'], stolen_usd=320000000,
                                   recovered_usd=270000000))


def event(facts, ident=77, model='embed:3', vector=(1, 0, 0), first=None, last=None):
    return NS(id=ident, title=facts['summary'], event_type=facts['event_type'],
              entity=facts['entity'], action=facts['action'], target=facts['target'],
              assets=facts['assets'], state=facts['state'], key_claims=facts['key_claims'],
              status=facts['status'], embedding=list(vector), created_at=first or NOW,
              updated_at=last or NOW, _first_published_at=first or NOW,
              _last_published_at=last or first or NOW, _embedding_model_key=model,
              article_count=1, importance=8)


class OneIncidentOneEventTests(unittest.TestCase):
    def test_usd_story_and_btc_story_are_the_same_incident(self):
        # Different units, different entities, no shared exact amount: the
        # recovery share (3400/4000 vs 270/320) anchors the identity.
        self.assertTrue(compatible(NEWS_TWO, NEWS_ONE))
        self.assertTrue(strong_identity(NEWS_TWO, NEWS_ONE))
        found, _, why = select_match(NEWS_TWO, [event(NEWS_ONE)], [0, 1, 0], 'embed:3',
                                     NOW+timedelta(hours=5), 24, .85, 168)
        self.assertEqual(found.id, 77)
        self.assertEqual(why, 'structured identity')

    def test_follow_up_after_the_short_window_still_joins_the_incident(self):
        # State accumulated from both earlier articles, as the repository stores it.
        e = event(MERGED, first=NOW-timedelta(days=3), last=NOW-timedelta(hours=6))
        found, _, why = select_match(NEWS_THREE, [e], [0, 1, 0], 'embed:3', NOW, 24, .85, 168)
        self.assertEqual(found.id, 77)
        self.assertEqual(why, 'structured identity')

    def test_shared_protocol_alone_does_not_reach_across_the_long_window(self):
        # Without a quantity anchor on either side the short window still applies.
        e = event(NEWS_ONE, first=NOW-timedelta(days=3), last=NOW-timedelta(hours=6))
        self.assertIsNone(select_match(NEWS_THREE, [e], [0, 1, 0], 'embed:3', NOW, 24, .85, 168)[0])

    def test_stale_incident_without_recent_coverage_does_not_absorb_news(self):
        e = event(MERGED, first=NOW-timedelta(days=3), last=NOW-timedelta(days=3))
        self.assertIsNone(select_match(NEWS_THREE, [e], [0, 1, 0], 'embed:3', NOW, 24, .85, 168)[0])

    def test_strong_window_is_opt_in_only(self):
        e = event(MERGED, first=NOW-timedelta(days=3), last=NOW-timedelta(hours=6))
        self.assertIsNone(select_match(NEWS_THREE, [e], [0, 1, 0], 'embed:3', NOW, 24, .85)[0])

    def test_other_protocol_hack_with_similar_numbers_does_not_merge(self):
        other = dict(NEWS_TWO, entity='Curve', target='Curve',
                     state=dict(NEWS_TWO['state'], affected_protocol='Curve'))
        self.assertFalse(compatible(other, NEWS_ONE))

    def test_unnamed_protocol_needs_a_quantity_anchor(self):
        vague = {'event_type': 'SECURITY_INCIDENT', 'entity': 'unknown hackers', 'assets': [],
                 'action': 'security_incident', 'target': 'a DeFi protocol', 'status': 'REPORTED',
                 'summary': 'Hackers drained a protocol.', 'state': {}, 'key_claims': []}
        self.assertFalse(strong_identity(vague, NEWS_ONE))

    def test_novelty_is_computed_on_the_event_not_guessed(self):
        self.assertEqual(article_novelty('NEW', {}), 'NEW')
        self.assertEqual(article_novelty('UPDATE', {'recovered_usd': {'old': None, 'new': 270000000}}),
                         'INCREMENTAL')
        self.assertEqual(article_novelty('DUPLICATE', {}), 'DUPLICATE')
        self.assertEqual(article_novelty('UPDATE', {'location': {'old': None, 'new': 'US'}}), 'DUPLICATE')
        self.assertIn('stolen_native', material_changes({'stolen_native': {'old': None, 'new': 4000}}))

    def test_event_novelty_prefers_identity_over_model_opinion(self):
        f = standalone_function('event_novelty')
        self.assertEqual(f('NEW', ['DUPLICATE']), 'DUPLICATE')
        self.assertEqual(f('INCREMENTAL', ['NEW', 'DUPLICATE']), 'NEW')
        self.assertEqual(f('STALE', ['NEW']), 'STALE')


def heavy(price_impact='LOW', assets=True, novelty='NEW', critical=False, importance=None):
    rows = {}
    if assets:
        rows['BTC'] = {'asset': 'BTC', 'relation': 'DIRECT', 'direction': 'BEARISH',
                       'price_impact': price_impact, 'magnitude': price_impact, 'confidence': .6,
                       'horizon_minutes': 360}
    out = {'assets': rows, 'novelty': novelty, 'is_critical': critical,
           'asset_scope': 'KNOWN' if assets else 'UNKNOWN'}
    if importance is not None:
        out['event_importance'] = importance
    return out


class AlertPolicyTests(unittest.TestCase):
    def test_important_hack_alerts_even_with_low_price_impact(self):
        d = alert_policy.decide(heavy(), 'EXCHANGE_HACK', 9)
        self.assertTrue(d.send)
        self.assertIn(d.priority, {'HIGH', 'CRITICAL'})
        self.assertEqual(d.breakdown['price_impact'], 'LOW')

    def test_routine_low_impact_incremental_news_stays_quiet(self):
        d = alert_policy.decide(heavy(novelty='INCREMENTAL'), 'OTHER', 4,
                                is_new_event=False, material_changes=['count'])
        self.assertFalse(d.send)
        self.assertEqual(d.priority, 'NONE')

    def test_unknown_assets_do_not_silence_an_important_event(self):
        d = alert_policy.decide(heavy(assets=False), 'SECURITY_INCIDENT', 7)
        self.assertTrue(d.send)
        self.assertEqual(d.breakdown['asset_scope'], 'UNKNOWN')

    def test_unknown_price_impact_scores_above_low(self):
        low = alert_policy.decide(heavy('LOW'), 'WHALE_MOVEMENT', 6).score
        unknown = alert_policy.decide(heavy('UNKNOWN'), 'WHALE_MOVEMENT', 6).score
        medium = alert_policy.decide(heavy('MEDIUM'), 'WHALE_MOVEMENT', 6).score
        self.assertLess(low, unknown)
        self.assertLess(unknown, medium)

    def test_institutional_purchase_is_policy_dependent(self):
        default = alert_policy.decide(heavy(), 'INSTITUTIONAL_ADOPTION', 8)
        self.assertEqual(default.priority, 'NORMAL')
        self.assertTrue(default.send)
        self.assertFalse(alert_policy.decide(heavy(), 'INSTITUTIONAL_ADOPTION', 8,
                                             min_priority='HIGH').send)

    def test_stale_and_priced_in_never_alert_on_their_own(self):
        self.assertFalse(alert_policy.decide(heavy('HIGH', novelty='STALE'), 'EXCHANGE_HACK', 9).send)
        self.assertFalse(alert_policy.decide(heavy('HIGH', novelty='ALREADY_PRICED'),
                                            'EXCHANGE_HACK', 9, min_priority='NORMAL').send)

    def test_repeat_coverage_needs_new_information(self):
        quiet = alert_policy.decide(heavy(), 'EXCHANGE_HACK', 9, is_new_event=False,
                                    material_changes=[], last_alert={'priority': 'HIGH'})
        self.assertFalse(quiet.send)
        loud = alert_policy.decide(heavy(), 'EXCHANGE_HACK', 9, is_new_event=False,
                                   material_changes=['recovered_usd'], last_alert={'priority': 'HIGH'})
        self.assertTrue(loud.send)

    def test_escalation_reopens_a_known_event(self):
        d = alert_policy.decide(heavy('EXTREME'), 'EXCHANGE_HACK', 9, is_new_event=False,
                                material_changes=[], last_alert={'priority': 'NORMAL'})
        self.assertTrue(d.send)

    def test_analyst_critical_flag_lifts_priority(self):
        d = alert_policy.decide(heavy(novelty='INCREMENTAL', critical=True), 'OTHER', 5)
        self.assertEqual(d.priority, 'HIGH')

    def test_importance_and_impact_are_reported_separately(self):
        d = alert_policy.decide(heavy(importance=9), 'EXCHANGE_HACK', 9)
        self.assertEqual(d.breakdown['importance'], 9)
        self.assertEqual(d.breakdown['price_impact'], 'LOW')
        self.assertIn('policy_version', d.as_dict())


class GateTests(unittest.TestCase):
    def test_critical_class_reaches_analysis_below_the_normal_floor(self):
        action = standalone_function('evidence_action')
        self.assertEqual(action('NEW', False, 6, 7), 'EVIDENCE_ONLY')
        self.assertEqual(action('NEW', False, 6, 7, 'EXCHANGE_HACK', ['EXCHANGE_HACK'], 5), 'ANALYZE')
        self.assertEqual(action('NEW', False, 4, 7, 'EXCHANGE_HACK', ['EXCHANGE_HACK'], 5), 'EVIDENCE_ONLY')
        self.assertEqual(action('NEW', False, 6, 7, 'PARTNERSHIP', ['EXCHANGE_HACK'], 5), 'EVIDENCE_ONLY')


class ContractTests(unittest.TestCase):
    def base(self, **over):
        d = {'is_critical': False, 'novelty': 'NEW', 'verdict_summary': 'Local trust impact.',
             'cross_check_notes': 'Only supplied articles.', 'key_risks': [],
             'reported_facts': [], 'assets': []}
        d.update(over)
        return d

    def asset(self, **over):
        a = {'asset': 'BTC', 'relation': 'DIRECT', 'direction': 'NEUTRAL', 'price_impact': 'UNKNOWN',
             'expected_move_pct': None, 'confidence': .4, 'horizon_minutes': 360,
             'causality': 'SENTIMENT', 'mechanism': 'Unclear.', 'market_impact': 'Unclear.',
             'risks': 'Unclear.', 'spillover_evidence': []}
        a.update(over)
        return a

    def test_unknown_price_impact_is_a_valid_answer(self):
        d = self.base(assets=[self.asset()], event_importance=8, asset_scope='KNOWN')
        self.assertIs(validate_impact(d), d)

    def test_importance_out_of_range_rejected(self):
        with self.assertRaises(ValueError):
            validate_impact(self.base(event_importance=11, assets=[self.asset()]))

    def test_empty_assets_becomes_unknown_scope_not_silence(self):
        out = apply_policy(self.base(event_importance=7), 'one:model',
                           {'type': 'SECURITY_INCIDENT', 'entity': 'Liquid', 'target': 'Liquid'},
                           ARTICLES, source_coverage(ARTICLES))
        self.assertEqual(out['asset_scope'], 'UNKNOWN')
        self.assertEqual(out['event_importance'], 7)
        self.assertIn('unknown_asset_note', out)

    def test_spillover_override_does_not_touch_importance(self):
        d = self.base(assets=[self.asset(price_impact='HIGH', direction='BEARISH')], event_importance=9)
        out = apply_policy(d, 'one:model', {'type': 'SECURITY_INCIDENT', 'entity': 'Liquid',
                                            'target': 'Liquid', 'state': {'affected_protocol': 'Liquid'}},
                           ARTICLES, source_coverage(ARTICLES))
        self.assertEqual(out['assets']['BTC']['price_impact'], 'LOW')
        self.assertEqual(out['event_importance'], 9)

    def test_alert_reports_importance_impact_and_priority_separately(self):
        out = apply_policy(self.base(assets=[self.asset(price_impact='LOW', direction='BEARISH')],
                                     event_importance=9), 'one:model',
                           {'type': 'EXCHANGE_HACK', 'entity': 'Liquid', 'target': 'Liquid'},
                           ARTICLES, source_coverage(ARTICLES))
        decision = alert_policy.decide(out, 'EXCHANGE_HACK', 9)
        text = format_alert(NS(title='t', source='A', url='https://coindesk.com/liquid'),
                            NS(id=77, title='Liquid hack', event_type='EXCHANGE_HACK', article_count=2),
                            'UPDATE', 'heavy', out, None, out, {'importance': 9},
                            alert=decision.as_dict())
        self.assertIn('Importance: 9.0/10', text)
        self.assertIn('Price impact: LOW', text)
        self.assertIn('Alert priority: ', text)

    def test_unknown_exposure_is_visible_in_the_alert(self):
        out = apply_policy(self.base(event_importance=8), 'one:model',
                           {'type': 'SECURITY_INCIDENT', 'entity': 'Liquid'}, ARTICLES,
                           source_coverage(ARTICLES))
        text = format_alert(NS(title='t', source='A', url='https://coindesk.com/liquid'),
                            NS(id=77, title='Theft', event_type='SECURITY_INCIDENT', article_count=1),
                            'NEW', 'heavy', out, None, out, {'importance': 8},
                            alert=alert_policy.decide(out, 'SECURITY_INCIDENT', 8).as_dict())
        self.assertIn('Asset exposure: UNKNOWN', text)


if __name__ == '__main__':
    unittest.main()
