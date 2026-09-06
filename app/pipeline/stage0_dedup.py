import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..config import Settings
from ..db.models import Event
from ..db.repository import Database
from ..providers.router import LLMRouter
from ..sources.base import RawNews
from ..utils.jsonx import as_float
from ..utils.text import cosine, exact_hash, normalize, normalized_hash, truncate
from .prompts import FACT_EXTRACTION_SYSTEM, article_block

log = logging.getLogger(__name__)

_STATE_KEYS = ("decision", "date", "amount_usd", "price", "percentage", "count", "location", "time_reference")


@dataclass
class Stage0Result:
    decision: str                      # DUPLICATE / UPDATE / NEW
    news_id: int
    event: Optional[Event] = None
    facts: Dict[str, Any] = field(default_factory=dict)
    changes: Dict[str, Any] = field(default_factory=dict)
    similarity: float = 0.0
    embedding: Optional[List[float]] = None
    reason: str = ""


class Stage0:
    def __init__(self, settings: Settings, db: Database, router: LLMRouter):
        self.s, self.db, self.router = settings, db, router

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _identity_match(facts: dict, ev: Event) -> bool:
        if (facts.get("event_type") or "OTHER").upper() != (ev.event_type or "OTHER").upper():
            return False
        ent_a, ent_b = normalize(facts.get("entity") or ""), normalize(ev.entity or "")
        ent_ok = bool(ent_a and ent_b) and (ent_a in ent_b or ent_b in ent_a or
                                            len(set(ent_a.split()) & set(ent_b.split())) >= 1)
        assets_a, assets_b = set(map(str.upper, facts.get("assets") or [])), set(map(str.upper, ev.assets or []))
        asset_ok = (not assets_a and not assets_b) or bool(assets_a & assets_b)
        act_ok = normalize(facts.get("action") or "") == normalize(ev.action or "") or \
            bool(set(normalize(facts.get("action") or "").split("_")) & set(normalize(ev.action or "").split("_")))
        return ent_ok and asset_ok and act_ok

    @staticmethod
    def _diff_state(facts: dict, ev: Event) -> Dict[str, Any]:
        changes: Dict[str, Any] = {}
        new_state, old_state = facts.get("state") or {}, ev.state or {}
        for k in _STATE_KEYS:
            nv, ov = new_state.get(k), old_state.get(k)
            if nv in (None, "", []):
                continue
            if isinstance(nv, (int, float)) or isinstance(ov, (int, float)):
                nf, of = as_float(nv, None), as_float(ov, None) if ov not in (None, "") else None
                if of is None or (nf is not None and of and abs(nf - of) / max(abs(of), 1e-9) > 0.01) or \
                        (nf is not None and not of):
                    changes[k] = {"old": ov, "new": nv}
            elif normalize(str(nv)) != normalize(str(ov or "")):
                changes[k] = {"old": ov, "new": nv}
        new_status = (facts.get("status") or "").upper()
        if new_status and new_status != (ev.status or "").upper():
            changes["status"] = {"old": ev.status, "new": new_status}
        old_claims = {normalize(c) for c in (ev.key_claims or [])}
        novel = [c for c in (facts.get("key_claims") or []) if normalize(c) not in old_claims]
        # claim جدید فقط وقتی حساب می‌شود که واقعاً متفاوت باشد (نه بازنویسی)
        truly_novel = [c for c in novel if not any(
            len(set(normalize(c).split()) & set(o.split())) / max(len(set(normalize(c).split())), 1) > 0.7
            for o in old_claims)]
        if truly_novel:
            changes["new_claims"] = truly_novel
        return changes

    async def _extract_facts(self, raw: RawNews) -> Dict[str, Any]:
        user = article_block(raw.title, truncate(raw.content, 3500), raw.source,
                             raw.published_at.isoformat() if raw.published_at else "unknown")
        res = await self.router.ask_json(self.s.stage0_fact_model, FACT_EXTRACTION_SYSTEM, user, max_tokens=900)
        if not res.ok:
            # fallback به یکی از مدل‌های استخر اصلی
            for spec in self.s.stage_models:
                if spec != self.s.stage0_fact_model:
                    res = await self.router.ask_json(spec, FACT_EXTRACTION_SYSTEM, user, max_tokens=900)
                    if res.ok:
                        break
        facts = res.data if res.ok else {}
        facts.setdefault("event_type", "OTHER")
        facts["event_type"] = str(facts["event_type"]).upper()
        facts.setdefault("assets", [])
        facts["assets"] = [str(a).upper().replace("$", "") for a in (facts["assets"] or []) if a][:8]
        facts.setdefault("state", {})
        facts.setdefault("key_claims", [])
        return facts

    # ------------------------------------------------------------------ main
    async def run(self, raw: RawNews) -> Stage0Result:
        eh, nh = exact_hash(raw.title, raw.content), normalized_hash(raw.title, raw.content)

        # 1) Hash dedup — بدون هزینه
        prior = self.db.find_news_by_hash(eh, nh)
        if prior is not None:
            n = self.db.add_news(source=raw.source, url=raw.url, title=raw.title, content=raw.content,
                                 published_at=raw.published_at, exact_hash=eh, normalized_hash=nh,
                                 event_id=prior.event_id, dedup_result="DUPLICATE", pipeline_status="dropped",
                                 dropped_at_stage="stage0")
            if prior.event_id:
                self.db.touch_event_duplicate(prior.event_id, raw.source)
            return Stage0Result("DUPLICATE", n.id, self.db.get_event(prior.event_id) if prior.event_id else None,
                                reason="hash match")

        # 2) Embedding + candidate search (7 روز)
        emb_text = f"{raw.title}\n{truncate(raw.content, 1500)}"
        embedding = await self.router.embed(emb_text)
        candidates = []
        for ev in self.db.recent_events(self.s.search_window_days):
            if ev.embedding:
                sim = cosine(embedding, ev.embedding)
                if sim >= self.s.similarity_threshold:
                    candidates.append((sim, ev))
        candidates.sort(key=lambda x: -x[0])
        candidates = candidates[:3]

        # 3) Fact extraction (یک call ارزان)
        facts = await self._extract_facts(raw)

        n = self.db.add_news(source=raw.source, url=raw.url, title=raw.title, content=raw.content,
                             published_at=raw.published_at, exact_hash=eh, normalized_hash=nh,
                             embedding=embedding, pipeline_status="stage0")

        # 4) Event assignment via identity
        matched: Optional[Event] = None
        matched_sim = 0.0
        for sim, ev in candidates:
            if self._identity_match(facts, ev) or (sim >= self.s.identity_sim_threshold and
                                                   facts["event_type"] == (ev.event_type or "").upper()):
                matched, matched_sim = ev, sim
                break

        if matched is None:
            ev = self.db.create_event(
                title=facts.get("summary") or raw.title, event_type=facts["event_type"],
                entity=facts.get("entity") or "", assets=facts["assets"], action=facts.get("action") or "",
                target=facts.get("target") or "", status=(facts.get("status") or "REPORTED").upper(),
                state=facts.get("state") or {}, key_claims=facts.get("key_claims") or [], embedding=embedding,
                sources=[raw.source])
            self.db.update_news(n.id, event_id=ev.id, dedup_result="NEW")
            log.info("Stage0 NEW  event#%d [%s] %s", ev.id, ev.event_type, raw.title[:70])
            return Stage0Result("NEW", n.id, ev, facts, {}, max((c[0] for c in candidates), default=0.0),
                                embedding, "no identity match" if candidates else "no candidates")

        # 5) State comparison
        changes = self._diff_state(facts, matched)
        if changes:
            self.db.apply_event_update(matched.id, n.id, facts.get("state") or {}, facts.get("key_claims") or [],
                                       (facts.get("status") or "").upper(), changes, raw.source)
            self.db.update_news(n.id, event_id=matched.id, dedup_result="UPDATE")
            log.info("Stage0 UPDATE event#%d sim=%.2f changes=%s", matched.id, matched_sim, list(changes))
            return Stage0Result("UPDATE", n.id, self.db.get_event(matched.id), facts, changes, matched_sim,
                                embedding, "state changed")

        self.db.touch_event_duplicate(matched.id, raw.source)
        self.db.update_news(n.id, event_id=matched.id, dedup_result="DUPLICATE", pipeline_status="dropped",
                            dropped_at_stage="stage0")
        log.info("Stage0 DUP  event#%d sim=%.2f", matched.id, matched_sim)
        return Stage0Result("DUPLICATE", n.id, matched, facts, {}, matched_sim, embedding, "same state")
