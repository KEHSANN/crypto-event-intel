"""No-network regression suite. Missing transport libraries use explicit test doubles.
SQLAlchemy-dependent integration tests SKIP when SQLAlchemy is absent, never fake a pass.
Run: python -m unittest discover -s tests -v
"""
import asyncio
import copy
import importlib.util
import json
import math
import os
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

SQL_AVAILABLE = importlib.util.find_spec('sqlalchemy') is not None
TEST_DOUBLES = []
if importlib.util.find_spec('dotenv') is None:
    module = types.ModuleType('dotenv')
    module.load_dotenv = lambda *a,**k: None
    sys.modules['dotenv'] = module
    TEST_DOUBLES.append('dotenv loader')
if importlib.util.find_spec('httpx') is None:
    module = types.ModuleType('httpx')
    for name in ['TimeoutException','NetworkError','RemoteProtocolError']:
        setattr(module,name,type(name,(Exception,),{}))
    class NoNetworkClient:
        def __init__(self,*a,**k): pass
        async def aclose(self): pass
        async def post(self,*a,**k): raise AssertionError('Network forbidden in tests')
    module.AsyncClient = NoNetworkClient
    sys.modules['httpx'] = module
    TEST_DOUBLES.append('httpx transport')
if not SQL_AVAILABLE:
    module = types.ModuleType('app.db.models')
    module.Event = type('Event',(),{})
    sys.modules['app.db.models'] = module
    TEST_DOUBLES.append('Event annotation only (NOT an ORM substitute)')
if importlib.util.find_spec('feedparser') is None:
    module = types.ModuleType('feedparser')
    sys.modules['feedparser'] = module
    TEST_DOUBLES.append('feedparser import (RSS parsing is not integration-tested)')
if importlib.util.find_spec('telegram') is None:
    sys.modules['telegram'] = types.ModuleType('telegram')
    constants = types.ModuleType('telegram.constants')
    constants.ParseMode = NS(HTML='HTML')
    ext = types.ModuleType('telegram.ext')
    ext.Application = object
    ext.CommandHandler = object
    sys.modules['telegram.constants'] = constants
    sys.modules['telegram.ext'] = ext
    TEST_DOUBLES.append('Telegram transport')

from app.config import Settings, ModelSpec, parse_models
from app.sources.base import RawNews
from app.sources.prefilter import Prefilter, utc_naive
from app.sources.ingestor import Ingestor
from app.pipeline.batch_triage import BatchTriage, decode_items, validate_item, SYSTEM
from app.pipeline.stage0_dedup import Stage0
from app.pipeline.orchestrator import Pipeline
from app.providers.base import BaseProvider, BudgetExceeded, ProviderError, RequestBudget
from app.providers.gemini import GeminiProvider
from app.providers.key_pool import KeyPool
from app.providers.router import LLMRouter, ModelResult, valid_impact
from app.telegram.bot import TelegramBot
from app.utils.text import normalized_hash

print('Test doubles:', ', '.join(TEST_DOUBLES) or 'none')
print('SQLAlchemy integration:', 'enabled' if SQL_AVAILABLE else 'SKIPPED: dependency absent')


def settings(**kw):
    s = Settings()
    s.triage_models = [ModelSpec('groq','test-triage')]
    s.final_models = [ModelSpec('groq','test-heavy')]
    s.embed_dim = 3
    for key,value in kw.items():
        setattr(s,key,value)
    return s


def raw(i=1,**kwargs):
    data = dict(source='test',url=f'https://example.org/news/{i}',
                title=f'Bitcoin exchange event number {i}',content=f'A concrete market development with evidence {i}.',
                published_at=datetime.utcnow())
    data.update(kwargs)
    return RawNews(**data)


def triage(ident='1',importance=5,entity=None):
    return {'id':str(ident),'decision':'KEEP','importance':importance,'reason':'reported development',
        'facts':{'event_type':'REGULATION','entity':entity or 'Authority '+str(ident),'assets':['BTC'],
            'action':'announces_rule','target':'crypto custody','status':'CONFIRMED',
            'state':{'date':'2026-09-07','amount_usd':0},'key_claims':['The custody rule was confirmed.'],
            'summary':'A custody rule was confirmed.'}}


def impact():
    return {'is_critical':False,'novelty':'NEW','verdict_summary':'Possible modest impact; uncertain.',
        'assets':[{'asset':'BTC','relation':'INDIRECT','direction':'BULLISH','magnitude':'MEDIUM',
            'expected_move_pct':{'min':0,'max':1},'confidence':0.6,'horizon_minutes':180,
            'causality':'REGULATORY','mechanism':'A new rule changes custody access.','risks':'Already anticipated.'}],
        'key_risks':['Uncertain timing'],'cross_check_notes':'Reported facts only.'}


class FakeRouter(LLMRouter):
    def __init__(self,s,score=5,same_event=False,malformed=False):
        self.settings = s
        self.budget = RequestBudget(s.max_ai_requests_per_cycle)
        self.score,self.same_event,self.malformed = score,same_event,malformed
        self.triage_sizes,self.embed_sizes,self.heavy_calls = [],[],0
        self.fail_heavy = False
        self.novelty = 'NEW'
    def has(self,p): return True
    async def ask_json(self,spec,system,user,**kwargs):
        self.budget.take('fake chat')
        if '"items" array' in system:
            records = json.loads(user)['articles']
            self.triage_sizes.append(len(records))
            values = [triage(r['id'],self.score,'Same Authority' if self.same_event else None) for r in records]
            if self.malformed:
                values = values[:-1]
            return ModelResult(spec,True,{'items':values})
        self.heavy_calls += 1
        if self.fail_heavy:
            return ModelResult(spec,False,error='simulated outage')
        data = impact()
        data['novelty'] = self.novelty
        return ModelResult(spec,True,data)
    async def embed_many(self,texts):
        self.budget.take('fake embedding')
        self.embed_sizes.append(len(texts))
        return [[1.0,0.0,0.0] for t in texts]


class MemoryDB:
    """Test double for orchestration only. Real DB tests are in DatabaseIntegrationTests."""
    def __init__(self):
        self.jobs,self.news,self.events = {},{},{}
        self.analyses,self.predictions,self.alerts,self.votes = [],[],[],[]
    def enqueue_news(self,r,keep=True,reason=''):
        h = normalized_hash(r.title,r.content)
        if any(j.content_hash == h for j in self.jobs.values()): return None
        ident = len(self.jobs)+1
        self.news[ident] = NS(id=ident,**vars(r),fetched_at=datetime.utcnow(),event_id=None)
        self.jobs[ident] = NS(id=ident,news_id=ident,content_hash=h,status='pending' if keep else 'filtered',
            attempts=0,next_attempt=datetime.utcnow(),triage=None,embedding_cache=None,assignment=None,
            heavy_cache=None,analysis_id=None,last_error=reason)
        return ident
    def claim_batch_jobs(self,limit):
        result=[]
        for j in self.jobs.values():
            if j.status in {'pending','retry'} and j.next_attempt <= datetime.utcnow() and len(result)<limit:
                j.status='processing';j.attempts+=1
                result.append((copy.deepcopy(j),copy.deepcopy(self.news[j.news_id])))
        return result
    def batch_job(self,ident): return copy.deepcopy(self.jobs[ident])
    def checkpoint_job(self,ident,**kw):
        for k,v in kw.items(): setattr(self.jobs[ident],k,copy.deepcopy(v))
    def finish_job(self,ident,stage,duplicate=False):
        self.jobs[ident].status='done'
    def defer_job(self,ident,error,s,penalize=True):
        j=self.jobs[ident]
        if j.status!='processing': return
        if not penalize:j.attempts=max(0,j.attempts-1)
        j.status='dead' if j.attempts>=s.max_job_attempts else 'retry'
        j.last_error=error
        j.next_attempt=datetime.utcnow()+timedelta(seconds=s.retry_delay_seconds)
    def ready(self):
        for j in self.jobs.values(): j.next_attempt=datetime.utcnow()-timedelta(seconds=1)
    def recover_batch_jobs(self):
        for j in self.jobs.values():
            if j.status=='processing':j.status='retry';j.attempts=max(0,j.attempts-1)
        self.ready()
    def candidate_events(self,*a):return copy.deepcopy(list(self.events.values()))
    def get_event(self,ident):return copy.deepcopy(self.events[ident])
    def assign_batch_event(self,ident,facts,vector,matched_id=None,changes=None):
        j=self.jobs[ident]
        if j.assignment:return copy.deepcopy(j.assignment)
        now=datetime.utcnow()
        if matched_id:
            ev=self.events[matched_id];ev.article_count+=1
            decision='UPDATE' if changes else 'DUPLICATE'
            if changes:
                ev.state.update(facts['state']);ev.status=facts['status'];ev.updated_at=now
        else:
            ev=NS(id=len(self.events)+1,created_at=now,updated_at=now,title=facts['summary'],
                  event_type=facts['event_type'],entity=facts['entity'],action=facts['action'],target=facts['target'],
                  assets=facts['assets'],status=facts['status'],state=copy.deepcopy(facts['state']),
                  key_claims=facts['key_claims'],embedding=vector,sources=['test'],article_count=1,importance=8)
            self.events[ev.id]=ev;decision='NEW'
        data={'decision':decision,'event_id':ev.id,'news_id':j.news_id,'changes':changes or {}}
        j.assignment=copy.deepcopy(data);self.news[j.news_id].event_id=ev.id
        return data
    def event_updates(self,*a):return []
    def related_events(self,*a,**k):return []
    def add_votes(self,rows):self.votes.extend(rows)
    def finalize_batch_event(self,ids,leader_id,heavy,predictions,text=None):
        if self.jobs[leader_id].analysis_id:return self.jobs[leader_id].analysis_id
        ident=len(self.analyses)+1
        self.analyses.append(heavy);self.predictions.extend(predictions)
        if text:self.alerts.append(NS(id=len(self.alerts)+1,text=text,status='pending',attempts=0))
        for i in ids:self.jobs[i].status='done';self.jobs[i].analysis_id=ident
        return ident
    def due_alerts(self):return [a for a in self.alerts if a.status=='pending']
    def finish_alert(self,ident,sent,error=''):
        a=self.alerts[ident-1];a.attempts+=1
        if sent:a.status='sent'
    def batch_stats(self):
        return {s:sum(j.status==s for j in self.jobs.values()) for s in {j.status for j in self.jobs.values()}}


def pipeline(s=None,db=None,**router_kw):
    s=s or settings();db=db or MemoryDB()
    router=FakeRouter(s,**router_kw)
    prices=NS(snapshot=AsyncMock(return_value={'price':50000,'change_24h':0,'volume_usd':1e9}),
              price=AsyncMock(return_value=50000))
    bot=NS(send_alert=AsyncMock(return_value=True))
    return Pipeline(s,db,router,bot,prices)


class PrefilterTests(unittest.TestCase):
    def setUp(self):self.f=Prefilter(settings())
    def test_stale(self):self.assertEqual(self.f.check(raw(published_at=datetime.utcnow()-timedelta(hours=7))).reason,'stale')
    def test_future(self):self.assertEqual(self.f.check(raw(published_at=datetime.utcnow()+timedelta(hours=2))).reason,'future_timestamp')
    def test_timezone(self):
        value=datetime(2026,9,7,12,tzinfo=timezone(timedelta(hours=3,minutes=30)))
        self.assertEqual(utc_naive(value),datetime(2026,9,7,8,30))
    def test_missing_timestamp_configurable(self):
        self.assertTrue(self.f.check(raw(published_at=None)).keep)
        self.f.s.require_published_at=True
        self.assertFalse(self.f.check(raw(published_at=None)).keep)
    def test_promo(self):self.assertFalse(self.f.check(raw(title='Sponsored: the next Bitcoin 100x gem')).keep)
    def test_macro_preserved(self):self.assertTrue(self.f.check(raw(title='Federal Reserve announces new interest rates')).keep)
    def test_critical_prediction_title_preserved(self):self.assertTrue(self.f.check(raw(title='Bitcoin price prediction after exchange bankruptcy')).keep)
    def test_unfamiliar_subject_preserved(self):self.assertTrue(self.f.check(raw(title='Zorpa announces a validator network change')).keep)
    def test_multilingual_preserved(self):self.assertTrue(self.f.check(raw(title='تصویب قانون جدید برای بازار رمزارزها')).keep)
    def test_archive_url(self):self.assertFalse(self.f.check(raw(url='https://example.org/category/crypto')).keep)
    def test_tracking_cleaned(self):
        r=raw(url='https://EXAMPLE.org/Article?utm_source=x&id=123#fragment')
        self.f.check(r);self.assertEqual(r.url,'https://example.org/Article?id=123')
    def test_clear_unrelated(self):self.assertFalse(self.f.check(raw(title='New wedding dress collection',content='Beauty tips and fashion')).keep)


class ValidationTests(unittest.TestCase):
    def test_valid(self):self.assertEqual(validate_item(triage())['importance'],5)
    def test_nan_and_bool_scores(self):
        for value in [float('nan'),float('inf'),True,'7',0,11]:
            with self.assertRaises(ValueError):validate_item(triage(importance=value))
    def test_duplicate_and_unknown_ids(self):
        out,err=decode_items({'items':[triage('1'),triage('1'),triage('2'),triage('unknown')]},{'1','2','3'})
        self.assertEqual(set(out),{'2'});self.assertEqual(set(err),{'1','3'})
    def test_invalid_facts(self):
        item=triage();item['facts']['state']['amount_usd']='$1M'
        with self.assertRaises(ValueError):validate_item(item)
    def test_unknown_type(self):
        item=triage();item['facts']['event_type']='MADE_UP'
        with self.assertRaises(ValueError):validate_item(item)
    def test_valid_empty_impact(self):
        item=impact();item['assets']=[]
        self.assertTrue(valid_impact(item))
    def test_invalid_impact(self):
        for key,value in [('confidence',True),('direction','BUY'),('horizon_minutes',13)]:
            item=impact();item['assets'][0][key]=value
            self.assertFalse(valid_impact(item))
    def test_malformed_enum_types_are_invalid_not_exceptions(self):
        for where,key,value in [('top','novelty',[]),('asset','direction',{}),('asset','asset',[])]:
            data=impact()
            target=data if where=='top' else data['assets'][0]
            target[key]=value
            self.assertFalse(valid_impact(data))

    def test_reverse_price_range(self):
        item=impact();item['assets'][0]['expected_move_pct']={'min':3,'max':1}
        self.assertFalse(valid_impact(item))
    def test_embedding_validation(self):
        self.assertEqual(GeminiProvider.normalize_vector([3,0,4],3),[0.6,0,0.8])
        for values in [[0,0,0],[1,2],[float('nan'),0,1]]:
            with self.assertRaises(ProviderError):GeminiProvider.normalize_vector(values,3)
    def test_strict_event_identity(self):
        f=triage()['facts'];ev=NS(**{k:v for k,v in f.items() if k!='event_type'},event_type=f['event_type'])
        self.assertTrue(Stage0._identity_match(f,ev))
        changed=copy.deepcopy(f);changed['entity']='Unrelated Authority'
        self.assertFalse(Stage0._identity_match(changed,ev))
        changed=copy.deepcopy(f);changed['state']['date']='2026-09-08'
        self.assertFalse(Stage0._identity_match(changed,ev))
    def test_zero_and_novel_numbers(self):
        f=triage()['facts'];ev=NS(state=f['state'],status=f['status'],key_claims=f['key_claims'])
        self.assertEqual(Stage0._diff_state(f,ev),{})
        changed=copy.deepcopy(f);changed['state']['amount_usd']=1
        self.assertIn('amount_usd',Stage0._diff_state(changed,ev))
    def test_fixed_schedule(self):
        self.assertEqual(Ingestor.next_deadline(0,120,600),600)
        self.assertEqual(Ingestor.next_deadline(0,610,600),1200)
    def test_model_parser_deduplicates(self):
        self.assertEqual(len(parse_models('groq:x,groq:x')),1)
    def test_budget(self):
        b=RequestBudget(1);b.take('chat')
        with self.assertRaises(BudgetExceeded):b.take('embedding')
        self.assertEqual(b.attempts,1);b.reset();self.assertEqual(b.attempts,0)


class BatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_hundred_low_importance_is_five_screening_calls(self):
        p=pipeline()
        for i in range(100):p.enqueue(raw(i))
        await p.process_pending()
        self.assertEqual(p.router.triage_sizes,[20]*5)
        self.assertEqual(p.router.embed_sizes,[])
        self.assertEqual(p.router.heavy_calls,0)
        self.assertEqual(p.db.batch_stats(),{'done':100})

    async def test_exact_duplicates_zero_extra_calls(self):
        p=pipeline();r=raw()
        for i in range(100):p.enqueue(copy.deepcopy(r))
        await p.process_pending()
        p.enqueue(copy.deepcopy(r));await p.process_pending()
        self.assertEqual(p.router.triage_sizes,[1]);self.assertEqual(len(p.db.jobs),1)

    async def test_changed_content_same_url_is_not_lost(self):
        p=pipeline();p.enqueue(raw());p.enqueue(raw(content='The decision was reversed.'))
        self.assertEqual(len(p.db.jobs),2)

    async def test_backlogged_stale_news_stops_without_ai(self):
        p=pipeline();p.enqueue(raw())
        p.db.news[1].published_at=datetime.utcnow()-timedelta(hours=7)
        await p.process_pending()
        self.assertEqual(p.router.budget.attempts,0)
        self.assertEqual(p.db.jobs[1].status,'done')

    async def test_prefilter_uses_no_ai(self):
        p=pipeline();p.enqueue(raw(title='Sponsored Bitcoin presale promotion'))
        await p.process_pending();self.assertEqual(p.router.budget.attempts,0)

    async def test_same_event_heavy_only_once(self):
        p=pipeline(score=8,same_event=True)
        for i in range(20):p.enqueue(raw(i))
        await p.process_pending()
        self.assertEqual(p.router.triage_sizes,[20]);self.assertEqual(p.router.embed_sizes,[20])
        self.assertEqual(p.router.heavy_calls,1);self.assertEqual(len(p.db.events),1)
        self.assertEqual(p.db.events[1].article_count,20)

    async def test_partial_response_valid_items_checkpointed(self):
        p=pipeline(malformed=True)
        for i in range(3):p.enqueue(raw(i))
        await p.process_pending()
        self.assertEqual(p.db.jobs[1].status,'done');self.assertEqual(p.db.jobs[2].status,'done')
        self.assertEqual(p.db.jobs[3].status,'retry');self.assertIsNone(p.db.jobs[3].triage)
        p.router.malformed=False;p.db.ready();p.router.begin_cycle()
        await p.process_pending();self.assertEqual(p.router.triage_sizes,[3,1])

    async def test_partial_retry_sends_only_missing_ids(self):
        s=settings(triage_models=[ModelSpec('groq','a'),ModelSpec('groq','b')]);r=FakeRouter(s)
        db=MemoryDB()
        for i in range(3):db.enqueue_news(raw(i))
        chunk=next(BatchTriage(s,r).chunks(db.claim_batch_jobs(10)))
        original=r.ask_json;calls=0
        async def ask(*args,**kw):
            nonlocal calls
            r.malformed=calls==0;calls+=1
            return await original(*args,**kw)
        r.ask_json=ask
        result=await BatchTriage(s,r).run(chunk)
        self.assertEqual(r.triage_sizes,[3,1]);self.assertEqual(len(result.items),3)

    async def test_multibyte_input_cap(self):
        s=settings(batch_max_input_bytes=8000,triage_content_chars=1400)
        db=MemoryDB()
        for i in range(30):db.enqueue_news(raw(i,content='خبر'*1000+str(i)))
        t=BatchTriage(s,FakeRouter(s))
        for chunk in t.chunks(db.claim_batch_jobs(100)):
            self.assertLessEqual(len(SYSTEM.encode())+len(t.payload([x[2] for x in chunk]).encode()),8000)

    async def test_budget_deferred_without_dropping(self):
        p=pipeline(settings(max_ai_requests_per_cycle=7),score=8)
        for i in range(100):p.enqueue(raw(i))
        await p.process_pending()
        self.assertEqual(p.router.budget.attempts,7)
        self.assertEqual(p.router.heavy_calls,0)
        self.assertTrue(all(j.status=='retry' and j.attempts==0 for j in p.db.jobs.values()))
        self.assertTrue(all(j.triage and j.embedding_cache and j.assignment for j in p.db.jobs.values()))
        p.db.ready();p.router.begin_cycle();await p.process_pending()
        self.assertEqual(p.router.triage_sizes,[20]*5);self.assertEqual(p.router.embed_sizes,[50,50])
        self.assertEqual(p.router.heavy_calls,7)

    async def test_failed_heavy_retry_skips_triage_and_embedding(self):
        p=pipeline(score=8);p.router.fail_heavy=True;p.enqueue(raw())
        await p.process_pending();self.assertEqual(p.db.jobs[1].status,'retry')
        p.router.fail_heavy=False;p.db.ready();p.router.begin_cycle();await p.process_pending()
        self.assertEqual(p.router.triage_sizes,[1]);self.assertEqual(p.router.embed_sizes,[1])
        self.assertEqual(p.db.jobs[1].status,'done');self.assertEqual(len(p.db.events),1)

    async def test_alert_failure_never_repeats_analysis(self):
        p=pipeline(score=8);p.enqueue(raw());await p.process_pending()
        p.bot.send_alert.return_value=False;await p.flush_alerts()
        self.assertEqual(p.db.alerts[0].status,'pending')
        p.bot.send_alert.return_value=True;await p.flush_alerts()
        self.assertEqual(p.db.alerts[0].status,'sent');self.assertEqual(p.router.heavy_calls,1)

    async def test_highest_importance_analyzed_first(self):
        p=pipeline(settings(max_ai_requests_per_cycle=3),score=7)
        p.enqueue(raw(1));p.enqueue(raw(2))
        original=p.router.ask_json
        async def ask(spec,system,user,**kw):
            result=await original(spec,system,user,**kw)
            if result.ok and 'items' in result.data:
                result.data['items'][1]['importance']=10
            return result
        p.router.ask_json=ask
        await p.process_pending()
        self.assertEqual(p.db.jobs[2].status,'done')
        self.assertEqual(p.db.jobs[1].status,'retry')

    async def test_oversized_heavy_context_is_deferred_not_sent(self):
        p=pipeline(settings(batch_max_input_bytes=8000),score=8)
        p.enqueue(raw())
        original=p.db.get_event
        def get_event(ident):
            event=original(ident);event.key_claims=['large historical context '*1000];return event
        p.db.get_event=get_event
        await p.process_pending()
        self.assertEqual(p.router.heavy_calls,0)
        self.assertEqual(p.db.jobs[1].status,'retry')
        self.assertIn('Heavy context exceeds',p.db.jobs[1].last_error)

    async def test_dead_letter_after_bounded_failures(self):
        p=pipeline(settings(max_job_attempts=2),malformed=True);p.enqueue(raw())
        await p.process_pending();p.db.ready();await p.process_pending()
        self.assertEqual(p.db.jobs[1].status,'dead')

    async def test_stale_heavy_no_prediction_or_alert(self):
        p=pipeline(score=8);p.router.novelty='STALE';p.enqueue(raw());await p.process_pending()
        self.assertEqual(len(p.db.analyses),1);self.assertEqual(p.db.predictions,[]);self.assertEqual(p.db.alerts,[])

    async def test_cancel_retains_valid_triage(self):
        p=pipeline(score=8);p.enqueue(raw())
        started=asyncio.Event()
        async def hang(texts):
            started.set();await asyncio.Event().wait()
        p.router.embed_many=hang
        task=asyncio.create_task(p.process_pending());await started.wait();task.cancel()
        with self.assertRaises(asyncio.CancelledError):await task
        self.assertEqual(p.db.jobs[1].status,'retry');self.assertIsNotNone(p.db.jobs[1].triage)
        self.assertEqual(p.db.jobs[1].attempts,0)

    async def test_heavy_schema_failure_falls_through(self):
        s=settings();r=FakeRouter(s);responses=[{'assets':'bad'},impact()]
        async def ask(spec,*args,**kw):return ModelResult(spec,True,responses.pop(0))
        r.ask_json=ask
        result=await r.ask_final_sequential([ModelSpec('groq','one'),ModelSpec('groq','two')],'','')
        self.assertFalse(result[0].ok);self.assertTrue(result[1].ok)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_429_rotates_only_rate_limited_key(self):
        pool=KeyPool('test',['k1','k2','k3']);p=BaseProvider(pool);p.budget=RequestBudget(5)
        calls=[]
        async def call(key):
            calls.append(key)
            if key=='k1':raise ProviderError('limited',429,True,120)
            return 'ok'
        out,key=await p._with_failover(call,what='test')
        self.assertEqual(calls,['k1','k2']);self.assertEqual(out,'ok')
        self.assertFalse(pool._states[0].is_available());self.assertTrue(pool._states[2].is_available())
        self.assertGreaterEqual(pool.seconds_until_next_available(),0)
        await p.close()

    async def test_bad_request_does_not_try_every_key(self):
        p=BaseProvider(KeyPool('test',['a','b','c']));calls=[]
        async def call(key):calls.append(key);raise ProviderError('bad model',404)
        with self.assertRaises(ProviderError):await p._with_failover(call,what='model')
        self.assertEqual(calls,['a']);await p.close()

    async def test_retry_counted_and_budget_enforced(self):
        p=BaseProvider(KeyPool('test',['a','b']));p.budget=RequestBudget(1)
        async def call(key):raise ProviderError('temporary',503)
        with patch('app.providers.base.asyncio.sleep',new=AsyncMock()):
            with self.assertRaises(BudgetExceeded):await p._with_failover(call,what='model')
        self.assertEqual(p.budget.attempts,1);await p.close()

    async def test_native_embedding_is_one_http_for_many(self):
        p=GeminiProvider(KeyPool('test',['a']));p.budget=RequestBudget(10)
        client=p.client
        response=NS(status_code=200,json=lambda:{'embeddings':[{'values':[3,0,4]} for _ in range(20)]})
        p.client=NS(post=AsyncMock(return_value=response),aclose=AsyncMock())
        output=await p.embed_many(['test']*20,'model',3)
        self.assertEqual(len(output),20);self.assertEqual(p.budget.attempts,1)
        self.assertEqual(len(p.client.post.call_args.kwargs['json']['requests']),20)
        await client.aclose()

    async def test_embedding_missing_row_rejected(self):
        p=GeminiProvider(KeyPool('test',['a']));client=p.client
        p.client=NS(post=AsyncMock(return_value=NS(status_code=200,json=lambda:{'embeddings':[]})))
        with self.assertRaises(ProviderError):await p.embed_many(['test'],'model',3)
        await client.aclose()

    async def test_telegram_success_failure_and_missing_chat(self):
        bot=TelegramBot.__new__(TelegramBot);bot.s=settings(telegram_alert_chat_id='123')
        bot.app=NS(bot=NS(send_message=AsyncMock()))
        self.assertTrue(await bot.send_alert('<b>test</b>'))
        bot.app.bot.send_message.side_effect=RuntimeError('failure')
        self.assertFalse(await bot.send_alert('test'))
        bot.s.telegram_alert_chat_id='';self.assertFalse(await bot.send_alert('test'))

    async def test_long_telegram_html_not_cut_mid_tag(self):
        bot=TelegramBot.__new__(TelegramBot);bot.s=settings(telegram_alert_chat_id='123')
        bot.app=NS(bot=NS(send_message=AsyncMock()))
        self.assertTrue(await bot.send_alert('<b>'+'🚀'*5000+'</b>'))
        kw=bot.app.bot.send_message.call_args.kwargs
        self.assertIsNone(kw['parse_mode']);self.assertLess(len(kw['text'].encode('utf-16-le'))//2,4096)


@unittest.skipUnless(SQL_AVAILABLE,'SQLAlchemy absent: real persistence integration NOT executed')
class DatabaseIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        from app.db.repository import Database
        self.temp=tempfile.TemporaryDirectory()
        self.db=Database('sqlite:///'+str(Path(self.temp.name)/'test.db'))
    def tearDown(self):
        self.db.engine.dispose();self.temp.cleanup()

    async def test_real_pipeline_atomic_dedup_and_outbox(self):
        p=pipeline(db=self.db,score=8,same_event=True)
        for i in range(20):p.enqueue(raw(i))
        await p.process_pending()
        self.assertEqual(self.db.stats()['events'],1)
        self.assertEqual(self.db.stats()['analyses'],1)
        self.assertEqual(self.db.stats()['alerts'],0)
        p.bot.send_alert.return_value=True;await p.flush_alerts()
        self.assertEqual(self.db.stats()['alerts'],1)
        p.enqueue(raw(0));await p.process_pending()
        self.assertEqual(self.db.stats()['analyses'],1)

    async def test_cursor_and_recovery_persist(self):
        self.db.set_source_cursor('tg:test',123)
        self.db.set_source_cursor('tg:test',100)
        self.assertEqual(self.db.source_cursor('tg:test'),123)
        ident=self.db.enqueue_news(raw())
        self.db.claim_batch_jobs(1)
        self.db.checkpoint_job(ident,triage=dict(triage(),model='test'))
        self.db.recover_batch_jobs()
        j=self.db.batch_job(ident)
        self.assertEqual(j.status,'retry');self.assertIsNotNone(j.triage);self.assertEqual(j.attempts,0)

    async def test_content_revision_same_url_and_unique_hash(self):
        self.assertIsNotNone(self.db.enqueue_news(raw()))
        self.assertIsNone(self.db.enqueue_news(raw()))
        self.assertIsNotNone(self.db.enqueue_news(raw(content='Changed material fact')))
        self.assertEqual(self.db.stats()['news'],2)

    async def test_embedding_provenance_blocks_cross_model_matches(self):
        ident=self.db.enqueue_news(raw());self.db.claim_batch_jobs(1)
        self.db.checkpoint_job(ident,triage=dict(triage(importance=8),model='test'),
                               embedding_cache={'model':'first:3','vector':[1,0,0]})
        self.db.assign_batch_event(ident,triage()['facts'],[1,0,0])
        self.assertEqual(len(self.db.candidate_events(7,50,'first:3')),1)
        self.assertEqual(len(self.db.candidate_events(7,50,'different:3')),0)

    async def test_finalization_rollback(self):
        ident=self.db.enqueue_news(raw());self.db.claim_batch_jobs(1)
        self.db.checkpoint_job(ident,triage=dict(triage(importance=8),model='test'),
                               embedding_cache={'model':'test:3','vector':[1,0,0]})
        self.db.assign_batch_event(ident,triage()['facts'],[1,0,0])
        with self.assertRaises(Exception):self.db.finalize_batch_event([ident],ident,impact(),[{}],'alert')
        self.assertEqual(self.db.stats()['analyses'],0)
        self.assertEqual(self.db.batch_job(ident).status,'processing')

if __name__=='__main__':unittest.main()
