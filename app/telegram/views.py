"""Telegram HTML renderers for the two plans. Pure functions, no I/O.

Everything a NORMAL user could receive is rendered from an already-filtered
payload: the service layer strips titles, summaries and sources from PRO_ONLY
events *before* calling in here, so a rendering bug cannot leak content. These
functions also never print secrets, ids of other users, or provider keys.

Numerical price claims stay withheld by reusing the pipeline's own guard
(impact_policy.qualitative_text) instead of a second, divergent copy.
"""
from __future__ import annotations

from html import escape

from ..pipeline.impact_policy import qualitative_text
from . import pro_flow, search_input, stickers
from .access_policy import LOCKED_TEASER, UPGRADE_HINT
from .formatter import _units
from .plans import PLAN_PRO, normalize_plan

RULE = '━━━━━━━━━━━━━━'
BRAND = '🧠 NeuroPulse'
LIMIT = 3850

# Search takes plain text. There is no syntax to teach, only examples to give.
SEARCH_EXAMPLE = 'BTC'
SEARCH_EXAMPLES = ('BTC', 'Ethereum ETF', 'Bitcoin hack', 'Solana', 'BlackRock ETF')
DASHBOARD_LABEL = '🏠 Dashboard'
# How long an event button label may get before it stops fitting on a phone.
BUTTON_LABEL_LIMIT = 24


class Block:
    """Append-only text builder that never cuts an HTML tag in half."""

    def __init__(self, limit=LIMIT):
        self.parts = []
        self.limit = limit

    def add(self, text=''):
        if _units('\n'.join(self.parts+[text])) <= self.limit:
            self.parts.append(text)
        return self

    def text(self) -> str:
        return '\n'.join(self.parts)


def _imp(value) -> str:
    try:
        return f'{float(value or 0):.1f}/10'
    except (TypeError, ValueError):
        return 'n/a'


def _when(value) -> str:
    if not value:
        return 'unknown'
    text = str(value)
    return escape(text[:16].replace('T', ' '))


def header(plan, is_admin=False) -> str:
    label = 'NeuroPulse PRO' if normalize_plan(plan) == PLAN_PRO else 'NeuroPulse'
    return f'🧠 <b>{label}</b>'+('  ·  🛡 admin' if is_admin else '')


def dashboard(ctx) -> str:
    b = Block()
    b.add(header(ctx.plan, ctx.is_admin))
    b.add('<i>Crypto event intelligence</i>')
    b.add(RULE)
    if normalize_plan(ctx.plan) == PLAN_PRO:
        b.add('💎 Plan: <b>PRO</b>'+(f'  ·  expires {_when(ctx.expires_at)}' if ctx.expires_at else ''))
        b.add('Everything unlocked: all events, full analysis, search, watchlist, '
              'real-time alerts.')
        b.add('')
        b.add(f'🔎 Tap <b>Search</b>, then send anything: <code>{SEARCH_EXAMPLE}</code>')
    else:
        b.add('👤 Plan: <b>NORMAL</b>')
        b.add('You see public, low-importance events.')
        b.add('')
        b.add('💎 <b>PRO</b> adds every event, full AI analysis, search, watchlist, '
              'related events and real-time alerts.')
    return b.text()


# -------------------------------------------------------------- news browser
def news_row(card, index=None) -> str:
    """One line per event. Locked rows carry no title and no source."""
    prefix = f'{index}. ' if index is not None else ''
    if card.get('locked'):
        return f'{prefix}{LOCKED_TEASER}'
    emoji = stickers.type_emoji(card.get('event_type'))
    prio = stickers.priority_emoji(card.get('alert_priority'))
    title = escape(str(card.get('title') or 'Untitled event')[:110])
    return (f'{prefix}{emoji} <b>{title}</b>\n'
            f'    {prio} {escape(stickers.type_label(card.get("event_type")))} · '
            f'🔥 {_imp(card.get("importance"))} · 🕐 {_when(card.get("created_at"))}')


def _first_index(page, page_size, cards) -> int:
    """Numbering follows the page, not the length of the last page."""
    size = int(page_size or 0) or (len(cards) or 1)
    return 1+max(0, int(page or 0))*size


def news_page(cards, plan, page=0, locked_count=0, page_size=None) -> str:
    b = Block()
    title = '📰 <b>All News</b>' if normalize_plan(plan) == PLAN_PRO else '📰 <b>News</b>'
    b.add(title+f'  (page {page+1})')
    if normalize_plan(plan) != PLAN_PRO:
        b.add('<i>Low-importance events only. Higher-priority events are PRO.</i>')
    b.add(RULE)
    if not cards:
        b.add('Nothing to show yet. New events appear here as the pipeline processes them.')
    for i, card in enumerate(cards, start=_first_index(page, page_size, cards)):
        b.add(news_row(card, i))
    if cards:
        b.add(RULE)
        b.add('<i>Tap an event button below to open it.</i>')
    if locked_count:
        b.add(f'🔒 {locked_count} important event(s) available for PRO users.')
    return b.text()


def critical_page(cards, page=0, page_size=None) -> str:
    b = Block()
    b.add('🚨 <b>Critical Events</b>'+f'  (page {page+1})')
    b.add(RULE)
    if not cards:
        b.add('No critical events in the retention window. That is good news.')
    for i, card in enumerate(cards, start=_first_index(page, page_size, cards)):
        b.add(news_row(card, i))
    if cards:
        b.add(RULE)
        b.add('<i>Tap an event button below to open it.</i>')
    return b.text()


# --------------------------------------------------------------- event views
def event_card(detail, plan) -> str:
    """Short card. For NORMAL this is only ever called on a PUBLIC event."""
    b = Block()
    kind = detail.get('event_type')
    b.add(f'{stickers.type_emoji(kind)} <b>{escape(str(detail.get("title") or "")[:220])}</b>')
    b.add(RULE)
    b.add(f'📌 {escape(stickers.type_label(kind))} · 🔥 Importance: {_imp(detail.get("importance"))}')
    b.add(f'{stickers.priority_emoji(detail.get("alert_priority"))} Priority: '
          f'{escape(str(detail.get("alert_priority") or "NONE"))} '
          f'{stickers.novelty_emoji(detail.get("novelty"))} {escape(str(detail.get("novelty") or ""))}')
    b.add(f'🌐 Sources: {int(detail.get("source_count") or 0)} · '
          f'📰 Articles: {int(detail.get("article_count") or 0)} · '
          f'🕐 Detected: {_when(detail.get("created_at"))}')
    summary = qualitative_text(detail.get('verdict_summary'))
    if summary and normalize_plan(plan) == PLAN_PRO:
        b.add('')
        b.add('<b>Verdict:</b> '+escape(summary[:400]))
    elif not detail.get('has_analysis'):
        b.add('')
        b.add('<i>No heavy analysis was produced for this event: the pipeline did not '
              'consider it material enough.</i>')
    else:
        b.add('')
        b.add('<i>Full analysis is available to PRO users.</i>')
    return b.text()


def full_analysis(detail) -> str:
    """PRO only. Every field the spec asks for, sourced from the real analysis."""
    b = Block()
    b.add(f'🔎 <b>Full Analysis · Event #{int(detail.get("event_id") or 0)}</b>')
    b.add(f'{stickers.type_emoji(detail.get("event_type"))} '
          f'<b>{escape(str(detail.get("title") or "")[:220])}</b>')
    b.add(RULE)
    b.add(f'🔥 Importance: {_imp(detail.get("importance"))}')
    b.add(f'{stickers.priority_emoji(detail.get("alert_priority"))} Alert Priority: '
          f'{escape(str(detail.get("alert_priority") or "NONE"))} '
          f'(score {float(detail.get("alert_score") or 0):.1f})')
    b.add(f'{stickers.novelty_emoji(detail.get("novelty"))} Novelty: '
          f'{escape(str(detail.get("novelty") or "NEW"))}')
    b.add(f'🎯 Asset Exposure: {escape(str(detail.get("asset_scope") or "UNKNOWN"))}')
    b.add(f'📈 Price Impact (event-wide): {escape(str(detail.get("price_impact") or "UNKNOWN"))}')
    b.add('<i>Importance, price impact and access tier are independent. '
          'LOW price impact does not make an event unimportant.</i>')
    summary = qualitative_text(detail.get('verdict_summary'))
    if summary:
        b.add('')
        b.add('📌 <b>Why it matters</b>')
        b.add(escape(summary[:600]))
    for ticker, asset in (detail.get('assets') or {}).items():
        impact = asset.get('price_impact') or asset.get('magnitude') or 'UNKNOWN'
        arrow = stickers.direction_emoji(asset.get('direction'))
        b.add('')
        b.add(f'{arrow} <b>{escape(str(ticker))}</b> · {escape(str(asset.get("direction") or "UNKNOWN"))} '
              f'· Price impact: {escape(str(impact))} · {escape(str(asset.get("relation") or ""))}')
        mechanism = qualitative_text(asset.get('mechanism'))
        if mechanism:
            b.add('⚙️ Mechanism: '+escape(mechanism[:320]))
        market = qualitative_text(asset.get('market_impact'))
        if market:
            b.add('📊 Qualitative impact: '+escape(market[:260]))
        risks = qualitative_text(asset.get('risks'))
        if risks:
            b.add('⚠️ Counter-risk: '+escape(risks[:220]))
    risks = [qualitative_text(x) for x in (detail.get('key_risks') or [])][:4]
    if risks:
        b.add('')
        b.add('⚠️ <b>Key Risks</b>')
        for risk in risks:
            b.add('• '+escape(risk[:200]))
    facts = detail.get('reported_facts') or []
    if facts:
        b.add('')
        b.add('🧾 <b>Evidence</b> <i>(quoted, truth not verified)</i>')
        for fact in facts[:3]:
            b.add(f'• Article {int(fact.get("article_id") or 0)}: '+escape(str(fact.get('quote'))[:180]))
    notes = qualitative_text(detail.get('cross_check_notes'))
    if notes:
        b.add('')
        b.add('🧠 <b>Advanced intelligence</b>')
        b.add(escape(notes[:400]))
    b.add('')
    b.add(f'🌐 Sources: {int(detail.get("source_count") or 0)} · '
          f'🕐 Detected: {_when(detail.get("created_at"))}')
    b.add('<i>Qualitative event analysis, not a calibrated price forecast.</i>')
    return b.text()


def sources(detail, limit=8) -> str:
    b = Block()
    b.add(f'🌐 <b>Sources · Event #{int(detail.get("event_id") or 0)}</b>')
    b.add(RULE)
    urls = detail.get('sources') or []
    if not urls:
        b.add('No source URL was retained for this event.')
    for url in urls[:limit]:
        host = escape(str(detail.get('hosts', {}).get(url) or url)[:70])
        b.add(f'• <a href="{escape(str(url), quote=True)}">{host}</a>')
    b.add('')
    b.add('<i>Several publishers are not necessarily independent.</i>')
    return b.text()


def related(rows) -> str:
    b = Block()
    b.add('🔗 <b>Related Events</b>')
    b.add(RULE)
    if not rows:
        b.add('No comparable past event of this class in the retention window.')
    for row in rows[:5]:
        b.add(f'• #{int(row.get("event_id") or 0)} {escape(str(row.get("title") or "")[:90])} '
              f'({_when(row.get("date"))})')
    return b.text()


# ------------------------------------------------------------ critical alert
def critical_alert(detail, plan) -> str:
    """Immediate push. PRO gets the analysis hooks; NORMAL gets the fact only."""
    pro = normalize_plan(plan) == PLAN_PRO
    b = Block()
    b.add('🚨 <b>CRITICAL EVENT</b>')
    b.add(BRAND)
    b.add(f'{stickers.type_emoji(detail.get("event_type"))} '
          f'<b>{escape(stickers.type_label(detail.get("event_type")))}</b>')
    b.add(f'<b>{escape(str(detail.get("title") or "")[:220])}</b>')
    b.add(RULE)
    b.add(f'🔥 Importance: {_imp(detail.get("importance"))}')
    b.add(f'🚨 Priority: {escape(str(detail.get("alert_priority") or "CRITICAL"))}')
    b.add(f'{stickers.novelty_emoji(detail.get("novelty"))} {escape(str(detail.get("novelty") or "NEW"))}')
    summary = qualitative_text(detail.get('verdict_summary'))
    if summary:
        b.add('')
        b.add('📌 <b>Why it matters</b>')
        b.add(escape(summary[:420 if pro else 220]))
    if pro:
        risks = [qualitative_text(x) for x in (detail.get('key_risks') or [])][:2]
        if risks:
            b.add('')
            b.add('⚠️ <b>Key Risks</b>')
            for risk in risks:
                b.add('• '+escape(risk[:180]))
    b.add('')
    b.add(f'🌐 Sources: {int(detail.get("source_count") or 0)}')
    b.add(f'🕐 Detected: {_when(detail.get("created_at"))}')
    if not pro:
        b.add('')
        b.add('🔒 Full analysis, related events and real-time intelligence are PRO features.')
    return b.text()


# ---------------------------------------------------------------- misc views
def membership_required() -> str:
    return ('📢 <b>Channel Membership Required</b>\n'+RULE+
            '\nJoin our channel first to continue.\n'
            'Then press ✅ Check Membership.')


def membership_unavailable() -> str:
    """Telegram could not confirm membership. Fail closed, explain nothing technical."""
    return ('📢 <b>Membership check unavailable</b>\n'+RULE+
            '\nWe could not confirm your channel membership right now.\n'
            'Please make sure you joined the channel and press '
            '✅ Check Membership again in a moment.')


def upgrade() -> str:
    """What PRO unlocks. Short list, one screen, no wall of text."""
    b = Block()
    b.add('💎 <b>NeuroPulse PRO</b>')
    b.add(RULE)
    for line in ('📰 Every event, not only public ones',
                 '🧠 Full AI analysis of each event',
                 f'🔎 Search by sending plain text, e.g. <code>{SEARCH_EXAMPLE}</code>',
                 '👁 Watchlist for assets and events',
                 '🔗 Related events & 🎛 custom filters',
                 '🚨 Critical alerts in real time',
                 '🌐 Sources behind every event'):
        b.add('• '+line)
    b.add('')
    b.add('Tap <b>💎 Request PRO</b> to see the price and payment wallet.')
    return b.text()


# ------------------------------------------------------------ contact admin
def contact_admin_prompt(admin_username='') -> str:
    """📩 Contact Admin. One screen, one message, no forms."""
    b = Block()
    b.add('📩 <b>Contact Admin</b>')
    b.add(RULE)
    b.add('Send your message now and it goes straight to the administrator.')
    b.add('')
    b.add('Use this for:')
    b.add('• 👤 Account problems')
    b.add('• 💎 PRO questions')
    b.add('• 💰 Payment questions')
    b.add('• 🛠 Technical issues')
    b.add('• ❓ General support')
    b.add('')
    b.add('You can attach a 📸 screenshot or a 📎 file with your message.')
    contact = admin_id_line(admin_username)
    if contact:
        b.add('')
        b.add(contact)
    b.add('')
    b.add('<i>Your next message is sent to the administrator.</i>')
    return b.text()


def contact_admin_sent() -> str:
    b = Block()
    b.add('✅ <b>Message sent to the administrator</b>')
    b.add(RULE)
    b.add('You will get the answer here in this chat.')
    b.add('')
    b.add('Tap 📩 Contact Admin again if you want to send something else.')
    return b.text()


def contact_admin_empty() -> str:
    b = Block()
    b.add('📩 <b>Contact Admin</b>')
    b.add(RULE)
    b.add('⚠️ Nothing to send yet. Write your message, or attach a screenshot or a file.')
    return b.text()


def contact_admin_cancelled() -> str:
    return ('↩️ <b>Cancelled</b>\n'+RULE+
            '\nNothing was sent. Tap 📩 Contact Admin whenever you need support.')


def contact_admin_unavailable() -> str:
    """No administrator is configured, so nothing can be promised to the user."""
    return ('📩 <b>Contact Admin</b>\n'+RULE+
            '\nSupport is not available right now.\nPlease try again later.')


def contact_admin_card(payload) -> str:
    """What an administrator receives. Every user-supplied value is escaped."""
    payload = payload or {}
    b = Block()
    b.add('📩 <b>Message from a user</b>')
    b.add(RULE)
    b.add(f'🆔 Telegram ID: <code>{int(payload.get("telegram_user_id") or 0)}</code>')
    username = str(payload.get('username') or '').lstrip('@')
    b.add('👋 Username: '+(f'@{escape(username)}' if username else 'not set'))
    name = str(payload.get('first_name') or '').strip()
    if name:
        b.add(f'🙋 Name: {escape(name[:64])}')
    b.add(f'📦 Plan: <b>{escape(normalize_plan(payload.get("plan")))}</b>')
    b.add(RULE)
    message = str(payload.get('text') or '').strip()
    if message:
        b.add('💬 <b>Message</b>')
        b.add(escape(message[:1500]))
    else:
        b.add('💬 <i>No text, attachment only.</i>')
    kind = str(payload.get('file_kind') or '').strip().lower()
    if kind:
        b.add('')
        b.add({'photo': '📸 Screenshot attached.',
               'document': '📎 File attached.'}.get(kind, '📎 Attachment included.'))
    return b.text()


# ------------------------------------------------------------ search interface
def _examples() -> str:
    return '\n'.join(f'<code>{escape(x)}</code>' for x in SEARCH_EXAMPLES)


def search_prompt() -> str:
    """The waiting-for-a-query screen. No syntax, no brackets: just send text."""
    b = Block()
    b.add('🔎 <b>Search</b>')
    b.add(RULE)
    b.add('Send anything you want to search for.')
    b.add('')
    b.add('<b>Examples</b>')
    b.add(_examples())
    b.add('')
    b.add('<i>Your next message is the search query.</i>')
    return b.text()


# Historical name kept: same screen, new content.
def search_screen() -> str:
    return search_prompt()


def search_locked() -> str:
    """NORMAL users get the upsell, never a search."""
    b = Block()
    b.add('🔎 <b>Search is a PRO feature</b>')
    b.add(RULE)
    b.add('PRO search covers every event, asset, headline and source in the '
          'intelligence archive.')
    b.add('')
    b.add('💎 Tap <b>Request PRO</b> to unlock it.')
    return b.text()


def search_hint(result=None) -> str:
    """Answer while the user is still in the search state: ask again, politely."""
    b = Block()
    b.add('🔎 <b>Search</b>')
    b.add(RULE)
    reason = getattr(result, 'reason', '') or 'Send the text you want to search for.'
    b.add('⚠️ '+escape(str(reason)))
    b.add('')
    b.add('<b>Examples</b>')
    b.add(_examples())
    b.add('')
    b.add(f'<i>Up to {search_input.MAX_LENGTH} characters.</i>')
    return b.text()


def search_empty() -> str:
    return search_hint(search_input.parse(''))


def search_cancelled() -> str:
    return ('🔎 <b>Search cancelled</b>\n'+RULE+
            '\nNothing was searched. Tap 🔎 Search whenever you want to try again.')


def search_results(term, result) -> str:
    """PRO results. The query is escaped once, here."""
    b = Block()
    b.add('🔎 <b>Results for</b> <code>'+escape(str(term)[:search_input.MAX_LENGTH])+'</code>')
    b.add(RULE)
    buckets = (('📰 Events', (result or {}).get('events') or []),
               ('🎯 Assets', (result or {}).get('assets') or []),
               ('🗞 Headlines', (result or {}).get('news') or []),
               ('🌐 Sources', (result or {}).get('sources') or []))
    empty = True
    for label, rows in buckets:
        if not rows:
            continue
        empty = False
        b.add(f'<b>{label}</b>')
        for card in rows:
            b.add(news_row(card))
        b.add('')
    if empty:
        b.add('Nothing matched inside your access scope.')
        b.add('')
        b.add(f'<i>Try a shorter query, for example </i><code>{SEARCH_EXAMPLE}</code>')
        b.add('')
        b.add('<i>Tap 🔎 New Search to try another one.</i>')
    return b.text()


def chat_nudge() -> str:
    """Reply to ordinary chat text. Deliberately NOT a search.

    A plain message is never a query: the user has to tap 🔎 Search first, which
    is what keeps a "thanks" from hitting the search backend.
    """
    b = Block()
    b.add('👋 I work with buttons.')
    b.add(RULE)
    b.add('🏠 /start – dashboard')
    b.add('🔎 Tap <b>Search</b>, then send what you want to search for.')
    return b.text()


# --------------------------------------------------------------- PRO requests
def pro_not_configured() -> str:
    return ('💎 <b>Request PRO</b>\n'+RULE+
            '\nPRO pricing is not published yet.\nPlease try again later.')


def proof_line(value, limit=400) -> str:
    """Render one submitted reference in FULL.

    A URL becomes a real link, anything else is shown verbatim inside <code>.
    Nothing is shortened to a fixed width: an admin has to be able to copy the
    whole hash or open the whole explorer link.
    """
    text = str(value or '').strip()
    if not text:
        return ''
    if pro_flow.is_url(text):
        safe = escape(text[:limit], quote=True)
        return f'<a href="{safe}">{escape(text[:limit])}</a>'
    return f'<code>{escape(text[:limit])}</code>'


def admin_id_line(admin_id) -> str:
    """The configured administrator contact, or '' when none is configured.

    The value always comes from the Telegram configuration; nothing is ever
    written into the code.
    """
    handle = str(admin_id or '').strip().lstrip('@')
    return f'👤 Contact: @{escape(handle)}' if handle else ''


def pro_payment(config, request=None, admin_id=None) -> str:
    """ONE message with everything a payer needs: price, wallet, network, time.

    English only, like the whole payment / PRO flow.
    """
    config = config or {}
    b = Block()
    b.add('💎 <b>Request PRO</b>')
    b.add(RULE)
    b.add(f'💰 Price: <b>{escape(pro_flow.price_amount(config) or "not set")} '
          f'{escape(pro_flow.currency(config))}</b>')
    b.add(f'👛 Wallet: <code>{escape(str(config.get("wallet") or "not set"))}</code>')
    b.add(f'🌐 Network: <b>{escape(str(config.get("network") or "not set"))}</b>')
    b.add(f'⏳ Duration: <b>{pro_flow.duration_days(config)} days</b>')
    contact = admin_id_line(admin_id)
    if contact:
        b.add('')
        b.add(contact)
    note = str(config.get('note') or '')
    if note:
        b.add('')
        b.add('ℹ️ '+escape(note[:200]))
    b.add(RULE)
    b.add('Please complete the payment and then send your payment proof here.')
    b.add('')
    b.add('You can send:')
    b.add('📸 Payment screenshot')
    b.add('🔗 Transaction hash / transaction link')
    b.add('')
    b.add('After receiving your message, the request will be sent to the '
          'administrator for review.')
    if request:
        b.add('')
        b.add(pro_progress(request))
    return b.text()


# Historical name kept: same purpose, one screen instead of four steps.
def pro_upgrade(config, request=None, admin_id=None) -> str:
    return pro_payment(config, request, admin_id=admin_id)


def pro_proof_prompt(config=None, admin_id=None) -> str:
    """After ✅ I Have Paid. Deliberately permissive about what counts as proof."""
    b = Block()
    b.add('✅ <b>Payment received as a submission step.</b>')
    b.add(RULE)
    b.add('Please send your payment proof now.')
    b.add('')
    b.add('You may send:')
    b.add('📸 screenshot')
    b.add('🔗 transaction hash/link')
    b.add('📝 text containing payment details')
    b.add('or any combination of these.')
    contact = admin_id_line(admin_id)
    if contact:
        b.add('')
        b.add(contact)
    b.add('')
    b.add('<i>Send as many messages as you need. Everything you send is '
          'forwarded to the administrator.</i>')
    return b.text()


def pro_progress(request) -> str:
    """What has been received so far. No item is mandatory on its own."""
    request = request or {}
    shot = '✅' if request.get('screenshot') else '⬜️'
    reference = str(request.get('tx_hash') or '').strip()
    ref_mark = '✅' if reference else '⬜️'
    note = '✅' if str(request.get('proof_text') or '').strip() else '⬜️'
    return (f'{shot} 📸 Screenshot   {ref_mark} 🔗 Hash/link   {note} 📝 Details\n'
            f'Status: {escape(pro_flow.status_label(request.get("status")))}')


def pro_proof_saved(request) -> str:
    """One confirmation for any accepted proof, whatever shape it arrived in."""
    b = Block()
    b.add('📨 <b>Payment proof received</b>')
    b.add(RULE)
    b.add(pro_progress(request))
    reference = str((request or {}).get('tx_hash') or '').strip()
    if reference:
        b.add('')
        b.add('🔗 Reference:')
        b.add(proof_line(reference))
    b.add('')
    b.add(f'Reference: <code>#{int((request or {}).get("id") or 0)}</code>')
    b.add('Your request is with the administrators. You can send more details '
          'here if you have them.')
    return b.text()


# Retained aliases so any older call site still renders something correct.
def pro_screenshot_saved(request) -> str:
    return pro_proof_saved(request)


def pro_tx_saved(request) -> str:
    return pro_proof_saved(request)


def pro_missing(missing=None) -> str:
    b = Block()
    b.add('⚠️ <b>Nothing received yet</b>')
    b.add(RULE)
    b.add('Send at least one of these and the request goes straight to an admin:')
    for item in (missing or (pro_flow.MISSING_PROOF,)):
        b.add('• '+escape(str(item)))
    return b.text()


def pro_submitted(request) -> str:
    b = Block()
    b.add('✅ <b>Request sent to the administrator</b>')
    b.add(RULE)
    b.add(pro_progress(request))
    b.add('')
    b.add(f'Reference: <code>#{int((request or {}).get("id") or 0)}</code>')
    b.add('You will get a message here as soon as it is reviewed.')
    return b.text()


def pro_pending(request) -> str:
    b = Block()
    b.add('📨 <b>PRO request in review</b>')
    b.add(RULE)
    b.add(pro_progress(request))
    b.add('')
    b.add('No action needed from you right now. You can still send more proof.')
    return b.text()


def pro_cancelled() -> str:
    return '↩️ <b>Request cancelled</b>\n'+RULE+'\nYou can start again any time.'


def pro_activated(days, expires_at=None) -> str:
    b = Block()
    b.add('🎉 <b>PRO activated</b>')
    b.add(RULE)
    b.add(f'Duration: <b>{int(days or 0)} day(s)</b>')
    if expires_at:
        b.add(f'Expires: {_when(expires_at)}')
    b.add('')
    b.add('Unlocked: all events, full analysis, search, watchlist, related events, '
          'sources and real-time alerts.')
    b.add(f'🔎 Try it: tap <b>Search</b> and send <code>{SEARCH_EXAMPLE}</code>')
    return b.text()


def pro_rejected(note='') -> str:
    b = Block()
    b.add('❌ <b>PRO request rejected</b>')
    b.add(RULE)
    b.add('Your account stays on NORMAL.')
    if note:
        b.add('')
        b.add('Admin note: '+escape(str(note)[:200]))
    b.add('')
    b.add('If you believe this is a mistake, submit a new request with a clearer '
          'screenshot or transaction link.')
    return b.text()


def help_text(plan) -> str:
    b = Block()
    b.add('❓ <b>Help</b>')
    b.add(RULE)
    b.add('🏠 /start – dashboard')
    b.add('📰 /news – events you have access to')
    b.add('🔔 /alerts – your own alert history')
    if normalize_plan(plan) == PLAN_PRO:
        b.add('🔎 /search – open search, then send what you want to find')
        b.add('👁 /watchlist – manage what you follow')
        b.add('🎛 /filters – assets, event types, minimum priority')
        b.add('🧠 /intel – advanced intelligence')
    else:
        b.add('💎 /upgrade – price, wallet and how to request PRO')
    b.add('📩 /contact – message the administrator')
    b.add('')
    b.add('<i>A message only becomes a search after you tap 🔎 Search. '
          'Ordinary messages are never searched.</i>')
    b.add('')
    b.add('<i>Access is derived from the AI event importance and the alert policy, '
          'not from a manual per-article flag.</i>')
    return b.text()


def account(ctx) -> str:
    b = Block()
    b.add('👤 <b>Account</b>')
    b.add(RULE)
    b.add(f'Plan: <b>{escape(ctx.plan)}</b>')
    if ctx.plan == 'PRO':
        b.add(f'Status: {escape(str(ctx.subscription_status or "ACTIVE"))}')
        b.add(f'Activated: {_when(ctx.activated_at)}')
        b.add(f'Expires: {_when(ctx.expires_at)}')
        if ctx.reference:
            b.add(f'Reference: {escape(str(ctx.reference)[:40])}')
    else:
        b.add('Default account with User Access limits applied.')
    b.add(f'Member since: {_when(ctx.created_at)}')
    return b.text()


def my_alerts(rows) -> str:
    b = Block()
    b.add('🔔 <b>My Alerts</b>')
    b.add(RULE)
    if not rows:
        b.add('No alert has been delivered to you yet.')
    for row in rows[:10]:
        b.add(f'{stickers.priority_emoji(row.get("priority"))} #{int(row.get("event_id") or 0)} '
              f'{escape(str(row.get("title") or "")[:70])} · {escape(str(row.get("kind") or ""))} '
              f'· {_when(row.get("sent_at") or row.get("created_at"))}')
    return b.text()


def watchlist(items) -> str:
    b = Block()
    b.add('👁 <b>Watchlist</b>')
    b.add(RULE)
    if not items:
        b.add('Empty. Add one with /watch BTC or the 👁 button on an event.')
    for item in items[:30]:
        b.add(f'• {escape(str(item.get("kind") or "").title())}: '
              f'<b>{escape(str(item.get("value") or ""))}</b>')
    return b.text()


def filters(prefs) -> str:
    b = Block()
    b.add('🎛 <b>Custom Filters</b>')
    b.add(RULE)
    b.add('Assets: '+(escape(', '.join(prefs.get('assets') or [])) or 'all'))
    b.add('Event types: '+(escape(', '.join(prefs.get('event_types') or [])) or 'all'))
    b.add('Minimum priority: '+escape(str(prefs.get('min_priority') or 'LOW')))
    b.add('')
    b.add('Send: <code>/filters assets=BTC,ETH types=REGULATION,SECURITY_INCIDENT min=HIGH</code>')
    b.add('Supported type shortcuts: security, regulation, etf, institutional, macro.')
    return b.text()


def intelligence(summary) -> str:
    b = Block()
    b.add('🧠 <b>Advanced Intelligence</b>')
    b.add(RULE)
    b.add(f'Events tracked (7d): <b>{int(summary.get("events_7d") or 0)}</b>')
    b.add(f'Analysed events (7d): <b>{int(summary.get("analyses_7d") or 0)}</b>')
    b.add(f'Critical (7d): <b>{int(summary.get("critical_7d") or 0)}</b>')
    b.add('')
    b.add('<b>By alert priority (7d)</b>')
    for priority, count in (summary.get('by_priority') or {}).items():
        b.add(f'{stickers.priority_emoji(priority)} {escape(str(priority))}: {int(count)}')
    b.add('')
    b.add('<b>Most active event classes (7d)</b>')
    for kind, count in (summary.get('by_type') or {}).items():
        b.add(f'{stickers.type_emoji(kind)} {escape(stickers.type_label(kind))}: {int(count)}')
    return b.text()


def denied(reason) -> str:
    return ('🔒 <b>PRO feature</b>\n'+RULE+'\n'+escape(str(reason or ''))+
            '\n\n💎 Tap <b>Request PRO</b> to unlock it.')


def banned() -> str:
    return '🚫 This account has been disabled by an administrator.'


def rate_limited(seconds) -> str:
    return f'⏳ Too many requests. Try again in {int(seconds)}s.'


def locked_teaser() -> str:
    return LOCKED_TEASER


def locked_event() -> str:
    """Shown when a NORMAL user opens (or replays a callback for) a PRO event.

    The protected content itself is never loaded, so there is nothing to leak.
    """
    b = Block()
    b.add('🔒 <b>PRO event</b>')
    b.add(RULE)
    b.add(LOCKED_TEASER)
    b.add('')
    b.add(UPGRADE_HINT)
    return b.text()
