"""Presentation layer for the NeuroPulse Telegram product.

Everything a user or admin reads is built here, and nothing here touches the
database, the network or the pipeline. Two hard rules kept from the previous
formatter, because they are correctness features and not styling:

  * importance, price impact and alert priority are printed as SEPARATE lines,
    so "unlikely to move the price" can never be read as "unimportant";
  * no numeric return estimate ever leaks into free prose, and model agreement
    is never faked for a single model.

Emoji are semantic markers (severity, event class, direction), never decoration.
"""
import re
from datetime import datetime
from dataclasses import dataclass
from html import escape, unescape
from urllib.parse import urlsplit

BRAND = 'NeuroPulse'
HR = '━━━━━━━━━━━━━━'
LIMIT = 3850                      # UTF-16 units, Telegram hard limit is 4096

DIRECTIONS = {'BULLISH': 'Bullish', 'BEARISH': 'Bearish', 'NEUTRAL': 'Neutral', 'MIXED': 'Mixed'}
DIRECTION_EMOJI = {'BULLISH': '🟢', 'BEARISH': '🔴', 'NEUTRAL': '⚪', 'MIXED': '🟠', 'UNKNOWN': '⚫'}

# Severity hierarchy (§3): fixed, never improvised.
SEVERITY_EMOJI = {'CRITICAL': '🚨', 'HIGH': '🔥', 'NORMAL': '🟡', 'LOW': '🔵',
                  'INFO': 'ℹ️', 'NONE': 'ℹ️'}
SEVERITY_TITLE = {'CRITICAL': 'CRITICAL EVENT', 'HIGH': 'HIGH PRIORITY EVENT',
                  'NORMAL': 'MARKET EVENT', 'LOW': 'MARKET NOTE', 'INFO': 'INFO',
                  'NONE': 'INFO'}

# Event class markers (§3).
TYPE_EMOJI = {
    'SECURITY_INCIDENT': '🔐', 'EXCHANGE_HACK': '🛡️', 'REGULATION': '⚖️', 'LEGAL_ACTION': '⚖️',
    'ETF_APPROVAL': '🏦', 'ETF_FLOWS': '🏦', 'INSTITUTIONAL_ADOPTION': '🏢', 'FUNDING': '🏢',
    'PARTNERSHIP': '🤝', 'EXCHANGE_LISTING': '🪙', 'MACRO': '🌍', 'STABLECOIN': '💵',
    'LIQUIDATION': '📉', 'WHALE_MOVEMENT': '🐋', 'TOKEN_UNLOCK': '🔓', 'MINING': '⛏️',
    'MARKET_MOVEMENT': '📈', 'OTHER': '📰',
}
GROUP_EMOJI = {'SECURITY': '🔐', 'REGULATION': '⚖️', 'ETF': '🏦', 'INSTITUTIONAL': '🏢',
               'PARTNERSHIP': '🤝', 'LISTING': '🪙', 'MACRO': '🌍', 'OTHER': '📰'}
ASSET_EMOJI = {'BTC': '₿', 'ETH': 'Ξ', 'STABLES': '💵', 'OTHER': '🪙'}
NOVELTY_EMOJI = {'NEW': '🆕', 'INCREMENTAL': '➕', 'ALREADY_PRICED': '📉', 'STALE': '🕸',
                 'DUPLICATE': '♻️'}
DOT = {'ok': '🟢', 'warn': '🟡', 'down': '🔴', 'unknown': '⚪', 'idle': '🟡'}
LEVEL_DOT = {'CRITICAL': '🔴', 'ERROR': '🔴', 'WARNING': '🟡', 'INFO': '🟢', 'DEBUG': '⚪'}


# --------------------------------------------------------------------------- #
# primitives
# --------------------------------------------------------------------------- #
def units(text):
    """Telegram counts UTF-16 code units, not characters."""
    return len(str(text).encode('utf-16-le')) // 2


def esc(value):
    return escape(str('' if value is None else value))


def clip(value, size):
    text = str('' if value is None else value)
    return text if len(text) <= size else text[:max(0, size - 1)].rstrip() + '…'


def strip_html(text):
    return unescape(re.sub(r'<[^>]*>', '', str(text or '')))


def qualitative(text, size):
    """Free prose may not carry a numeric return estimate. Kept from v1."""
    text = str(text or '')
    if re.search(r'\d\s*(?:%|percent\b|per cent\b|bps\b)', text, re.I):
        return 'Numerical claim withheld from qualitative summary; see source evidence.'
    return text[:size]


def stamp(value, fallback='—'):
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d %H:%M') + ' UTC'
    if isinstance(value, str) and value:
        return clip(value.replace('T', ' ')[:16] + ' UTC', 30)
    return fallback


def ago(value, now=None):
    if not isinstance(value, datetime):
        return '—'
    delta = (now or datetime.utcnow()) - value
    seconds = int(delta.total_seconds())
    if seconds < 0:
        return 'just now'
    if seconds < 60:
        return f'{seconds}s ago'
    if seconds < 3600:
        return f'{seconds // 60}m ago'
    if seconds < 86400:
        return f'{seconds // 3600}h ago'
    return f'{seconds // 86400}d ago'


def horizon(minutes):
    try:
        minutes = int(minutes)
    except (TypeError, ValueError):
        return '—'
    return f'{minutes}m' if minutes < 60 else f'{minutes // 60}h'


class Body:
    """Append-only message builder that never exceeds the Telegram limit and
    never cuts an HTML entity, tag or URL in half."""

    def __init__(self, limit=LIMIT):
        self.limit = limit
        self.parts = []
        self.truncated = False

    def add(self, text=''):
        candidate = '\n'.join(self.parts + [text])
        if units(candidate) <= self.limit:
            self.parts.append(text)
        else:
            self.truncated = True
        return self

    def rule(self):
        return self.add(HR)

    def text(self):
        return '\n'.join(self.parts)


@dataclass(frozen=True)
class PageInfo:
    page: int
    pages: int
    offset: int
    limit: int
    total: int

    @property
    def has_prev(self):
        return self.page > 1

    @property
    def has_next(self):
        return self.page < self.pages

    @property
    def label(self):
        return f'{self.page}/{self.pages}'


def paginate(total, page=1, page_size=5):
    total = max(0, int(total or 0))
    page_size = max(1, int(page_size or 1))
    pages = max(1, -(-total // page_size))
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    page = min(max(1, page), pages)
    return PageInfo(page, pages, (page - 1) * page_size, page_size, total)


def split_pages(text, size=3200):
    """Split long prose for a "Read more" flow without breaking words."""
    text = str(text or '')
    if not text:
        return ['']
    out, rest = [], text
    while units(rest) > size:
        window = rest[:size]
        cut = max(window.rfind('\n'), window.rfind('. '), window.rfind(' '))
        cut = cut if cut > size // 2 else size
        out.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    out.append(rest)
    return out


# --------------------------------------------------------------------------- #
# alert envelope + rendering
# --------------------------------------------------------------------------- #
def build_envelope(event, heavy, alert=None, *, analysis_id=None, importance=None):
    """Machine-readable summary of an alert, used for routing and stickers."""
    heavy = heavy or {}
    alert = alert or heavy.get('alert') or {}
    breakdown = alert.get('breakdown') or {}
    assets = heavy.get('assets') or {}
    lead = max(assets.values(), key=lambda a: a.get('confidence', 0) or 0, default={})
    return {
        'event_id': getattr(event, 'id', None) if event is not None else None,
        'analysis_id': analysis_id,
        'event_type': (getattr(event, 'event_type', '') if event is not None else '')
                      or breakdown.get('event_type') or 'OTHER',
        'assets': list(assets.keys()) or list(getattr(event, 'assets', None) or []),
        'priority': str(alert.get('priority') or 'NORMAL').upper(),
        'score': float(alert.get('score') or 0),
        'importance': float(importance if importance is not None else (breakdown.get('importance') or 0)),
        'novelty': str(breakdown.get('novelty') or 'NEW').upper(),
        'price_impact': str(breakdown.get('price_impact') or 'UNKNOWN').upper(),
        'direction': str(lead.get('direction') or 'UNKNOWN').upper(),
        'is_critical': bool(heavy.get('is_critical')),
        'title': clip(getattr(event, 'title', '') if event is not None else '', 200),
    }


def severity_header(priority, is_critical=False):
    priority = str(priority or 'NORMAL').upper()
    if is_critical and priority not in {'CRITICAL', 'HIGH'}:
        priority = 'HIGH'
    emoji = SEVERITY_EMOJI.get(priority, 'ℹ️')
    return f'{emoji} <b>{SEVERITY_TITLE.get(priority, "MARKET EVENT")}</b>'


def type_line(event_type):
    kind = str(event_type or 'OTHER').upper()
    return f'{TYPE_EMOJI.get(kind, "📰")} <b>{esc(kind.replace("_", " "))}</b>'


def asset_marker(ticker):
    ticker = str(ticker or '').upper()
    if ticker in ('BTC', 'ETH'):
        return ASSET_EMOJI[ticker]
    return '🪙'


def format_alert(raw, event, dedup, layer, chosen, stage5, final, stage2, alert=None):
    """Premium alert message. Signature and guarantees kept from v1 so the
    pipeline (Event -> Analysis -> Alert Policy -> AlertOutbox -> Telegram) and
    its regression tests are untouched."""
    chosen = chosen or {}
    stage2 = stage2 or {}
    assets = chosen.get('assets') or {}
    coverage = chosen.get('source_coverage') or {}
    alert = alert or chosen.get('alert') or {}
    breakdown = alert.get('breakdown') or {}
    publishers = coverage.get('context_publishers')
    importance = max(float(stage2.get('importance', 0) or 0),
                     float(chosen.get('event_importance') or 0),
                     float(breakdown.get('importance') or 0))
    priority = str(alert.get('priority') or 'NONE').upper()
    novelty = str(breakdown.get('novelty') or 'NEW').upper()
    impact = str(breakdown.get('price_impact') or 'UNKNOWN').upper()
    body = Body()

    body.add(severity_header(priority, chosen.get('is_critical')))
    body.add(f'🧠 <b>{BRAND}</b> · EVENT #{esc(getattr(event, "id", "?"))} · {esc(str(dedup or "NEW"))}')
    body.rule()
    body.add(type_line(getattr(event, 'event_type', 'OTHER')))
    body.add(f'<b>{esc(clip(getattr(event, "title", None) or getattr(raw, "title", ""), 220))}</b>')
    body.add('')
    body.add(f'🔥 Importance: {importance:.1f}/10')
    if alert:
        body.add(f'{SEVERITY_EMOJI.get(priority, "ℹ️")} Alert: {esc(priority)} '
                 f'(score {float(alert.get("score", 0)):.1f})')
    body.add(f'{NOVELTY_EMOJI.get(novelty, "🆕")} Novelty: {esc(novelty)}')

    scope = chosen.get('asset_scope') or ('KNOWN' if assets else 'UNKNOWN')
    for ticker, asset in list(assets.items())[:6]:
        direction = str(asset.get('direction') or 'UNKNOWN').upper()
        body.add(f'{asset_marker(ticker)} <b>{esc(ticker)}</b> '
                 f'{DIRECTION_EMOJI.get(direction, "⚫")} {esc(DIRECTIONS.get(direction, "Unknown"))}')
        level = asset.get('price_impact') or asset.get('magnitude') or 'UNKNOWN'
        body.add(f'⚠️ Price impact: {esc(str(level).upper())}')
        body.add('📐 Expected return: N/A (no calibrated estimator)')
        votes = asset.get('votes') or []
        count = asset.get('model_count', len({v.get('model') for v in votes if v.get('model')}))
        agreement = asset.get('model_agreement', asset.get('agreement'))
        agreement_text = 'N/A (single model)' if count == 1 else 'N/A (not measured)'
        if count >= 2 and agreement is not None:
            agreement_text = f'{agreement * 100:.0f}% ({count} models; not market consensus)'
        body.add(f'🤝 Model Agreement: {agreement_text}')
        body.add(f'🎯 Confidence: {float(asset.get("confidence", 0) or 0):.2f} (subjective, uncalibrated)'
                 f' · ⏱ Watch: {horizon(asset.get("horizon_minutes", 180))}')
    if scope != 'KNOWN':
        body.add('⚫ Asset exposure: UNKNOWN (no ticker attributed; importance unaffected)')
        body.add(f'⚠️ Price impact: {esc(impact)}')

    body.rule()
    summary = qualitative(chosen.get('verdict_summary'), 340)
    if summary:
        body.add('🧠 <b>AI Verdict</b>')
        body.add(esc(summary))
    lead = max(assets.values(), key=lambda a: a.get('confidence', 0) or 0, default={})
    if lead:
        body.add('')
        body.add('📌 <b>Hypothesized mechanism:</b> ' + esc(qualitative(lead.get('mechanism'), 260)))
        body.add('📊 <b>Qualitative impact (model inference):</b> '
                 + esc(qualitative(lead.get('market_impact'), 220)))
        body.add('⚠️ <b>Counter-risk:</b> ' + esc(qualitative(lead.get('risks'), 180)))
    risks = [qualitative(r, 150) for r in (chosen.get('key_risks') or [])[:2]]
    for risk in risks:
        body.add('⚠️ Risk: ' + esc(risk))

    reported = chosen.get('reported_facts') or []
    if reported:
        body.add('')
        body.add('🔎 <b>Reported evidence (not independently verified):</b>')
        for index, item in enumerate(reported[:3], start=1):
            body.add(f'{index}. Article {esc(item.get("article_id"))}: {esc(clip(item.get("quote"), 170))}')

    body.rule()
    published = getattr(raw, 'published_at', None)
    body.add(f'📅 Published: {esc(stamp(published))}')
    body.add(f'🕐 Detected: {esc(stamp(datetime.utcnow()))}')
    if publishers is not None:
        body.add(f'🌐 Sources: {esc(coverage.get("context_articles", 0))} article(s), '
                 f'{esc(publishers)} publisher(s) · independence not verified')
    body.add('ℹ️ Qualitative event analysis, not a calibrated price forecast.')
    urls = coverage.get('context_urls') or ([getattr(raw, 'url', '')] if getattr(raw, 'url', '') else [])
    links = []
    for url in urls[:5]:
        parsed = urlsplit(str(url))
        if parsed.scheme in {'http', 'https'} and parsed.hostname:
            links.append(f'<a href="{escape(str(url), quote=True)}">{esc(parsed.hostname[:70])}</a>')
    if links:
        body.add('🔗 ' + ' · '.join(links))
    return body.text()


def shorten_for_telegram(text, limit=3900):
    """Last-resort shrink used by the sender: HTML is dropped, never sliced."""
    if units(text) <= limit:
        return text, True
    plain = strip_html(text)
    while units(plain) > limit - 150:
        plain = plain[:-100]
    return plain + '\n[Shortened alert. Full analysis is retained in the database.]', False


# --------------------------------------------------------------------------- #
# user screens
# --------------------------------------------------------------------------- #
def _kv(label, value):
    return f'{label}: <b>{esc(value)}</b>'


def render_dashboard(ctx):
    ctx = ctx or {}
    body = Body()
    body.add(f'🧠 <b>{BRAND}</b>')
    body.add(f'{DOT.get(ctx.get("system_state", "ok"), "⚪")} System Status: '
             f'<b>{esc(ctx.get("system_label", "Online"))}</b>')
    body.add(f'📡 Market Intelligence: <b>{esc(ctx.get("intel_label", "Active"))}</b>')
    body.add(f'⏱ Last update: {esc(ctx.get("last_update", "—"))}')
    body.add(f'🔔 Alerts today: <b>{esc(ctx.get("alerts_today", 0))}</b>')
    body.add(f'📊 Subscription: <b>{esc(ctx.get("badge", "FREE"))}</b>')
    if ctx.get('delayed'):
        body.add('⏳ Free plan: alerts arrive delayed. Upgrade for real-time.')
    if ctx.get('watch_hits'):
        body.add(f'👁 Watchlist hits today: <b>{esc(ctx["watch_hits"])}</b>')
    return body.text()


def render_alert_list(title, items, page_info, *, empty='No events yet.'):
    body = Body()
    body.add(f'<b>{esc(title)}</b>')
    if page_info and page_info.total:
        body.add(f'{esc(page_info.total)} result(s) · page {page_info.label}')
    body.rule()
    if not items:
        body.add(empty)
        return body.text()
    for item in items:
        priority = str(item.get('priority') or 'NORMAL').upper()
        kind = str(item.get('event_type') or 'OTHER').upper()
        body.add(f'{SEVERITY_EMOJI.get(priority, "🟡")} {TYPE_EMOJI.get(kind, "📰")} '
                 f'<b>#{esc(item.get("event_id"))}</b> {esc(clip(item.get("title"), 90))}')
        body.add(f'    🔥 {float(item.get("importance") or 0):.1f}/10 · {esc(priority)} · '
                 f'{esc(ago(item.get("created_at")))}')
    return body.text()


def render_market_overview(data):
    data = data or {}
    body = Body()
    body.add('📊 <b>Market Overview</b>')
    body.add(f'Window: last {esc(data.get("window_hours", 24))}h')
    body.rule()
    body.add(_kv('📰 Events tracked', data.get('events', 0)))
    body.add(_kv('🔔 Alerts sent', data.get('alerts', 0)))
    counts = data.get('by_priority') or {}
    body.add(f'🚨 Critical: {esc(counts.get("CRITICAL", 0))} · 🔥 High: {esc(counts.get("HIGH", 0))} '
             f'· 🟡 Normal: {esc(counts.get("NORMAL", 0))}')
    groups = data.get('by_group') or {}
    if groups:
        body.rule()
        body.add('<b>By category</b>')
        for name, count in sorted(groups.items(), key=lambda kv: -kv[1])[:8]:
            body.add(f'{GROUP_EMOJI.get(name, "📰")} {esc(name.title())}: <b>{esc(count)}</b>')
    top = data.get('top') or []
    if top:
        body.rule()
        body.add('<b>Highest importance</b>')
        for item in top[:5]:
            body.add(f'#{esc(item.get("event_id"))} · 🔥 {float(item.get("importance") or 0):.1f} · '
                     f'{esc(clip(item.get("title"), 70))}')
    return body.text()


def render_event(detail, *, section='overview', page_info=None):
    """One event, three sections: overview / full analysis / sources."""
    detail = detail or {}
    body = Body()
    kind = str(detail.get('event_type') or 'OTHER').upper()
    priority = str(detail.get('priority') or 'NONE').upper()
    body.add(f'{TYPE_EMOJI.get(kind, "📰")} <b>EVENT #{esc(detail.get("id"))}</b> · '
             f'{SEVERITY_EMOJI.get(priority, "ℹ️")} {esc(priority)}')
    body.add(f'<b>{esc(clip(detail.get("title"), 200))}</b>')
    body.rule()
    if section == 'overview':
        body.add(_kv('🏷 Type', kind.replace('_', ' ')))
        body.add(_kv('🔥 Importance', f'{float(detail.get("importance") or 0):.1f}/10'))
        body.add(_kv('🆕 Novelty', detail.get('novelty') or 'NEW'))
        body.add(_kv('📄 Articles', detail.get('article_count') or 0))
        body.add(_kv('🌐 Sources', len(detail.get('sources') or [])))
        body.add(_kv('📌 Status', detail.get('status') or 'REPORTED'))
        assets = detail.get('assets') or []
        if assets:
            body.add(_kv('🪙 Assets', ', '.join(str(a) for a in assets[:8])))
        body.add(_kv('🕐 Created', stamp(detail.get('created_at'))))
        body.add(_kv('♻️ Updated', stamp(detail.get('updated_at'))))
        verdict = qualitative(detail.get('verdict'), 400)
        if verdict:
            body.rule()
            body.add('🧠 <b>AI Verdict</b>')
            body.add(esc(verdict))
    elif section == 'full':
        pages = split_pages(qualitative(detail.get('verdict'), 4000) + '\n\n'
                            + qualitative(detail.get('mechanism'), 1200), 2600)
        index = (page_info.page - 1) if page_info else 0
        body.add('🧠 <b>Full Analysis</b>')
        body.add(esc(pages[min(index, len(pages) - 1)]))
        risks = detail.get('risks') or []
        if risks and index == 0:
            body.rule()
            body.add('⚠️ <b>Risks</b>')
            for risk in risks[:4]:
                body.add('• ' + esc(qualitative(risk, 200)))
    else:
        body.add('🔎 <b>Sources</b>')
        urls = detail.get('urls') or []
        if not urls:
            body.add('No source link recorded.')
        for index, url in enumerate(urls[:10], start=1):
            parsed = urlsplit(str(url))
            if parsed.scheme in {'http', 'https'} and parsed.hostname:
                body.add(f'{index}. <a href="{escape(str(url), quote=True)}">'
                         f'{esc(parsed.hostname[:60])}</a>')
        body.add('')
        body.add('ℹ️ Publisher count is not independent verification.')
    return body.text()


def render_search_prompt():
    return ('🔎 <b>Search Events</b>\n' + HR + '\nSend a keyword, ticker or entity.\n'
            'Examples: <code>Liquid hack</code>, <code>ETF</code>, <code>BTC</code>\n\n'
            'Search covers events, news titles and sources.')


def render_search_results(query, items, page_info):
    body = Body()
    body.add(f'🔎 <b>Results for</b> <code>{esc(clip(query, 60))}</code>')
    if not items:
        body.rule()
        body.add('Nothing matched. Try a shorter keyword.')
        return body.text()
    return render_alert_list(f'🔎 Results: {clip(query, 40)}', items, page_info,
                            empty='Nothing matched.')


def render_watchlist(items, *, limit=25):
    body = Body()
    body.add('👁 <b>Watchlist</b>')
    body.add(f'{esc(len(items or []))}/{esc(limit)} entries')
    body.rule()
    if not items:
        body.add('Empty. Add a ticker, entity or keyword to get matched alerts even '
                 'when they fall below your priority filter.')
        return body.text()
    for item in items:
        kind = str(item.get('kind') or 'KEYWORD').upper()
        marker = {'ASSET': '🪙', 'EVENT': '📰', 'KEYWORD': '🔤'}.get(kind, '🔤')
        hits = item.get('hits') or 0
        body.add(f'{marker} <b>{esc(clip(item.get("value"), 40))}</b> · {esc(kind.title())}'
                 + (f' · {esc(hits)} hit(s)' if hits else ''))
    return body.text()


def render_settings(user, plan, state):
    user = user or {}
    body = Body()
    body.add('⚙️ <b>Settings</b>')
    body.rule()
    body.add(_kv('🔔 Alerts', 'ON' if user.get('alerts_enabled', True) else 'OFF'))
    body.add(_kv('🔥 Minimum priority', user.get('min_priority') or plan.min_priority))
    assets = user.get('preferred_assets') or []
    types = user.get('preferred_event_types') or []
    regions = user.get('regions') or []
    body.add(_kv('🪙 Assets', ', '.join(assets) if assets else 'All'))
    body.add(_kv('📂 Event types', ', '.join(types) if types else 'All'))
    body.add(_kv('🌍 Regions', ', '.join(regions) if regions else 'Global'))
    body.add(_kv('🌐 Language', (user.get('language') or 'en').upper()))
    body.rule()
    body.add(f'📊 Plan: <b>{esc(plan.code)}</b> · floor {esc(plan.min_priority)}'
             + (f' · delay {esc(plan.delay_minutes)}m' if plan.delay_minutes else ' · real-time'))
    if plan.daily_alert_limit:
        body.add(f'📉 Daily alert cap: <b>{esc(plan.daily_alert_limit)}</b>')
    return body.text()


def render_toggle_screen(title, note, selected, options):
    body = Body()
    body.add(f'<b>{esc(title)}</b>')
    body.rule()
    body.add(esc(note))
    chosen = {str(s).upper() for s in (selected or [])}
    body.add('')
    body.add('Selected: <b>' + (esc(', '.join(sorted(chosen))) if chosen else 'All') + '</b>')
    return body.text()


def render_subscription(state, plan, plans, *, admin=False):
    body = Body()
    body.add('💳 <b>Subscription</b>')
    body.rule()
    body.add(_kv('Plan', f'{plan.emoji} {plan.code}'))
    body.add(_kv('Status', state.status))
    if state.expires_at:
        body.add(_kv('Expires', stamp(state.expires_at)))
        body.add(_kv('Days left', state.days_left))
    body.rule()
    for spec in plans:
        marker = '✅' if spec.code == plan.code else '▫️'
        line = f'{marker} {spec.emoji} <b>{esc(spec.code)}</b>'
        if spec.price:
            line += f' · {spec.price:g}/mo'
        body.add(line)
        bits = []
        bits.append('real-time' if spec.delay_minutes == 0 else f'{spec.delay_minutes}m delay')
        bits.append('unlimited' if not spec.daily_alert_limit else f'{spec.daily_alert_limit}/day')
        bits.append(f'from {spec.min_priority}')
        body.add('    ' + esc(' · '.join(bits)))
        if spec.features:
            body.add('    ' + esc(', '.join(sorted(spec.features))))
    if admin:
        body.rule()
        body.add('🛡️ You are an admin: entitlement checks are bypassed.')
    return body.text()


def render_help():
    body = Body()
    body.add(f'❓ <b>{BRAND} Help</b>')
    body.rule()
    body.add(f'<b>{BRAND} monitors:</b>')
    body.add('📰 Crypto News')
    body.add('🔐 Security Incidents')
    body.add('⚖️ Regulation')
    body.add('🏦 ETF &amp; Institutional Activity')
    body.add('📈 Market Events')
    body.add('🌍 Macro Events')
    body.rule()
    body.add('<b>Importance ≠ Price Impact</b>')
    body.add('Importance measures how material an event is. It is NOT a price '
             'prediction. A $300M exploit can be importance 9 with LOW expected '
             'price movement, and still deserve your attention.')
    body.rule()
    body.add('<b>Severity</b>')
    body.add('🚨 Critical · 🔥 High · 🟡 Normal · 🔵 Low · ℹ️ Info')
    body.add('')
    body.add('<b>Commands</b>')
    body.add('/start · /dashboard · /alerts · /search &lt;text&gt; · /watchlist')
    body.add('/settings · /subscription · /help · /myid')
    body.rule()
    body.add('ℹ️ Every analysis is qualitative and uncalibrated. Nothing here is '
             'financial advice.')
    return body.text()


def render_upgrade(feature, plan):
    labels = {'search': '🔎 Event search', 'watchlist': '📈 Watchlist',
              'full_analysis': '🧠 Full analysis', 'related_events': '📊 Related events',
              'custom_filters': '⚙️ Custom filters', 'advanced_intelligence': '🧠 Advanced intelligence',
              'realtime': '⚡ Real-time alerts'}
    body = Body()
    body.add('🔒 <b>Locked feature</b>')
    body.rule()
    body.add(f'{esc(labels.get(feature, feature))} is not part of <b>{esc(plan.code)}</b>.')
    body.add('Upgrade to PRO or ELITE to unlock it.')
    return body.text()


def render_expired(state):
    body = Body()
    body.add('⌛ <b>Subscription expired</b>')
    body.rule()
    body.add(f'Your <b>{esc(state.plan)}</b> plan ended {esc(stamp(state.expires_at))}.')
    body.add('You are on FREE limits: delayed alerts, high priority only.')
    return body.text()


ERROR_TEXT = '⚠️ Something went wrong.\nTry again.'
STALE_TEXT = '⌛ This menu expired. Open /dashboard again.'
DENIED_TEXT = '🚫 Not authorized.'
RATE_TEXT = '🐢 Too many taps. Give it a second.'
BANNED_TEXT = '🚫 Your access has been suspended.'


# --------------------------------------------------------------------------- #
# admin screens
# --------------------------------------------------------------------------- #
def render_admin_home(summary):
    summary = summary or {}
    body = Body()
    body.add(f'🛡️ <b>{BRAND} Admin</b>')
    body.rule()
    users = summary.get('users') or {}
    body.add(f'👥 Users: <b>{esc(users.get("total", 0))}</b> · '
             f'🟢 {esc(users.get("active", 0))} · 💳 {esc(users.get("paid", 0))} · '
             f'⌛ {esc(users.get("expired", 0))}')
    alerts = summary.get('alerts') or {}
    body.add(f'🔔 Alerts today: <b>{esc(alerts.get("sent", 0))}</b> sent · '
             f'{esc(alerts.get("pending", 0))} pending · {esc(alerts.get("failed", 0))} failed')
    body.add(f'📰 Events today: <b>{esc(summary.get("events_today", 0))}</b>')
    body.add(f'📡 Pipeline: {esc(summary.get("pipeline", "⚪ UNKNOWN"))}')
    body.add(f'🤖 Final model: <b>{esc(summary.get("current_model", "—"))}</b>')
    body.add(f'⏱ Last news: {esc(summary.get("last_news", "—"))} · '
             f'last alert: {esc(summary.get("last_alert", "—"))}')
    return body.text()


def render_admin_users(counts):
    counts = counts or {}
    body = Body()
    body.add('👥 <b>Users</b>')
    body.rule()
    body.add(_kv('Total', counts.get('total', 0)))
    body.add(_kv('Active', counts.get('active', 0)))
    body.add(_kv('Expired', counts.get('expired', 0)))
    body.add(_kv('Banned', counts.get('banned', 0)))
    body.rule()
    for code, count in (counts.get('by_plan') or {}).items():
        body.add(f'{esc(code)}: <b>{esc(count)}</b>')
    return body.text()


def render_admin_user_list(title, rows, page_info):
    body = Body()
    body.add(f'👥 <b>{esc(title)}</b>')
    body.add(f'{esc(page_info.total)} user(s) · page {page_info.label}')
    body.rule()
    if not rows:
        body.add('No user in this filter.')
        return body.text()
    for row in rows:
        name = clip(row.get('first_name') or row.get('username') or 'user', 24)
        handle = f"@{row.get('username')}" if row.get('username') else '—'
        body.add(f'{esc(row.get("plan_emoji", "🎫"))} <b>{esc(name)}</b> · {esc(handle)}')
        body.add(f'    🆔 <code>{esc(row.get("telegram_user_id"))}</code> · '
                 f'{esc(row.get("plan"))} · {esc(row.get("status"))}'
                 + (f" · exp {esc(stamp(row.get('subscription_expires_at'), '—'))}"
                    if row.get('subscription_expires_at') else ''))
        body.add(f'    👀 seen {esc(ago(row.get("last_seen_at")))} · '
                 f'🔔 {esc(row.get("alerts_received", 0))}')
    return body.text()


def render_admin_user(profile):
    profile = profile or {}
    body = Body()
    body.add('👤 <b>User Profile</b>')
    body.rule()
    body.add(_kv('Name', profile.get('first_name') or '—'))
    body.add(_kv('Username', f"@{profile['username']}" if profile.get('username') else '—'))
    body.add(f'Telegram ID: <code>{esc(profile.get("telegram_user_id"))}</code>')
    body.add(_kv('Plan', profile.get('plan')))
    body.add(_kv('Status', profile.get('status')))
    body.add(_kv('Subscription', profile.get('sub_status')))
    body.add(_kv('Joined', stamp(profile.get('created_at'))))
    body.add(_kv('Expires', stamp(profile.get('subscription_expires_at'), 'never')))
    body.add(_kv('Last seen', ago(profile.get('last_seen_at'))))
    body.add(_kv('Alerts received', profile.get('alerts_received', 0)))
    body.add(_kv('Alerts today', profile.get('alerts_today', 0)))
    body.add(_kv('Watchlist', profile.get('watchlist', 0)))
    prefs = profile.get('preferred_assets') or []
    types = profile.get('preferred_event_types') or []
    body.add(_kv('Assets', ', '.join(prefs) if prefs else 'All'))
    body.add(_kv('Types', ', '.join(types) if types else 'All'))
    body.add(_kv('Min priority', profile.get('min_priority') or 'plan default'))
    return body.text()


def render_admin_paying(summary, rows, page_info):
    summary = summary or {}
    body = Body()
    body.add('💰 <b>Paying Customers</b>')
    body.rule()
    body.add(_kv('Paid users', summary.get('paid_users', 0)))
    body.add(_kv('MRR', f"{float(summary.get('mrr') or 0):.2f}"))
    body.add(_kv('Active subscriptions', summary.get('active', 0)))
    body.add(_kv('Expiring ≤7d', summary.get('expiring', 0)))
    body.add(_kv('Expired', summary.get('expired', 0)))
    body.rule()
    if not rows:
        body.add('No paid subscription recorded yet.')
        return body.text()
    body.add(f'page {page_info.label}')
    for row in rows:
        body.add(f'{esc(row.get("plan_emoji", "💎"))} <b>{esc(clip(row.get("name"), 22))}</b> · '
                 f'{esc(row.get("plan"))} · {float(row.get("amount") or 0):g}')
        body.add(f'    {esc(stamp(row.get("started_at"), "—"))} → '
                 f'{esc(stamp(row.get("expires_at"), "—"))} · {esc(row.get("status"))}')
    return body.text()


def render_admin_models(models):
    body = Body()
    body.add('🤖 <b>AI MODEL STATUS</b>')
    for role in ('FINAL', 'STAGE', 'TRIAGE', 'EMBEDDING'):
        group = [m for m in (models or []) if m.get('role') == role]
        if not group:
            continue
        body.rule()
        body.add(f'<b>{esc(role)}</b>')
        for model in group:
            state = str(model.get('state') or 'unknown')
            body.add(f'{DOT.get(state, "⚪")} <b>{esc(clip(model.get("model"), 40))}</b>')
            body.add(f'    Provider: {esc(model.get("provider"))} · Status: '
                     f'{esc(model.get("status", "Unknown"))}')
            if model.get('requests'):
                body.add(f'    Requests: {esc(model.get("requests"))} · '
                         f'Success: {esc(model.get("success"))} · Errors: {esc(model.get("errors"))}')
                body.add(f'    Avg latency: {float(model.get("avg_latency_ms") or 0) / 1000:.1f}s')
            elif model.get('note'):
                body.add(f'    {esc(model["note"])}')
    body.rule()
    body.add('ℹ️ Window: last 24h of recorded model votes. No key material is shown.')
    return body.text()


def render_admin_keys(keys):
    body = Body()
    body.add('🔑 <b>Key Status</b>')
    body.rule()
    if not keys:
        body.add('No provider configured.')
        return body.text()
    for provider, rows in keys.items():
        body.add(f'<b>{esc(provider)}</b>')
        for row in rows:
            state = '🟢 Available' if row.get('available') else (
                '🟡 Cooldown' if row.get('cooldown_s') else '🔴 Unavailable')
            body.add(f'    Key #{esc(row.get("index"))} {state}'
                     + (f' · {esc(row.get("cooldown_s"))}s' if row.get('cooldown_s') else ''))
    body.rule()
    body.add('🔒 Keys, fragments and provider bodies are never displayed.')
    return body.text()


def render_admin_logs(rows, page_info, *, level='ALL'):
    body = Body()
    body.add('📜 <b>SYSTEM LOGS</b>')
    body.add(f'Filter: <b>{esc(level)}</b> · {esc(page_info.total)} row(s) · page {page_info.label}')
    body.rule()
    if not rows:
        body.add('Nothing logged for this filter yet.')
        return body.text()
    for row in rows:
        when = row.get('created_at')
        clock = when.strftime('%H:%M:%S') if isinstance(when, datetime) else '--:--:--'
        dot = LEVEL_DOT.get(str(row.get('level') or 'INFO').upper(), '⚪')
        body.add(f'{dot} <code>{esc(clock)}</code> {esc(clip(row.get("message"), 150))}')
    body.rule()
    body.add('🔒 Secrets are redacted before a log row is stored.')
    return body.text()


def render_admin_live(snapshot):
    snapshot = snapshot or {}
    body = Body()
    body.add('📡 <b>LIVE SYSTEM</b>')
    body.rule()
    for component in snapshot.get('components') or []:
        body.add(f'{DOT.get(component.get("state", "unknown"), "⚪")} '
                 f'{esc(component.get("name"))}: <b>{esc(component.get("label"))}</b>'
                 + (f' · {esc(component.get("detail"))}' if component.get('detail') else ''))
    body.rule()
    body.add(f'🧠 Current model: <b>{esc(snapshot.get("current_model", "—"))}</b>')
    body.add(f'📰 Last news: {esc(snapshot.get("last_news", "—"))}')
    body.add(f'📊 Last event: {esc(snapshot.get("last_event", "—"))}')
    body.add(f'🔔 Last alert: {esc(snapshot.get("last_alert", "—"))}')
    queue = snapshot.get('queue') or {}
    if queue:
        body.rule()
        body.add('<b>Queue</b>')
        for key in ('pending', 'processing', 'retry', 'done', 'filtered', 'dead'):
            if key in queue:
                body.add(f'{esc(key.title())}: <b>{esc(queue[key])}</b>')
    outbox = snapshot.get('outbox') or {}
    if outbox:
        body.add('<b>Alert outbox</b>: ' + esc(', '.join(f'{k}={v}' for k, v in outbox.items())))
    budget = snapshot.get('budget') or {}
    if budget:
        body.add(f'🧮 AI HTTP attempts this cycle: {esc(budget.get("attempts", 0))}/'
                 f'{esc(budget.get("limit", 0))}')
    return body.text()


def render_admin_events(rows, page_info):
    body = Body()
    body.add('📰 <b>EVENTS</b>')
    body.add(f'{esc(page_info.total)} event(s) · page {page_info.label}')
    body.rule()
    if not rows:
        body.add('No event recorded yet.')
        return body.text()
    for row in rows:
        kind = str(row.get('event_type') or 'OTHER').upper()
        body.add(f'<b>#{esc(row.get("id"))}</b> {TYPE_EMOJI.get(kind, "📰")} {esc(kind)}')
        body.add(f'    Importance: {float(row.get("importance") or 0):.1f} · '
                 f'Articles: {esc(row.get("article_count", 0))} · '
                 f'Alerts: {esc(row.get("alerts", 0))} · {esc(ago(row.get("created_at")))}')
        body.add(f'    {esc(clip(row.get("title"), 80))}')
    return body.text()


def render_admin_alert_monitor(data):
    data = data or {}
    today = data.get('today') or {}
    body = Body()
    body.add('🔔 <b>ALERT MONITOR</b>')
    body.rule()
    body.add('<b>Today</b>')
    body.add(f'Sent: <b>{esc(today.get("sent", 0))}</b>')
    body.add(f'Failed: <b>{esc(today.get("failed", 0))}</b>')
    body.add(f'Pending: <b>{esc(today.get("pending", 0))}</b>')
    counts = today.get('by_priority') or {}
    body.add(f'🚨 Critical: {esc(counts.get("CRITICAL", 0))} · '
             f'🔥 High: {esc(counts.get("HIGH", 0))} · '
             f'🟡 Normal: {esc(counts.get("NORMAL", 0))}')
    deliveries = data.get('deliveries') or {}
    if deliveries:
        body.rule()
        body.add('<b>User deliveries</b>: ' + esc(', '.join(f'{k}={v}' for k, v in deliveries.items())))
    latest = data.get('latest') or []
    if latest:
        body.rule()
        body.add('<b>Latest</b>')
        for row in latest[:6]:
            priority = str(row.get('priority') or 'NORMAL').upper()
            body.add(f'{SEVERITY_EMOJI.get(priority, "🟡")} Event #{esc(row.get("event_id"))} · '
                     f'{esc(ago(row.get("created_at")))}')
    return body.text()


def render_admin_analytics(data):
    data = data or {}
    body = Body()
    body.add('📊 <b>Analytics</b>')
    body.rule()
    for section in ('users', 'alerts', 'events', 'revenue'):
        block = data.get(section) or {}
        if not block:
            continue
        body.add(f'<b>{esc(section.title())}</b>')
        for key, value in block.items():
            body.add(f'    {esc(str(key).replace("_", " ").title())}: <b>{esc(value)}</b>')
    return body.text()


def render_admin_system(info):
    info = info or {}
    body = Body()
    body.add('⚙️ <b>System</b>')
    body.rule()
    for key, value in (info.get('runtime') or {}).items():
        body.add(_kv(str(key).replace('_', ' ').title(), value))
    body.rule()
    body.add('<b>Plans</b>')
    for line in info.get('plans') or []:
        body.add('• ' + esc(line))
    body.rule()
    body.add(_kv('Stickers', 'ON' if info.get('stickers') else 'OFF'))
    body.add(_kv('Admins configured', info.get('admins', 0)))
    body.add(_kv('Fan-out', 'ON' if info.get('fanout') else 'OFF'))
    body.add(_kv('Channel broadcast', 'ON' if info.get('broadcast') else 'OFF'))
    body.rule()
    body.add('🔒 No token, key or secret is ever rendered in this panel.')
    return body.text()
