"""راهنمای بستهٔ اصلاح دریافت خبر
================================
این بسته پروژهٔ کامل نیست. قبل از جایگزینی، از پروژهٔ فعلی نسخهٔ پشتیبان بگیرید.
سه فایل داخل app/sources را در همان مسیر پروژهٔ خود جایگزین کنید؛ فایل‌های
rss.py، parallel_search.py و prefilter.py باید با هم جایگزین شوند.
فایل حاضر آزمون و راهنماست؛ آن را در پوشهٔ tests پروژه قرار دهید.
از ریشهٔ پروژه اجرا کنید: python -m unittest discover -s tests -p test_news_sources.py -v
برای اجرای معمول، همان requirements.txt پروژه کافی است؛ وابستگی جدیدی اضافه نشده.

تغییرات:
* RSS با حداکثر چهار دریافت هم‌زمان، خروجی تدریجی، محدودیت حجم و مهلت هر فید.
* ثبت ETag فقط بعد از مصرف کامل خبرهای آن فید؛ لغو دریافت موجب ثبت زودهنگام نمی‌شود.
* یک ورودی خراب دریافت کل فید را متوقف نمی‌کند؛ لینک نسبی و متن کامل‌تر پشتیبانی می‌شود.
* updated دیگر به‌جای published استفاده نمی‌شود؛ زمان‌ها UTC هستند.
* Parallel با قالب فعلی v1، mode=basic، سه عبارت جست‌وجو و حداکثر ۲۰ نتیجه.
* تاریخ روزانه ساعت ساختگی نمی‌گیرد؛ ناشر در source ثبت می‌شود.
* نتایج دقیقاً یکسان در یک پاسخ حذف می‌شوند، اما تغییر متن در URL ثابت حفظ می‌شود.
* Retry-After عددی و HTTP-date، یک تلاش مجدد، و تعویق در محدودیت طولانی پشتیبانی می‌شود.
* زیردامنه‌های مسدود هم مسدودند؛ پارامترهای مهم لینک و لینک‌های ?p=123 حفظ می‌شوند.
* تبلیغ دارای برچسب کنار گذاشته می‌شود؛ گزارش هکِ محتوای تبلیغاتی بی‌دلیل حذف نمی‌شود.

محدودیت‌های مهم:
این اصلاح صحت خبر را تضمین نمی‌کند و راستی‌آزمایی مستقل چندمنبعی انجام نمی‌دهد.
ترجیح منابع اصلی در متن جست‌وجو اعمال شده، نه به‌صورت امتیاز اعتبارِ اثبات‌شده.
در REQUIRE_PUBLISHED_AT=false، خبر با زمان نامعلوم همچنان وارد تریاژ می‌شود؛
برای Parallel عدم قطعیت در ابتدای متن هم ثبت می‌شود. برای الزام زمان دقیق،
REQUIRE_PUBLISHED_AT=true را در .env موجود تنظیم کنید. این انتخاب بیشتر نتایج
Parallel با تاریخ فقط روزانه و RSSهای فاقد زمان انتشار را حذف می‌کند.
article_fetcher.py در مسیر فعلی دریافت استفاده نمی‌شود و تغییر نکرده؛ این بسته
دریافت متن کامل صفحات را فعال نمی‌کند. متن RSS و excerptهای Parallel استفاده می‌شوند.
تعداد منابع RSS و فاصلهٔ پایش و مدل‌های تحلیل تغییر نکرده‌اند. چندفراخوانی موضوعی
اضافه نشده؛ یک جست‌وجو در هر دور و حداکثر یک retry ممکن است مصرف API را افزایش دهد.
برای منابع بیشتر RSS_FEEDS موجود را ویرایش کنید؛ نشانی تازه و تأییدنشده اضافه نشده.
پاک‌سازی URL دفاع کامل در برابر SSRF نیست؛ اگر بعداً scraping اضافه شد، DNS و
هر redirect و محدودیت شبکه نیز باید جداگانه بررسی شوند.
آزمون‌ها منطق برنامه را با پاسخ‌های ساختگی بررسی می‌کنند؛ بدون اینترنت هستند.
اگر httpx یا feedparser نصب نباشد، فقط برای این آزمون‌ها بدل محدود ساخته می‌شود
و آزمون XML واقعی صریحاً skip می‌شود. این نتیجه تست زندهٔ سرویس یا کل پروژه نیست.

مرجع قالب API بررسی‌شده در ۲۰۲۶/۰۹/۰۸:
https://docs.parallel.ai/search/search-migration-guide
https://docs.parallel.ai/api-reference/search/search
https://docs.parallel.ai/search/advanced-search-settings
"""
import asyncio
import json
import sys
import types
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
STUBS = []
try:
    import httpx
except ModuleNotFoundError:
    httpx = types.ModuleType('httpx')
    for name in ('TimeoutException', 'NetworkError', 'RemoteProtocolError'):
        setattr(httpx, name, type(name, (Exception,), {}))
    class UnusedClient:
        def __init__(self, **kwargs):
            pass
        async def aclose(self):
            pass
    httpx.AsyncClient = UnusedClient
    sys.modules['httpx'] = httpx
    STUBS.append('httpx')
try:
    import feedparser
except ModuleNotFoundError:
    feedparser = types.ModuleType('feedparser')
    def unavailable_parse(*args, **kwargs):
        raise AssertionError('A parsed feed fixture is required when feedparser is absent')
    feedparser.parse = unavailable_parse
    sys.modules['feedparser'] = feedparser
    STUBS.append('feedparser')
if STUBS:
    print('ISOLATED UNIT TESTS ONLY: dependency stubs = '+', '.join(STUBS), file=sys.stderr)

from app.sources.base import RawNews
from app.sources.prefilter import Prefilter, canonical_url, domain_blocked
from app.sources.rss import RSSSource, _strip_html, parse_timestamp, retry_after_seconds
from app.sources.parallel_search import ParallelSearchSource

NOW = datetime(2026, 9, 8, 15, 0)

def settings(**overrides):
    values = dict(max_news_age_hours=6, future_tolerance_minutes=15,
        require_published_at=False, blocked_domains=[], parallel_api_key='test-placeholder',
        source_timeout_seconds=90)
    values.update(overrides)
    return types.SimpleNamespace(**values)


def raw(**overrides):
    values = dict(source='test', url='https://news.example/story',
        title='Bitcoin exchange reports security incident', content='Withdrawals were paused.',
        published_at=NOW)
    values.update(overrides)
    return RawNews(**values)


def result(**overrides):
    values = dict(url='https://news.example/story', title='Bitcoin exchange reports incident',
        excerpts=['Withdrawals were paused.'], publish_date='2026-09-08')
    values.update(overrides)
    return values


class Feed(dict):
    __getattr__ = dict.__getitem__


def parsed_feed():
    return Feed(version='rss20', bozo=False, feed={'title': 'Publisher'}, entries=[
        {'title': 'Bitcoin development one', 'link': '/one', 'summary': 'First article'},
        {'title': 'Ethereum development two', 'link': '/two', 'summary': 'Second article'},
    ])


class Response:
    def __init__(self, status=200, body=b'', headers=None, url='https://feed.example/rss'):
        self.status_code, self.body = status, body
        self.headers, self.url = headers or {}, url
    async def __aenter__(self):
        return self
    async def __aexit__(self, *args):
        return False
    async def aiter_bytes(self):
        for offset in range(0, len(self.body), 1024):
            yield self.body[offset:offset+1024]


class Client:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
    def stream(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item
    async def aclose(self):
        pass


class DateAndFilterTests(unittest.TestCase):
    def test_timezone(self):
        self.assertEqual(parse_timestamp('2026-09-08T18:30:00+03:30'), NOW)
    def test_rfc_date(self):
        self.assertEqual(parse_timestamp('Tue, 08 Sep 2026 15:00:00 GMT'), NOW)
    def test_inexact_dates(self):
        for value in ('2026-09-08', '2026-09-08T15:00:00', 'bad', '', None, 7):
            with self.subTest(value=value):
                self.assertIsNone(parse_timestamp(value))
    def test_retry_after(self):
        self.assertEqual(retry_after_seconds('120'), 120)
        self.assertEqual(retry_after_seconds('Tue, 08 Sep 2026 15:02:00 GMT', NOW), 120)
        self.assertEqual(retry_after_seconds('-1'), 0)
        self.assertIsNone(retry_after_seconds('NaN'))
        self.assertIsNone(retry_after_seconds('infinity'))
    def test_html(self):
        self.assertEqual(_strip_html('<p>BTC &amp; ETH</p><script>bad()</script><p>rose</p>'), 'BTC & ETH rose')
    def test_canonical_url(self):
        value = 'HTTPS://News.Example/Story/?empty=&q=A%20B&utm_source=x&gclid=x#top'
        self.assertEqual(canonical_url(value), 'https://news.example/Story/?empty=&q=A%20B')
    def test_canonical_idempotent(self):
        value = 'https://news.example/Story/?empty=&q=A%20B&utm_source=x'
        self.assertEqual(canonical_url(canonical_url(value)), canonical_url(value))
    def test_unsafe_links(self):
        for value in ['file:///etc/passwd', 'https://user:pass@news.example/a',
                      'https://127.0.0.1/a', 'http://[::1]/a', 'https://localhost/a',
                      'https://news.example:bad/a', 'https://news.example/\npath']:
            with self.subTest(value=value), self.assertRaises(ValueError):
                canonical_url(value)
    def test_subdomain_block(self):
        self.assertTrue(domain_blocked('www.blocked.example', ['blocked.example']))
        self.assertFalse(domain_blocked('notblocked.example', ['blocked.example']))
        d = Prefilter(settings(blocked_domains=['news.example'])).check(raw(url='https://www.news.example/a'), NOW)
        self.assertEqual(d.reason, 'blocked_domain')
    def test_query_article(self):
        self.assertTrue(Prefilter(settings()).check(raw(url='https://news.example/?p=123'), NOW).keep)
    def test_listings(self):
        for url in ['https://news.example/', 'https://news.example/tag/bitcoin', 'https://news.example/?s=bitcoin']:
            self.assertEqual(Prefilter(settings()).check(raw(url=url), NOW).reason, 'listing_url')
    def test_time_bounds(self):
        p = Prefilter(settings())
        self.assertTrue(p.check(raw(published_at=NOW-timedelta(hours=6)), NOW).keep)
        self.assertEqual(p.check(raw(published_at=NOW-timedelta(hours=6, seconds=1)), NOW).reason, 'stale')
        self.assertEqual(p.check(raw(published_at=NOW+timedelta(minutes=16)), NOW).reason, 'future_timestamp')
    def test_missing_time(self):
        self.assertEqual(Prefilter(settings(require_published_at=True)).check(raw(published_at=None), NOW).reason, 'missing_timestamp')
        self.assertIn('timestamp_unknown', Prefilter(settings()).check(raw(published_at=None), NOW).reason)
    def test_sponsor_label(self):
        self.assertEqual(Prefilter(settings()).check(raw(content='Sponsored content: New Bitcoin opportunity'), NOW).reason, 'promotion')
    def test_scam_report_preserved(self):
        self.assertTrue(Prefilter(settings()).check(raw(title='Hack exposes crypto scam promising guaranteed returns'), NOW).keep)
    def test_unrelated(self):
        self.assertFalse(Prefilter(settings()).check(raw(title='Weekend football scores', content='Match results'), NOW).keep)
    def test_rss_fuller_content(self):
        item = {'title': 'Bitcoin announcement', 'summary': 'Short', 'content': [{'value': '<p>Much longer full article text</p>'}], 'link': '/new'}
        n = RSSSource._entry(item, 'publisher', 'https://feed.example/rss')
        self.assertEqual(n.content, 'Much longer full article text')
        self.assertEqual(n.url, 'https://feed.example/new')
    def test_updated_not_publication(self):
        n = RSSSource._entry({'title': 'Bitcoin announcement', 'updated_parsed': NOW.timetuple()}, 'p', 'https://feed.example/')
        self.assertIsNone(n.published_at)
        self.assertEqual(n.url, '')
    def test_date_only_rss(self):
        n = RSSSource._entry({'title': 'Bitcoin announcement', 'published': '2026-09-08', 'published_parsed': NOW.timetuple()}, 'p', 'https://feed.example/')
        self.assertIsNone(n.published_at)
    def test_rss_utc_tuple(self):
        n = RSSSource._entry({'title': 'Bitcoin announcement', 'published_parsed': NOW.timetuple()}, 'p', 'https://feed.example/')
        self.assertEqual(n.published_at, NOW)
    @unittest.skipIf('feedparser' in STUBS, 'feedparser unavailable: real XML parsing not tested')
    def test_real_rss_xml(self):
        feed = feedparser.parse(b'<rss version="2.0"><channel><title>Test</title><link>https://news.example/</link><description>News</description><item><title>Bitcoin announcement</title><link>https://news.example/a</link><pubDate>Tue, 08 Sep 2026 15:00:00 GMT</pubDate></item></channel></rss>')
        self.assertEqual(RSSSource._entry(feed.entries[0], 'p', 'https://news.example/rss').published_at, NOW)


class ParallelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.source = ParallelSearchSource(settings())
    async def asyncTearDown(self):
        await self.source.close()
    async def replace_client(self, client):
        await self.source.client.aclose()
        self.source.client = client
    async def test_v1_payload(self):
        p = self.source._payload(NOW.replace(tzinfo=timezone.utc))
        self.assertEqual(p['mode'], 'basic')
        self.assertEqual(len(p['search_queries']), 3)
        self.assertEqual(p['advanced_settings']['source_policy']['after_date'], '2026-09-08')
        self.assertEqual(p['advanced_settings']['max_results'], 20)
    async def test_daily_precision(self):
        n = self.source._news(result(), NOW)
        self.assertIsNotNone(n)
        self.assertIsNone(n.published_at)
        self.assertIn('NOT verified', n.content)
        self.assertEqual(n.source, 'parallel:news.example')
    async def test_old_and_future_days(self):
        self.assertIsNone(self.source._news(result(publish_date='2026-09-07'), NOW))
        self.assertIsNone(self.source._news(result(publish_date='2026-09-09'), NOW))
    async def test_midnight_overlap(self):
        self.assertIsNotNone(self.source._news(result(publish_date='2026-09-07'), datetime(2026, 9, 8, 2)))
    async def test_precise_timestamp(self):
        n = self.source._news(result(published_at='2026-09-08T18:30:00+03:30'), NOW)
        self.assertEqual(n.published_at, NOW)
        self.assertIsNone(self.source._news(result(published_at='2026-09-08T08:00:00Z'), NOW))
    async def test_strict_timestamp(self):
        self.source.s.require_published_at = True
        self.assertIsNone(self.source._news(result(), NOW))
    async def test_empty_or_malformed_rows(self):
        for item in [None, 7, [], result(excerpts=[]), result(excerpts=[{}, 8]), result(url='not a url')]:
            self.assertIsNone(self.source._news(item, NOW))
    async def test_excerpts_not_objects(self):
        n = self.source._news(result(excerpts=[{'text': 'One fact'}, None, {'x': 4}, 'One fact', 'Other fact']), NOW)
        self.assertEqual(n.content.count('One fact'), 1)
        self.assertNotIn('None', n.content)
    async def test_exact_duplicate_and_revision(self):
        # Undated fixtures are independent of the clock used by fetch().
        rows = [result(publish_date=None), result(publish_date=None), result(publish_date=None, excerpts=['A changed amount'])]
        self.source._request = AsyncMock(return_value=rows)
        news = [n async for n in self.source.fetch()]
        self.assertEqual(len(news), 2)
    async def test_json_request(self):
        client = Client([Response(body=json.dumps({'results': [result()]}).encode())])
        await self.replace_client(client)
        self.assertEqual(len(await self.source._request({})), 1)
    async def test_long_retry_after_defers(self):
        client = Client([Response(429, headers={'retry-after': '120'})])
        await self.replace_client(client)
        with self.assertRaises(RuntimeError):
            await self.source._request({})
        self.assertEqual(len(client.calls), 1)
        self.assertEqual([n async for n in self.source.fetch()], [])
    async def test_one_retry(self):
        client = Client([Response(503, headers={'retry-after': '0'}), Response(body=b'{"results": []}')])
        await self.replace_client(client)
        self.assertEqual(await self.source._request({}), [])
        self.assertEqual(len(client.calls), 2)
    async def test_auth_not_retried(self):
        client = Client([Response(401)])
        await self.replace_client(client)
        with self.assertRaises(RuntimeError):
            await self.source._request({})
        self.assertEqual(len(client.calls), 1)
    async def test_response_size(self):
        self.source.MAX_BYTES = 10
        await self.replace_client(Client([Response(body=b'x'*11)]))
        with self.assertRaises(ValueError):
            await self.source._request({})
    async def test_cancellation_not_swallowed(self):
        await self.replace_client(Client([asyncio.CancelledError()]))
        with self.assertRaises(asyncio.CancelledError):
            await self.source._request({})


class RSSTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.source = RSSSource(['https://feed.example/rss'])
    async def asyncTearDown(self):
        await self.source.close()
    async def test_commit_after_consumption(self):
        self.source._download = AsyncMock(return_value=(b'fixture', {'If-None-Match': 'v1'}, 'https://feed.example/rss'))
        with patch('app.sources.rss.feedparser.parse', return_value=parsed_feed()):
            it = self.source.fetch()
            await anext(it)
            self.assertEqual(self.source.validators, {})
            await anext(it)
            self.assertEqual(self.source.validators, {})
            with self.assertRaises(StopAsyncIteration):
                await anext(it)
            self.assertEqual(self.source.validators['https://feed.example/rss'], {'If-None-Match': 'v1'})
    async def test_close_does_not_commit(self):
        self.source._download = AsyncMock(return_value=(b'fixture', {'If-None-Match': 'v1'}, 'https://feed.example/rss'))
        with patch('app.sources.rss.feedparser.parse', return_value=parsed_feed()):
            it = self.source.fetch()
            await anext(it)
            await it.aclose()
            self.assertEqual(self.source.validators, {})
    async def test_slow_feed_does_not_block_fast(self):
        self.source.feeds = ['https://slow.example/rss', 'https://fast.example/rss']
        release = asyncio.Event()
        async def download(url):
            if 'slow' in url:
                await release.wait()
            return b'fixture', {}, url
        self.source._download = download
        with patch('app.sources.rss.feedparser.parse', return_value=parsed_feed()):
            it = self.source.fetch()
            try:
                first = await asyncio.wait_for(anext(it), 1)
                self.assertIn('fast.example', first.url)
            finally:
                await it.aclose()
    async def test_concurrency_limit(self):
        self.source.feeds = [f'https://feed{i}.example/rss' for i in range(12)]
        active = maximum = 0
        async def download(url):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            try:
                await asyncio.sleep(0.01)
                return b'fixture', {}, url
            finally:
                active -= 1
        self.source._download = download
        with patch('app.sources.rss.feedparser.parse', return_value=parsed_feed()):
            news = [n async for n in self.source.fetch()]
        self.assertEqual(len(news), 24)
        self.assertLessEqual(maximum, 4)
    async def test_one_bad_entry(self):
        fixture = parsed_feed()
        fixture.entries.insert(0, None)
        self.source._download = AsyncMock(return_value=(b'fixture', {}, 'https://feed.example/rss'))
        with patch('app.sources.rss.feedparser.parse', return_value=fixture):
            self.assertEqual(len([n async for n in self.source.fetch()]), 2)
    async def test_invalid_feed_not_cached(self):
        self.source._download = AsyncMock(return_value=(b'fixture', {'If-None-Match': 'v1'}, 'https://feed.example/rss'))
        fixture = Feed(version='', bozo=False, feed={}, entries=[])
        with patch('app.sources.rss.feedparser.parse', return_value=fixture):
            self.assertEqual([n async for n in self.source.fetch()], [])
        self.assertEqual(self.source.validators, {})
    async def test_304(self):
        await self.source.client.aclose()
        self.source.client = Client([Response(304)])
        self.source.validators['https://feed.example/rss'] = {'If-None-Match': 'v1'}
        self.assertEqual([n async for n in self.source.fetch()], [])
        self.assertEqual(self.source.client.calls[0][1]['headers'], {'If-None-Match': 'v1'})
    async def test_size_limit(self):
        await self.source.client.aclose()
        self.source.MAX_BYTES = 10
        self.source.client = Client([Response(body=b'x'*11)])
        with self.assertRaises(ValueError):
            await self.source._download('https://feed.example/rss')


if __name__ == '__main__':
    unittest.main(verbosity=2)
