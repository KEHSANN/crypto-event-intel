# بازبینی نقدها + اصلاح بخش خبر (news pipeline)

تمام کد پروژه از `project_snapshot.txt` استخراج و اجرا شد. هر نقد را با کد واقعی چک کردم،
بعد فقط مسیر خبر (تشخیص هویت رویداد → تحلیل → سیاست هشدار) را اصلاح کردم.
تست‌های موجود پروژه (۹۴ تست، ۸ تای DB نیازمند `sqlalchemy` skip شد) همه پاس می‌شوند.

---

## ۱) نتیجه بازبینی نقدها

**نقد ۱ (چند Event برای یک حادثه) — درست است.** سه علت مشخص در کد:

1. `event_identity.actors()` فقط `entity`/`target`/`state.affected_protocol` را می‌خواند و بعد یک
   لیست **هارد‌کد شده** (`cronos, tectonic, strategy, bitcoin, ethereum`) را جست‌وجو می‌کرد. پس
   «Blockstream» و «hackers behind Liquid heist» هیچ اشتراکی پیدا نمی‌کردند و `compatible()`
   خروجی `False` می‌داد → Event جدید.
2. `strong_identity()` برای لنگر عددی فقط فیلدهای `*_usd` را با تلورانس **۱٪** مقایسه می‌کرد.
   خبر ۱ عددها را به BTC می‌داد (۴۰۰۰/۳۴۰۰/۶۰۰) و خبر ۲ به دلار (۳۲۰M/۲۷۰M) → هیچ لنگری
   پیدا نمی‌شد و همه‌چیز به cosine ≥ 0.85 روی ۱۵۰۰ کاراکتر متن سپرده می‌شد.
3. پنجره هویت (۲۴ ساعت) از **اولین** مقاله حساب می‌شد؛ خبر پیگیری چند روز بعد (بازگشت وجه،
   کیفرخواست) اصلاً شانس merge نداشت.
   ضمناً `identity_sim_threshold = 0.92` در کانفیگ **هیچ‌جا استفاده نمی‌شود** (کد مرده).

**نقد ۲ (Importance ≠ Price Impact) — درست است.** در `orchestrator._analyze_event`:
`highest = max(MAGNITUDES.index(a['magnitude']))` و شرط `highest >= alert_min_magnitude`.
`event.importance` فقط برای «آیا Heavy اجرا شود» (≥ ۷) استفاده می‌شد و در تصمیم هشدار
هیچ نقشی نداشت. یعنی Importance 9 + magnitude LOW = سکوت کامل.

**نقد ۳ (`LOW` یعنی «بی‌اهمیت» نیست) — درست است، و از آنچه گفتی بدتر.**
در `HEAVY_SYSTEM` نوشته شده «Magnitude labels are qualitative event relevance, NOT a measured
price movement» ولی همان برچسب مستقیم شیر هشدار را می‌بست. بدتر: `apply_policy` برای
حادثه‌های محلی، BTC/ETH را **به‌زور** روی `NEUTRAL/LOW` می‌گذاشت و purchase pause را هم
`LOW` می‌کرد؛ یعنی صداقت لایه policy («انتقال اثبات‌نشده») به «بی‌اهمیت» ترجمه می‌شد.

**نقد ۴ (`assets=[]`) — درست است.** شرط هشدار با `if assets and ...` شروع می‌شد؛ لیست خالی
= هشدار صفر، مهم بودن رویداد هم بی‌اثر. همزمان پرامپت می‌گفت «An empty assets list is valid.
Never manufacture an asset» → پاسخ صادقانه مدل تضمین سکوت بود. هیچ حالت `UNKNOWN` وجود نداشت.

**نقد ۵ (هشدار نباید فقط به Magnitude وابسته باشد) — درست است.** علاوه بر آن دو سیگنال
«اهمیت» که از قبل ساخته می‌شدند ولی **هیچ‌وقت خوانده نمی‌شدند**: `critical_event_types` در کانفیگ
(REGULATION، EXCHANGE_HACK، ETF_APPROVAL…) و `Analysis.is_critical` که ذخیره می‌شد و بس.

**نقد ۶ (NEW/INCREMENTAL/STALE روی Event) — درست است.** `novelty` را مدل Heavy تولید می‌کرد،
در حالی که `Stage0._diff_state` دقیقاً «این خبر چه چیزی اضافه کرد» را حساب می‌کرد و این diff
هیچ‌وقت به تصمیم novelty یا به پرامپت نمی‌رسید.

**نقد ۷ (معماری) — تقریباً همان چیزی است که وجود دارد**؛ Normalize → Event identity →
create/update → analysis → policy از قبل هست. کمبود واقعی، جدا‌بودن Market Impact /
Alert Policy بود که اضافه شد. دو جا با تو موافق نیستم:

- **مرحله «Price Estimate» را اضافه نکردم.** کل پروژه عمداً هیچ برآورد عددی نمی‌دهد
  (`quantitative_status = UNAVAILABLE_NO_CALIBRATED_ESTIMATOR`). افزودن آن بدون
  estimator کالیبره‌شده، فقط عدد جعلی تولید می‌کند.
- **Alert Policy را درخت شرطی نکردم.** با امتیاز وزن‌دار + آستانه پیاده شد؛ هر سیاست جدید
  یک وزن است نه یک شرط جدید (وگرنه چند هفته بعد یک آبشار if می‌شود).

---

## ۲) چیزی که تغییر کرد

### `app/pipeline/event_identity.py` (بازنویسی هسته هویت)
- `actors()` بدون لیست هارد‌کد: توکن‌های «مشخص» از فیلدهای ساخت‌یافته (`Blockstream Liquid` →
  `{blockstream, liquid}`) + فیلتر کلمات عمومی (`hackers, protocol, heist, funds, …`).
- `shared_actors()`: اشتراک ساخت‌یافته + شناسایی یک‌طرفه در متن خبر مقابل. BTC/ETH هرگز
  نمی‌توانند پل دو حادثه بی‌ربط شوند (`NON_BRIDGING_ACTORS`).
- لنگر عددی مستقل از واحد: فیلدهای `*_native` + `native_asset`، تلورانس مبلغ ۸٪ و
  `incident_shares()` که نسبت بازگشت را می‌سنجد (۳۴۰۰/۴۰۰۰ = ۰٫۸۵ ≈ ۲۷۰/۳۲۰ = ۰٫۸۴).
- `in_window()`: مسیر معنایی همان پنجره ۲۴ ساعته؛ مسیر ساخت‌یافته تا
  `event_identity_strong_window_hours` (پیش‌فرض ۱۶۸ ساعت) ادامه می‌دهد، **به شرطی که** حادثه
  همچنان پوشش خبری داشته باشد (خبر جدید حداکثر یک پنجره بعد از آخرین خبر ثبت‌شده).
- ابهام‌زدایی درست شد: هویت ساخت‌یافته بر «شبیه‌بودن» مقدم است؛ فقط دو کاندید ساخت‌یافته
  همزمان به review انسانی می‌روند.
- `article_novelty()` و `material_changes()`: novelty از diff محاسبه می‌شود، نه از مدل.

### `app/pipeline/alert_policy.py` (فایل جدید)
چهار مفهوم جدا، یک امتیاز وزن‌دار:
`score = (importance/2) + type_points + price_impact_points + relevance` سپس `× novelty_factor`
و آستانه‌ها: `≥8 CRITICAL، ≥6 HIGH، ≥4.5 NORMAL، ≥3 LOW`.
- `LOW` فقط امتیاز کم می‌کند، **وتو نمی‌کند**. `UNKNOWN` بین LOW و MEDIUM امتیاز می‌گیرد (نه صفر).
- `asset_scope=UNKNOWN` رویداد را ساکت نمی‌کند.
- `STALE/DUPLICATE` صفر، `ALREADY_PRICED` سقف LOW.
- ضد‌اسپم: خبر پیگیری فقط با «تغییر مادی» یا «ارتقای اولویت نسبت به آخرین هشدار» دوباره
  هشدار می‌دهد (این همان چیزی است که یک حادثه را از ۵ بار زنگ زدن نگه می‌دارد).

### `app/pipeline/impact_policy.py` → `incident-evidence-v2`
- قرارداد JSON جدید: `event_importance` (۱-۱۰)، `asset_scope: KNOWN|UNKNOWN`،
  `price_impact` به‌جای `magnitude` با مقدار مجاز `UNKNOWN` (اسم قدیمی هنوز پذیرفته می‌شود).
- override اسپیل‌اور BTC/ETH و purchase pause فقط **ادعای قیمت** را محدود می‌کند و در
  `policy_notes` صریح نوشته می‌شود که importance را پایین نمی‌آورد.
- لیست خالی assets → `asset_scope=UNKNOWN` + `unknown_asset_note`، نه حذف رویداد.

### `app/pipeline/orchestrator.py`
- شیر هشدار از `MAGNITUDES.index(...)` به `alert_policy.decide(...)` منتقل شد.
- `evidence_action(...)` حالا `critical_event_types` را با آستانه پایین‌تر
  (`critical_min_importance`، پیش‌فرض ۵) می‌خواند؛ آن کانفیگ دیگر مرده نیست.
- `event_novelty()`: نظر مدل فقط برای `STALE/ALREADY_PRICED` وزن دارد؛ بقیه از هویت می‌آید.
- «این بچ چه چیزی اضافه کرد» (`article_novelty` + `material_changes`) صریحاً به پرامپت Heavy می‌رود.
- تصمیم هشدار با کل breakdown در `Analysis.final['alert']` ذخیره و لاگ می‌شود.

### بقیه
- `batch_triage.py`: اسکیمای state با `native_asset`, `stolen_native`, `recovered_native`,
  `unrecovered_native` و دستور صریح «برای هر حادثه امنیتی همیشه `affected_protocol` را پر کن»
  و «هیچ‌وقت کوین را خودت به دلار تبدیل نکن».
- `telegram/formatter.py`: سه خط جدا — `Importance`، `Alert priority (score) | Novelty`،
  و per-asset `Price impact` + خط `Asset exposure: UNKNOWN` وقتی دارایی نامعلوم است.
- `config.py`: `critical_min_importance=5.0`، `alert_min_priority='NORMAL'`،
  `event_identity_strong_window_hours=168` (+ اعتبارسنجی). `alert_min_magnitude` فقط legacy ماند.
- `db/repository.py`: `_last_published_at` برای کاندیدها + `mark_event_alert()` /
  `event_alert_state()` برای منطق ارتقای اولویت.

---

## ۳) اثبات روی همان مثال خودت

```
cycle 1: "Blockstream: hackers stole 4,000 BTC from Liquid"  -> Event #77 [NEW]   alert HIGH   (score 6.9)
cycle 2: "Hackers behind $320M Liquid heist returned $270M"  -> Event #77 [UPDATE] alert NORMAL (score 4.8)
news -> event: {1: (77, NEW), 2: (77, UPDATE)}   events: {77: article_count=2, importance=9}
```
با کد قبلی: دو Event جدا و **هیچ هشداری** (چون BTC magnitude = LOW).

## ۴) اجرا و تست
```
cp -r app tests  <project-root>/        # فایل‌ها drop-in هستند، schema تغییر نکرده
python -m unittest discover -s tests -t .
```
`tests/test_news_pipeline_v2.py` شامل ۲۶ تست است: کیس Liquid، پنجره طولانی، عدم merge پروتکل
متفاوت، ماتریس اولویت هشدار، حالت UNKNOWN و رندر هشدار.

## ۵) کارهای باقی‌مانده (دست نزدم چون بخش خبر نبود)
- `identity_sim_threshold` هنوز کد مرده است: یا حذفش کن یا به‌عنوان آستانه سخت‌گیرانه‌تر
  برای مسیر «فقط معنایی» وصلش کن.
- وزن‌های `TYPE_POINTS` و آستانه‌ها باید با داده واقعی خودت کالیبره شوند؛ عددهای فعلی نقطه شروع‌اند.
- مسیرهای legacy (`stage1..stage5`, `consensus.py`) دست‌نخورده‌اند و همان قرارداد قدیمی
  `magnitude` را دارند.
