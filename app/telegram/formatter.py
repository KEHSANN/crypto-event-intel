from html import escape
from typing import Dict, Optional

from ..db.models import Event
from ..sources.base import RawNews


_DIR = {
    "BULLISH": "🟢 Bullish",
    "BEARISH": "🔴 Bearish",
    "NEUTRAL": "⚪ Neutral",
    "MIXED": "🟡 Mixed",
}


_LAYER = {
    "stage4": "⚡ Consensus (5 models)",
    "stage5": "🧠 Deep cross-check",
    "heavy": "🧠 HEAVY ANALYSIS",
    "final": "🚨 FINAL (NVIDIA layer)",
}


def _h(minutes: int) -> str:
    return (
        f"{minutes}m"
        if minutes < 60
        else f"{minutes // 60}h"
    )


def format_alert(
    raw: RawNews,
    event: Event,
    dedup: str,
    layer: str,
    chosen: Dict,
    stage5: Optional[Dict],
    final: Optional[Dict],
    stage2: Dict,
) -> str:

    assets = chosen.get("assets") or {}

    if not assets:
        return (
            f"<b>📊 CRYPTO MARKET EVENT</b> "
            f"<i>[{escape(dedup)}]</i>\n\n"
            f"<b>{escape(raw.title)}</b>\n\n"
            f"Event #{event.id} · "
            f"{escape(event.event_type)} · "
            f"importance "
            f"{stage2.get('importance', 0):.1f}/10\n"
            f"Layer: {_LAYER.get(layer, layer)}\n\n"
            f"<b>Source:</b> {escape(raw.source)}"
        )

    lead = max(
        assets.values(),
        key=lambda asset: asset.get(
            "confidence",
            0.0,
        ),
    )

    tag = (
        "UPDATE"
        if dedup == "UPDATE"
        else "NEW"
    )

    icon = (
        "🚨"
        if layer == "final"
        else "📊"
    )

    lines = [
        (
            f"<b>{icon} "
            f"{escape(lead.get('asset', 'CRYPTO'))} "
            f"MARKET EVENT</b> "
            f"<i>[{tag}]</i>"
        ),

        f"<b>{escape(raw.title)}</b>",

        "",

        (
            f"Event #{event.id} · "
            f"{escape(event.event_type)} · "
            f"importance "
            f"{stage2.get('importance', 0):.1f}/10 · "
            f"{event.article_count} article(s)"
        ),

        (
            f"Layer: "
            f"{escape(_LAYER.get(layer, layer))}"
        ),

        "",
    ]

    for ticker, asset in assets.items():

        direction = asset.get(
            "direction",
            "NEUTRAL",
        )

        direction_text = _DIR.get(
            direction,
            direction,
        )

        min_pct = asset.get(
            "expected_min_pct",
            0.0,
        )

        max_pct = asset.get(
            "expected_max_pct",
            0.0,
        )

        confidence = asset.get(
            "confidence",
            0.0,
        )

        agreement = asset.get(
            "agreement",
            1.0,
        )

        horizon = asset.get(
            "horizon_minutes",
            180,
        )

        causality = asset.get(
            "causality",
            "",
        )

        magnitude = asset.get(
            "magnitude",
            "LOW",
        )

        lines += [
            (
                f"<b>{escape(str(ticker))}</b> — "
                f"{direction_text} · "
                f"{escape(str(magnitude))}"
            ),

            (
                f"  Expected: "
                f"{float(min_pct):+.1f}% → "
                f"{float(max_pct):+.1f}% · "
                f"Conf: "
                f"{float(confidence) * 100:.0f}% · "
                f"Agreement: "
                f"{float(agreement) * 100:.0f}% · "
                f"Horizon: "
                f"{_h(int(horizon))} · "
                f"{escape(str(causality))}"
            ),
        ]

    mechanism = str(
        lead.get(
            "mechanism",
            "",
        )
    )

    if mechanism:

        lines += [
            "",
            (
                f"<b>Reason:</b> "
                f"{escape(mechanism[:500])}"
            ),
        ]

    risks_text = str(
        lead.get(
            "risks",
            "",
        )
    )

    if risks_text:

        lines.append(
            (
                f"<b>Risk:</b> "
                f"{escape(risks_text[:300])}"
            )
        )

    # ------------------------------------------------------------
    # Verdict
    # ------------------------------------------------------------

    verdict_source = (
        final
        or stage5
        or chosen
        or {}
    )

    verdict = verdict_source.get(
        "verdict_summary"
    )

    if verdict:

        lines += [
            "",
            (
                f"<b>Verdict:</b> "
                f"{escape(str(verdict)[:700])}"
            ),
        ]

    # ------------------------------------------------------------
    # Cross-check
    # ------------------------------------------------------------

    cross_check = (
        stage5 or {}
    ).get(
        "cross_check_notes"
    )

    if (
        cross_check
        and not verdict
    ):

        lines += [
            "",
            (
                f"<b>Cross-check:</b> "
                f"{escape(str(cross_check)[:500])}"
            ),
        ]

    # ------------------------------------------------------------
    # Key risks
    # ------------------------------------------------------------

    risks = (
        final
        or stage5
        or chosen
        or {}
    ).get(
        "key_risks"
    ) or []

    if risks:

        lines += [
            "",
            "<b>Key risks:</b>",
        ]

        for risk in risks[:4]:

            lines.append(
                f"• {escape(str(risk))[:150]}"
            )

    # ------------------------------------------------------------
    # Source
    # ------------------------------------------------------------

    lines += [
        "",
        (
            f"Source: "
            f"{escape(raw.source)}"
        ),
    ]

    if raw.url:

        lines.append(
            f'<a href="{escape(raw.url)}">link</a>'
        )

    return "\n".join(lines)
