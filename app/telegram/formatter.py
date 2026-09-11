"""Compact Telegram HTML with explicit uncertainty and real model counts.

Importance, price impact and alert priority are printed as separate lines so a
reader can never confuse "unlikely to move the price" with "unimportant".
"""
import re
from html import escape
from urllib.parse import urlsplit

DIRECTIONS = {'BULLISH': 'Bullish', 'BEARISH': 'Bearish', 'NEUTRAL': 'Neutral', 'MIXED': 'Mixed'}


def _h(minutes):
    return f'{minutes}m' if minutes < 60 else f'{minutes//60}h'


def _units(text):
    return len(text.encode('utf-16-le'))//2


def _qualitative(text, limit):
    text = str(text or '')
    # Prevent a withheld return estimate leaking into trader-facing free prose.
    if re.search(r'\d\s*(?:%|percent\b|per cent\b|bps\b)', text, re.I):
        return 'Numerical claim withheld from qualitative summary; see source evidence.'
    return text[:limit]


def format_alert(raw, event, dedup, layer, chosen, stage5, final, stage2, alert=None):
    assets = chosen.get('assets') or {}
    coverage = chosen.get('source_coverage') or {}
    alert = alert or chosen.get('alert') or {}
    breakdown = alert.get('breakdown') or {}
    count = coverage.get('context_publishers')
    importance = max(float(stage2.get('importance', 0) or 0),
                     float(chosen.get('event_importance') or 0),
                     float(breakdown.get('importance') or 0))
    parts = []

    def add(text):
        # Entire HTML fragments only: never cut an entity, tag or URL midway.
        if _units('\n'.join(parts+[text])) <= 3850:
            parts.append(text)

    add(f'<b>NeuroPulse | EVENT #{event.id}</b> [{escape(dedup)}]')
    add(f'<b>{escape(str(event.title or raw.title)[:220])}</b>')
    add(f'{escape(event.event_type)} | Importance: {importance:.1f}/10 | {event.article_count} article(s)')
    if alert:
        add(f'Alert priority: {escape(str(alert.get("priority", "NONE")))} '
            f'(score {float(alert.get("score", 0)):.1f}) | Novelty: {escape(str(breakdown.get("novelty", "NEW")))}')
    scope = chosen.get('asset_scope') or ('KNOWN' if assets else 'UNKNOWN')
    if scope != 'KNOWN':
        add('Asset exposure: UNKNOWN (no ticker could be attributed; importance unaffected).')
    if count is not None:
        add(f'Evidence in analysis: {coverage.get("context_articles", 0)} articles, {count} publisher(s); independence not verified.')
    add('Qualitative event analysis, not a calibrated price forecast.')
    summary = _qualitative(chosen.get('verdict_summary'), 320)
    if summary:
        add('<b>Verdict:</b> '+escape(summary))
    for ticker, asset in assets.items():
        votes = asset.get('votes') or []
        n = asset.get('model_count', len({v.get('model') for v in votes if v.get('model')}))
        agreement = asset.get('model_agreement', asset.get('agreement'))
        agreement_text = 'N/A (single model)' if n == 1 else 'N/A (not measured)'
        if n >= 2 and agreement is not None:
            agreement_text = f'{agreement*100:.0f}% ({n} models; not market consensus)'
        impact = asset.get('price_impact') or asset.get('magnitude', 'UNKNOWN')
        add(f'\n<b>{escape(str(ticker))}: {escape(DIRECTIONS.get(asset.get("direction"), "Unknown"))} | '
            f'Price impact: {escape(str(impact))}</b>')
        add('Expected return: N/A (no calibrated estimator)')
        add(f'Model Agreement: {agreement_text}')
        add(f'Model confidence: {float(asset.get("confidence", 0)):.2f} (subjective, uncalibrated) | Watch: {_h(int(asset.get("horizon_minutes", 180)))}')
    reported = chosen.get('reported_facts') or []
    if reported:
        add('\n<b>Reported evidence (not independently verified):</b>')
        for r in reported[:2]:
            add(f'Article {r["article_id"]}: {escape(r["quote"][:170])}')
    lead = max(assets.values(), key=lambda a: a.get('confidence', 0), default={})
    if lead:
        add('\n<b>Hypothesized mechanism:</b> '+escape(_qualitative(lead.get('mechanism'), 260)))
        add('<b>Qualitative impact (model inference):</b> '+escape(_qualitative(lead.get('market_impact'), 220)))
        add('<b>Counter-risk:</b> '+escape(_qualitative(lead.get('risks'), 180)))
    for risk in (chosen.get('key_risks') or [])[:2]:
        add('Risk: '+escape(_qualitative(risk, 150)))
    urls = coverage.get('context_urls') or ([raw.url] if raw.url else [])
    for url in urls[:5]:
        parsed = urlsplit(url)
        if parsed.scheme in {'http', 'https'} and parsed.hostname:
            add(f'<a href="{escape(url, quote=True)}">{escape(parsed.hostname[:70])}</a>')
    return '\n'.join(parts)
