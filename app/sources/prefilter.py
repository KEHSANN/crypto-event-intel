"""Free, conservative screening: unknown subjects proceed to batch triage."""
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import urlsplit
from ..utils.text import clean_url, normalize

@dataclass(frozen=True)
class FilterDecision:
    keep: bool
    reason: str

CRYPTO = re.compile(r'\b(crypto\w*|bitcoin|ethereum|blockchain|btc|eth|defi|stablecoin\w*|binance|coinbase|solana|ripple|tether|token\w*|on.chain|web3)\b|کریپتو|بیت.?کوین|اتریوم|رمزارز|رمز ارز|بلاک.?چین', re.I)
MACRO = re.compile(r'\b(federal reserve|fomc|inflation|interest rates?|central bank|treasury yields?|sanctions?|banking crisis|bank failure|oil shock|war|invasion|ceasefire|tariffs?|geopolitical)\b|تورم|نرخ بهره|فدرال رزرو|تحریم|جنگ|تعرفه', re.I)
CRITICAL = re.compile(r'\b(hack\w*|exploit\w*|depeg\w*|insolven\w*|bankrupt\w*|approv\w*|reject\w*|lawsuit|indict\w*|halt\w*|liquidation\w*)\b|هک|ورشکست|توقف برداشت|تصویب', re.I)
PROMO = re.compile(r'\b(sponsored|advertorial|paid partnership|promo code|buy now|100x gem|guaranteed returns?|best presales?)\b|رپورتاژ|سود تضمینی|کد تخفیف', re.I)
EVERGREEN = re.compile(r'^(what is|how to buy|beginner.s guide|top \d+ coins|best crypto wallets|weekly recap|monthly recap)\b|\bprice prediction\b|آموزش خرید|پیش.?بینی قیمت', re.I)
UNRELATED = re.compile(r'\b(celebrity|movie review|football scores?|beauty tips|cooking recipe|wedding dress|horoscope)\b', re.I)

def utc_naive(value):
    if value is not None and value.tzinfo is not None:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value

class Prefilter:
    def __init__(self, settings):
        self.s = settings

    def check(self, raw, now=None):
        now = utc_naive(now) or datetime.now(timezone.utc).replace(tzinfo=None)
        raw.url = clean_url(raw.url)
        raw.title = re.sub(r'\s+', ' ', raw.title or '').strip()[:500]
        raw.content = (raw.content or '').strip()[:12000]
        raw.published_at = utc_naive(raw.published_at)
        if len(normalize(raw.title)) < 8:
            return FilterDecision(False, 'short_title')
        if raw.published_at:
            age = (now - raw.published_at).total_seconds()
            if age > self.s.max_news_age_hours * 3600:
                return FilterDecision(False, 'stale')
            if age < -self.s.future_tolerance_minutes * 60:
                return FilterDecision(False, 'future_timestamp')
        elif self.s.require_published_at:
            return FilterDecision(False, 'missing_timestamp')
        if raw.url:
            try:
                u = urlsplit(raw.url)
                if u.scheme not in {'http', 'https'} or not u.hostname or u.username:
                    return FilterDecision(False, 'invalid_url')
                path = u.path.lower().rstrip('/')
                if not path or re.match(r'^/(tags?|categor(?:y|ies)|topics?|search|authors?)(/|$)', path):
                    return FilterDecision(False, 'listing_url')
                if u.hostname.lower() in self.s.blocked_domains:
                    return FilterDecision(False, 'blocked_domain')
            except ValueError:
                return FilterDecision(False, 'invalid_url')
        text = raw.title + '\n' + raw.content[:2000]
        important = bool(MACRO.search(text) or CRITICAL.search(raw.title))
        if PROMO.search(raw.title):
            return FilterDecision(False, 'promotion')
        if EVERGREEN.search(raw.title) and not important:
            return FilterDecision(False, 'evergreen_or_prediction')
        if UNRELATED.search(text) and not (CRYPTO.search(text) or important):
            return FilterDecision(False, 'unrelated')
        return FilterDecision(True, 'candidate' if CRYPTO.search(text) or important else 'uncertain')
