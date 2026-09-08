"""Durable batch-first pipeline. Screening is batched; Heavy is per EVENT."""
import asyncio
import json
import logging
from collections import defaultdict
from datetime import datetime
from ..sources.base import RawNews
from ..sources.prefilter import Prefilter
from ..telegram.formatter import format_alert
from ..providers.base import BudgetExceeded
from .batch_triage import BatchTriage
from .consensus import mag_rank, max_magnitude
from .stage0_dedup import Stage0
from .stage_heavy import HeavyAnalysis
from .prompts import HEAVY_SYSTEM
log = logging.getLogger(__name__)

class Pipeline:
    def __init__(self,settings,db,router,bot,prices):
        self.s,self.db,self.router,self.bot,self.prices = settings,db,router,bot,prices
        self.prefilter = Prefilter(settings)
        self.triage = BatchTriage(settings,router)
        self.stage0 = Stage0(settings,db,router)
        self.heavy = HeavyAnalysis(settings,router)
        self._lock = asyncio.Lock()

    def enqueue(self,raw):
        result = self.prefilter.check(raw)
        return self.db.enqueue_news(raw,result.keep,result.reason)

    async def process(self,raw):
        # Compatibility for callers; ingestion uses enqueue + ONE process_pending call per cycle.
        self.enqueue(raw)
        await self.process_pending()

    async def flush_alerts(self):
        for row in self.db.due_alerts():
            try:
                sent = await self.bot.send_alert(row.text)
                self.db.finish_alert(row.id,sent is True,'Telegram delivery not confirmed' if sent is not True else '')
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.db.finish_alert(row.id,False,type(exc).__name__)

    async def process_pending(self):
        async with self._lock:
            pairs = self.db.claim_batch_jobs(self.s.max_jobs_per_cycle)
            try:
                await self._process(pairs)
            except BudgetExceeded:
                log.info('AI budget reached; unfinished jobs deferred without charging retry attempts')
            finally:
                # Covers cancellation/timeouts too; validated checkpoints are NOT erased.
                for job,news in pairs:
                    self.db.defer_job(job.id,'cycle interrupted or budget reached',self.s,penalize=False)

    async def _process(self,pairs):
        if not pairs:
            return
        active = []
        now = datetime.utcnow()
        for job, news in pairs:
            stamp = news.published_at or news.fetched_at
            if (now-stamp).total_seconds() > self.s.max_news_age_hours*3600:
                self.db.finish_job(job.id,'queue_stale')
            else:
                active.append((job,news))
        pairs = active
        fresh = [(j,n) for j,n in pairs if not j.triage]
        for chunk in self.triage.chunks(fresh):
            try:
                result = await self.triage.run(chunk,on_valid=lambda ident,item:self.db.checkpoint_job(ident,triage=item))
                for job,news,record in chunk:
                    if str(job.id) in result.errors:
                        self.db.defer_job(job.id,result.errors[str(job.id)],self.s)
            except BudgetExceeded:
                raise
            except Exception as exc:
                for job,news,record in chunk:
                    self.db.defer_job(job.id,'triage '+type(exc).__name__,self.s)
        eligible = []
        for old,news in pairs:
            job = self.db.batch_job(old.id)
            if job.status != 'processing' or not job.triage:
                continue
            if job.triage['decision'] == 'REMOVE':
                self.db.finish_job(job.id,'batch_triage')
            elif job.triage['importance'] < self.s.heavy_min_importance:
                self.db.finish_job(job.id,'importance')
            else:
                eligible.append((job,news))
        model_key = self.s.embed_model+':'+str(self.s.embed_dim)
        missing = [(j,n) for j,n in eligible if not j.assignment and (
            not j.embedding_cache or j.embedding_cache.get('model') != model_key)]
        for offset in range(0,len(missing),self.s.embedding_batch_size):
            group = missing[offset:offset+self.s.embedding_batch_size]
            texts = [n.title+'\n'+n.content[:1500] for j,n in group]
            try:
                vectors = await self.router.embed_many(texts)
                if len(vectors) != len(group):
                    raise ValueError('embedding result count')
                for (job,news),vector in zip(group,vectors):
                    self.db.checkpoint_job(job.id,embedding_cache={'model':model_key,'vector':vector})
            except BudgetExceeded:
                raise
            except Exception as exc:
                for job,news in group:
                    self.db.defer_job(job.id,'embedding '+type(exc).__name__,self.s)
        candidates = self.db.candidate_events(self.s.search_window_days,self.s.max_event_candidates,model_key)
        groups = defaultdict(list)
        # Within-cycle older facts are assigned first, reducing status reversal by late arrival.
        eligible.sort(key=lambda pair:(pair[1].published_at or pair[1].fetched_at,pair[0].id))
        for old,news in eligible:
            job = self.db.batch_job(old.id)
            if job.status != 'processing':
                continue
            try:
                vector = (job.embedding_cache or {}).get('vector',[])
                s0 = await self.stage0.run_prepared(job,job.triage['facts'],vector,candidates)
                if s0.decision == 'DUPLICATE':
                    self.db.finish_job(job.id,'stage0',duplicate=True)
                    continue
                groups[s0.event.id].append((self.db.batch_job(job.id),news,s0))
            except Exception as exc:
                self.db.defer_job(job.id,'assignment '+type(exc).__name__,self.s)
        ranked_groups = sorted(groups.items(),key=lambda pair:max(j.triage['importance'] for j,n,s in pair[1]),reverse=True)
        for event_id,group in ranked_groups:
            try:
                await self._analyze_event(event_id,group)
            except BudgetExceeded:
                raise
            except Exception as exc:
                log.warning('Event analysis deferred: %s',type(exc).__name__)
                for job,news,s0 in group:
                    self.db.defer_job(job.id,str(exc) if str(exc).startswith('Heavy context exceeds') else 'heavy '+type(exc).__name__,self.s)
        log.info('Batch funnel: input=%d important=%d event_groups=%d queue=%s',
                 len(pairs),len(eligible),len(groups),self.db.batch_stats())

    async def _analyze_event(self,event_id,group):
        leader,news,s0 = group[-1]
        event = self.db.get_event(event_id)
        triage = dict(leader.triage)
        triage['importance'] = max(j.triage['importance'] for j,n,s in group)
        # Shared checkpoint identifies exact input set; never reuse an older Heavy result
        # for a materially different update grouped in a later cycle.
        signature = ','.join(str(j.id) for j,n,s in group)
        cache = leader.heavy_cache
        if cache and cache.get('signature') == signature:
            heavy = cache['result']
        else:
            articles = [{'id':j.news_id,'source':n.source,'url':n.url,
                         'published_at':n.published_at.isoformat() if n.published_at else None,
                         'title':n.title[:300],'content':n.content[:2400],
                         'facts':j.triage['facts'],'changes':s.changes} for j,n,s in group[-8:]]
            snapshots = {}
            for asset in list(dict.fromkeys(['BTC']+(event.assets or [])))[:7]:
                snap = await self.prices.snapshot(asset)
                if snap:
                    snapshots[asset] = snap
            event_dump = {'id':event.id,'type':event.event_type,'entity':event.entity,'action':event.action,
                          'target':event.target,'status':event.status,'state':event.state,
                          'assets':event.assets,'key_claims':event.key_claims,'sources':event.sources,
                          'article_count':event.article_count,'first_seen':event.created_at}
            history = [{'at':u.created_at,'changes':u.changes} for u in self.db.event_updates(event_id,5)]
            # Bound historical context too; old large states must not inflate each Heavy request.
            related = self.db.related_events(event.event_type,event.assets or [],event_id,limit=2)
            context = HeavyAnalysis.build_context(json.dumps(articles,ensure_ascii=False),event_dump,history,
                related,json.dumps(snapshots),{'importance':triage['importance'],'reason':triage['reason']})
            prompt_bytes = len(HEAVY_SYSTEM.encode()) + 300
            if len(context.encode()) + prompt_bytes > self.s.batch_max_input_bytes:
                # Structured minimal context rather than slicing malformed JSON.
                context = json.dumps({'articles':articles[-3:],'event':event_dump,
                    'market':snapshots,'importance':triage['importance']},ensure_ascii=False,default=str)
            if len(context.encode()) + prompt_bytes > self.s.batch_max_input_bytes:
                raise ValueError('Heavy context exceeds BATCH_MAX_INPUT_BYTES; review context or raise the configured limit')
            heavy,results = await self.heavy.run(context)
            self.db.add_votes([{'news_id':news.id,'event_id':event_id,'stage':'heavy',
                'model_name':r.spec.name,'ok':r.ok,'output':r.data if r.ok else None,
                'error':r.error,'latency_ms':r.latency_ms} for r in results])
            if heavy.get('fallback_exhausted'):
                raise RuntimeError('all Heavy providers failed')
            for job,n,s in group:
                self.db.checkpoint_job(job.id,heavy_cache={'signature':signature,'result':heavy})
        assets = heavy.get('assets') or {}
        predictions = []
        for asset,data in (assets.items() if heavy.get('novelty') not in {'STALE','ALREADY_PRICED'} else []):
            entry = await self.prices.price(asset)
            predictions.append({'asset':asset,'event_type':event.event_type,'layer':'heavy',
                'direction':data['direction'],'magnitude':data['magnitude'],
                'expected_min_pct':data['expected_min_pct'],'expected_max_pct':data['expected_max_pct'],
                'confidence':data['confidence'],'horizon_minutes':data['horizon_minutes'],
                'entry_price':entry,'status':'OPEN' if entry else 'NO_PRICE'})
        text = None
        if assets and heavy.get('novelty') not in {'STALE','ALREADY_PRICED'} and mag_rank(max_magnitude(assets)) >= mag_rank(self.s.alert_min_magnitude):
            raw = RawNews(news.source,news.url,news.title,news.content,news.published_at)
            text = format_alert(raw,event,s0.decision,'heavy',heavy,None,heavy,triage)
        self.db.finalize_batch_event([j.id for j,n,s in group],leader.id,heavy,predictions,text)
