import hashlib
import re
import unicodedata
from typing import List
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import numpy as np

_CHAR_MAP = {
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u00a0": " ", "\u2026": "...",
}
# کاراکترهای مالی مهم که حفظ می‌شوند
_KEEP_PUNCT = set("$%+-?!.")
_TRACKING_PREFIXES = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "ref_src", "igshid")


def clean_url(url: str) -> str:
    if not url:
        return ""
    try:
        parts = urlsplit(url.strip())
        query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
                 if not k.lower().startswith(_TRACKING_PREFIXES)]
        return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"),
                           urlencode(query), ""))
    except Exception:
        return url.strip()


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    for a, b in _CHAR_MAP.items():
        text = text.replace(a, b)
    text = re.sub(r"https?://\S+", " ", text)
    text = text.lower()
    text = "".join(ch if (ch.isalnum() or ch.isspace() or ch in _KEEP_PUNCT) else " " for ch in text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def exact_hash(title: str, content: str) -> str:
    return sha256(f"{(title or '').strip()}\n{(content or '').strip()}")


def normalized_hash(title: str, content: str) -> str:
    return sha256(normalize(f"{title}\n{content}"))


def cosine(a: List[float], b: List[float]) -> float:
    va, vb = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
    na, nb = np.linalg.norm(va), np.linalg.norm(vb)
    if na == 0 or nb == 0:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def truncate(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit] + " ..."
