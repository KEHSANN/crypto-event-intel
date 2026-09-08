import os
from dataclasses import dataclass, field
from typing import List
from dotenv import load_dotenv
load_dotenv()

def _env(name, default=''):
    return os.getenv(name, '').strip() or default

def _env_int(name, default):
    return int(_env(name, str(default)))

def _env_float(name, default):
    return float(_env(name, str(default)))

def _env_bool(name, default=False):
    value = _env(name, str(default)).lower()
    if value not in {'true','false','1','0','yes','no'}:
        raise ValueError(f'{name}: expected true/false')
    return value in {'true','1','yes'}

def _env_list(name, default=''):
    return [v.strip() for v in _env(name, default).split(',') if v.strip()]

def load_keys(prefix):
    keys = [_env(f'{prefix}_API_KEY_{i}') for i in range(1,101)]
    keys += [_env(f'{prefix}_API_KEY')] + _env_list(f'{prefix}_API_KEYS')
    return list(dict.fromkeys(k for k in keys if k))

@dataclass(frozen=True)
class ModelSpec:
    provider: str
    model_id: str
    @property
    def name(self):
        return f'{self.provider}:{self.model_id}'

def parse_models(value):
    out = []
    for item in value.split(','):
        if not item.strip():
            continue
        if ':' not in item:
            raise ValueError('Expected provider:model_id')
        provider, model = item.strip().split(':',1)
        if provider not in {'groq','gemini','nvidia'} or not model.strip():
            raise ValueError('Invalid provider/model: ' + item)
        spec = ModelSpec(provider,model.strip())
        if spec not in out:
            out.append(spec)
    return out

@dataclass
class Settings:
    telegram_bot_token: str = ''
    telegram_alert_chat_id: str = ''
    gemini_keys: List[str] = field(default_factory=list)
    groq_keys: List[str] = field(default_factory=list)
    nvidia_keys: List[str] = field(default_factory=list)
    embed_model: str = 'gemini-embedding-2'
    embed_dim: int = 1536
    stage0_fact_model: ModelSpec = ModelSpec('gemini','gemini-3.5-flash-lite')
    stage_models: List[ModelSpec] = field(default_factory=list)
    stage5_models: List[ModelSpec] = field(default_factory=list)
    final_models: List[ModelSpec] = field(default_factory=list)
    similarity_threshold: float = 0.85
    identity_sim_threshold: float = 0.92
    search_window_days: int = 7
    stage1_remove_votes: int = 2
    stage2_min_yes: int = 3
    heavy_min_importance: float = 7.0
    alert_min_magnitude: str = 'MEDIUM'
    critical_event_types: List[str] = field(default_factory=lambda: ['REGULATION','LEGAL_ACTION','EXCHANGE_HACK','ETF_APPROVAL','LIQUIDATION','STABLECOIN'])
    observe_horizons: List[int] = field(default_factory=lambda: [15,60,180,360,1440])
    neutral_band_pct: float = 0.3
    rss_feeds: List[str] = field(default_factory=list)
    poll_interval: int = 600
    pipeline_concurrency: int = 1
    tg_api_id: str = ''
    tg_api_hash: str = ''
    tg_source_channels: List[str] = field(default_factory=list)
    db_url: str = 'sqlite:///data/crypto_intel.db'
    log_level: str = 'INFO'
    triage_models: List[ModelSpec] = field(default_factory=list)
    triage_batch_size: int = 20
    triage_content_chars: int = 1400
    batch_max_input_bytes: int = 48000
    batch_max_output_tokens: int = 12000
    triage_model_attempts: int = 2
    embedding_batch_size: int = 50
    max_ai_requests_per_cycle: int = 40
    max_keys_per_request: int = 3
    transient_retries: int = 1
    provider_timeout_seconds: int = 75
    max_jobs_per_cycle: int = 200
    max_job_attempts: int = 5
    retry_delay_seconds: int = 600
    cycle_processing_seconds: int = 450
    source_timeout_seconds: int = 90
    max_news_age_hours: float = 6.0
    future_tolerance_minutes: int = 15
    require_published_at: bool = False
    blocked_domains: List[str] = field(default_factory=list)
    event_identity_window_hours: int = 24
    max_event_candidates: int = 5000
    parallel_enabled: bool = False
    parallel_api_key: str = ''

    @classmethod
    def load(cls):
        s = cls()
        for p in ['gemini','groq','nvidia']:
            setattr(s, p+'_keys', load_keys(p.upper()))
        for attr, env in {
            'telegram_bot_token':'TELEGRAM_BOT_TOKEN','telegram_alert_chat_id':'TELEGRAM_ALERT_CHAT_ID',
            'embed_model':'GEMINI_EMBED_MODEL','tg_api_id':'TG_API_ID','tg_api_hash':'TG_API_HASH',
            'db_url':'DB_URL','log_level':'LOG_LEVEL','parallel_api_key':'PARALLEL_API_KEY'
        }.items():
            setattr(s,attr,_env(env,getattr(s,attr)))
        ints = {
            'embed_dim':'EMBED_DIMENSIONS','search_window_days':'SEARCH_WINDOW_DAYS',
            'poll_interval':'POLL_INTERVAL_SECONDS','triage_batch_size':'TRIAGE_BATCH_SIZE',
            'triage_content_chars':'TRIAGE_CONTENT_CHARS','batch_max_input_bytes':'BATCH_MAX_INPUT_BYTES',
            'batch_max_output_tokens':'BATCH_MAX_OUTPUT_TOKENS','triage_model_attempts':'TRIAGE_MODEL_ATTEMPTS',
            'embedding_batch_size':'EMBEDDING_BATCH_SIZE','max_ai_requests_per_cycle':'MAX_AI_REQUESTS_PER_CYCLE',
            'max_keys_per_request':'MAX_KEYS_PER_REQUEST','transient_retries':'TRANSIENT_RETRIES',
            'provider_timeout_seconds':'PROVIDER_TIMEOUT_SECONDS','max_jobs_per_cycle':'MAX_JOBS_PER_CYCLE',
            'max_job_attempts':'MAX_JOB_ATTEMPTS','retry_delay_seconds':'RETRY_DELAY_SECONDS',
            'cycle_processing_seconds':'CYCLE_PROCESSING_SECONDS','source_timeout_seconds':'SOURCE_TIMEOUT_SECONDS',
            'future_tolerance_minutes':'FUTURE_TOLERANCE_MINUTES',
            'event_identity_window_hours':'EVENT_IDENTITY_WINDOW_HOURS','max_event_candidates':'MAX_EVENT_CANDIDATES'
        }
        for attr, env in ints.items():
            setattr(s,attr,_env_int(env,getattr(s,attr)))
        for attr, env in {'similarity_threshold':'SIMILARITY_THRESHOLD','identity_sim_threshold':'IDENTITY_SIM_THRESHOLD',
            'heavy_min_importance':'HEAVY_MIN_IMPORTANCE','neutral_band_pct':'NEUTRAL_BAND_PCT',
            'max_news_age_hours':'MAX_NEWS_AGE_HOURS'}.items():
            setattr(s,attr,_env_float(env,getattr(s,attr)))
        s.stage0_fact_model = parse_models(_env('STAGE0_FACT_MODEL',s.stage0_fact_model.name))[0]
        s.stage_models = parse_models(_env('STAGE_MODELS','groq:openai/gpt-oss-120b,gemini:gemini-3.5-flash-lite'))
        s.stage5_models = parse_models(_env('STAGE5_MODELS',','.join(m.name for m in s.stage_models)))
        s.triage_models = parse_models(_env('TRIAGE_MODELS',','.join(m.name for m in [s.stage0_fact_model]+s.stage_models)))
        # Model IDs retained from supplied snapshot; verify access in your provider account.
        s.final_models = parse_models(_env('FINAL_MODELS','nvidia:moonshotai/kimi-k3,nvidia:deepseek-ai/deepseek-v4-pro-0813,nvidia:nvidia/nemotron-3-ultra-550b-a55b,groq:openai/gpt-oss-120b,gemini:gemma-4-31b-it'))
        s.rss_feeds = _env_list('RSS_FEEDS','https://www.coindesk.com/arc/outboundfeeds/rss/,https://cointelegraph.com/rss,https://decrypt.co/feed,https://www.theblock.co/rss.xml')
        s.tg_source_channels = _env_list('TG_SOURCE_CHANNELS')
        s.critical_event_types = [x.upper() for x in _env_list('CRITICAL_EVENT_TYPES',','.join(s.critical_event_types))]
        s.observe_horizons = sorted(set(int(x) for x in _env_list('OBSERVE_HORIZONS','15,60,180,360,1440')))
        s.alert_min_magnitude = _env('ALERT_MIN_MAGNITUDE','MEDIUM').upper()
        s.blocked_domains = [d.lower() for d in _env_list('BLOCKED_DOMAINS')]
        s.require_published_at = _env_bool('REQUIRE_PUBLISHED_AT')
        s.parallel_enabled = _env_bool('PARALLEL_ENABLED',bool(s.parallel_api_key))
        return s

    def validate(self):
        import math
        problems = []
        if not self.telegram_bot_token:
            problems.append('TELEGRAM_BOT_TOKEN missing')
        if not self.gemini_keys:
            problems.append('GEMINI keys required for batch embeddings')
        available = {p for p in ['gemini','groq','nvidia'] if getattr(self,p+'_keys')}
        for name in ['triage_models','final_models']:
            if not any(m.provider in available for m in getattr(self,name)):
                problems.append(name+' has no configured provider')
        if self.parallel_enabled and not self.parallel_api_key:
            problems.append('PARALLEL_ENABLED requires PARALLEL_API_KEY')
        positive = ['poll_interval','triage_batch_size','triage_content_chars','batch_max_output_tokens',
            'triage_model_attempts','embedding_batch_size','max_ai_requests_per_cycle','max_keys_per_request',
            'max_jobs_per_cycle','max_job_attempts','retry_delay_seconds','cycle_processing_seconds',
            'source_timeout_seconds','provider_timeout_seconds','event_identity_window_hours','max_event_candidates',
            'search_window_days','embed_dim']
        for name in positive:
            if getattr(self,name) <= 0:
                problems.append(name+' must be positive')
        if not 1 <= self.triage_batch_size <= 50 or not 1 <= self.embedding_batch_size <= 100:
            problems.append('triage batch limit is 50; embedding batch limit is 100')
        if self.batch_max_input_bytes < 8000:
            problems.append('BATCH_MAX_INPUT_BYTES must be >=8000')
        if not 0 <= self.transient_retries <= 3:
            problems.append('TRANSIENT_RETRIES must be 0..3')
        for name in ['similarity_threshold','identity_sim_threshold','heavy_min_importance','neutral_band_pct','max_news_age_hours']:
            if not math.isfinite(getattr(self,name)):
                problems.append(name+' must be finite')
        if not 1 <= self.heavy_min_importance <= 10:
            problems.append('HEAVY_MIN_IMPORTANCE must be 1..10')
        if not 0 <= self.similarity_threshold <= self.identity_sim_threshold <= 1:
            problems.append('invalid similarity thresholds')
        if self.max_news_age_hours <= 0 or self.neutral_band_pct < 0 or self.future_tolerance_minutes < 0:
            problems.append('invalid age/band/timestamp tolerance')
        if not self.observe_horizons or min(self.observe_horizons) <= 0:
            problems.append('OBSERVE_HORIZONS must be positive')
        if self.alert_min_magnitude not in {'LOW','MEDIUM','HIGH','EXTREME'}:
            problems.append('invalid ALERT_MIN_MAGNITUDE')
        if problems:
            raise SystemExit('Configuration errors: '+ '; '.join(problems))
