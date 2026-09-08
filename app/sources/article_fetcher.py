import asyncio
import os
import re
from typing import Optional
from urllib.parse import quote, urlparse

import httpx
import trafilatura
from bs4 import BeautifulSoup
from dotenv import load_dotenv


load_dotenv()


class ArticleFetcher:
    """
    Robust article fetcher.

    Strategy:

        1. Direct request
        2. Retry transient failures
        3. ScraperAPI fallback for blocked/rate-limited pages
        4. Extract article text
        5. Return None only when all methods fail

    IMPORTANT:
        Returning None does NOT mean the news should be discarded.
        ParallelSearchSource should fall back to Parallel excerpts.
    """

    RETRYABLE_STATUS_CODES = {
        408,
        429,
        500,
        502,
        503,
        504,
    }

    def __init__(self):
        self.user_agent = os.getenv(
            "ARTICLE_FETCH_USER_AGENT",
            "CryptoEventIntel/1.0",
        )

        self.scraper_api_key = os.getenv(
            "SCRAPER_API_KEY"
        )

        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=10.0,
                read=30.0,
                write=30.0,
                pool=10.0,
            ),
            follow_redirects=True,
        )

    async def fetch(
        self,
        url: str,
    ) -> Optional[str]:
        """
        Try to obtain the main article text.

        Direct request is attempted first.
        ScraperAPI is used as a fallback when configured.

        Returns:
            Extracted article text or None.
        """

        # =========================================================
        # 1. DIRECT REQUEST
        # =========================================================

        response = await self._direct_fetch(url)

        if response is not None:
            html = response

            article = self._extract_article(
                html
            )

            if article:
                return article

        # =========================================================
        # 2. SCRAPERAPI FALLBACK
        # =========================================================

        if self.scraper_api_key:

            print(
                "[SCRAPERAPI FALLBACK]",
                url,
            )

            html = await self._scraper_api_fetch(
                url
            )

            if html:

                article = self._extract_article(
                    html
                )

                if article:
                    return article

        else:

            print(
                "[SCRAPERAPI NOT CONFIGURED]"
            )

        # =========================================================
        # 3. COMPLETE FAILURE
        # =========================================================

        return None

    async def _direct_fetch(
        self,
        url: str,
    ) -> Optional[str]:
        """
        Direct HTTP fetch with retry/backoff.

        Handles:
            429
            5xx
            timeout
            temporary network failures
        """

        parsed = urlparse(
            url
        )

        domain = (
            parsed.netloc
            .lower()
            .removeprefix("www.")
        )

        headers = self._headers_for_domain(
            domain
        )

        max_attempts = 3

        for attempt in range(
            1,
            max_attempts + 1,
        ):

            try:

                response = await self.client.get(
                    url,
                    headers=headers,
                )

                status = response.status_code

                # -------------------------------------------------
                # Success
                # -------------------------------------------------

                if 200 <= status < 300:

                    content_type = (
                        response.headers.get(
                            "content-type",
                            "",
                        )
                        .lower()
                    )

                    if (
                        "text/html" not in content_type
                        and "application/xhtml" not in content_type
                    ):

                        print(
                            "[SKIP NON-HTML]",
                            url,
                            content_type,
                        )

                        return None

                    return response.text

                # -------------------------------------------------
                # Retryable status
                # -------------------------------------------------

                if status in self.RETRYABLE_STATUS_CODES:

                    retry_after = self._retry_after(
                        response
                    )

                    if retry_after is None:

                        retry_after = min(
                            2 ** attempt,
                            8,
                        )

                    print(
                        f"[DIRECT RETRY] "
                        f"{status} | "
                        f"attempt={attempt}/{max_attempts} | "
                        f"sleep={retry_after}s | "
                        f"{url}"
                    )

                    if attempt < max_attempts:

                        await asyncio.sleep(
                            retry_after
                        )

                        continue

                    print(
                        "[DIRECT FAILED]",
                        status,
                        url,
                    )

                    return None

                # -------------------------------------------------
                # Forbidden / unauthorized / other
                # -------------------------------------------------

                if status in {
                    401,
                    403,
                }:

                    print(
                        "[DIRECT BLOCKED]",
                        status,
                        url,
                    )

                    return None

                print(
                    "[DIRECT HTTP ERROR]",
                    status,
                    url,
                )

                return None

            except (
                httpx.TimeoutException,
                httpx.NetworkError,
            ) as exc:

                print(
                    "[DIRECT NETWORK ERROR]",
                    type(exc).__name__,
                    "attempt=",
                    attempt,
                    url,
                )

                if attempt < max_attempts:

                    delay = min(
                        2 ** attempt,
                        8,
                    )

                    await asyncio.sleep(
                        delay
                    )

                    continue

                return None

            except Exception as exc:

                print(
                    "[DIRECT ERROR]",
                    type(exc).__name__,
                    exc,
                    url,
                )

                return None

        return None

    async def _scraper_api_fetch(
        self,
        target_url: str,
    ) -> Optional[str]:
        """
        Fetch target URL through ScraperAPI.

        Uses the official query-param style:

            https://api.scraperapi.com/
                ?api_key=...
                &url=...
        """

        if not self.scraper_api_key:
            return None

        endpoint = (
            "https://api.scraperapi.com/"
            f"?api_key={quote(self.scraper_api_key)}"
            f"&url={quote(target_url, safe='')}"
        )

        # Optional:
        # render=true can help with JS-heavy websites.
        #
        # We deliberately do NOT enable it by default because
        # rendering is more expensive/slower.
        render_js = False

        if render_js:
            endpoint += "&render=true"

        max_attempts = 2

        for attempt in range(
            1,
            max_attempts + 1,
        ):

            try:

                response = await self.client.get(
                    endpoint,
                    headers={
                        "User-Agent": self.user_agent,
                    },
                    timeout=httpx.Timeout(
                        connect=15.0,
                        read=60.0,
                        write=30.0,
                        pool=10.0,
                    ),
                )

                status = response.status_code

                if 200 <= status < 300:

                    print(
                        "[SCRAPERAPI OK]",
                        target_url,
                        len(response.text),
                        "chars",
                    )

                    return response.text

                if status == 429:

                    retry_after = self._retry_after(
                        response
                    )

                    if retry_after is None:
                        retry_after = 5

                    print(
                        "[SCRAPERAPI 429]",
                        target_url,
                        f"sleep={retry_after}s",
                    )

                    if attempt < max_attempts:

                        await asyncio.sleep(
                            retry_after
                        )

                        continue

                print(
                    "[SCRAPERAPI HTTP ERROR]",
                    status,
                    target_url,
                )

                return None

            except (
                httpx.TimeoutException,
                httpx.NetworkError,
            ) as exc:

                print(
                    "[SCRAPERAPI NETWORK ERROR]",
                    type(exc).__name__,
                    target_url,
                )

                if attempt < max_attempts:

                    await asyncio.sleep(
                        3 * attempt
                    )

                    continue

                return None

            except Exception as exc:

                print(
                    "[SCRAPERAPI ERROR]",
                    type(exc).__name__,
                    exc,
                    target_url,
                )

                return None

        return None

    def _extract_article(
        self,
        html: str,
    ) -> Optional[str]:
        """
        Extract the main article from HTML.

        Extraction order:
            1. Trafilatura
            2. BeautifulSoup semantic elements
            3. JSON-LD articleBody
        """

        if not html:
            return None

        # =========================================================
        # 1. TRAFILATURA
        # =========================================================

        try:

            extracted = trafilatura.extract(
                html,
                include_comments=False,
                include_tables=True,
                include_links=False,
                favor_precision=True,
            )

            if extracted:

                text = self.clean_text(
                    extracted
                )

                if len(text) >= 300:
                    return text

        except Exception as exc:

            print(
                "[TRAFILATURA ERROR]",
                type(exc).__name__,
                exc,
            )

        # =========================================================
        # 2. BEAUTIFULSOUP
        # =========================================================

        try:

            soup = BeautifulSoup(
                html,
                "html.parser",
            )

            for tag in soup.find_all(
                [
                    "script",
                    "style",
                    "noscript",
                    "svg",
                    "nav",
                    "footer",
                    "header",
                    "form",
                    "aside",
                ]
            ):

                tag.decompose()

            candidates = []

            selectors = (
                "article",
                "main",
                '[role="main"]',
                ".article-body",
                ".article-content",
                ".story-body",
                ".post-content",
                ".entry-content",
            )

            for selector in selectors:

                for node in soup.select(
                    selector
                ):

                    text = self.clean_text(
                        node.get_text(
                            "\n",
                            strip=True,
                        )
                    )

                    if len(text) >= 300:

                        candidates.append(
                            text
                        )

            if candidates:

                candidates.sort(
                    key=len,
                    reverse=True,
                )

                return candidates[0]

        except Exception as exc:

            print(
                "[BS4 ERROR]",
                type(exc).__name__,
                exc,
            )

        # =========================================================
        # 3. JSON-LD articleBody FALLBACK
        # =========================================================

        try:

            soup = BeautifulSoup(
                html,
                "html.parser",
            )

            scripts = soup.find_all(
                "script",
                type="application/ld+json",
            )

            for script in scripts:

                raw_json = script.string

                if not raw_json:
                    continue

                # Simple extraction without trusting arbitrary
                # website JSON structures.
                match = re.search(
                    r'"articleBody"\s*:\s*"(.+?)"',
                    raw_json,
                    flags=re.DOTALL,
                )

                if match:

                    text = match.group(
                        1
                    )

                    text = (
                        text
                        .replace(
                            '\\"',
                            '"',
                        )
                        .replace(
                            "\\n",
                            "\n",
                        )
                    )

                    text = self.clean_text(
                        text
                    )

                    if len(text) >= 300:
                        return text

        except Exception as exc:

            print(
                "[JSON-LD ERROR]",
                type(exc).__name__,
                exc,
            )

        return None

    @staticmethod
    def _headers_for_domain(
        domain: str,
    ) -> dict:

        # SEC specifically requests declared user agent.
        if (
            domain == "sec.gov"
            or domain.endswith(".sec.gov")
        ):

            return {
                "User-Agent": os.getenv(
                    "ARTICLE_FETCH_USER_AGENT",
                    "CryptoEventIntel/1.0",
                ),
                "Accept": (
                    "text/html,"
                    "application/xhtml+xml,"
                    "application/xml;q=0.9,"
                    "*/*;q=0.8"
                ),
                "Accept-Encoding": (
                    "gzip, deflate"
                ),
                "Host": "www.sec.gov",
                "Connection": "keep-alive",
            }

        return {
            "User-Agent": os.getenv(
                "ARTICLE_FETCH_USER_AGENT",
                "CryptoEventIntel/1.0",
            ),
            "Accept": (
                "text/html,"
                "application/xhtml+xml,"
                "application/xml;q=0.9,"
                "*/*;q=0.8"
            ),
            "Accept-Language": (
                "en-US,en;q=0.8"
            ),
            "Accept-Encoding": (
                "gzip, deflate, br"
            ),
            "Connection": "keep-alive",
        }

    @staticmethod
    def _retry_after(
        response: httpx.Response,
    ) -> Optional[float]:

        value = response.headers.get(
            "Retry-After"
        )

        if not value:
            return None

        try:

            return max(
                0,
                min(
                    float(value),
                    30,
                ),
            )

        except ValueError:

            return None

    @staticmethod
    def clean_text(
        text: str,
    ) -> str:

        if not text:
            return ""

        text = re.sub(
            r"<[^>]+>",
            " ",
            text,
        )

        text = (
            text.replace(
                "\r\n",
                "\n",
            )
            .replace(
                "\r",
                "\n",
            )
        )

        text = re.sub(
            r"[ \t]+",
            " ",
            text,
        )

        text = re.sub(
            r"\n\s*\n\s*\n+",
            "\n\n",
            text,
        )

        junk_patterns = (
            r"^advertisement$",
            r"^advertisements?$",
            r"^subscribe$",
            r"^sign up$",
            r"^newsletter$",
        )

        cleaned_lines = []

        for line in text.split("\n"):

            line = line.strip()

            if not line:
                continue

            if any(
                re.fullmatch(
                    pattern,
                    line,
                    flags=re.IGNORECASE,
                )
                for pattern in junk_patterns
            ):
                continue

            cleaned_lines.append(
                line
            )

        return "\n".join(
            cleaned_lines
        ).strip()

    async def close(
        self,
    ):
        await self.client.aclose()
