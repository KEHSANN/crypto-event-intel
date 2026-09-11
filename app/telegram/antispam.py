"""Per-user delivery de-duplication. One event never spams one user.

The fingerprint is a content decision, not a timestamp: two deliveries with the
same fingerprint are the same news for the same user, so the second one is
suppressed. Because the fingerprint is stored with a UNIQUE (user, event,
fingerprint) constraint, delivery is idempotent even if the dispatcher crashes
mid-cycle and replays the same batch.

Rules required by the spec:
    same event + no material change  -> no notification
    same event + material update     -> UPDATE notification
    priority upgrade                 -> ESCALATION notification
    critical material update         -> CRITICAL notification
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .access_policy import PRIORITY_CRITICAL, normalize_priority, priority_rank

KIND_NEW = 'NEW'
KIND_UPDATE = 'UPDATE'
KIND_ESCALATION = 'ESCALATION'
KIND_CRITICAL = 'CRITICAL'
KIND_CRITICAL_UPDATE = 'CRITICAL_UPDATE'
KIND_SUPPRESSED = 'SUPPRESSED'


def material_fingerprint(priority, importance, material_changes=None, is_critical=False,
                         event_status='', novelty='NEW') -> str:
    """Stable hash of everything that makes a delivery *new information*.

    Deliberately excluded: timestamps, article counts, analysis ids, source
    counts. Those change on every re-crawl and would defeat the purpose.
    Importance is bucketed to 0.5 so model jitter is not a "material update".
    """
    try:
        bucket = round(float(importance or 0.0)*2)/2
    except (TypeError, ValueError):
        bucket = 0.0
    payload = {
        'priority': normalize_priority(priority),
        'importance_bucket': bucket,
        'is_critical': bool(is_critical),
        'status': str(event_status or '').upper(),
        'novelty': str(novelty or 'NEW').upper(),
        'material': sorted({str(x) for x in (material_changes or [])}),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


@dataclass(frozen=True)
class DeliveryDecision:
    send: bool
    kind: str
    reason: str

    def as_dict(self) -> dict:
        return {'send': self.send, 'kind': self.kind, 'reason': self.reason}


def decide(previous, priority, fingerprint, is_critical=False, has_material_change=False) -> DeliveryDecision:
    """`previous` is the last delivery row for this (user, event), or None."""
    priority = normalize_priority(priority)
    critical = priority == PRIORITY_CRITICAL or bool(is_critical)
    if not previous:
        return DeliveryDecision(True, KIND_CRITICAL if critical else KIND_NEW,
                                'first delivery of this event to this user')

    last_priority = normalize_priority(previous.get('priority'))
    last_fingerprint = previous.get('fingerprint')
    escalated = priority_rank(priority) > priority_rank(last_priority)

    if last_fingerprint == fingerprint and not escalated:
        return DeliveryDecision(False, KIND_SUPPRESSED,
                                'same event, no material change and no priority upgrade')
    if escalated:
        kind = KIND_CRITICAL if critical else KIND_ESCALATION
        return DeliveryDecision(True, kind, f'priority upgraded {last_priority} -> {priority}')
    if last_fingerprint != fingerprint:
        # A changed fingerprint IS the material change: priority, status,
        # importance bucket or the reported change set moved.
        if critical:
            return DeliveryDecision(True, KIND_CRITICAL_UPDATE, 'critical material update')
        detail = 'material update to a known event'
        if has_material_change:
            detail += ' (pipeline reported material changes)'
        return DeliveryDecision(True, KIND_UPDATE, detail)
    return DeliveryDecision(False, KIND_SUPPRESSED, 'nothing new for this user')
