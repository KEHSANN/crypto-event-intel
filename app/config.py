import os
from dataclasses import dataclass
from typing import List

from dotenv import load_dotenv

load_dotenv()


def _env(name: str, default: str = "") -> str:
    v = os.getenv(name)
    return v.strip() if v is not None and v.strip() else default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _env_list(name: str, default: str = "") -> List[str]:
    return [
        x.strip()
        for x in _env(name, default).split(",")
        if x.strip()
    ]


def load_keys(prefix: str) -> List[str]:
    """
    کلیدها را از PREFIX_API_KEY_1..N ، PREFIX_API_KEY
    و PREFIX_API_KEYS می‌خواند.

    ترتیب = اولویت.
    """
    keys: List[str] = []

    for i in range(1, 101):
        v = os.getenv(f"{prefix}_API_KEY_{i}")
        if v and v.strip():
            keys.append(v.strip())

    single = os.getenv(f"{prefix}_API_KEY")
    if single and single.strip():
        keys.append(single.strip())

    bulk = os.getenv(f"{prefix}_API_KEYS")
    if bulk:
        keys += [
            k.strip()
            for k in bulk.split(",")
            if k.strip()
        ]

    seen, out = set(), []

    for k in keys:
        if k not in seen:
            seen.add(k)
            out.append(k)

    return out


@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model_id: str

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.model_id}"


def parse_models(value: str) -> List[ModelSpec]:
    specs: List[ModelSpec] = []

    for item in value.split(","):
        item = item.strip()

        if not item:
            continue

        if ":" not in item:
            raise ValueError(
                f"Bad model spec '{item}', expected provider:model_id"
            )

        provider, model_id = item.split(":", 1)

        specs.append(
            ModelSpec(
                provider.strip().lower(),
                model_id.strip(),
            )
        )

    return specs


@dataclass
class Settings:
    telegram_bot_token: str
    telegram_alert_chat_id: str

    gemini_keys: List[str]
    groq_keys: List[str]
    nvidia_keys: List[str]

    embed_model: str
    embed_dim: int

    stage0_fact_model: ModelSpec
    stage_models: List[ModelSpec]
    stage5_models: List[ModelSpec]
    final_models: List[ModelSpec]

    similarity_threshold: float
    identity_sim_threshold: float
    search_window_days: int
    stage1_remove_votes: int
    stage2_min_yes: int

    # حداقل اهمیت برای ورود به Heavy Analysis
    heavy_min_importance: float

    alert_min_magnitude: str
    critical_event_types: List[str]
    observe_horizons: List[int]
    neutral_band_pct: float

    rss_feeds: List[str]
    poll_interval: int
    pipeline_concurrency: int

    tg_api_id: str
    tg_api_hash: str
    tg_source_channels: List[str]

    db_url: str
    log_level: str

    @classmethod
    def load(cls) -> "Settings":
        return cls(
            telegram_bot_token=_env(
                "TELEGRAM_BOT_TOKEN"
            ),

            telegram_alert_chat_id=_env(
                "TELEGRAM_ALERT_CHAT_ID"
            ),

            gemini_keys=load_keys("GEMINI"),
            groq_keys=load_keys("GROQ"),
            nvidia_keys=load_keys("NVIDIA"),

            embed_model=_env(
                "GEMINI_EMBED_MODEL",
                "gemini-embedding-001",
            ),

            embed_dim=_env_int(
                "EMBED_DIMENSIONS",
                1536,
            ),

            stage0_fact_model=parse_models(
                _env(
                    "STAGE0_FACT_MODEL",
                    "gemini:gemini-3.5-flash-lite",
                )
            )[0],

            # Stage 1
            # همه مدل‌های Stage 1 همچنان موازی اجرا می‌شوند.
            stage_models=parse_models(
                _env(
                    "STAGE_MODELS",
                    "groq:openai/gpt-oss-120b,"
                    "groq:qwen/qwen3.8-27b,"
                    "gemini:gemma-4-31b-it,"
                    "gemini:gemini-3.5-flash-lite,"
                    "groq:qwen/qwen3.6-27b",
                )
            ),

            # برای compatibility نگه داشته شده.
            # Heavy دیگر از stage5_models استفاده نمی‌کند.
            stage5_models=parse_models(
                _env(
                    "STAGE5_MODELS",
                    "groq:openai/gpt-oss-120b,"
                    "gemini:gemini-3.5-flash-lite",
                )
            ),

            # زنجیره Heavy / Final
            # ترتیب دقیق failover:
            # Kimi -> DeepSeek -> Nemotron -> GPT -> Gemma
            final_models=parse_models(
                _env(
                    "FINAL_MODELS",
                    "nvidia:moonshotai/kimi-k3,"
                    "nvidia:deepseek-ai/deepseek-v4-pro-0813,"
                    "nvidia:nvidia/nemotron-3-ultra-550b-a55b,"
                    "groq:openai/gpt-oss-120b,"
                    "gemini:gemma-4-31b-it",
                )
            ),

            similarity_threshold=_env_float(
                "SIMILARITY_THRESHOLD",
                0.85,
            ),

            identity_sim_threshold=_env_float(
                "IDENTITY_SIM_THRESHOLD",
                0.92,
            ),

            search_window_days=_env_int(
                "SEARCH_WINDOW_DAYS",
                7,
            ),

            stage1_remove_votes=_env_int(
                "STAGE1_REMOVE_VOTES",
                2,
            ),

            stage2_min_yes=_env_int(
                "STAGE2_MIN_YES",
                3,
            ),

            # اگر اهمیت >= این مقدار باشد Heavy اجرا می‌شود.
            heavy_min_importance=_env_float(
                "HEAVY_MIN_IMPORTANCE",
                7.0,
            ),

            alert_min_magnitude=_env(
                "ALERT_MIN_MAGNITUDE",
                "MEDIUM",
            ).upper(),

            critical_event_types=[
                x.upper()
                for x in _env_list(
                    "CRITICAL_EVENT_TYPES",
                    "REGULATION,LEGAL_ACTION,EXCHANGE_HACK,"
                    "ETF_APPROVAL,LIQUIDATION,STABLECOIN",
                )
            ],

            observe_horizons=sorted(
                int(x)
                for x in _env_list(
                    "OBSERVE_HORIZONS",
                    "15,60,180,360,1440",
                )
            ),

            neutral_band_pct=_env_float(
                "NEUTRAL_BAND_PCT",
                0.3,
            ),

            rss_feeds=_env_list(
                "RSS_FEEDS",
                "https://www.coindesk.com/arc/outboundfeeds/rss/,"
                "https://cointelegraph.com/rss,"
                "https://decrypt.co/feed,"
                "https://www.theblock.co/rss.xml",
            ),

            poll_interval=_env_int(
                "POLL_INTERVAL_SECONDS",
                120,
            ),

            pipeline_concurrency=_env_int(
                "PIPELINE_CONCURRENCY",
                2,
            ),

            tg_api_id=_env("TG_API_ID"),
            tg_api_hash=_env("TG_API_HASH"),
            tg_source_channels=_env_list(
                "TG_SOURCE_CHANNELS"
            ),

            db_url=_env(
                "DB_URL",
                "sqlite:///data/crypto_intel.db",
            ),

            log_level=_env(
                "LOG_LEVEL",
                "INFO",
            ),
        )

    def validate(self) -> None:
        problems = []

        if not self.telegram_bot_token:
            problems.append(
                "TELEGRAM_BOT_TOKEN missing"
            )

        if not self.gemini_keys:
            problems.append(
                "No GEMINI keys (needed for embeddings)"
            )

        needed = {
            model.provider
            for model in (
                self.stage_models
                + self.stage5_models
                + [self.stage0_fact_model]
            )
        }

        if "groq" in needed and not self.groq_keys:
            problems.append(
                "STAGE_MODELS use groq but no GROQ keys"
            )

        final_providers = {
            model.provider
            for model in self.final_models
        }

        if (
            "nvidia" in final_providers
            and not self.nvidia_keys
        ):
            problems.append(
                "WARNING: no NVIDIA keys -> "
                "NVIDIA final models will failover"
            )

        if (
            "groq" in final_providers
            and not self.groq_keys
        ):
            problems.append(
                "WARNING: no GROQ keys -> "
                "GPT-OSS final fallback unavailable"
            )

        if (
            "gemini" in final_providers
            and not self.gemini_keys
        ):
            problems.append(
                "WARNING: no GEMINI keys -> "
                "Gemma final fallback unavailable"
            )

        for problem in problems:
            print("[config]", problem)

        if any(
            not problem.startswith("WARNING")
            for problem in problems
        ):
            raise SystemExit(
                "Fix .env and restart."
            )
