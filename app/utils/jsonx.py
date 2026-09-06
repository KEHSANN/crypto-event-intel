import json
import re
from typing import Any


_THINK_RE = re.compile(r"<think>.*?</think>", flags=re.S | re.I)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", flags=re.S | re.I)


def _extract_balanced_json(text: str) -> Any:
    """
    اولین JSON object/array متوازن را از متن پیدا می‌کند.
    با متن قبل/بعد از JSON و چند JSON پشت سر هم کنار می‌آید.
    """
    candidates = []

    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)

        while start != -1:
            depth = 0
            in_str = False
            esc = False

            for i in range(start, len(text)):
                ch = text[i]

                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue

                if ch == '"':
                    in_str = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1

                    if depth == 0:
                        fragment = text[start:i + 1]

                        try:
                            value = json.loads(fragment)
                            candidates.append((start, value))
                        except json.JSONDecodeError:
                            pass

                        break

            start = text.find(opener, start + 1)

    if not candidates:
        raise ValueError(f"no valid JSON found in: {text[:300]}")

    candidates.sort(key=lambda x: x[0])

    # اولین JSON معتبر
    return candidates[0][1]


def parse_json_loose(text: str) -> Any:
    """
    JSON parser مقاوم برای خروجی مدل‌های reasoning/thinking.

    پشتیبانی:
    - JSON خالص
    - <think>...</think> + JSON
    - متن + JSON
    - ```json ... ```
    - چند JSON پشت‌سرهم
    """
    if text is None:
        raise ValueError("empty response")

    s = str(text).strip()

    if not s:
        raise ValueError("empty response")

    # 1) اول تلاش برای JSON خالص
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass

    # 2) حذف thinking block استاندارد
    s_no_think = _THINK_RE.sub("", s).strip()

    try:
        return json.loads(s_no_think)
    except json.JSONDecodeError:
        pass

    # 3) استخراج fenced JSON
    fence = _FENCE_RE.search(s_no_think)

    if fence:
        fenced = fence.group(1).strip()

        try:
            return json.loads(fenced)
        except json.JSONDecodeError:
            try:
                return _extract_balanced_json(fenced)
            except ValueError:
                pass

    # 4) JSON داخل متن
    return _extract_balanced_json(s_no_think)


def as_float(v: Any, default: float = 0.0) -> float:
    try:
        if isinstance(v, str):
            v = v.strip().rstrip("%")
        return float(v)
    except (TypeError, ValueError):
        return default


def as_int(v: Any, default: int = 0) -> int:
    try:
        return int(float(str(v).strip()))
    except (TypeError, ValueError):
        return default
