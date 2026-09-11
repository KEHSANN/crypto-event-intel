# NeuroPulse — بازطراحی کامل بخش Telegram

> نسخه: `telegram-product-v2` · تاریخ: 2026-09-09
> کل کد پروژه از `project_snapshot.txt` بازسازی و اجرا شد؛ قبل از هر تغییری معماری فعلی خوانده شد.
> **هیچ بخشی از pipeline تحلیل خبر، Event Identity، Alert Policy، Impact Policy یا Provider Router تغییر نکرده است.**

---

## ۰) معماری فعلی که قبل از کدزدن بررسی شد

جریان واقعی Alert در کد فعلی:

```
Sources (RSS / Parallel / TG channels)
  → Prefilter → Database.enqueue_news (batch_jobs)
  → BatchTriage → embeddings → Stage0 (event_identity) → assign_batch_event
  → evidence_action() → HeavyAnalysis
  → alert_policy.decide()            ← تصمیم ارسال/priority
  → format_alert()                    ← متن
  → finalize_batch_event(..., alert_text)  → جدول alert_outbox
  → Ingestor.poll_once() → Pipeline.flush_alerts() → db.due_alerts()
  → TelegramBot.send_alert(text) → db.finish_alert(id, sent)   ← retry/backoff
```

نکات کلیدی معماری که رعایت شدند:

- `AlertOutbox` تنها منبع تولید Alert است و `finish_alert` بر اساس **مقدار برگشتی `send_alert`** وضعیت retry را می‌سازد؛ پس امضا و معنای `send_alert(text) -> bool` حفظ شد.
- `Analysis.final` شامل کلید `alert` (خروجی `alert_policy.decide().as_dict()`) است → همین payload برای مسیریابی per-user استفاده شد و **هیچ داده‌ای duplicate نشد**.
- `Base.metadata.create_all()` داخل `Database.__init__` اجرا می‌شود → جدول‌های جدید فقط additive اضافه شدند.
- `ModelVote` (stage / model_name / ok / latency_ms) وجود دارد → پنل «AI Model Monitoring» از داده واقعی ساخته شد، نه fake.
- `LLMRouter.status()` قبلاً کلیدها را redact می‌کند → پنل Key Status روی همان بنا شد.

### مشکلات معماری‌ای که پیدا شد (و رفع شد)

| # | مشکل | وضعیت |
|---|------|-------|
| 1 | Bot فقط یک broadcaster یک‌طرفه بود: هیچ مدل User/Subscription وجود نداشت | ✅ جدول‌های `bot_users` / `bot_subscriptions` / `bot_plans` |
| 2 | هیچ Inline Keyboard و CallbackQuery نبود؛ همه چیز command | ✅ ناوبری stateful با callback namespaced |
| 3 | مجوز دسترسی = «برابری chat_id با TELEGRAM_ALERT_CHAT_ID» (بدون تفکیک Admin/User) | ✅ `TELEGRAM_ADMIN_IDS` + بررسی server-side در هر entry point |
| 4 | `bot.py` یک فایل تک‌تکه با handlerهای غول | ✅ پکیج ماژولار ۱۷ فایلی + UI text جدا از business logic |
| 5 | متن Alert خام و بدون hierarchy بصری | ✅ رندر premium با severity/type emoji سمانتیک |
| 6 | هیچ rate limiting، هیچ error handler سراسری، هر exception ممکن بود handler را بترکاند | ✅ token bucket + `add_error_handler` + try/except در همه مسیرها |
| 7 | هیچ راهی برای دیدن Log/Model/Queue از داخل تلگرام | ✅ پنل ادمین: Live System / Models / Keys / Logs / Alerts / Analytics |
| 8 | `formatter.py` تنها مصرف‌کننده‌ی UI بود و مستقیم از orchestrator import می‌شد | ✅ `formatter.py` به‌صورت shim حفظ شد (backward-compatible) |

---

## ۱) چه فایل‌هایی تغییر کردند؟ (فقط ۳ فایل، همه داخل `app/telegram/`)

| فایل | تغییر |
|------|-------|
| `app/telegram/bot.py` | بازنویسی کامل. `TelegramBot(settings, db, router)` / `start()` / `stop()` / `send_alert(text)` و commandهای legacy (`/status /stats /performance /last /keys`) حفظ شدند. |
| `app/telegram/formatter.py` | تبدیل به shim: `from .formatters import format_alert, DIRECTIONS`. مسیر import قدیمی (`orchestrator` و `tests/test_regressions.py`) دست‌نخورده کار می‌کند. |
| `app/telegram/__init__.py` | خالی بود → export تنبل (`TelegramBot`, `BotConfig`) تا importِ ماژول‌های pure نیازی به python-telegram-bot/SQLAlchemy نداشته باشد. |

خروجی `diff` نسبت به snapshot اصلی: **دقیقاً همین ۳ فایل** تفاوت دارند. `app/pipeline/*`، `app/db/*`، `app/providers/*`، `app/sources/*`، `app/feedback/*`، `app/config.py`، `app/logger.py` و `main.py` بایت‌به‌بایت یکسان‌اند.

## ۲) چه فایل‌هایی اضافه شدند؟

```
app/telegram/
├── config.py         BotConfig: پلن‌ها، فلگ‌ها، sticker map، admin ids (همه از env)
├── models.py         ۹ جدول جدید bot_* (additive)
├── repo.py           BotRepository؛ نوشتن فقط روی bot_*، خواندن read-only از pipeline
├── auth.py           admin identity، rate limiter، callback/feature authorization
├── callbacks.py      pack/parse با namespace + اعتبارسنجی (سقف ۶۴ بایت تلگرام)
├── keyboards.py      layoutها به‌صورت data خالص + markup() تنبل
├── formatters.py     رندر Alert + تمام صفحه‌های User/Admin
├── formatter.py       (shim سازگاری)
├── stickers.py       انتخاب slot سمانتیک، حداکثر ۱ استیکر، قابل خاموش‌کردن
├── subscription.py   state پلن، entitlement، route_alert (تصمیم per-user)
├── delivery.py       fan-out پایدار + worker ارسال با retry/backoff
├── monitor.py        وضعیت واقعی سیستم/مدل‌ها/کلیدها/صف
├── logbus.py         هندلر لاگ حلقه‌ای + redaction + نگه‌داشت سقف رکورد
├── security.py       redact/scrub/safe_error
└── handlers/
    ├── __init__.py   ثبت command‌ها + dispatcher واحد callback + error handler
    ├── base.py       Ctx، گاردها، render/answer ایمن
    ├── user.py       Dashboard / Alerts / Event / Search / Watchlist / Settings / Subscription / Help
    └── admin.py      کل پنل مدیریت
scripts/init_bot_schema.py     ساخت/بررسی جدول‌های bot_* (idempotent)
.env.telegram.example          مستند همه‌ی متغیرهای جدید (بدون هیچ مقدار واقعی)
EXAMPLE_TELEGRAM_UI.txt        خروجی واقعی رندرشده‌ی ۲۱ صفحه‌ی Bot
tests/test_bot_callbacks.py    · test_bot_auth.py · test_bot_subscription.py
tests/test_bot_formatters.py   · test_bot_keyboards.py · test_bot_stickers.py
tests/test_bot_security.py     · test_bot_monitor.py
TELEGRAM_REDESIGN_REPORT_fa.md همین گزارش
```

## ۳) چه جدول‌هایی اضافه/تغییر کردند؟

**هیچ جدول یا ستون موجودی تغییر نکرد.** ۹ جدول جدید (همه با prefix `bot_`):

| جدول | نقش |
|------|-----|
| `bot_users` | هویت + وضعیت + پلن: `telegram_user_id, username, first_name, status, plan, subscription_started_at, subscription_expires_at, created_at, last_seen_at, alerts_enabled, preferred_assets, preferred_event_types, min_priority, regions, language, alerts_received` |
| `bot_subscriptions` | تاریخچه‌ی هر grant/renewal (plan, amount, source, started_at, expires_at, created_by) |
| `bot_alert_preferences` | تنظیمات پیشرفته (watchlist_alerts، quiet hours، سقف روزانه‌ی سفارشی، novelty filter) |
| `bot_user_preferences` | key/value برای toggleهای آینده بدون migration |
| `bot_watchlists` | ASSET / EVENT / KEYWORD + شمارش hit |
| `bot_admin_actions` | audit trail هر تغییر ادمین |
| `bot_logs` | دنباله‌ی لاگ برای نمایش داخل تلگرام (بعد از redaction) |
| `bot_alert_deliveries` | ارسال per-user (status/attempts/due_at) — پایدار و retryable |
| `bot_plans` | محدودیت پلن‌ها در دیتابیس (seed از config، قابل تغییر توسط ادمین) |

Event/Analysis/News هیچ‌جا کپی نشدند؛ همه‌ی هوشمندی از جدول‌های موجود **خوانده** می‌شود.

## ۴) User Panel چه امکاناتی دارد؟

- 🏠 **Dashboard**: وضعیت واقعی سیستم، آخرین آپدیت، تعداد alert امروز، badge اشتراک، هشدار انقضا.
- 📰 **Latest Alerts** و 🔥 **Critical Events** با pagination.
- 📊 **Market Overview**: شمارش رویداد/alert ۲۴ ساعت، تفکیک priority و دسته‌بندی، مهم‌ترین رویدادها.
- 🔎 **Search Events** (PRO+): جست‌وجو روی Event، خبر و source.
- 📈 **Watchlist** (PRO+): ticker / entity / keyword؛ match آن‌ها فیلتر priority را دور می‌زند (اما سقف روزانه را نه).
- 🧠 **Event view** در سه بخش: Overview / Full Analysis (با Read-more) / Sources.
- ⚙️ **Settings**: روشن‌خاموش Alert، Assets (₿/Ξ/Stablecoins/Other)، Event Types (۸ دسته)، Minimum Priority، Regions (ELITE)، Language، Advanced.
- 💳 **Subscription**: پلن، وضعیت، انقضا، روزهای مانده، مقایسه‌ی FREE/PRO/ELITE.
- ❓ **Help**: دامنه‌ی پوشش + توضیح صریح **Importance ≠ Price Impact**.
- همه‌ی ناوبری Inline است؛ تایپ command اجباری نیست (`/start` کافی است).

## ۵) Admin Panel چه امکاناتی دارد؟

`🛡️ NeuroPulse Admin` → `👥 Users · 💳 Subscriptions · 📡 Live System · 🤖 AI Models · 📰 Events · 🔔 Alerts · 📜 Logs · 📊 Analytics · ⚙️ System`

- **Users**: total/active/expired/banned + تفکیک پلن؛ فیلترهای All/Active/Paid/Expiring/Banned/Search؛ پروفایل کاربر (Change Plan، Extend ۷/۳۰/۹۰ روز، Ban/Unban، Alerts، Activity).
- **Paying Customers**: paid users، MRR (از پرداخت‌های ثبت‌شده، وگرنه از list price پلن‌ها)، active subscriptions، expiring ≤۷ روز، expired + لیست صفحه‌بندی‌شده.
- **Live System**: Bot / Ingestion / Pipeline / Telegram / Database / هر Provider، مدل جاری، آخرین خبر/رویداد/alert، عمق صف `batch_jobs`، وضعیت `alert_outbox`، بودجه‌ی HTTP این سایکل. همه از **timestampهای واقعی**.
- **AI Models**: تفکیک FINAL / STAGE / TRIAGE / EMBEDDING با Requests / Success / Errors / Avg latency از `model_votes` (۲۴ ساعت) و تشخیص cooldown مدل.
- **Key Status**: فقط `Key #1 🟢 Available` / `Key #2 🟡 Cooldown` — هیچ کلید، تکه‌ی کلید یا body خطای provider نمایش داده نمی‌شود.
- **Events**: لیست رویدادها با importance/articles/alerts + جزئیات هر رویداد.
- **Alert Monitor**: Sent/Failed/Pending امروز، تفکیک Critical/High/Normal، وضعیت outbox و fan-out، آخرین alertها.
- **Logs**: فیلتر Errors/Warnings/Success/AI/Telegram/Sources + pagination (لاگ‌ها redact شده ذخیره می‌شوند).
- **Analytics** و **System** (پارامترهای اجرایی، پلن‌ها، وضعیت sticker/fan-out/broadcast).
- ورود کاربر عادی به namespace `admin:` غیرممکن است: dispatcher رد می‌کند و هر handler دوباره server-side چک می‌کند (defence in depth) و تلاش غیرمجاز log می‌شود.

## ۶) چه تست‌هایی اجرا شدند؟

`155 تست` اجرا شد: **۰ failure، ۰ error، ۸ skip** (آن ۸ تست به `sqlalchemy` نیاز دارند که در محیط اجرای من نصب نیست).

- **۶۸ تست موجود پروژه** (`test_regressions`, `test_review`, `test_identity_negatives`, `test_summary_guard`) بدون تغییر پاس می‌شوند → یعنی قرارداد `format_alert` و کل pipeline سالم است.
- **۸۷ تست جدید**:
  - `test_bot_callbacks` (۸): namespace، roundtrip، sanitize آرگومان، سقف ۶۴ بایت، رد callback بدشکل/stale، clamp عددی.
  - `test_bot_auth` (۱۰): admin فقط از config، سازگاری alert chat خصوصی، بلاک کردن namespace ادمین، banned، feature gate، ownership، rate limit (burst/throttle/recover/جدا بودن کاربران).
  - `test_bot_subscription` (۲۲): state (active/expired/free/ISO date)، fallback پلن منقضی به FREE، گروه‌بندی asset/event، realtime vs delay، سقف روزانه، فیلترها، اینکه کاربر نمی‌تواند floor پلن را شل کند، bypass واچ‌لیست، badge.
  - `test_bot_formatters` (۲۲): سلسله‌مراتب severity، جدا بودن Importance/Impact/Priority، ممنوعیت agreement جعلی و leak درصد، escape HTML، سقف UTF-16، لینک منابع، envelope مسیریابی، pagination، Read-more، مقاوم بودن همه‌ی صفحه‌های ادمین به داده‌ی خالی، escape ورودی کاربر.
  - `test_bot_keyboards` (۹): parse شدن هر دکمه، قفل خوردن featureهای FREE، فلش‌های pager، محدود بودن دکمه‌های ادمین به namespace مجاز، scope بودن حذف واچ‌لیست به id.
  - `test_bot_stickers` (۸): فقط رویدادهای مهم، انتخاب سمانتیک slot، خاموش بودن پیش‌فرض، نبود crash با file_id غایب، نبود هیچ id هاردکدشده.
  - `test_bot_security` + logbus (۱۲): redact توکن تلگرام/کلیدهای Groq/NVIDIA/OpenAI/Google، حذف کلیدهای configured، scrub mapping، safe_error، هیچ‌وقت raise نکردن، دسته‌بندی لاگ، bounded بودن بافر، نادیده‌گرفتن لاگ‌های sqlalchemy.
  - `test_bot_monitor` (۳): استخراج سلامت از timestamp واقعی (`UNKNOWN` وقتی داده نیست، نه `OK`).

اجرای تست:

```bash
pytest -q                     # یا:
python -m unittest discover -s tests -t . -p "test_*.py"
```

تست‌های نیازمند شبکه/تلگرام اجرا نشدند (بدون token و بدون اینترنت در محیط من). ماژول‌های pure عمداً هیچ import سنگینی ندارند تا همین تست‌ها همه‌جا اجرا شوند.

## ۷) چه چیزهایی باقی مانده؟

1. **پرداخت واقعی**: `bot_subscriptions.amount/source` آماده است، اما درگاه (Telegram Stars / کریپتو / Stripe) وصل نیست؛ الان فقط grant دستی ادمین. MRR اگر پرداختی ثبت نشده باشد از list price تخمین می‌زند (در UI برچسب `basis` را نشان می‌دهد).
2. **زبان فارسی UI**: کلید `language` ذخیره و انتخاب می‌شود، ولی متن‌ها فعلاً انگلیسی‌اند (i18n نیاز به فایل ترجمه دارد).
3. **Regions**: فیلتر ذخیره می‌شود اما pipeline فعلاً فیلد region روی Event تولید نمی‌کند؛ تا آن موقع در مسیریابی اعمال نمی‌شود (عمداً، تا alert بی‌دلیل حذف نشود).
4. **Quiet hours / novelty filter**: ستون‌هایشان ساخته شده، UI و اعمالشان مرحله‌ی بعد.
5. **استیکرها**: باید یک بار file_id واقعی را در env بگذارید (`/start` روی @Stickers یا فوروارد به @RawDataBot)؛ تا آن زمان سیستم خاموش و بی‌خطر است.
6. **fan-out در مقیاس بزرگ**: صف پایدار است، اما بالای چند هزار کاربر بهتر است `sent_today` را batch کنید یا worker را جدا اجرا کنید.
7. تست‌های DB (۸ مورد skip شده) و یک تست end-to-end واقعی تلگرام باید در محیط خودت با `sqlalchemy` و token اجرا شوند.

## ۸) چگونه Bot را اجرا کنم؟

```bash
pip install -r requirements.txt

# ۱) env را کامل کن (از .env.telegram.example کپی کن)
#    TELEGRAM_BOT_TOKEN=...
#    TELEGRAM_ALERT_CHAT_ID=...
#    TELEGRAM_ADMIN_IDS=<user id خودت>

# ۲) (اختیاری) جدول‌ها را قبل از اجرا بساز/چک کن
python scripts/init_bot_schema.py            # ساخت + seed پلن‌ها
python scripts/init_bot_schema.py --check    # فقط گزارش، بدون نوشتن

# ۳) اجرای عادی سیستم (همان دستور قبلی، بدون تغییر)
python main.py
```

سپس در تلگرام: `/start` → داشبورد. اگر id خودت را در `TELEGRAM_ADMIN_IDS` نگذاشته‌ای، اول `/myid` بزن و id را در env بگذار و ری‌استارت کن؛ بعد `/admin`.

## ۹) آیا migration لازم است؟

**نه به‌صورت دستی.** تغییر schema کاملاً additive است و `Base.metadata.create_all()` (که همین حالا در `Database.__init__` صدا زده می‌شود) جدول‌های جدید را می‌سازد. برای اطمینان، `BotRepository.ensure_schema()` هم در startup فقط جدول‌های **غایب** `bot_*` را با `checkfirst=True` می‌سازد؛ پس ترتیب import هم مهم نیست.

- هیچ `ALTER`، `DROP` یا backfill اجرا نمی‌شود.
- داده‌ی تاریخی News/Event/Analysis/Prediction دست نمی‌خورد.
- rollback: کافی است به `bot.py`/`formatter.py`/`__init__.py` قبلی برگردی؛ جدول‌های `bot_*` بی‌استفاده باقی می‌مانند (حذفشان اجباری نیست).
- توصیه: قبل از اولین اجرا یک کپی از `data/crypto_intel.db` بگیر.

## ۱۰) آیا هیچ بخشی از pipeline اصلی تغییر کرده است؟

**خیر.** `diff` کل درخت نسبت به snapshot ورودی فقط سه فایل داخل `app/telegram/` را نشان می‌دهد. مشخصاً:

- `app/pipeline/alert_policy.py`، `event_identity.py`، `impact_policy.py`، `orchestrator.py`، `stage*.py`، `consensus.py`، `final_nvidia.py` → بدون تغییر.
- `app/providers/router.py`، `key_pool.py`، `gemini.py`، `openai_compat.py` → بدون تغییر.
- `app/db/models.py`، `repository.py`، `repository_base.py`، `app/config.py`، `main.py` → بدون تغییر.

جریان `Event → Analysis → Alert Policy → AlertOutbox → Telegram` دست‌نخورده است. `Pipeline.flush_alerts()` همان `bot.send_alert(row.text)` را صدا می‌زند؛ چون خودِ Bot با `repo.alert_meta_for_text()` پاکت مسیریابی را از `alert_outbox → analyses` بازیابی می‌کند، **نیازی به تغییر امضای تابع یا orchestrator نبود**.

نکته‌ی مهم درباره‌ی retry: نتیجه‌ی برگشتی `send_alert` هنوز فقط با ارسال به کانال تعیین می‌شود (اگر `BOT_BROADCAST_TO_CHANNEL` روشن باشد)؛ خطای fan-out هرگز باعث `dead` شدن رکورد outbox نمی‌شود. اگر کانالی تنظیم نشده باشد (`TELEGRAM_ALERT_CHAT_ID` خالی یا broadcast خاموش)، موفقیت = «حداقل یک delivery در صف قرار گرفت» — قبلاً در این حالت `False` برمی‌گشت و alert تا ابد retry می‌شد.

---

## پیوست: قواعدی که در پیاده‌سازی رعایت شد

- **هیچ secret در کد نیست**: توکن/کلید/sticker id فقط از env؛ `security.redact()` روی هر متن قبل از log یا نمایش؛ پنل Key Status هیچ تکه‌ی کلیدی نشان نمی‌دهد.
- **Error handling**: `add_error_handler` سراسری، try/except در delivery/monitor/logbus، پاسخ کوتاه `⚠️ Something went wrong. Try again.` به کاربر و ثبت در لاگ ادمین؛ callback منقضی → `⌛ This menu expired.`؛ رکورد غایب، اشتراک منقضی، ادمین غیرمجاز، callback بدشکل و خطای Telegram API جداگانه مدیریت شده‌اند؛ کاربری که Bot را block کرده `BLOCKED` می‌شود و صفش پاک می‌شود.
- **Security**: admin server-side، اعتبارسنجی هر پارامتر callback، محدودیت طول callback، rate limiting، جلوگیری از دسترسی به داده‌ی کاربر دیگر (حذف watchlist با `user_id` در همان query)، ممنوعیت spoof کردن callback ادمین.
- **UX**: پیام‌های کوتاه، hierarchy ثابت، emoji سمانتیک، حداکثر یک استیکر، pagination و Read-more برای متن بلند، رعایت سقف UTF-16 تلگرام بدون بریدن تگ HTML.
