"""No provider requests. Dependency-free tests plus real-DB tests when installed."""
import ast
import asyncio
import copy
import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from datetime import datetime, timedelta, timezone

from app.pipeline.event_identity import (article_identity, canonical_facts, compatible, cosine,
    event_facts, family, near_number, protected_status, select_match, strong_identity, utc)
from app.pipeline.batch_triage import validate_item, decode_items, BatchTriage
from app.pipeline.stage0_dedup import Stage0
from app.pipeline.impact_policy import (validate_impact, apply_policy, price_rows, source_coverage,
    matched_quotes)
from app.pipeline.stage_heavy import HeavyAnalysis
from app.telegram.formatter import format_alert

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.utcnow()


def facts(**overrides):
    f = {'event_type': 'SECURITY_INCIDENT', 'entity': 'Cronos', 'assets': ['CRO'],
         'action': 'security_incident', 'target': 'Tectonic', 'status': 'REPORTED',
         'summary': 'Cronos rollback after Tectonic exploit recovered funds.',
         'state': {'affected_protocol': 'Tectonic', 'recovered_usd': 111200000,
                   'borrowed_usd': 120400000, 'unrecovered_usd': 9190000},
         'key_claims': ['Cronos recovered $111.2 million after a Tectonic exploit.']}
    f.update(overrides)
    return f


def event(f=None, ident=66, model='embed:3', vector=None):
    f = f or facts()
    return NS(id=ident, title=f['summary'], event_type=f['event_type'], entity=f['entity'],
              action=f['action'], target=f['target'], assets=f['assets'], state=f['state'],
              key_claims=f['key_claims'], status=f['status'], embedding=vector or [1, 0, 0],
              created_at=NOW, updated_at=NOW, _first_published_at=NOW,
              _embedding_model_key=model, article_count=2, importance=8)


def item():
    return {'id': '1', 'decision': 'KEEP', 'importance': 8, 'reason': 'material incident', 'facts': facts()}


def impact():
    return {'is_critical': False, 'novelty': 'NEW', 'verdict_summary': 'Possible local trust impact.',
            'cross_check_notes': 'Only supplied articles checked.', 'key_risks': ['Recovery could offset loss.'],
            'reported_facts': [{'article_id': 1, 'quote': 'Cronos recovered funds.'}],
            'assets': [{'asset': 'CRO', 'relation': 'DIRECT', 'direction': 'BEARISH', 'magnitude': 'HIGH',
                        'expected_move_pct': {'min': -12, 'max': -2}, 'confidence': .72,
                        'horizon_minutes': 360, 'causality': 'FUNDAMENTAL',
                        'mechanism': 'Trust concerns may reduce demand.',
                        'market_impact': 'Potential bearish sentiment, not measured selling.',
                        'risks': 'Recovery could mitigate losses.', 'spillover_evidence': []}]}

ARTICLES = [{'id': 1, 'title': 'Cronos recovered funds.', 'content': 'A rollback followed the exploit.',
             'source': 'CoinDesk', 'url': 'https://coindesk.com/story'},
            {'id': 2, 'title': 'Cronos erased transactions.', 'content': 'The Tectonic exploit was reversed.',
             'source': 'Decrypt', 'url': 'https://decrypt.co/story'}]


def standalone_function(name):
    """Load actual pure helper without importing network clients; not an E2E test."""
    tree = ast.parse((ROOT/'app/pipeline/orchestrator.py').read_text())
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    import hashlib
    scope = {'hashlib': hashlib, 'json': json, 'POLICY_VERSION': 'test'}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT/'app/pipeline/orchestrator.py'), 'exec'), scope)
    return scope[name]


class IdentityTests(unittest.TestCase):
    def test_rollback_cause_overrides_upgrade(self):
        self.assertEqual(canonical_facts(facts(event_type='PROTOCOL_UPGRADE'))['event_type'], 'SECURITY_INCIDENT')

    def test_planned_upgrade_not_hack(self):
        f = facts(event_type='PROTOCOL_UPGRADE', summary='Scheduled upgrade prevents exploit attacks.',
                  action='scheduled_upgrade', key_claims=[])
        self.assertEqual(canonical_facts(f)['event_type'], 'PROTOCOL_UPGRADE')

    def test_no_exploit_not_security(self):
        f = facts(event_type='PROTOCOL_UPGRADE', summary='No exploit occurred; rollback simulation only.',
                  action='upgrade', key_claims=[])
        self.assertEqual(canonical_facts(f)['event_type'], 'PROTOCOL_UPGRADE')

    def test_66_72_cluster_different_headlines_type_action(self):
        e = event(facts(event_type='PROTOCOL_UPGRADE', action='rollback_to_recover',
            summary='Cronos executes controversial blockchain rollback to recover crypto worth $111 million'))
        f = facts(action='erased_transactions',
            summary='Cronos Erased Two Hours of Transactions to Reverse $111 Million DeFi Exploit')
        found, sim, why = select_match(f, [e], [0, 1, 0], 'embed:3', NOW+timedelta(hours=4), 24, .85)
        self.assertEqual(found.id, 66)
        self.assertEqual(why, 'structured identity')

    def test_semantic_path_handles_missing_role_amounts(self):
        f, old = facts(state={}), facts(state={}, action='rollback_recover')
        e = event(old, vector=[1, 0, 0])
        found, _, _ = select_match(f, [e], [.9, .4358899, 0], 'embed:3', NOW, 24, .85)
        self.assertEqual(found.id, 66)

    def test_different_protocols_do_not_merge(self):
        other = facts(state={'affected_protocol': 'OtherProtocol', 'recovered_usd': 111200000})
        self.assertFalse(compatible(other, facts()))

    def test_different_incident_dates_do_not_merge(self):
        a, b = facts(), facts()
        a['state']['incident_date'], b['state']['incident_date'] = '2026-09-07', '2026-09-08'
        self.assertFalse(compatible(a, b))

    def test_different_incident_ids_do_not_merge(self):
        a, b = facts(), facts()
        a['state']['incident_id'], b['state']['incident_id'] = '0xAAA', '0xBBB'
        self.assertFalse(compatible(a, b))

    def test_generic_amount_not_an_incident_identifier(self):
        a = facts(state={'amount_usd': 111000000})
        self.assertFalse(strong_identity(a, a))

    def test_monetary_roles_not_interchangeable(self):
        a = facts(state={'affected_protocol': 'Tectonic', 'recovered_usd': 111000000})
        b = facts(state={'affected_protocol': 'Tectonic', 'stolen_usd': 111000000})
        self.assertFalse(strong_identity(a, b))

    def test_vector_model_change_needs_structured_evidence(self):
        f = facts(state={})
        e = event(f, model='old:3')
        self.assertIsNone(select_match(f, [e], [1, 0, 0], 'new:3', NOW, 24, .85)[0])

    def test_structured_identity_survives_model_change(self):
        self.assertIsNotNone(select_match(facts(), [event(model='old:3')], [1, 0], 'new:2', NOW, 24, .85)[0])

    def test_repeated_story_does_not_extend_identity_window(self):
        e = event()
        e._first_published_at = NOW-timedelta(days=2)
        e.updated_at = NOW
        self.assertIsNone(select_match(facts(), [e], [1, 0, 0], 'embed:3', NOW, 24, .85)[0])

    def test_ambiguous_existing_duplicates_left_for_review(self):
        found, _, why = select_match(facts(), [event(ident=66), event(ident=72)], [1, 0, 0], 'embed:3', NOW, 24, .85)
        self.assertIsNone(found)
        self.assertIn('ambiguous', why)

    def test_zero_and_nonfinite_vectors(self):
        self.assertEqual(cosine([0, 0], [1, 0]), 0)
        self.assertEqual(cosine([math.nan], [1]), 0)
        self.assertEqual(cosine([1], [1, 2]), 0)

    def test_utc_aware(self):
        t = datetime(2026, 9, 8, 10, tzinfo=timezone(timedelta(hours=3, minutes=30)))
        self.assertEqual(utc(t), datetime(2026, 9, 8, 6, 30))

    def test_no_status_downgrade(self):
        self.assertEqual(protected_status('CONFIRMED', 'RUMORED'), 'CONFIRMED')
        self.assertEqual(protected_status('COMPLETED', 'REPORTED'), 'COMPLETED')
        self.assertEqual(protected_status('REPORTED', 'DENIED'), 'DENIED')

    def test_purchase_pause_action(self):
        self.assertEqual(family(facts(event_type='INSTITUTIONAL_ADOPTION',
            entity='Strategy', action='paused_bitcoin_purchases', key_claims=[], summary='No buys last week.')), 'purchase_pause')


class ArticleAndTriageTests(unittest.TestCase):
    def test_cross_source_identical_text_is_retained(self):
        a = article_identity('A', 'https://a.com/story', 'Same title', 'Same text')
        b = article_identity('B', 'https://b.com/story', 'Same title', 'Same text')
        self.assertNotEqual(a, b)

    def test_tracking_url_dedup(self):
        a = article_identity('A', 'https://a.com/story/?utm_source=feed', 'Same title', 'Same text')
        b = article_identity('A', 'https://a.com/story', 'Same title', 'Same text')
        self.assertEqual(a, b)

    def test_revised_content_at_same_url_retained(self):
        self.assertNotEqual(article_identity('A', 'https://a.com/x', 'Title', 'Recovered 1'),
                            article_identity('A', 'https://a.com/x', 'Title', 'Recovered 2'))

    def test_financial_sign_is_preserved(self):
        self.assertNotEqual(article_identity('A', '', 'Move', '+2%'), article_identity('A', '', 'Move', '-2%'))

    def test_role_fields_validated(self):
        r = validate_item(item())
        self.assertNotEqual(r['facts']['state']['recovered_usd'], r['facts']['state']['borrowed_usd'])

    def test_unknown_state_field_rejected(self):
        i = item(); i['facts']['state']['invented'] = 1
        with self.assertRaises(ValueError): validate_item(i)

    def test_nonfinite_or_boolean_quantities_rejected(self):
        for val in (math.nan, math.inf, True):
            i = item(); i['facts']['state']['recovered_usd'] = val
            with self.assertRaises(ValueError): validate_item(i)

    def test_duplicate_result_id_rejected(self):
        good, bad = decode_items({'items': [item(), item()]}, {'1'})
        self.assertFalse(good); self.assertIn('1', bad)

    def test_unknown_result_id_ignored(self):
        i = item(); i['id'] = '999'
        good, bad = decode_items({'items': [item(), i]}, {'1'})
        self.assertEqual(set(good), {'1'}); self.assertFalse(bad)

    def test_batch_budget_still_bounded(self):
        settings = NS(triage_batch_size=2, triage_content_chars=1400, batch_max_input_bytes=8000)
        b = BatchTriage(settings, None)
        news = NS(source='A', url='https://a.com', published_at=NOW, title='سلام'*70, content='خبر'*1500)
        chunks = list(b.chunks([(NS(id=i), news) for i in range(4)]))
        from app.pipeline.batch_triage import SYSTEM
        for c in chunks:
            self.assertLessEqual(len(SYSTEM.encode())+len(b.payload([r for j,n,r in c]).encode()), 8000)
            self.assertLessEqual(len(c), 2)


class ImpactTests(unittest.TestCase):
    def policy(self, d=None, e=None):
        return apply_policy(d or impact(), 'one:model', e or {'type':'SECURITY_INCIDENT', 'entity':'Cronos', 'target':'Tectonic'},
                            ARTICLES, source_coverage(ARTICLES, 2))

    def test_numeric_forecast_withheld_not_clamped(self):
        a = self.policy()['assets']['CRO']
        self.assertIsNone(a['expected_min_pct']); self.assertIsNone(a['expected_max_pct'])
        self.assertEqual(price_rows(self.policy()), [])

    def test_single_model_agreement_is_unavailable(self):
        a = self.policy()['assets']['CRO']
        self.assertIsNone(a['agreement']); self.assertIsNone(a['model_agreement'])
        self.assertEqual(a['model_count'], 1)

    def test_nullable_range_valid(self):
        d = impact(); d['assets'][0]['expected_move_pct'] = None
        self.assertIs(validate_impact(d), d)

    def test_malformed_number_rejected(self):
        for val in (math.nan, math.inf, True):
            d = impact(); d['assets'][0]['expected_move_pct']['min'] = val
            with self.assertRaises(ValueError): validate_impact(d)

    def test_duplicate_asset_rejected(self):
        d = impact(); d['assets'].append(copy.deepcopy(d['assets'][0]))
        with self.assertRaises(ValueError): validate_impact(d)

    def test_no_spillover_to_btc_eth_for_local_incident(self):
        d = impact()
        d['assets'] = [dict(d['assets'][0], asset=a) for a in ('CRO', 'BTC', 'ETH')]
        o = self.policy(d)
        for ticker in ('BTC', 'ETH'):
            self.assertEqual(o['assets'][ticker]['direction'], 'NEUTRAL')
            self.assertEqual(o['assets'][ticker]['magnitude'], 'LOW')
        self.assertEqual(o['assets']['CRO']['direction'], 'BEARISH')

    def test_direct_major_incident_is_not_forced_neutral(self):
        d = impact(); d['assets'][0]['asset'] = 'ETH'
        self.assertEqual(self.policy(d, {'type':'SECURITY_INCIDENT', 'entity':'Ethereum', 'target':'Ethereum validators'})['assets']['ETH']['direction'], 'BEARISH')

    def test_pause_is_low_with_longer_watch_window(self):
        d = impact(); d['assets'][0].update(asset='BTC', horizon_minutes=60, magnitude='MEDIUM')
        o = self.policy(d, {'type':'INSTITUTIONAL_ADOPTION', 'entity':'Strategy', 'action':'paused_bitcoin_purchases', 'target':'Bitcoin', 'state':{}})
        a = o['assets']['BTC']
        self.assertEqual(a['magnitude'], 'LOW'); self.assertEqual(a['horizon_minutes'], 360)

    def test_confidence_is_labeled_not_invented(self):
        a = self.policy()['assets']['CRO']
        self.assertEqual(a['confidence'], .72)
        self.assertEqual(a['confidence_kind'], 'SUBJECTIVE_UNCALIBRATED')

    def test_only_exact_source_quotes_retained(self):
        refs = [{'article_id': 999, 'quote': 'Cronos recovered funds.'},
                {'article_id': 1, 'quote': 'This quote is fabricated.'},
                {'article_id': 1, 'quote': 'Cronos recovered funds.'}]
        self.assertEqual(len(matched_quotes(refs, ARTICLES)), 1)

    def test_publishers_are_not_independent_verification(self):
        c = source_coverage(ARTICLES, 12)
        self.assertEqual(c['article_count'], 12); self.assertEqual(c['context_articles'], 2)
        self.assertEqual(c['context_publishers'], 2); self.assertEqual(c['independence'], 'NOT_VERIFIED')

    def test_www_and_no_www_one_publisher(self):
        a = copy.deepcopy(ARTICLES)
        a[1]['url'] = 'https://www.coindesk.com/other'
        self.assertEqual(source_coverage(a)['context_publishers'], 1)

    def test_raw_prediction_retained_for_audit_only(self):
        o = self.policy()
        self.assertEqual(o['raw_model_output']['assets'][0]['expected_move_pct']['min'], -12)
        self.assertIsNone(o['assets']['CRO']['expected_min_pct'])


class FormattingTests(unittest.TestCase):
    def text(self, data=None):
        out = apply_policy(data or impact(), 'one:model', {'type':'SECURITY_INCIDENT','entity':'Cronos','target':'Tectonic'}, ARTICLES, source_coverage(ARTICLES))
        raw = NS(title='<unsafe & title>', source='A', url='https://coindesk.com/story')
        return format_alert(raw, event(), 'NEW', 'heavy', out, None, out, {'importance': 8})

    def test_no_false_agreement_or_expected_number(self):
        s = self.text()
        self.assertIn('Model Agreement: N/A (single model)', s)
        self.assertIn('Expected return: N/A', s)
        self.assertNotIn('-12', s); self.assertNotIn('100%', s)

    def test_fact_inference_separation_rendered(self):
        s = self.text()
        for label in ('Reported evidence', 'Hypothesized mechanism', 'model inference', 'Counter-risk'):
            self.assertIn(label, s)

    def test_percent_forecast_cannot_leak_into_mechanism(self):
        d = impact(); d['assets'][0]['mechanism'] = 'We predict -12% tomorrow.'
        self.assertNotIn('-12%', self.text(d))

    def test_html_and_utf16_bounds(self):
        d = impact(); d['assets'][0]['mechanism'] = '<b>fake</b> & 🐻'*80
        s = self.text(d)
        self.assertLessEqual(len(s.encode('utf-16-le'))//2, 3850)
        self.assertNotIn('<b>fake</b>', s)

    def test_all_sample_source_links(self):
        s = self.text()
        self.assertIn('https://coindesk.com/story', s)
        self.assertIn('https://decrypt.co/story', s)


class FlowHelpersTests(unittest.TestCase):
    def test_low_score_corroboration_kept_as_evidence(self):
        action = standalone_function('evidence_action')
        self.assertEqual(action('DUPLICATE', True, 8, 7), 'EVIDENCE_ONLY')
        self.assertEqual(action('NEW', False, 5, 7), 'EVIDENCE_ONLY')
        self.assertEqual(action('UPDATE', True, 8, 7), 'ANALYZE')

    def test_failed_initial_analysis_can_retry_on_duplicate(self):
        self.assertEqual(standalone_function('evidence_action')('DUPLICATE', False, 8, 7), 'ANALYZE')

    def test_cache_invalidated_by_new_evidence(self):
        f = standalone_function('cache_signature')
        self.assertNotEqual(f({'id':66}, ARTICLES[:1]), f({'id':66}, ARTICLES))

    def test_stage0_changes_do_not_downgrade_status(self):
        e = event(); e.status = 'COMPLETED'
        changes = Stage0._diff_state(facts(status='RUMORED'), e)
        self.assertNotIn('status', changes)

    def test_new_role_claim_is_material_update(self):
        f = facts(); f['state']['unrecovered_usd'] = 9000000
        self.assertIn('unrecovered_usd', Stage0._diff_state(f, event()))


class HeavyFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_first_valid_model_only_no_fanout_consensus(self):
        class Router:
            calls = []
            def has(self, provider): return True
            async def ask_json(self, spec, *args, **kwargs):
                self.calls.append(spec.name)
                return NS(spec=spec, ok=spec.name != 'bad', data=impact(), error='bad' if spec.name == 'bad' else '')
        r = Router()
        specs = [NS(name=n, provider='x') for n in ('bad', 'winner', 'unused')]
        heavy = HeavyAnalysis(NS(final_models=specs), r)
        result, attempts = await heavy.run('{}', {'type':'SECURITY_INCIDENT','entity':'Cronos','target':'Tectonic'}, ARTICLES, source_coverage(ARTICLES))
        self.assertEqual(r.calls, ['bad', 'winner']); self.assertEqual(result['responding'], 1)
        self.assertIsNone(result['assets']['CRO']['agreement']); self.assertEqual(len(attempts), 2)

    async def test_invalid_schema_falls_back(self):
        class Router:
            def has(self, p): return True
            async def ask_json(self, spec, *args, **kwargs):
                return NS(spec=spec, ok=True, data={} if spec.name=='bad' else impact(), error='')
        h = HeavyAnalysis(NS(final_models=[NS(name=n,provider='x') for n in ('bad','good')]), Router())
        out, attempts = await h.run('{}', {}, ARTICLES, source_coverage(ARTICLES))
        self.assertEqual(out['winner'], 'good'); self.assertFalse(attempts[0].ok)

    async def test_exhaustion_explicit(self):
        class Router:
            def has(self, p): return False
        out, attempts = await HeavyAnalysis(NS(final_models=[NS(name='x',provider='x')]), Router()).run('{}')
        self.assertTrue(out['fallback_exhausted']); self.assertEqual(out['responding'], 0)


DEPS = all(importlib.util.find_spec(x) is not None for x in ('sqlalchemy', 'numpy', 'httpx', 'dotenv'))

@unittest.skipUnless(DEPS, 'real SQLite/SQLAlchemy + full pipeline dependencies not installed; no database stubs')
class DatabaseIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app.db.repository import Database
        from app.sources.base import RawNews
        self.RawNews = RawNews
        self.db = Database('sqlite:///:memory:')

    async def asyncTearDown(self):
        self.db.engine.dispose()

    def enqueue(self, source='A', url='https://a.com/x', score=8, f=None):
        ident = self.db.enqueue_news(self.RawNews(source, url, 'Cronos rollback', 'Tectonic recovered funds.', NOW))
        self.db.checkpoint_job(ident, triage=dict(item(), importance=score, model='fixture', facts=f or facts()),
                               embedding_cache={'model':'embed:3','vector':[1,0,0]})
        return ident

    async def test_cross_source_retries_and_article_count(self):
        a = self.enqueue()
        x = self.db.assign_batch_event(a, facts(), [1,0,0])
        y = self.db.assign_batch_event(a, facts(), [1,0,0])
        self.assertEqual(x, y)
        b = self.enqueue('B', 'https://b.com/x')
        self.db.assign_batch_event(b, facts(), [1,0,0], x['event_id'], {})
        e = self.db.get_event(x['event_id'])
        self.assertEqual(e.article_count, 2); self.assertEqual(len(self.db.event_articles(e.id)), 2)

    async def test_same_publisher_retry_does_not_enqueue_twice(self):
        self.enqueue()
        r = self.db.enqueue_news(self.RawNews('A','https://a.com/x','Cronos rollback','Tectonic recovered funds.',NOW))
        self.assertIsNone(r)

    async def test_conflicting_amount_is_not_silently_overwritten(self):
        a = self.enqueue(); x = self.db.assign_batch_event(a, facts(), [1,0,0])
        f = facts(); f['state']['recovered_usd'] = 110000000
        b = self.enqueue('B', 'https://b.com/x', f=f)
        self.db.assign_batch_event(b, f, [1,0,0], x['event_id'], {'recovered_usd':{'old':111200000,'new':110000000}})
        e = self.db.get_event(x['event_id'])
        self.assertEqual(e.state['recovered_usd'],111200000); self.assertEqual(e.state['_conflicts'][-1]['reported'],110000000)

    async def test_legacy_model_candidates_not_excluded(self):
        a=self.enqueue(); self.db.assign_batch_event(a,facts(),[1,0,0])
        self.assertEqual(len(self.db.candidate_events(7,100,'different:3')),1)

    async def test_vector_provenance_updates_together(self):
        a=self.enqueue(); x=self.db.assign_batch_event(a,facts(),[1,0,0])
        b=self.enqueue('B','https://b.com/x')
        self.db.checkpoint_job(b, embedding_cache={'model':'new:2','vector':[0,1]})
        self.db.assign_batch_event(b,facts(),[0,1],x['event_id'],{})
        e=self.db.candidate_events(7,100)[0]
        self.assertEqual(e.embedding,[0,1]); self.assertEqual(e._embedding_model_key,'new:2')

    async def test_66_and_72_real_repository_stage0(self):
        from app.config import Settings
        a=self.enqueue(f=facts(event_type='PROTOCOL_UPGRADE'))
        stage=Stage0(Settings(),self.db,None); candidates=[]
        first=await stage.run_prepared(self.db.batch_job(a), facts(event_type='PROTOCOL_UPGRADE'),[1,0,0],candidates)
        b=self.enqueue('B','https://b.com/x',f=facts(action='erased_transactions'))
        second=await stage.run_prepared(self.db.batch_job(b),facts(action='erased_transactions'),[1,0,0],candidates)
        self.assertEqual(first.event.id,second.event.id)
        self.assertEqual(second.event.event_type,'SECURITY_INCIDENT')

    async def test_full_pipeline_low_score_second_source_included(self):
        from app.pipeline.orchestrator import Pipeline
        from app.config import Settings
        class Router:
            def has(self,p): return True
            async def ask_json(self,spec,*args,**kwargs):
                return NS(spec=spec,ok=True,data=impact(),error='',latency_ms=0)
        class Prices:
            async def snapshot(self,a): return None
        a=self.enqueue(); self.enqueue('B','https://b.com/x',score=5)
        settings=Settings(); settings.embed_model='embed'; settings.embed_dim=3
        settings.final_models=[NS(name='fixture',provider='x')]
        pipeline=Pipeline(settings,self.db,Router(),None,Prices())
        await pipeline.process_pending()
        event_id=self.db.batch_job(a).assignment['event_id']
        self.assertEqual(self.db.get_event(event_id).article_count,2)
        self.assertTrue(self.db.event_has_analysis(event_id))
        self.assertEqual(self.db.stats()['predictions'],0)
        from app.db.models import Analysis
        with self.db.session() as s:
            output=s.get(Analysis,self.db.batch_job(a).analysis_id).final
        self.assertEqual(output['source_coverage']['context_publishers'],2)

    async def test_corroboration_after_prior_analysis_no_new_analysis(self):
        a=self.enqueue(); x=self.db.assign_batch_event(a,facts(),[1,0,0])
        self.db.finalize_batch_event([a],a,{'assets':{}},[],None)
        b=self.enqueue('B','https://b.com/x')
        self.db.assign_batch_event(b,facts(),[1,0,0],x['event_id'],{})
        self.db.complete_evidence(b)
        self.assertEqual(self.db.stats()['analyses'],1)
        self.assertEqual(self.db.get_event(x['event_id']).article_count,2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
