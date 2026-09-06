from collections import Counter
from statistics import mean, median
from typing import Any, Dict, List

from ..providers.router import ModelResult
from ..utils.jsonx import as_float, as_int


MAGNITUDES = [
    "LOW",
    "MEDIUM",
    "HIGH",
    "EXTREME",
]

DIRECTIONS = {
    "BULLISH",
    "BEARISH",
    "NEUTRAL",
    "MIXED",
}

HORIZONS = [
    15,
    60,
    180,
    360,
    1440,
]


def mag_rank(m: str) -> int:
    m = (m or "LOW").upper()

    return (
        MAGNITUDES.index(m)
        if m in MAGNITUDES
        else 0
    )


def _snap_horizon(h: int) -> int:
    return min(
        HORIZONS,
        key=lambda x: abs(x - h),
    )


def stage1_consensus(
    results: List[ModelResult],
    remove_votes: int,
) -> Dict[str, Any]:

    votes = {
        r.spec.name:
        (
            r.data.get(
                "decision",
                "KEEP",
            )
            or "KEEP"
        ).upper()

        for r in results

        if r.ok and r.data
    }

    removes = sum(
        1
        for value in votes.values()
        if value == "REMOVE"
    )

    decision = (
        "REMOVE"
        if (
            removes >= remove_votes
            or (
                votes
                and removes == len(votes)
            )
        )
        else "KEEP"
    )

    return {
        "decision": decision,
        "votes": votes,
        "remove_count": removes,
        "responding": len(votes),
    }


def stage2_consensus(
    results: List[ModelResult],
    min_yes: int = 3,
) -> Dict[str, Any]:
    """
    Stage 2 جدید فقط importance را تجمیع می‌کند.

    min_yes برای compatibility با نسخه قبلی
    در signature نگه داشته شده ولی دیگر استفاده نمی‌شود.
    """

    votes: Dict[str, float] = {}
    importances: List[float] = []

    for result in results:

        if not (
            result.ok
            and result.data
        ):
            continue

        raw_importance = result.data.get(
            "importance",
            0.0,
        )

        importance = max(
            1.0,
            min(
                10.0,
                as_float(
                    raw_importance,
                    5.0,
                ),
            ),
        )

        votes[result.spec.name] = round(
            importance,
            2,
        )

        importances.append(
            importance
        )

    average_importance = (
        mean(importances)
        if importances
        else 0.0
    )

    return {
        "importance": round(
            average_importance,
            2,
        ),
        "votes": votes,
        "responding": len(votes),
    }


def stage3_consensus(
    results: List[ModelResult],
) -> Dict[str, Any]:

    per_asset: Dict[str, List[dict]] = {}
    responding = 0

    for result in results:

        if not (
            result.ok
            and result.data
        ):
            continue

        responding += 1

        for asset in (
            result.data.get(
                "assets",
                [],
            )
            or []
        ):

            if (
                not isinstance(
                    asset,
                    dict,
                )
                or not asset.get("asset")
            ):
                continue

            ticker = (
                str(asset["asset"])
                .upper()
                .strip()
                .replace("$", "")
            )

            per_asset.setdefault(
                ticker,
                [],
            ).append(
                {
                    "model": result.spec.name,
                    "relation": (
                        asset.get(
                            "relation",
                        )
                        or "INDIRECT"
                    ).upper(),
                    "confidence": max(
                        0.0,
                        min(
                            1.0,
                            as_float(
                                asset.get(
                                    "confidence"
                                ),
                                0.5,
                            ),
                        ),
                    ),
                    "evidence": asset.get(
                        "evidence",
                        "",
                    ),
                }
            )

    assets = []

    for ticker, votes in per_asset.items():

        support = len(votes)

        avg_confidence = mean(
            v["confidence"]
            for v in votes
        )

        if (
            support < 2
            and not (
                responding <= 2
                and avg_confidence >= 0.8
            )
        ):
            continue

        relation = Counter(
            v["relation"]
            for v in votes
        ).most_common(1)[0][0]

        assets.append(
            {
                "asset": ticker,
                "relation": relation,
                "support": support,
                "responding": responding,
                "confidence": round(
                    avg_confidence
                    * (
                        support
                        / max(
                            responding,
                            1,
                        )
                    ),
                    3,
                ),
                "evidence": max(
                    votes,
                    key=lambda x:
                    x["confidence"],
                )["evidence"],
            }
        )

    assets.sort(
        key=lambda x: (
            x["relation"] != "DIRECT",
            -x["confidence"],
        )
    )

    return {
        "assets": assets[:6],
        "responding": responding,
    }


def _norm_asset_vote(
    asset: dict,
    model: str,
) -> dict:

    move = (
        asset.get(
            "expected_move_pct"
        )
        or {}
    )

    if isinstance(
        move,
        (int, float, str),
    ):
        move = {
            "min": move,
            "max": move,
        }

    direction = (
        asset.get("direction")
        or "NEUTRAL"
    ).upper()

    return {
        "model": model,

        "direction":
            direction
            if direction in DIRECTIONS
            else "NEUTRAL",

        "magnitude":
            (
                asset.get(
                    "magnitude"
                )
                or "LOW"
            ).upper(),

        "min": as_float(
            move.get("min"),
            0.0,
        ),

        "max": as_float(
            move.get("max"),
            0.0,
        ),

        "confidence": max(
            0.0,
            min(
                1.0,
                as_float(
                    asset.get(
                        "confidence"
                    ),
                    0.5,
                ),
            ),
        ),

        "horizon":
            _snap_horizon(
                as_int(
                    asset.get(
                        "horizon_minutes"
                    ),
                    180,
                )
            ),

        "causality":
            (
                asset.get(
                    "causality"
                )
                or "DIRECT"
            ).upper(),

        "mechanism":
            asset.get(
                "mechanism",
                "",
            ),

        "risks":
            asset.get(
                "risks",
                "",
            ),
    }


def impact_consensus(
    results: List[ModelResult],
    allowed_assets: List[str] = None,
) -> Dict[str, Any]:
    """
    تجمیع تحلیل per-asset.

    برای Heavy/Final اگر allowed_assets خالی باشد
    همه assetهایی که مدل برگرداند پذیرفته می‌شوند.
    """

    per_asset: Dict[
        str,
        List[dict],
    ] = {}

    responding = 0

    for result in results:

        if not (
            result.ok
            and result.data
        ):
            continue

        responding += 1

        for asset in (
            result.data.get(
                "assets",
                [],
            )
            or []
        ):

            if (
                not isinstance(
                    asset,
                    dict,
                )
                or not asset.get("asset")
            ):
                continue

            ticker = (
                str(
                    asset["asset"]
                )
                .upper()
                .strip()
            )

            if (
                allowed_assets
                and ticker
                not in allowed_assets
            ):
                continue

            per_asset.setdefault(
                ticker,
                [],
            ).append(
                _norm_asset_vote(
                    asset,
                    result.spec.name,
                )
            )

    output = {}

    for ticker, votes in per_asset.items():

        if not votes:
            continue

        direction_counts = Counter(
            vote["direction"]
            for vote in votes
        )

        direction, top = (
            direction_counts
            .most_common(1)[0]
        )

        agreement = (
            top / len(votes)
        )

        if (
            agreement < 0.5
            and len(direction_counts) > 1
        ):
            direction = "MIXED"

        magnitude_values = sorted(
            mag_rank(
                vote["magnitude"]
            )
            for vote in votes
        )

        magnitude = MAGNITUDES[
            magnitude_values[
                len(magnitude_values)
                // 2
            ]
        ]

        best = max(
            votes,
            key=lambda vote:
            vote["confidence"],
        )

        output[ticker] = {
            "asset": ticker,
            "direction": direction,
            "magnitude": magnitude,

            "expected_min_pct": round(
                mean(
                    vote["min"]
                    for vote in votes
                ),
                2,
            ),

            "expected_max_pct": round(
                mean(
                    vote["max"]
                    for vote in votes
                ),
                2,
            ),

            "confidence": round(
                mean(
                    vote["confidence"]
                    for vote in votes
                )
                * agreement,
                3,
            ),

            "agreement": round(
                agreement,
                2,
            ),

            "horizon_minutes": int(
                median(
                    vote["horizon"]
                    for vote in votes
                )
            ),

            "causality":
                Counter(
                    vote["causality"]
                    for vote in votes
                ).most_common(1)[0][0],

            "mechanism":
                best["mechanism"],

            "risks":
                best["risks"],

            "votes": [
                {
                    "model":
                        vote["model"],

                    "direction":
                        vote["direction"],

                    "magnitude":
                        vote["magnitude"],

                    "confidence":
                        vote["confidence"],

                    "range": [
                        vote["min"],
                        vote["max"],
                    ],
                }

                for vote in votes
            ],
        }

    return {
        "assets": output,
        "responding": responding,
    }


def max_magnitude(
    assets: Dict[str, dict],
) -> str:

    return MAGNITUDES[
        max(
            (
                mag_rank(
                    asset["magnitude"]
                )
                for asset
                in assets.values()
            ),
            default=0,
        )
    ]


def min_agreement(
    assets: Dict[str, dict],
) -> float:

    return min(
        (
            asset.get(
                "agreement",
                1.0,
            )
            for asset
            in assets.values()
        ),
        default=1.0,
    )
