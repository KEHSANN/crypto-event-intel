"""Event assignment from ALREADY validated batched facts and embeddings. No LLM calls."""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional
from ..utils.text import cosine, normalize

@dataclass
class Stage0Result:
    decision: str
    news_id: int
    event: Any = None
    facts: Dict = field(default_factory=dict)
    changes: Dict = field(default_factory=dict)
    similarity: float = 0.0
    embedding: Optional[list] = None
    reason: str = ''

class Stage0:
    def __init__(self,settings,db,router):
        self.s,self.db,self.router = settings,db,router

    @staticmethod
    def _identity_match(facts, ev):
        if facts['event_type'] != ev.event_type:
            return False
        # Asset overlap or vector similarity alone cannot prove event identity.
        for key in ['entity','action']:
            a,b = normalize(facts.get(key,'')),normalize(getattr(ev,key,'') or '')
            if not a or a != b:
                return False
        if normalize(facts.get('target','')) != normalize(ev.target or ''):
            return False
        aa,bb = set(facts.get('assets') or []),set(ev.assets or [])
        if aa and bb and not aa.intersection(bb):
            return False
        a,b = (facts.get('state') or {}).get('date'),(ev.state or {}).get('date')
        if a and b and normalize(str(a)) != normalize(str(b)):
            return False
        return True

    @staticmethod
    def _diff_state(facts,ev):
        changes = {}
        for key,new in facts.get('state',{}).items():
            if new in (None,'',[]):
                continue
            old = (ev.state or {}).get(key)
            if isinstance(new,(int,float)) and not isinstance(new,bool):
                # Zero-to-zero is NOT new information; material numeric changes are preserved.
                if old is None or new != old:
                    changes[key] = {'old':old,'new':new}
            elif normalize(str(new)) != normalize(str(old or '')):
                changes[key] = {'old':old,'new':new}
        status = facts.get('status','REPORTED')
        # Do not downgrade a confirmed/completed event because another source merely reports it.
        if status != ev.status and not (status == 'REPORTED' and ev.status in {'CONFIRMED','COMPLETED','DENIED'}):
            changes['status'] = {'old':ev.status,'new':status}
        old_claims = [normalize(c) for c in (ev.key_claims or [])]
        new_claims = []
        for claim in facts.get('key_claims',[]):
            c = normalize(claim)
            numbers = set(re.findall(r'\d+(?:\.\d+)?',c))
            polarity = set(c.split()) & {'not','no','denied','rejected','approved','never'}
            redundant = False
            for old in old_claims:
                a,b = set(c.split()),set(old.split())
                overlap = len(a&b)/max(len(a|b),1)
                if c == old or (overlap >= 0.85 and numbers == set(re.findall(r'\d+(?:\.\d+)?',old))
                    and polarity == (set(old.split()) & {'not','no','denied','rejected','approved','never'})):
                    redundant = True
                    break
            if not redundant:
                new_claims.append(claim)
        if new_claims:
            changes['new_claims'] = new_claims
        return changes

    async def run_prepared(self,job,facts,embedding,candidates):
        if job.assignment:
            data = job.assignment
            return Stage0Result(data['decision'],data['news_id'],self.db.get_event(data['event_id']),
                                facts,data['changes'],embedding=embedding,reason='checkpoint')
        matched, best = None,0.0
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None)-timedelta(hours=self.s.event_identity_window_hours)
        for ev in candidates:
            if not ev.embedding or len(ev.embedding) != len(embedding):
                continue
            if ev.updated_at < cutoff or not self._identity_match(facts,ev):
                continue
            sim = cosine(embedding,ev.embedding)
            if sim >= self.s.identity_sim_threshold and sim > best:
                matched,best = ev,sim
        changes = self._diff_state(facts,matched) if matched else {}
        facts = dict(facts)
        if matched and facts['status'] == 'REPORTED' and matched.status in {'CONFIRMED','COMPLETED','DENIED'}:
            facts['status'] = matched.status
        data = self.db.assign_batch_event(job.id,facts,embedding,matched.id if matched else None,changes)
        ev = self.db.get_event(data['event_id'])
        candidates[:] = [x for x in candidates if x.id != ev.id]
        candidates.insert(0,ev)
        del candidates[self.s.max_event_candidates:]
        return Stage0Result(data['decision'],data['news_id'],ev,facts,data['changes'],best,embedding)

    async def run(self,raw):
        raise RuntimeError('Use Pipeline.process/process_pending; Stage0 now requires batched facts and embeddings')
