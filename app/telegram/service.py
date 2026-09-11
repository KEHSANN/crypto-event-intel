"""Server-side authorization + data service. No Telegram import, so it is testable.

Every read a handler performs goes through here, and every method re-derives the
plan from the database instead of trusting anything that arrived with the update.
The rules live in access_policy.py; this file only enforces them and shapes data.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

from . import access_policy, keyboards, pro_flow, search_input, ui_state, views
from .plans import (FEATURE_ADVANCED_INTELLIGENCE, FEATURE_CUSTOM_FILTERS, FEATURE_FULL_ANALYSIS,
                    FEATURE_NEWS_ALL, FEATURE_RELATED_EVENTS, FEATURE_SEARCH, FEATURE_SOURCES,
                    FEATURE_WATCHLIST, PLAN_NORMAL, PLAN_PRO, has_feature, normalize_plan)
from .ratelimit import RateLimiter

log = logging.getLogger(__name__)

GATE_BANNED = 'banned'
GATE_RATE = 'rate'
GATE_MEMBERSHIP = 'membership'
GATE_PLAN = 'plan'
GATE_ADMIN = 'admin'

# One support message stays one message: long enough for a real explanation.
MAX_CONTACT_LENGTH = 1500

# /filters shortcuts named in the spec.
TYPE_SHORTCUTS = {
    'SECURITY': ('SECURITY_INCIDENT', 'EXCHANGE_HACK'),
    'REGULATION': ('REGULATION', 'LEGAL_ACTION'),
    'ETF': ('ETF_APPROVAL', 'ETF_FLOWS'),
    'INSTITUTIONAL': ('INSTITUTIONAL_ADOPTION',),
    'MACRO': ('MACRO',),
}


@dataclass
class UserContext:
    id: int
    telegram_user_id: int
    chat_id: int
    plan: str = PLAN_NORMAL
    username: str = ''
    first_name: str = ''
    is_admin: bool = False
    is_banned: bool = False
    subscription_status: str = ''
    activated_at: str = None
    expires_at: str = None
    reference: str = ''
    created_at: str = None
    prefs: dict = field(default_factory=dict)

    @property
    def is_pro(self) -> bool:
        return normalize_plan(self.plan) == PLAN_PRO

    @property
    def tiers(self) -> tuple:
        return access_policy.visible_tiers(self.plan)


@dataclass
class Gate:
    kind: str
    message: str
    keyboard: tuple = ()

    @property
    def blocked(self) -> bool:
        return True


# Screen kinds returned by the message/search router.
SCREEN_IGNORED = 'ignored'      # ordinary chat text: never a search
SCREEN_HINT = 'hint'            # in a flow, but the message cannot be used yet
SCREEN_LOCKED = 'locked'        # NORMAL user hit a PRO feature
SCREEN_SEARCH = 'search'        # the search prompt: waiting for a query
SCREEN_RESULTS = 'results'      # a search actually ran
SCREEN_CANCELLED = 'cancelled'  # the user left a flow
SCREEN_SENT = 'sent'            # a Contact Admin message left the building


@dataclass
class Screen:
    """One rendered answer: text plus the keyboard that belongs to it."""
    kind: str
    text: str = ''
    keyboard: tuple = ()

    @property
    def searched(self) -> bool:
        return self.kind == SCREEN_RESULTS


class BotService:
    def __init__(self, settings, db, membership=None, limiter=None, states=None):
        self.s = settings
        self.db = db
        self.membership = membership
        # Which users are mid-flow (entering a search query, sending PRO proof).
        # Ephemeral by design: after a restart a stray message is not a search.
        self.states = states or ui_state.UiStateStore()
        self.thresholds = access_policy.AccessThresholds.from_settings(settings)
        self.page_size = max(1, int(getattr(settings, 'bot_page_size', 5)))
        self.limiter = limiter or RateLimiter(getattr(settings, 'bot_rate_limit_per_minute', 20))
        self.admin_ids = frozenset(int(x) for x in (getattr(settings, 'telegram_admin_ids', ()) or ()))

    # -------------------------------------------------------------- identity
    def is_admin(self, telegram_user_id) -> bool:
        """Admin comes ONLY from TELEGRAM_ADMIN_IDS. Never from the database."""
        try:
            return int(telegram_user_id) in self.admin_ids
        except (TypeError, ValueError):
            return False

    def context(self, telegram_user_id, chat_id=None, username='', first_name='',
                language_code='') -> UserContext:
        snapshot = self.db.upsert_bot_user(telegram_user_id, chat_id=chat_id, username=username,
                                          first_name=first_name, language_code=language_code)
        prefs = self.db.bot_prefs(snapshot['id'])
        return UserContext(id=snapshot['id'], telegram_user_id=snapshot['telegram_user_id'],
                           chat_id=snapshot['chat_id'], plan=snapshot['plan'],
                           username=snapshot.get('username') or '',
                           first_name=snapshot.get('first_name') or '',
                           is_admin=self.is_admin(snapshot['telegram_user_id']),
                           is_banned=snapshot['is_banned'],
                           subscription_status=snapshot['subscription_status'],
                           activated_at=snapshot['activated_at'], expires_at=snapshot['expires_at'],
                           reference=snapshot['reference'], created_at=snapshot['created_at'],
                           prefs=prefs)

    # ----------------------------------------------------------------- gates
    def rate_gate(self, ctx) -> Gate:
        if self.limiter.allow(ctx.telegram_user_id):
            return None
        return Gate(GATE_RATE, views.rate_limited(self.limiter.retry_after(ctx.telegram_user_id)))

    def ban_gate(self, ctx) -> Gate:
        return Gate(GATE_BANNED, views.banned()) if ctx.is_banned else None

    def _membership_denied(self, unavailable=False) -> Gate:
        """The only screen a non-member ever sees. No exception detail in it."""
        url = str(getattr(self.s, 'bot_channel_url', '') or '')
        message = views.membership_unavailable() if unavailable else views.membership_required()
        return Gate(GATE_MEMBERSHIP, message, keyboards.membership_gate(url))

    async def membership_gate(self, ctx, force=False) -> Gate:
        """BOT_REQUIRE_CHANNEL. Verified server-side against the Telegram API.

        Admins are exempt. Ordinary requests may reuse the cached verdict for
        BOT_MEMBERSHIP_TTL_SECONDS, but `force=True` (the ✅ Check Membership
        button) ALWAYS calls Telegram again, so somebody who just joined is let in
        immediately and never has to restart the bot.

        Failure is closed: a timeout, a permission problem or any other API error
        denies access, is logged server-side, and is not written to the cache, so
        one bad call cannot lock a real member out for the rest of the TTL.
        """
        if not getattr(self.s, 'bot_require_channel', False) or ctx.is_admin:
            return None
        channel = str(getattr(self.s, 'bot_channel_id', '') or '')
        if not channel:
            log.warning('BOT_REQUIRE_CHANNEL is on but BOT_CHANNEL_ID is empty; gate skipped')
            return None
        ttl = int(getattr(self.s, 'bot_membership_ttl_seconds', 600))
        cached = self.db.membership(ctx.id, channel, ttl_seconds=ttl)
        if not force and cached and cached.get('fresh'):
            return None if cached.get('is_member') else self._membership_denied()
        if self.membership is None:
            # No verifier wired: only a previous server-side verification counts.
            return None if (cached and cached.get('is_member')) else self._membership_denied()
        result = await self.membership.check(ctx.telegram_user_id, channel)
        if not result.verified:
            self.db.bot_log('membership_check_failed', user_id=ctx.id,
                            telegram_user_id=ctx.telegram_user_id, outcome='error',
                            detail=f'channel={channel} error={result.error}')
            return self._membership_denied(unavailable=True)
        self.db.set_membership(ctx.id, channel, result.is_member, result.status)
        if result.is_member:
            return None
        # 'left', 'kicked' and a restricted member with is_member=False land here.
        self.db.bot_log('membership_denied', user_id=ctx.id,
                        telegram_user_id=ctx.telegram_user_id, outcome='denied',
                        detail=f'channel={channel} status={result.status}')
        return self._membership_denied()

    def feature_gate(self, ctx, feature) -> Gate:
        if feature is None or has_feature(ctx.plan, feature):
            return None
        reasons = {
            FEATURE_NEWS_ALL: 'Important, High and Critical events are PRO only.',
            FEATURE_FULL_ANALYSIS: 'Full analysis of an event is a PRO feature.',
            FEATURE_SEARCH: 'Search across news, events, assets and sources is PRO.',
            FEATURE_WATCHLIST: 'Watchlists are a PRO feature.',
            FEATURE_CUSTOM_FILTERS: 'Custom filters are a PRO feature.',
            FEATURE_RELATED_EVENTS: 'Related events are a PRO feature.',
            FEATURE_ADVANCED_INTELLIGENCE: 'Advanced intelligence is a PRO feature.',
            FEATURE_SOURCES: 'Source lists are a PRO feature.',
        }
        return Gate(GATE_PLAN, views.denied(reasons.get(feature, 'This feature requires PRO.')))

    def admin_gate(self, ctx) -> Gate:
        if ctx.is_admin:
            return None
        # Deliberately generic: an unauthorized user learns nothing about the panel.
        self.db.bot_log('admin_denied', user_id=ctx.id, telegram_user_id=ctx.telegram_user_id,
                        outcome='denied', detail='non-admin attempted the admin panel')
        return Gate(GATE_ADMIN, '❓ Unknown command.')

    async def guard(self, ctx, feature=None, admin=False) -> Gate:
        """One call, all gates, always in the same order."""
        for gate in (self.ban_gate(ctx), self.rate_gate(ctx)):
            if gate:
                return gate
        gate = await self.membership_gate(ctx)
        if gate:
            return gate
        if admin:
            return self.admin_gate(ctx)
        return self.feature_gate(ctx, feature)

    # ------------------------------------------------------------------ news
    def news(self, ctx, page=0, critical_only=False):
        """Feed for this user. NORMAL never receives PRO_ONLY text, only a count."""
        page = max(0, int(page or 0))
        prefs = ctx.prefs or {}
        locked_tier = None
        if not ctx.is_pro and self.thresholds.show_locked_teaser:
            locked_tier = access_policy.TIER_PRO_ONLY
        result = self.db.news_feed(
            tiers=ctx.tiers, limit=self.page_size, offset=page*self.page_size,
            days=int(getattr(self.s, 'bot_news_max_age_days', 7)),
            critical_only=critical_only,
            assets=prefs.get('assets') if ctx.is_pro else None,
            event_types=prefs.get('event_types') if ctx.is_pro else None,
            locked_tier=locked_tier)
        return result

    def event_view(self, ctx, event_id):
        """Authorize first, render second. Returns (text, allowed, detail)."""
        access = self.db.event_access(int(event_id))
        if access is None:
            return ('❓ Event not found.', False, None)
        verdict = access_policy.classify(
            importance=access['importance'], alert_priority=access['alert_priority'],
            is_critical=access['is_critical'], price_impact=access['price_impact'],
            novelty=access['novelty'], thresholds=self.thresholds)
        if not access_policy.can_see_event(ctx.plan, verdict):
            self.db.bot_log('event_locked', user_id=ctx.id, telegram_user_id=ctx.telegram_user_id,
                            outcome='denied', detail=f'event={event_id} tier={verdict.tier}')
            return (views.locked_event(), False, None)
        detail = self.db.event_detail(int(event_id))
        if detail is None:
            return ('❓ Event not found.', False, None)
        if not ctx.is_pro:
            # Belt and braces: strip PRO-only payload before it reaches a renderer.
            detail = self.public_projection(detail)
        return (views.event_card(detail, ctx.plan), True, detail)

    @staticmethod
    def public_projection(detail):
        """What a NORMAL user may ever see about a PUBLIC event."""
        keep = ('event_id', 'title', 'event_type', 'importance', 'alert_priority', 'novelty',
                'created_at', 'updated_at', 'article_count', 'source_count', 'has_analysis',
                'tier', 'status')
        return {k: detail.get(k) for k in keep}

    def full_analysis(self, ctx, event_id):
        detail = self.db.event_detail(int(event_id))
        if detail is None:
            return '❓ Event not found.'
        if not access_policy.can_see_full_analysis(ctx.plan):
            return views.denied('Full analysis of an event is a PRO feature.')
        return views.full_analysis(detail)

    def sources_view(self, ctx, event_id):
        detail = self.db.event_detail(int(event_id))
        if detail is None:
            return '❓ Event not found.'
        return views.sources(detail)

    def related_view(self, ctx, event_id):
        detail = self.db.event_detail(int(event_id))
        if detail is None:
            return '❓ Event not found.'
        rows = self.db.related_events(detail.get('event_type') or '', detail.get('assets_list') or [],
                                      int(event_id), days=30, limit=5)
        return views.related(rows)

    # ---------------------------------------------------------------- search
    def awaiting_search(self, ctx) -> bool:
        """True only between tapping 🔎 Search and the next message."""
        return self.states.is_active(ctx.telegram_user_id, ui_state.STATE_SEARCH)

    def search_open(self, ctx) -> Screen:
        """The 🔎 Search button and /search. Opens the input state, searches nothing."""
        if not has_feature(ctx.plan, FEATURE_SEARCH):
            self.states.clear(ctx.telegram_user_id, ui_state.STATE_SEARCH)
            return Screen(SCREEN_LOCKED, views.search_locked(),
                          keyboards.search_prompt(ctx.plan))
        self.states.set(ctx.telegram_user_id, ui_state.STATE_SEARCH)
        return Screen(SCREEN_SEARCH, views.search_prompt(), keyboards.search_prompt(ctx.plan))

    # Historical name, same behaviour as the button.
    def search_screen(self, ctx) -> Screen:
        return self.search_open(ctx)

    def search_cancel(self, ctx) -> Screen:
        self.states.clear(ctx.telegram_user_id, ui_state.STATE_SEARCH)
        return Screen(SCREEN_CANCELLED, views.search_cancelled(), keyboards.home_only())

    def search_message(self, ctx, text) -> Screen:
        """Route one raw user message.

        A message is a query ONLY while the user is inside the search state, and
        exactly one message is consumed: the state is cleared before the backend
        runs. Outside the state this returns SCREEN_IGNORED, so ordinary chat text
        never reaches the search backend.
        """
        if not self.awaiting_search(ctx):
            return Screen(SCREEN_IGNORED)
        # The PRO check comes first, so a NORMAL user never learns whether their
        # query would have matched anything.
        if not has_feature(ctx.plan, FEATURE_SEARCH):
            self.states.clear(ctx.telegram_user_id, ui_state.STATE_SEARCH)
            self.db.bot_log('search_denied', user_id=ctx.id,
                            telegram_user_id=ctx.telegram_user_id, outcome='denied',
                            detail='NORMAL plan attempted search')
            return Screen(SCREEN_LOCKED, views.search_locked(),
                          keyboards.search_prompt(ctx.plan))
        parsed = search_input.parse(text)
        if not parsed.is_search:
            # Empty or oversized: stay in the state and ask again.
            self.states.touch(ctx.telegram_user_id)
            return Screen(SCREEN_HINT, views.search_hint(parsed),
                          keyboards.search_prompt(ctx.plan))
        self.states.clear(ctx.telegram_user_id, ui_state.STATE_SEARCH)
        return self.run_search(ctx, parsed.query)

    def run_search(self, ctx, query) -> Screen:
        """Server-side PRO check, then the existing search backend, unchanged."""
        if not has_feature(ctx.plan, FEATURE_SEARCH):
            return Screen(SCREEN_LOCKED, views.search_locked(),
                          keyboards.search_prompt(ctx.plan))
        parsed = search_input.parse(query)
        if not parsed.is_search:
            return Screen(SCREEN_HINT, views.search_hint(parsed),
                          keyboards.search_prompt(ctx.plan))
        term = parsed.query
        # Unchanged call into the existing backend: same signature, same filters.
        result = self.db.search(ctx.tiers, term, limit=self.page_size,
                                days=int(getattr(self.s, 'bot_search_max_age_days', 30)))
        self.db.bot_log('search', user_id=ctx.id, telegram_user_id=ctx.telegram_user_id,
                        detail=f'len={len(term)}')
        self.states.clear(ctx.telegram_user_id, ui_state.STATE_SEARCH)
        return Screen(SCREEN_RESULTS, views.search_results(term, result),
                      keyboards.search_results())

    def search(self, ctx, term):
        """Kept for compatibility: same backend, same tier filter, new rendering."""
        return self.run_search(ctx, term).text

    # ---------------------------------------------------------- contact admin
    def admin_contact_id(self):
        """The configured administrator shown to users. Never hardcoded.

        Read from the existing TELEGRAM_ADMIN_IDS setting; the lowest configured id
        is used so the value is stable instead of depending on env ordering.
        """
        return min(self.admin_ids) if self.admin_ids else None

    def admin_contact_username(self):
        """The support username shown to users, from TELEGRAM_CONTACT_USERNAME."""
        return str(getattr(self.s, 'telegram_contact_username', '') or '').strip()

    def awaiting_contact(self, ctx) -> bool:
        """True only between tapping 📩 Contact Admin and the next message."""
        return self.states.is_active(ctx.telegram_user_id, ui_state.STATE_CONTACT)

    def contact_open(self, ctx) -> Screen:
        """📩 Contact Admin: open the input state, send nothing yet."""
        if self.admin_contact_id() is None:
            self.states.clear(ctx.telegram_user_id, ui_state.STATE_CONTACT)
            return Screen(SCREEN_HINT, views.contact_admin_unavailable(),
                          keyboards.home_only())
        self.states.set(ctx.telegram_user_id, ui_state.STATE_CONTACT)
        return Screen(SCREEN_HINT, views.contact_admin_prompt(self.admin_contact_username()),
                      keyboards.contact_admin())

    def contact_cancel(self, ctx) -> Screen:
        self.states.clear(ctx.telegram_user_id, ui_state.STATE_CONTACT)
        return Screen(SCREEN_CANCELLED, views.contact_admin_cancelled(), keyboards.home_only())

    def contact_close(self, ctx) -> bool:
        """Silently leave the flow, so a later message is ordinary chat again."""
        return self.states.clear(ctx.telegram_user_id, ui_state.STATE_CONTACT)

    def contact_message(self, ctx, text='', file_reference='', file_kind=''):
        """Route one message written in Contact Admin mode.

        Returns (Screen, payload_or_None). The payload is what the bot forwards to
        the configured administrator; the recipient list stays server-side and is
        never derived from anything the user sent.
        """
        if not self.awaiting_contact(ctx):
            return (Screen(SCREEN_IGNORED), None)
        if self.admin_contact_id() is None:
            self.states.clear(ctx.telegram_user_id, ui_state.STATE_CONTACT)
            return (Screen(SCREEN_HINT, views.contact_admin_unavailable(),
                           keyboards.home_only()), None)
        body = ' '.join(str(text or '').split())
        if not body and not file_reference:
            self.states.touch(ctx.telegram_user_id)
            return (Screen(SCREEN_HINT, views.contact_admin_empty(),
                           keyboards.contact_admin()), None)
        payload = {'user_id': ctx.id, 'telegram_user_id': ctx.telegram_user_id,
                   'username': ctx.username, 'first_name': ctx.first_name,
                   'plan': ctx.plan, 'text': body[:MAX_CONTACT_LENGTH],
                   'file_reference': str(file_reference or ''),
                   'file_kind': str(file_kind or '')}
        # One tap sends one message: the state closes here, so nothing the user
        # types later is forwarded by accident.
        self.states.clear(ctx.telegram_user_id, ui_state.STATE_CONTACT)
        self.db.bot_log('contact_admin', user_id=ctx.id,
                        telegram_user_id=ctx.telegram_user_id,
                        detail=f'chars={len(body)} attachment={payload["file_kind"] or "none"}')
        return (Screen(SCREEN_SENT, views.contact_admin_sent(),
                       keyboards.contact_admin_done()), payload)

    # ----------------------------------------------------------- PRO requests
    def pro_config(self):
        return self.db.pro_config()

    def awaiting_payment_proof(self, ctx) -> bool:
        """True while an open request may still receive proof.

        Both the UI state (the user tapped ✅ I Have Paid) and an open request in
        persistence count, so a restart does not strand somebody mid-payment.
        """
        if self.states.is_active(ctx.telegram_user_id, ui_state.STATE_PRO_PROOF):
            return True
        return pro_flow.accepts_proof(self.db.open_pro_request(ctx.id))

    def pro_overview(self, ctx) -> Screen:
        """💎 Request PRO: price, wallet, network and duration in ONE message."""
        config = self.db.pro_config()
        if ctx.is_pro:
            return Screen(SCREEN_IGNORED, views.account(ctx), keyboards.home_only())
        if not pro_flow.is_configured(config):
            return Screen(SCREEN_LOCKED, views.pro_not_configured(),
                          keyboards.pro_payment(configured=False))
        request = self.db.open_pro_request(ctx.id)
        if request and pro_flow.normalize_status(request['status']) == pro_flow.STATUS_SUBMITTED:
            return Screen(SCREEN_LOCKED, views.pro_pending(request), keyboards.pro_pending())
        return Screen(SCREEN_LOCKED,
                      views.pro_payment(config, request,
                                        admin_id=self.admin_contact_username()),
                      keyboards.pro_payment())

    def pro_paid(self, ctx) -> Screen:
        """✅ I Have Paid: open the request and wait for whatever proof arrives."""
        config = self.db.pro_config()
        if ctx.is_pro:
            return Screen(SCREEN_IGNORED, views.account(ctx), keyboards.home_only())
        if not pro_flow.is_configured(config):
            return Screen(SCREEN_LOCKED, views.pro_not_configured(),
                          keyboards.pro_payment(configured=False))
        request = self.db.create_pro_request(ctx.id)
        self.states.set(ctx.telegram_user_id, ui_state.STATE_PRO_PROOF,
                        {'request_id': (request or {}).get('id')})
        if request and pro_flow.normalize_status(request['status']) == pro_flow.STATUS_SUBMITTED:
            return Screen(SCREEN_LOCKED, views.pro_pending(request), keyboards.pro_pending())
        return Screen(SCREEN_LOCKED,
                      views.pro_proof_prompt(config, admin_id=self.admin_contact_username()),
                      keyboards.pro_proof())

    # Historical name: starting the flow now means "I have paid".
    def pro_start(self, ctx) -> Screen:
        return self.pro_paid(ctx)

    def submit_proof(self, ctx, text='', file_reference='', file_kind=''):
        """Accept ANY submission and hand the request to the admins.

        Returns (Screen, request_to_notify_or_None). A photo, a document, a hash,
        a URL, a sentence, or several messages in a row: each one is stored and
        each one is enough. Nothing is rejected for the wrong shape - manual
        verification is the whole point of the flow.
        """
        if ctx.is_pro:
            return (Screen(SCREEN_IGNORED), None)
        request = self.db.open_pro_request(ctx.id)
        if not pro_flow.accepts_proof(request):
            if not self.states.is_active(ctx.telegram_user_id, ui_state.STATE_PRO_PROOF):
                return (Screen(SCREEN_IGNORED), None)
            request = self.db.create_pro_request(ctx.id)
        reference, note = pro_flow.split_submission(text)
        if file_reference and file_kind and file_kind not in ('photo', ''):
            note = pro_flow.merge_note(note, f'[{file_kind}] attached')
        stored = self.db.attach_pro_payment(ctx.id, screenshot=file_reference or None,
                                           tx_hash=reference or None, note=note or None)
        if stored is None:
            return (Screen(SCREEN_IGNORED), None)
        if not pro_flow.has_proof(stored):
            self.states.touch(ctx.telegram_user_id)
            return (Screen(SCREEN_HINT, views.pro_missing(), keyboards.pro_proof()), None)
        result = self.db.submit_pro_request(ctx.id) or stored
        self.states.touch(ctx.telegram_user_id)
        self.db.bot_log('pro_request_submitted', user_id=ctx.id,
                        telegram_user_id=ctx.telegram_user_id,
                        detail=f'request={result.get("id")} kinds={",".join(pro_flow.proof_items(result))}')
        return (Screen(SCREEN_LOCKED, views.pro_proof_saved(result), keyboards.pro_proof()),
                result)

    def pro_attach_screenshot(self, ctx, file_reference) -> Screen:
        """Compatibility wrapper: a screenshot alone is a complete submission."""
        return self.submit_proof(ctx, file_reference=file_reference, file_kind='photo')[0]

    def pro_attach_tx(self, ctx, text) -> Screen:
        """Compatibility wrapper: a hash, a link or a sentence, all accepted."""
        return self.submit_proof(ctx, text=text)[0]

    def pro_submit(self, ctx):
        """Explicit submit. Returns (Screen, request) so the bot can page admins."""
        if ctx.is_pro:
            return (Screen(SCREEN_IGNORED, views.account(ctx), keyboards.home_only()), None)
        request = self.db.open_pro_request(ctx.id)
        if not request:
            return (self.pro_paid(ctx), None)
        if pro_flow.normalize_status(request['status']) == pro_flow.STATUS_SUBMITTED:
            return (Screen(SCREEN_LOCKED, views.pro_pending(request), keyboards.pro_pending()),
                    None)
        if not pro_flow.has_proof(request):
            self.states.set(ctx.telegram_user_id, ui_state.STATE_PRO_PROOF,
                            {'request_id': request.get('id')})
            return (Screen(SCREEN_HINT, views.pro_missing(), keyboards.pro_proof()), None)
        result = self.db.submit_pro_request(ctx.id)
        if not result or result.get('missing'):
            return (Screen(SCREEN_HINT, views.pro_missing((result or {}).get('missing')),
                           keyboards.pro_proof()), None)
        self.db.bot_log('pro_request_submitted', user_id=ctx.id,
                        telegram_user_id=ctx.telegram_user_id, detail=f'request={result["id"]}')
        return (Screen(SCREEN_LOCKED, views.pro_submitted(result), keyboards.home_only()), result)

    def pro_cancel(self, ctx) -> Screen:
        self.states.clear(ctx.telegram_user_id, ui_state.STATE_PRO_PROOF)
        self.db.cancel_pro_request(ctx.id)
        return Screen(SCREEN_CANCELLED, views.pro_cancelled(), keyboards.home_only())

    # ------------------------------------------------------------- watchlist
    def watch(self, ctx, kind, value):
        try:
            added = self.db.watch_add(ctx.id, kind, value)
        except ValueError as exc:
            return f'⚠️ {exc}'
        return ('👁 Now watching <b>'+views.escape(str(value))+'</b>') if added else \
               ('👁 Already on your watchlist.')

    def unwatch(self, ctx, kind, value):
        removed = self.db.watch_remove(ctx.id, kind, value)
        return '🔻 Removed from your watchlist.' if removed else '⚠️ It was not on your watchlist.'

    def watchlist_view(self, ctx):
        return views.watchlist(self.db.watchlist(ctx.id))

    # ------------------------------------------------------------ preferences
    def toggle_pref(self, ctx, key):
        prefs = self.db.bot_prefs(ctx.id)
        if key == 'realtime':
            prefs = self.db.set_bot_prefs(ctx.id, realtime_enabled=not prefs['realtime_enabled'])
        elif key == 'stickers':
            prefs = self.db.set_bot_prefs(ctx.id, stickers_enabled=not prefs['stickers_enabled'])
        elif key == 'minprio' and ctx.is_pro:
            ladder = ['LOW', 'NORMAL', 'HIGH', 'CRITICAL']
            current = prefs['min_priority'] if prefs['min_priority'] in ladder else 'LOW'
            prefs = self.db.set_bot_prefs(
                ctx.id, min_priority=ladder[(ladder.index(current)+1) % len(ladder)])
        ctx.prefs = prefs
        return prefs

    def parse_filters(self, text):
        """`assets=BTC,ETH types=security,regulation min=HIGH` -> validated dict."""
        values = {}
        for token in str(text or '').split():
            if '=' not in token:
                continue
            key, raw = token.split('=', 1)
            key = key.strip().lower()
            items = [x.strip().upper() for x in raw.split(',') if x.strip()]
            if key in {'assets', 'asset'}:
                values['assets'] = items
            elif key in {'types', 'type', 'events'}:
                expanded = []
                for item in items:
                    expanded.extend(TYPE_SHORTCUTS.get(item, (item,)))
                values['event_types'] = list(dict.fromkeys(expanded))
            elif key in {'min', 'minimum', 'priority'}:
                values['min_priority'] = access_policy.normalize_priority(items[0] if items else 'LOW')
        return values

    def set_filters(self, ctx, text):
        values = self.parse_filters(text)
        if not values:
            return views.filters(self.db.bot_prefs(ctx.id))
        prefs = self.db.set_bot_prefs(ctx.id, **values)
        ctx.prefs = prefs
        return '✅ Filters updated.\n\n'+views.filters(prefs)

    # -------------------------------------------------------------- own data
    def my_alerts(self, ctx, page=0):
        rows = self.db.deliveries_for_user(ctx.id, limit=10, offset=max(0, int(page or 0))*10)
        return views.my_alerts(rows)

    def intelligence(self, ctx):
        return views.intelligence(self.db.intelligence_summary(
            days=int(getattr(self.s, 'bot_intel_window_days', 7))))

    def account(self, ctx):
        return views.account(ctx)

    def dashboard(self, ctx):
        return views.dashboard(ctx)
