"""Alert decision layer: four separate questions, one weighted score.

Importance, asset relevance, price impact and alert priority are DIFFERENT
things. A $300M exploit can be importance 9 with LOW expected BTC movement and
still deserve an alert; a routine purchase pause can be MEDIUM impact and not.

  Importance      -> did something material happen?
  Asset relevance -> which asset carries the exposure (may be UNKNOWN)?
  Price impact    -> how likely is a sharp move (may be UNKNOWN)?
  Alert priority  -> must the user hear about it now?

Deliberately a weighted score with an explicit threshold, not a condition tree:
new policy knobs become weights, not new branches. LOW price impact reduces the
score, it never vetoes an alert. UNKNOWN is uncertainty, never zero.
"""
from dataclasses import dataclass, field

POLICY_VERSION = 'alert-policy-v1'
PRIORITIES = ['NONE', 'LOW', 'NORMAL', 'HIGH', 'CRITICAL']
IMPACT_LEVELS = ['LOW', 'MEDIUM', 'HIGH', 'EXTREME']
UNKNOWN = 'UNKNOWN'
# Uncertainty scores between LOW and MEDIUM: never silently treated as LOW.
IMPACT_POINTS = {'LOW': 0.0, 'MEDIUM': 1.4, 'HIGH': 2.8, 'EXTREME': 4.0, UNKNOWN: 0.8}
NOVELTY_FACTOR = {'NEW': 1.0, 'INCREMENTAL': 0.7, 'ALREADY_PRICED': 0.3, 'STALE': 0.0,
                  'DUPLICATE': 0.0}
# Event-class weight. Security, regulation and systemic money keep their own
# claim on attention regardless of any modelled price movement.
TYPE_POINTS = {
    'EXCHANGE_HACK': 2.6, 'SECURITY_INCIDENT': 2.4, 'REGULATION': 2.0,
    'ETF_APPROVAL': 2.0, 'STABLECOIN': 2.0, 'LEGAL_ACTION': 1.5,
    'LIQUIDATION': 1.5, 'ETF_FLOWS': 1.0, 'INSTITUTIONAL_ADOPTION': 1.0,
    'MACRO': 1.0, 'TOKEN_UNLOCK': 0.6, 'WHALE_MOVEMENT': 0.5, 'MINING': 0.3,
    'FUNDING': 0.3, 'EXCHANGE_LISTING': 0.3, 'PARTNERSHIP': 0.2, 'OTHER': 0.0,
}
THRESHOLDS = ((8.0, 'CRITICAL'), (6.0, 'HIGH'), (4.5, 'NORMAL'), (3.0, 'LOW'))


@dataclass
class AlertDecision:
    send: bool
    priority: str
    score: float
    reasons: list = field(default_factory=list)
    breakdown: dict = field(default_factory=dict)

    def as_dict(self):
        return {'policy_version': POLICY_VERSION, 'send': self.send,
                'priority': self.priority, 'score': round(self.score, 2),
                'reasons': list(self.reasons), 'breakdown': dict(self.breakdown)}


def rank(priority):
    return PRIORITIES.index(priority) if priority in PRIORITIES else 0


def impact_level(asset):
    """Per-asset price impact. Missing or unusable -> UNKNOWN, never LOW."""
    value = asset.get('price_impact') or asset.get('magnitude')
    return value if value in IMPACT_LEVELS or value == UNKNOWN else UNKNOWN


def price_impact_summary(assets):
    """Highest per-asset impact across the event, and whether any is UNKNOWN."""
    levels = [impact_level(a) for a in (assets or {}).values()]
    known = [l for l in levels if l in IMPACT_LEVELS]
    if known:
        top = max(known, key=IMPACT_LEVELS.index)
    else:
        top = UNKNOWN if levels else UNKNOWN
    return {'top': top, 'unknown_present': UNKNOWN in levels, 'assets_scored': len(levels)}


def asset_scope(heavy):
    assets = heavy.get('assets') or {}
    if assets:
        return 'KNOWN'
    # An honest empty asset list means the exposure is unknown, NOT that the
    # event is irrelevant. It must never silence the event on its own.
    return heavy.get('asset_scope') or UNKNOWN


def decide(heavy, event_type, importance, novelty=None, is_new_event=True,
           material_changes=None, last_alert=None, min_priority='NORMAL',
           type_points=None, critical_types=()):
    heavy = heavy or {}
    reasons, breakdown = [], {}
    assets = heavy.get('assets') or {}
    novelty = novelty or heavy.get('novelty') or 'NEW'
    scope = asset_scope(heavy)
    impact = price_impact_summary(assets)

    importance = float(importance or 0)
    importance_points = max(0.0, min(importance, 10.0))/2.0
    kind_points = (type_points or TYPE_POINTS).get(event_type, 0.0)
    if event_type in (critical_types or ()) and kind_points < 1.5:
        kind_points = 1.5
    impact_points = IMPACT_POINTS.get(impact['top'], IMPACT_POINTS[UNKNOWN])
    relevance_points = 0.5 if any(a.get('relation') == 'DIRECT' for a in assets.values()) else 0.0
    if scope == UNKNOWN:
        # Unknown exposure is not evidence of harmlessness.
        relevance_points = 0.25
        reasons.append('asset exposure UNKNOWN; event scored on importance and event class')
    factor = NOVELTY_FACTOR.get(novelty, 0.7)
    raw = importance_points + kind_points + impact_points + relevance_points
    score = raw*factor

    breakdown.update(importance=round(importance, 2), importance_points=round(importance_points, 2),
                     event_type=event_type, type_points=round(kind_points, 2),
                     price_impact=impact['top'], price_impact_points=round(impact_points, 2),
                     asset_scope=scope, relevance_points=relevance_points,
                     novelty=novelty, novelty_factor=factor, raw_score=round(raw, 2))

    priority = 'NONE'
    for floor, name in THRESHOLDS:
        if score >= floor:
            priority = name
            break
    if heavy.get('is_critical') and rank(priority) < rank('HIGH'):
        priority = 'HIGH'
        reasons.append('analyst flagged the event as critical')
    if novelty in {'STALE', 'ALREADY_PRICED', 'DUPLICATE'}:
        priority = 'NONE' if novelty != 'ALREADY_PRICED' else min(priority, 'LOW', key=rank)
        reasons.append('novelty '+novelty+' caps priority')
    if impact['top'] == 'LOW' and rank(priority) >= rank('NORMAL'):
        reasons.append('LOW price impact does not veto an alert; the event still matters')

    send = rank(priority) >= rank(min_priority) and priority != 'NONE'
    if send and not is_new_event:
        # Repeat coverage of a known event only re-alerts on new information or
        # a genuine escalation. This is what keeps one incident from spamming.
        escalated = rank(priority) > rank((last_alert or {}).get('priority', 'NONE'))
        if not material_changes and not escalated:
            send = False
            reasons.append('follow-up article adds no material change and no escalation')
        elif material_changes:
            reasons.append('follow-up carries material change: '+', '.join(sorted(material_changes))[:180])
    if not send and priority != 'NONE':
        reasons.append('priority '+priority+' below configured minimum '+str(min_priority))
    return AlertDecision(send, priority, score, reasons, breakdown)
