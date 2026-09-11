"""Rules for the "Request PRO" flow. Pure: no Telegram, no DB, no settings.

The flow is deliberately SHORT: one payment screen, then one proof message.

    💎 Request PRO -> price + wallet + network + duration in ONE message
    ✅ I Have Paid -> the user enters the "payment proof pending" state
    any message    -> screenshot, file, transaction hash, URL or plain text is
                      accepted as proof, the request is completed and sent to
                      the administrator for manual verification
    ADMIN          -> APPROVED (PRO activated) or REJECTED

Two rules this module exists to enforce:

* Tolerance. The bot is a courier, not a validator. A submission is never
  discarded because a field "looks wrong" or is missing; the admin decides.
* Fidelity. A transaction reference is stored and displayed in FULL. It is not a
  fixed-width string (a hash is 64+ characters, a URL is longer), so nothing here
  truncates it - not to 12 characters, not to any other number.

Price, wallet, network and duration are read from admin-configurable persistence;
this module only sequences and normalises. Nothing here grants access: activation
is done by the existing set_plan/extend_pro persistence after an admin approves.
"""
from __future__ import annotations

import re

# Request lifecycle.
STATUS_PENDING = 'PENDING'       # created, waiting for the user's payment proof
STATUS_SUBMITTED = 'SUBMITTED'   # proof received, waiting for an admin
STATUS_APPROVED = 'APPROVED'
STATUS_REJECTED = 'REJECTED'
STATUS_CANCELLED = 'CANCELLED'
STATUSES = (STATUS_PENDING, STATUS_SUBMITTED, STATUS_APPROVED, STATUS_REJECTED,
            STATUS_CANCELLED)
OPEN_STATUSES = (STATUS_PENDING, STATUS_SUBMITTED)
DECIDABLE_STATUSES = (STATUS_PENDING, STATUS_SUBMITTED)

# Steps. PRICE/WALLET are now one screen; PROOF is the only input step.
STEP_PAYMENT = 'PAYMENT'
STEP_PROOF = 'PROOF'
STEP_REVIEW = 'REVIEW'
STEP_DONE = 'DONE'
# Legacy aliases: the payment screen replaced these two separate steps.
STEP_PRICE = STEP_PAYMENT
STEP_WALLET = STEP_PAYMENT

STATUS_LABELS = {
    STATUS_PENDING: '🕒 Awaiting payment proof',
    STATUS_SUBMITTED: '📨 Waiting for admin review',
    STATUS_APPROVED: '✅ Approved',
    STATUS_REJECTED: '❌ Rejected',
    STATUS_CANCELLED: '↩️ Cancelled',
}

# Settings keys held in admin-configurable persistence (never hardcoded values).
KEY_PRICE = 'pro_price'
KEY_CURRENCY = 'pro_currency'
KEY_WALLET = 'pro_wallet'
KEY_NETWORK = 'pro_wallet_network'
KEY_DURATION = 'pro_duration_days'
KEY_NOTE = 'pro_payment_note'
SETTING_KEYS = (KEY_PRICE, KEY_CURRENCY, KEY_WALLET, KEY_NETWORK, KEY_DURATION, KEY_NOTE)

# A whole transaction reference must survive: a 64-hex hash, a 0x hash, an
# explorer URL with query string. This bound only stops an abusive paste.
MAX_REFERENCE_LENGTH = 512
# Free-text explanations accumulate across messages, so they get more room.
MAX_NOTE_LENGTH = 2000

# Proof shapes, for DISPLAY only. None of these is ever a gate.
PROOF_URL = 'URL'
PROOF_HASH = 'HASH'
PROOF_TEXT = 'TEXT'
PROOF_FILE = 'FILE'

_URL = re.compile(r'^(?:https?|tg)://\S+$', re.IGNORECASE)
_HASH = re.compile(r'^(?:0x)?[A-Fa-f0-9]{16,128}$')
_REFERENCE_SHAPE = re.compile(r'^[A-Za-z0-9:_\-./?=&%#+~@]+$')

MISSING_PROOF = '📸 Screenshot, 🔗 transaction hash/link or 📝 payment details'
# Retained names, still used in messaging.
MISSING_SCREENSHOT = '📸 Payment screenshot'
MISSING_TX = '🔗 Transaction hash or link'


def normalize_status(value) -> str:
    status = str(value or '').strip().upper()
    return status if status in STATUSES else STATUS_PENDING


def status_label(value) -> str:
    return STATUS_LABELS.get(normalize_status(value), STATUS_LABELS[STATUS_PENDING])


# --------------------------------------------------------------- proof values
def is_url(value) -> bool:
    return bool(_URL.match(str(value or '').strip()))


def looks_like_tx_hash(value) -> bool:
    """Informational only: a hash is any length, and a non-match is still valid."""
    return bool(_HASH.match(str(value or '').strip()))


def proof_kind(value) -> str:
    text = str(value or '').strip()
    if is_url(text):
        return PROOF_URL
    if looks_like_tx_hash(text):
        return PROOF_HASH
    return PROOF_TEXT


def normalize_reference(value) -> str:
    """A transaction hash or URL, kept whole.

    Whitespace around it is removed and nothing else: no case folding (some
    chains are case sensitive), no truncation to a fixed width.
    """
    text = str(value or '').strip()
    if text.lower().startswith('tx:'):
        text = text[3:].strip()
    return text[:MAX_REFERENCE_LENGTH]


def is_reference_like(value) -> bool:
    """True when one whitespace-free token can stand as a transaction reference."""
    text = normalize_reference(value)
    if not text or any(ch.isspace() for ch in text):
        return False
    return bool(is_url(text) or (len(text) >= 8 and _REFERENCE_SHAPE.match(text)))


def clean_tx_hash(value) -> str:
    """Kept for compatibility, now tolerant: only truly empty input is refused.

    The old implementation rejected anything under 16 characters, anything with a
    "/" (so every explorer URL) and truncated nothing usefully. It rejected valid
    payments, which is exactly the behaviour this flow had to lose.
    """
    text = normalize_reference(value)
    if not text:
        raise ValueError('The transaction reference is empty.')
    return text


def split_submission(text):
    """Split one free message into (reference, note).

    A one-token hash or URL becomes the reference; a sentence stays a note. When a
    message contains both, both are kept - nothing is thrown away.
    """
    body = ' '.join(str(text or '').split())
    if not body:
        return ('', '')
    if is_reference_like(body):
        return (normalize_reference(body), '')
    for token in body.split(' '):
        if is_reference_like(token) and (is_url(token) or looks_like_tx_hash(token)):
            return (normalize_reference(token), body[:MAX_NOTE_LENGTH])
    return ('', body[:MAX_NOTE_LENGTH])


def merge_note(existing, addition) -> str:
    """Multiple messages are tolerated: later text is appended, never replaced."""
    old = str(existing or '').strip()
    new = str(addition or '').strip()
    if not new:
        return old[:MAX_NOTE_LENGTH]
    if not old:
        return new[:MAX_NOTE_LENGTH]
    if new in old:
        return old[:MAX_NOTE_LENGTH]
    return (old+'\n'+new)[:MAX_NOTE_LENGTH]


# ------------------------------------------------------------------- requests
def proof_items(request) -> tuple:
    """Everything the user has supplied so far, in submission-friendly order."""
    request = request or {}
    items = []
    if str(request.get('screenshot') or '').strip():
        items.append(PROOF_FILE)
    reference = str(request.get('tx_hash') or '').strip()
    if reference:
        items.append(proof_kind(reference))
    if str(request.get('proof_text') or '').strip():
        items.append(PROOF_TEXT)
    return tuple(items)


def has_proof(request) -> bool:
    """ANY evidence is enough. One field is never mandatory."""
    return bool(proof_items(request))


def missing_proof(screenshot=None, tx_hash=None, note=None) -> tuple:
    """Empty unless the user supplied literally nothing."""
    if any(str(value or '').strip() for value in (screenshot, tx_hash, note)):
        return ()
    return (MISSING_PROOF,)


def can_submit(request) -> bool:
    request = request or {}
    if normalize_status(request.get('status')) != STATUS_PENDING:
        return False
    return has_proof(request)


def can_decide(request) -> bool:
    """Guards double approvals: a decided request can never be decided again."""
    request = request or {}
    return normalize_status(request.get('status')) in DECIDABLE_STATUSES


def is_open(request) -> bool:
    """No request is not an open request: an absent row must never read PENDING."""
    if not request:
        return False
    return normalize_status(request.get('status')) in OPEN_STATUSES


def accepts_proof(request) -> bool:
    """Extra messages after submission are still forwarded, not rejected."""
    return is_open(request)


def step_of(request) -> str:
    """Which step the user is on."""
    if not request:
        return STEP_PAYMENT
    status = normalize_status(request.get('status'))
    if status == STATUS_SUBMITTED:
        return STEP_REVIEW
    if status != STATUS_PENDING:
        return STEP_DONE
    return STEP_PROOF


def duration_days(config, fallback=30) -> int:
    try:
        days = int((config or {}).get('duration_days') or 0)
    except (TypeError, ValueError):
        days = 0
    return days if days > 0 else int(fallback)


def price_amount(config) -> str:
    """"10" rather than "10.00": the price line has to read like a price."""
    try:
        price = float((config or {}).get('price') or 0)
    except (TypeError, ValueError):
        price = 0.0
    if price <= 0:
        return ''
    return f'{price:,.2f}'.rstrip('0').rstrip('.')


def currency(config) -> str:
    return str((config or {}).get('currency') or 'USD').upper()[:8]


def price_text(config) -> str:
    """Human price line built from configuration only."""
    amount = price_amount(config)
    if not amount:
        return 'not configured yet'
    days = duration_days(config, 0)
    period = f' / {days} days' if days > 0 else ''
    return f'{amount} {currency(config)}{period}'


def is_configured(config) -> bool:
    """An unconfigured product must not ask anybody for money."""
    config = config or {}
    try:
        price = float(config.get('price') or 0)
    except (TypeError, ValueError):
        price = 0.0
    return price > 0 and bool(str(config.get('wallet') or '').strip())
