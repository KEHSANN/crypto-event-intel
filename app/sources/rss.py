"""Concurrent RSS/Atom ingestion with consumer-committed HTTP validators."""

import asyncio
import calendar
import logging
import math
import re
import time
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin

import feedparser
import httpx

from .base import NewsSource, RawNews


log = logging.getLogger(__name__)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript"}:
            self.hidden.append(tag)

        if not self.hidden and tag in {
            "p",
            "div",
            "br",
            "li",
            "h1",
            "h2",
        }:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()

        if not self.hidden:
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _strip_html(value):
    parser = _Text()

    parser.feed(value if isinstance(value, str) else "")
    parser.close()

    return re.sub(
        r"\s+",
        " ",
        "".join(parser.parts),
    ).strip()


def parse_timestamp(value):
    """Return an exact UTC instant or None.

    Never manufacture a midnight time from a date-only value.
    """
    if not isinstance(value, str) or not value.strip():
        return None

    value = value.strip()

    # Reject date-only timestamps such as:
    # 2026-09-08
    # 20260908
    if re.fullmatch(r"\d{4}-?\d{2}-?\d{2}", value):
        return None

    try:
        stamp = datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value)
        except (ValueError, TypeError, OverflowError):
            return None

    # A timestamp without timezone information is unsafe.
    if stamp.tzinfo is None:
        return None

    try:
        return (
            stamp.astimezone(timezone.utc)
            .replace(tzinfo=None)
        )
    except (ValueError, OverflowError):
        return None


def retry_after_seconds(value, now=None):
    """Parse Retry-After as seconds or an HTTP date."""
    if not value:
        return None

    try:
        delay = float(value)
    except (ValueError, TypeError):
        stamp = parse_timestamp(value)

        if stamp is None:
            return None

        now = (
            now
            or datetime.now(timezone.utc).replace(tzinfo=None)
        )

        if now.tzinfo:
            now = (
                now.astimezone(timezone.utc)
                .replace(tzinfo=None)
            )

        delay = (stamp - now).total_seconds()

    return (
        max(0.0, delay)
        if math.isfinite(delay)
        else None
    )


class RSSSource(NewsSource):
    name = "rss"

    MAX_BYTES = 2_000_000
    CONCURRENCY = 4
    FEED_DEADLINE = 32

    def __init__(self, feeds):
        self.feeds = list(dict.fromkeys(feeds))

        self.client = httpx.AsyncClient(
            timeout=12.0,
            follow_redirects=True,
            headers={
                "User-Agent": "CryptoEventIntel/2.1",
                "Accept": (
                    "application/rss+xml, "
                    "application/atom+xml, "
                    "application/xml, "
                    "text/xml"
                ),
            },
        )

        # HTTP validators:
        # {
        #     "https://example.com/feed": {
        #         "If-None-Match": "...",
        #         "If-Modified-Since": "..."
        #     }
        # }
        self.validators = {}

        # Feed cooldown timestamps.
        self._cooldown = {}

        # Rotate starting feed on every fetch cycle.
        self._rotation = 0

    async def _download(self, url):
        """Download a feed with retry, validators and cooldown handling."""

        for attempt in range(2):
            delay = 1.0

            try:
                request_headers = self.validators.get(url, {})

                async with self.client.stream(
                    "GET",
                    url,
                    headers=request_headers,
                ) as response:

                    status = response.status_code

                    log.debug(
                        "RSS response: url=%s status=%s attempt=%s",
                        url,
                        status,
                        attempt + 1,
                    )

                    # Not modified.
                    if status == 304:
                        log.debug(
                            "RSS not modified: url=%s",
                            url,
                        )
                        return None

                    # Retryable HTTP responses.
                    if status in {
                        408,
                        429,
                        500,
                        502,
                        503,
                        504,
                    }:
                        retry_after = response.headers.get(
                            "retry-after"
                        )

                        parsed_delay = retry_after_seconds(
                            retry_after
                        )

                        delay = (
                            parsed_delay
                            if parsed_delay is not None
                            else 1.0
                        )

                        self._cooldown[url] = (
                            time.monotonic() + delay
                        )

                        log.warning(
                            "RSS retryable HTTP error: "
                            "url=%s status=%s "
                            "attempt=%s retry_after=%s "
                            "delay=%.2fs",
                            url,
                            status,
                            attempt + 1,
                            retry_after,
                            delay,
                        )

                        # Retry once unless Retry-After is large.
                        if attempt or delay > 4:
                            raise RuntimeError(
                                f"RSS HTTP {status}; deferred"
                            )

                    # All other non-200 responses.
                    elif status != 200:
                        content_type = response.headers.get(
                            "content-type",
                            ""
                        )

                        raise RuntimeError(
                            f"RSS HTTP {status} "
                            f"(content-type={content_type!r})"
                        )

                    else:
                        # Read body with a hard size limit.
                        body = bytearray()

                        async for chunk in response.aiter_bytes():
                            body.extend(chunk)

                            if len(body) > self.MAX_BYTES:
                                raise ValueError(
                                    "RSS feed exceeds 2 MB"
                                )

                        # Save HTTP validators only after a successful
                        # 200 response.
                        validators = {}

                        for header, conditional in [
                            (
                                "etag",
                                "If-None-Match",
                            ),
                            (
                                "last-modified",
                                "If-Modified-Since",
                            ),
                        ]:
                            header_value = response.headers.get(
                                header
                            )

                            if header_value:
                                validators[
                                    conditional
                                ] = header_value

                        final_url = str(response.url)

                        log.debug(
                            "RSS downloaded: "
                            "url=%s final_url=%s bytes=%d",
                            url,
                            final_url,
                            len(body),
                        )

                        return (
                            bytes(body),
                            validators,
                            final_url,
                        )

            except (
                httpx.TimeoutException,
                httpx.NetworkError,
                httpx.RemoteProtocolError,
            ) as exc:

                log.warning(
                    "RSS network error: "
                    "url=%s attempt=%s "
                    "error=%s: %s",
                    url,
                    attempt + 1,
                    type(exc).__name__,
                    exc,
                )

                if attempt:
                    raise

            await asyncio.sleep(delay)

        return None

    @staticmethod
    def _entry(entry, source, feed_url):
        """Convert feedparser entry into RawNews."""

        title = _strip_html(
            entry.get("title", "")
        )

        if not title:
            return None

        parts = [
            entry.get("summary", "")
        ]

        content = entry.get("content") or []

        if isinstance(content, list):
            parts.extend(
                value.get("value", "")
                for value in content
                if isinstance(value, dict)
            )

        text = max(
            (
                _strip_html(part)
                for part in parts
            ),
            key=len,
            default="",
        )

        published = None

        # Prefer the explicit published value.
        #
        # Membership guard preserves feedparser's backwards-compatible
        # aliases.
        if "published" in entry:
            published = parse_timestamp(
                entry.get("published")
            )

        # Fall back to feedparser's parsed timestamp.
        if (
            published is None
            and "published_parsed" in entry
        ):
            raw_date = entry.get(
                "published",
                "",
            )

            # Do not turn date-only values into midnight timestamps.
            if not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}",
                str(raw_date).strip(),
            ):
                try:
                    parsed_date = entry[
                        "published_parsed"
                    ]

                    if parsed_date:
                        published = (
                            datetime.fromtimestamp(
                                calendar.timegm(
                                    parsed_date
                                ),
                                timezone.utc,
                            ).replace(
                                tzinfo=None
                            )
                        )

                except (
                    ValueError,
                    TypeError,
                    OverflowError,
                    OSError,
                ):
                    pass

        # Resolve article URL.
        link = entry.get("link") or ""

        if not link:
            for alternative in (
                entry.get("links", [])
                or []
            ):
                if (
                    isinstance(alternative, dict)
                    and alternative.get(
                        "rel",
                        "alternate",
                    )
                    == "alternate"
                ):
                    link = (
                        alternative.get("href")
                        or ""
                    )

                    if link:
                        break

        article_url = (
            urljoin(
                feed_url,
                str(link),
            )
            if link
            else ""
        )

        return RawNews(
            source,
            article_url,
            title,
            text[:12000],
            published,
        )

    async def fetch(self):
        """Fetch RSS/Atom feeds concurrently."""

        if not self.feeds:
            return

        # Rotate feed order between fetch cycles.
        offset = (
            self._rotation
            % len(self.feeds)
        )

        self._rotation += 1

        pending = deque(
            self.feeds[offset:]
            + self.feeds[:offset]
        )

        output = asyncio.Queue(
            maxsize=16
        )

        async def read_feed(url):
            downloaded = await self._download(url)

            # 304 / no download.
            if downloaded is None:
                return

            body, validators, final_url = downloaded

            # feedparser can be CPU-ish for large malformed feeds,
            # so keep it off the event loop.
            parsed = await asyncio.to_thread(
                feedparser.parse,
                body,
            )

            # Invalid feed.
            if (
                not parsed.get("version")
                or (
                    parsed.get("bozo")
                    and not parsed.entries
                )
            ):
                bozo_exception = parsed.get(
                    "bozo_exception"
                )

                if bozo_exception:
                    raise ValueError(
                        "invalid RSS/Atom feed: "
                        f"{type(bozo_exception).__name__}: "
                        f"{bozo_exception}"
                    )

                raise ValueError(
                    "invalid RSS/Atom feed"
                )

            source = _strip_html(
                parsed.feed.get("title")
                or url
            )[:60]

            for entry in parsed.entries:
                try:
                    raw = self._entry(
                        entry,
                        source,
                        final_url,
                    )

                except (
                    ValueError,
                    TypeError,
                    AttributeError,
                ) as exc:

                    log.warning(
                        "RSS malformed entry skipped: "
                        "url=%s error=%s: %s",
                        url,
                        type(exc).__name__,
                        exc,
                    )

                    continue

                if raw is not None:
                    await output.put(
                        (
                            "item",
                            url,
                            raw,
                        )
                    )

            # IMPORTANT:
            # Validators are committed only after all entries have
            # successfully been handed to the consumer.
            await output.put(
                (
                    "commit",
                    url,
                    validators,
                )
            )

        async def worker():
            while pending:
                url = pending.popleft()

                # Skip feeds currently in cooldown.
                cooldown_until = self._cooldown.get(
                    url,
                    0,
                )

                if cooldown_until > time.monotonic():
                    remaining = (
                        cooldown_until
                        - time.monotonic()
                    )

                    log.info(
                        "RSS feed in cooldown: "
                        "url=%s remaining=%.2fs",
                        url,
                        max(0.0, remaining),
                    )

                    continue

                try:
                    await asyncio.wait_for(
                        read_feed(url),
                        self.FEED_DEADLINE,
                    )

                except asyncio.CancelledError:
                    raise

                except Exception as exc:
                    # IMPORTANT:
                    # Log the URL, exception type, actual message,
                    # and traceback. This is what was missing from
                    # the previous implementation.
                    log.warning(
                        "RSS feed deferred: "
                        "url=%s error=%s: %s",
                        url,
                        type(exc).__name__,
                        exc,
                        exc_info=True,
                    )

            await output.put(
                (
                    "done",
                    "",
                    None,
                )
            )

        worker_count = min(
            self.CONCURRENCY,
            len(pending),
        )

        tasks = [
            asyncio.create_task(worker())
            for _ in range(worker_count)
        ]

        done = 0

        try:
            while done < len(tasks):
                kind, url, value = (
                    await output.get()
                )

                if kind == "item":
                    yield value

                elif kind == "commit":
                    # Consumer has received/persisted previous items,
                    # so HTTP validators can safely be acknowledged.
                    self.validators[url] = value

                    log.debug(
                        "RSS validators committed: "
                        "url=%s validators=%s",
                        url,
                        list(value.keys()),
                    )

                else:
                    done += 1

        finally:
            for task in tasks:
                task.cancel()

            await asyncio.gather(
                *tasks,
                return_exceptions=True,
            )

    async def close(self):
        """Close the shared HTTP client."""

        await self.client.aclose()
