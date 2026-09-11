"""Article-independent incident matching. Heuristics, not probabilities.

Identity is decided on structured incident facts first, embeddings second.
No historical event merge. Ambiguous candidates are escalated by Stage0.

identity-v2 (news-side fixes):
  * actors() no longer depends on a hardcoded protocol list; specific tokens are
    taken from structured fields and, one-way, from the counterpart's narrative.
  * unit-independent incident anchors: role amounts in USD *or* native units,
    plus recovered/unrecovered SHARE of the stolen amount (a $270M/$320M story
    and a 3,400/4,000 BTC story describe the same incident).
  * a strong structured match may reach further back than the semantic window
    (multi-day incidents), while a merely similar repeat still may not.
  * per-article novelty is derived from the state diff, not from the model.
"""
import copy
import math
import re
from datetime import datetime, timezone
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

USD_ROLE_FIELDS = {'borrowed_usd', 'stolen_usd', 'recovered_usd', 'unrecovered_usd'}
NATIVE_ROLE_FIELDS = {'stolen_native', 'recovered_native', 'unrecovered_native'}
COUNT_ROLE_FIELDS = {'rollback_blocks', 'rollback_minutes'}
ROLE_FIELDS = USD_ROLE_FIELDS | NATIVE_ROLE_FIELDS | COUNT_ROLE_FIELDS
IDENTITY_FIELDS = {'incident_id', 'incident_date', 'affected_protocol', 'native_asset'}
BASE_STATE_FIELDS = {'date', 'decision', 'amount_usd', 'price', 'percentage',
                     'count', 'location', 'time_reference'}
ALIASES = {'cro': 'cronos', 'microstrategy': 'strategy', 'btc': 'bitcoin',
           'xbt': 'bitcoin', 'eth': 'ethereum'}
SECURITY_TYPES = {'SECURITY_INCIDENT', 'EXCHANGE_HACK'}
# Amounts are reported rounded and re-converted by different publishers.
AMOUNT_TOLERANCE = 0.08
COUNT_TOLERANCE = 0.01
SHARE_TOLERANCE = 0.06
# Words that never identify a specific incident actor.
GENERIC_ACTORS = {
    'hacker', 'hackers', 'attacker', 'attackers', 'exploiter', 'exploiters', 'thief',
    'thieves', 'unknown', 'unidentified', 'crypto', 'cryptocurrency', 'blockchain',
    'protocol', 'protocols', 'network', 'networks', 'exchange', 'exchanges', 'defi',
    'platform', 'bridge', 'chain', 'sidechain', 'layer', 'token', 'tokens', 'coin',
    'coins', 'stablecoin', 'wallet', 'wallets', 'users', 'user', 'customers', 'team',
    'teams', 'company', 'companies', 'project', 'projects', 'foundation', 'labs',
    'inc', 'ltd', 'llc', 'group', 'holdings', 'dao', 'fund', 'funds', 'finance',
    'capital', 'markets', 'market', 'heist', 'hack', 'attack', 'exploit', 'theft',
    'breach', 'incident', 'rollback', 'million', 'billion', 'usd', 'dollar',
    'dollars', 'the', 'and', 'for', 'from', 'with', 'into', 'over', 'some', 'other',
}
# Majors must never bridge two unrelated incidents through narrative mentions.
NON_BRIDGING_ACTORS = {'bitcoin', 'ethereum'}
# A state change on these keys is real new information about the incident.
MATERIAL_STATE_FIELDS = ROLE_FIELDS | IDENTITY_FIELDS | {
    'status', 'event_type', 'new_claims', 'decision', 'amount_usd', 'date'}


def norm(value):
    # Underscores separate action words. Do not use this lossy tokenizer for
    # article hashing, which must preserve monetary +/- punctuation.
    words = re.findall(r'[^\W_]+', str(value or '').lower(), re.UNICODE)
    return ' '.join(ALIASES.get(w, w) for w in words)


def tokens(value):
    return [w for w in norm(value).split() if w]


def utc(value):
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace('Z', '+00:00'))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def clean_url(url):
    p = urlsplit(str(url or '').strip())
    query = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
             if not k.lower().startswith(('utm_', 'fbclid', 'gclid', 'mc_cid', 'mc_eid'))]
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip('/'),
                       urlencode(sorted(query)), ''))


def article_identity(source, url, title, content):
    """Same publisher+URL+content is a retry; revisions remain new evidence.

    Identical text at different publishers is retained, NOT called independent
    confirmation. RawNews has no GUID, so no GUID-based guarantee is claimed.
    """
    import unicodedata
    def text(x):
        return ' '.join(unicodedata.normalize('NFKC', x or '').casefold().split())
    url = clean_url(url)
    publisher = (urlsplit(url).hostname or text(source)).removeprefix('www.')
    return sha256('\n'.join((publisher, url, text(title), text(content))).encode()).hexdigest()


def text_of(f):
    return ' '.join(str(f.get(k) or '') for k in ('entity', 'action', 'target', 'summary')) + ' ' + ' '.join(f.get('key_claims') or [])


def rollback_incident(text):
    t = str(text).lower().replace('_', ' ')
    if re.search(r'\b(?:prevent|prevents|preventing|hypothetical|simulated|simulation)\b', t):
        return False
    if re.search(r'\b(?:no|not|never)\s+(?:an?\s+)?(?:exploit|hack|attack|rollback)', t):
        return False
    reversal = re.search(r'\broll(?:ed)?[ -]?back\b|\brollback\b|\berased\b.{0,40}\btransactions\b', t)
    occurred = re.search(r'\b(?:exploited|hacked|stolen|drained)\b|'
        r'\b(?:after|following|reverse|reversing)\b.{0,100}\b(?:exploit|hack|attack)\b|'
        r'\brecover(?:ed|ing)?\b.{0,65}\b(?:funds|crypto|million|billion)\b', t)
    return bool(reversal and occurred)


def canonical_facts(facts):
    f = copy.deepcopy(facts)
    f.setdefault('state', {})
    if rollback_incident(text_of(f)):
        f['event_type'] = 'SECURITY_INCIDENT'
    return f


def event_facts(e):
    return {'event_type': e.event_type, 'entity': e.entity, 'action': e.action,
            'target': e.target, 'assets': e.assets or [], 'summary': e.title,
            'state': e.state or {}, 'key_claims': e.key_claims or []}


def family(f):
    if f.get('event_type') in SECURITY_TYPES or rollback_incident(text_of(f)):
        return 'security_incident'
    action, text = norm(f.get('action')), norm(text_of(f))
    if (action == 'purchase pause' or
        re.search(r'\b(?:pause|paused|halt|halted|stopped)\b.{0,65}\b(?:buy|buys|buying|purchases)\b', text) or
        re.search(r'\b(?:no|did not)\b.{0,30}\b(?:buy|buys|purchases)\b', text)):
        return 'purchase_pause'
    return action


def specific(word):
    """A token that can identify an incident actor on its own."""
    return len(word) >= 3 and word not in GENERIC_ACTORS and not word.isdigit()


def actors(f):
    """Structured actors only. NEVER an incidental BTC/ETH mention in narrative.

    Returns whole normalized names AND their specific tokens, so 'Blockstream
    Liquid' and 'Liquid' share the token 'liquid' with no hardcoded name list.
    """
    state = f.get('state') or {}
    out = set()
    for value in (f.get('entity'), f.get('target'), state.get('affected_protocol')):
        whole = norm(value)
        if not whole:
            continue
        out.add(whole)
        out.update(w for w in whole.split() if specific(w))
    return out - {''}


def narrative_actors(f):
    """Tokens a counterpart may be recognized by inside this article's prose."""
    return {w for w in tokens(text_of(f)) if specific(w) and w not in NON_BRIDGING_ACTORS}


def shared_actors(a, b):
    """Symmetric structured overlap, plus one-way narrative recognition."""
    direct = actors(a) & actors(b)
    soft = ({w for w in actors(a) if w not in NON_BRIDGING_ACTORS} & narrative_actors(b)) | \
           ({w for w in actors(b) if w not in NON_BRIDGING_ACTORS} & narrative_actors(a))
    return direct | {w for w in soft if ' ' not in w}


def compatible(facts, old):
    a, b = canonical_facts(facts), canonical_facts(old)
    sa, sb = a['state'], b['state']
    for k in ('incident_id', 'incident_date', 'affected_protocol', 'date', 'native_asset'):
        x, y = norm(sa.get(k)), norm(sb.get(k))
        if x and y and x != y:
            return False
    if not shared_actors(a, b) or not family(a) or family(a) != family(b):
        return False
    if family(a) == 'security_incident':
        return True
    return (a['event_type'] == b['event_type'] and
            norm(a.get('entity')) == norm(b.get('entity')) and
            norm(a.get('target')) == norm(b.get('target')))


def near_number(a, b, tolerance=0.01):
    return (type(a) in (int, float) and type(b) in (int, float) and
            math.isfinite(a) and math.isfinite(b) and
            abs(a-b) <= tolerance * max(abs(a), abs(b), 1))


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def incident_shares(state):
    """recovered/unrecovered as a share of the stolen amount, unit independent."""
    out = {}
    for role in ('recovered', 'unrecovered'):
        for unit in ('usd', 'native'):
            part, whole = state.get(role+'_'+unit), state.get('stolen_'+unit)
            if positive(part) and positive(whole) and part <= whole*1.05:
                out.setdefault(role+'_share', part/whole)
    return out


def matching_roles(a, b):
    """Same role, same quantity. Zero recovery is not an anchor."""
    same_native = bool(a.get('native_asset')) and norm(a.get('native_asset')) == norm(b.get('native_asset'))
    for key in ROLE_FIELDS:
        if key in NATIVE_ROLE_FIELDS and not same_native:
            continue
        tolerance = COUNT_TOLERANCE if key in COUNT_ROLE_FIELDS else AMOUNT_TOLERANCE
        if positive(a.get(key)) and positive(b.get(key)) and near_number(a[key], b[key], tolerance):
            return True
    return False


def matching_shares(a, b):
    x, y = incident_shares(a), incident_shares(b)
    return any(abs(x[k]-y[k]) <= SHARE_TOLERANCE for k in x.keys() & y.keys())


def strong_identity(f, old):
    if not compatible(f, old):
        return False
    a, b = f.get('state') or {}, old.get('state') or {}
    if a.get('incident_id') and norm(a['incident_id']) == norm(b.get('incident_id')):
        return True
    if family(f) != 'security_incident':
        return False
    shared_protocol = bool(a.get('affected_protocol') and
                           norm(a['affected_protocol']) == norm(b.get('affected_protocol')))
    shared_date = bool(a.get('incident_date') and
                       norm(a['incident_date']) == norm(b.get('incident_date')))
    named = {w for w in shared_actors(canonical_facts(f), canonical_facts(old))
             if w not in NON_BRIDGING_ACTORS}
    # A quantity anchor in ANY unit, or the same recovery share across units.
    quantity = matching_roles(a, b) or matching_shares(a, b)
    if shared_protocol and shared_date:
        return True
    # One specific shared actor plus a quantity anchor is enough; the actor
    # must not be a major asset name, so BTC/ETH cannot bridge two incidents.
    return bool((shared_protocol or named) and quantity)


def cosine(a, b):
    if not a or not b or len(a) != len(b):
        return 0.0
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in list(a)+list(b)):
        return 0.0
    denominator = math.sqrt(sum(v*v for v in a) * sum(v*v for v in b))
    return sum(x*y for x, y in zip(a, b))/denominator if denominator else 0.0


def in_window(stamp, first, last, window_hours, strong, strong_window_hours=None):
    """Semantic matches stay inside the first-article window.

    A structurally identified incident may span longer (recovered funds, arrests,
    indictments), but only while the incident keeps receiving coverage: the new
    article must land within one normal window of the latest known article.
    """
    if not stamp or not first:
        return False
    span = abs((stamp-first).total_seconds())/3600.0
    if span <= window_hours:
        return True
    if not strong or not strong_window_hours or span > strong_window_hours:
        return False
    last = last or first
    return abs((stamp-last).total_seconds())/3600.0 <= window_hours


def select_match(facts, candidates, vector, model_key, published_at, window_hours,
                 threshold, strong_window_hours=None):
    stamp = utc(published_at)
    matches = []
    for e in candidates:
        first = utc(getattr(e, '_first_published_at', None) or
                    (e.state or {}).get('_identity_first_published_at') or e.created_at)
        last = utc(getattr(e, '_last_published_at', None) or getattr(e, 'updated_at', None))
        old = event_facts(e)
        if not compatible(facts, old):
            continue
        strong = strong_identity(facts, old)
        if not in_window(stamp, first, last, window_hours, strong, strong_window_hours):
            continue
        same_model = model_key and model_key == getattr(e, '_embedding_model_key', None)
        sim = cosine(vector, e.embedding) if same_model else 0.0
        if strong or sim >= threshold:
            matches.append((e, sim, strong))
    matches.sort(key=lambda x: (x[2], x[1]), reverse=True)
    if not matches:
        return None, 0.0, 'no candidate passed identity gates'
    if len(matches) > 1:
        top, second = matches[0], matches[1]
        # Structured identity outranks a merely similar neighbour; two equally
        # structured candidates are a real collision and go to human review.
        if (top[2] and second[2]) or (not top[2] and top[1]-second[1] < 0.05):
            return None, 0.0, 'ambiguous candidates; left separate for review'
    return matches[0][0], matches[0][1], 'structured identity' if matches[0][2] else 'identity plus semantic similarity'


def material_changes(changes):
    """The subset of a state diff that carries new incident information."""
    return {k: v for k, v in (changes or {}).items()
            if k in MATERIAL_STATE_FIELDS or k.endswith(('_usd', '_native'))}


def article_novelty(decision, changes):
    """Novelty of THIS article against the event it was assigned to.

    Model independent: identity first, then what actually changed.
    """
    if decision == 'NEW':
        return 'NEW'
    return 'INCREMENTAL' if material_changes(changes) else 'DUPLICATE'


def protected_status(old, new):
    ranks = {'RUMORED': 0, 'REPORTED': 1, 'PENDING': 1, 'CONFIRMED': 2, 'COMPLETED': 3}
    if old in {'DENIED', 'COMPLETED', 'CONFIRMED'} and new in {'REPORTED', 'RUMORED'}:
        return old
    if old in ranks and new in ranks and ranks[new] < ranks[old]:
        return old
    return new or old
