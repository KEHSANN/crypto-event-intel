"""Conservative screening; unknown subjects still proceed to batch triage."""
import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from ..utils.text import normalize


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
SPONSOR_LABEL = re.compile(r'^\s*(?:(?:\*\*|__)\s*)?(?:sponsored(?:\s+(?:content|article|post))?|advertorial|paid partnership|رپورتاژ(?: آگهی)?)(?:\s*(?:\*\*|__))?\s*(?:$|[:|])', re.I)
TRACKING = {'fbclid', 'gclid', 'dclid', 'mc_cid', 'mc_eid', 'ref_src', 'igshid'}


def utc_naive(value):
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def canonical_url(url):
    """Keep semantic query bytes, blank values, path case and trailing slash.

    Removes known tracking keys only. This validates syntax/literal addresses,
    not DNS: it is NOT a complete SSRF defense for future page-scraping code.
    """
    if not isinstance(url, str):
        raise ValueError('URL must be text')
    url = url.strip()
    if re.search(r'[\x00-\x20\x7f\\]', url):
        raise ValueError('invalid URL characters')
    parts = urlsplit(url)
    if parts.scheme.lower() not in {'http', 'https'} or not parts.hostname:
        raise ValueError('invalid URL')
    if parts.username is not None or parts.password is not None:
        raise ValueError('URL credentials forbidden')
    port = parts.port
    host = parts.hostname.rstrip('.').encode('idna').decode('ascii').lower()
    if not host or host == 'localhost' or host.endswith(('.localhost', '.local', '.internal')):
        raise ValueError('non-public host')
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if '.' not in host or not re.fullmatch(r'[a-z0-9.-]+', host):
            raise ValueError('invalid hostname')
        if any(not label or label.startswith('-') or label.endswith('-') for label in host.split('.')):
            raise ValueError('invalid hostname')
    else:
        if not address.is_global:
            raise ValueError('non-public address')
    netloc = f'[{host}]' if ':' in host else host
    if port is not None:
        netloc += f':{port}'
    kept = []
    for piece in parts.query.split('&'):
        parsed = parse_qsl(piece, keep_blank_values=True)
        key = parsed[0][0].lower() if parsed else ''
        if not key.startswith('utm_') and key not in TRACKING:
            kept.append(piece)
    return urlunsplit((parts.scheme.lower(), netloc, parts.path, '&'.join(kept), ''))


def domain_blocked(host, blocked):
    host = host.lower().rstrip('.')
    for value in blocked:
        value = str(value).strip().lower().lstrip('.').rstrip('.')
        if not value:
            continue
        try:
            value = value.encode('idna').decode('ascii')
        except UnicodeError:
            continue
        if host == value or host.endswith('.'+value):
            return True
    return False


class Prefilter:
    def __init__(self, settings):
        self.s = settings

    def check(self, raw, now=None):
        now = utc_naive(now) or datetime.now(timezone.utc).replace(tzinfo=None)
        raw.title = re.sub(r'\s+', ' ', raw.title if isinstance(raw.title, str) else '').strip()[:500]
        raw.content = (raw.content if isinstance(raw.content, str) else '').strip()[:12000]
        raw.published_at = utc_naive(raw.published_at)
        if len(normalize(raw.title)) < 8:
            return FilterDecision(False, 'short_title')
        if raw.published_at:
            age = (now-raw.published_at).total_seconds()
            if age > self.s.max_news_age_hours*3600:
                return FilterDecision(False, 'stale')
            if age < -self.s.future_tolerance_minutes*60:
                return FilterDecision(False, 'future_timestamp')
        elif self.s.require_published_at:
            return FilterDecision(False, 'missing_timestamp')
        if raw.url:
            try:
                raw.url = canonical_url(raw.url)
                u = urlsplit(raw.url)
                if domain_blocked(u.hostname, self.s.blocked_domains):
                    return FilterDecision(False, 'blocked_domain')
                path = u.path.lower().rstrip('/')
                params = dict(parse_qsl(u.query, keep_blank_values=True))
                article_query = any(params.get(k) for k in ('p', 'page_id', 'article', 'story', 'id'))
                if (not path and not article_query) or re.match(
                    r'^/(tags?|categor(?:y|ies)|topics?|search|authors?)(/|$)', path
                ) or (not path and any(k in params for k in ('s', 'q', 'search'))):
                    return FilterDecision(False, 'listing_url')
            except (ValueError, UnicodeError):
                return FilterDecision(False, 'invalid_url')
        else:
            raw.url = ''
        text = raw.title+'\n'+raw.content[:2000]
        important = bool(MACRO.search(text) or CRITICAL.search(raw.title))
        if SPONSOR_LABEL.search(raw.title) or any(
            SPONSOR_LABEL.search(line) for line in raw.content[:300].splitlines()[:3]
        ):
            return FilterDecision(False, 'promotion')
        if PROMO.search(raw.title) and not (CRITICAL.search(raw.title) or MACRO.search(raw.title)):
            return FilterDecision(False, 'promotion')
        if EVERGREEN.search(raw.title) and not important:
            return FilterDecision(False, 'evergreen_or_prediction')
        if UNRELATED.search(text) and not (CRYPTO.search(text) or important):
            return FilterDecision(False, 'unrelated')
        reason = 'candidate' if CRYPTO.search(text) or important else 'uncertain'
        return FilterDecision(True, reason if raw.published_at else reason+'_timestamp_unknown')
