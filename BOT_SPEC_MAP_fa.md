# نقشهٔ اسپک → کد (بند به بند)

## ۱. فقط دو نوع کاربر
`app/telegram/plans.py`: `PLANS = ('NORMAL','PRO')` و `normalize_plan()` هر مقدار
ناشناخته (FREE/ELITE/PREMIUM/غلط املایی/None) را به **NORMAL** تبدیل می‌کند؛ یعنی
دسترسی هرگز با یک typo داده نمی‌شود. ستون `bot_users.plan` فقط این دو مقدار را می‌گیرد.
تست: `test_only_two_plans_exist`.

## ۲. منطق نمایش News
`access_policy.classify()` تنها از دو سیگنال واقعی pipeline استفاده می‌کند:
Event Importance و Alert Priority (به‌علاوهٔ فلگ `is_critical` تحلیل‌گر).

* NORMAL: فقط `tier == PUBLIC` را می‌بیند (importance ≤ ceiling و priority ≤ ceiling).
* PRO: `visible_tiers()` هر دو tier را برمی‌گرداند → همهٔ اخبار + Full Analysis.
* برای NORMAL، ردیف‌های PRO_ONLY فقط به‌صورت **شمارش** برگردانده می‌شوند
  (`news_feed(locked_tier=...)`) و متن آن‌ها اصلاً از DB خوانده نمی‌شود؛ در UI به شکل
  `🔒 Important event available for PRO users` دیده می‌شود.
* لایهٔ دوم محافظت: `BotService.public_projection()` قبل از رندر، فیلدهای تحلیلی را حذف
  می‌کند تا حتی یک باگ رندر هم چیزی لو ندهد.
تست‌ها: `test_normal_sees_low_importance_only`, `test_pro_sees_every_tier`,
`test_normal_feed_shows_a_teaser_without_any_content`, `test_normal_cannot_open_a_pro_only_event`.

## ۳ و ۱۳. News Tier با Event Importance/Price Impact قاطی نمی‌شود
`EventAccess` هر سه مفهوم را جدا نگه می‌دارد: `importance`, `alert_priority`,
`price_impact` (فقط برای نمایش) و `tier` (دسترسی). در `classify()` هیچ‌جا
`price_impact` در شرط gate استفاده نشده است. مثال دقیق اسپک تست شده است:
`importance=8 + price_impact=LOW + priority=HIGH` → NORMAL: hidden، PRO: visible.
تست‌ها: `test_importance_eight_with_low_price_impact_stays_pro_only`,
`test_price_impact_never_changes_access` (هر پنج مقدار price impact، همان tier).

## ۴. Access Policy مرکزی و configurable
یک فایل، یک تابع: `access_policy.classify()`.
آستانه‌ها در `AccessThresholds.from_settings(settings)` از config می‌آیند:
`BOT_NORMAL_MAX_IMPORTANCE`, `BOT_NORMAL_MAX_PRIORITY`, `BOT_NORMAL_LOCKED_TEASER`,
`BOT_CRITICAL_ALERTS_FOR_NORMAL`, `BOT_CRITICAL_ALERT_MIN_PRIORITY`.
مقدار پیش‌فرض hardcode نشده: `min(CRITICAL_MIN_IMPORTANCE, HEAVY_MIN_IMPORTANCE)`
(= 5.0 با تنظیمات فعلی). `alignment_notes()` هنگام بوت اگر آستانه‌ها با
`ALERT_MIN_PRIORITY` / `HEAVY_MIN_IMPORTANCE` ناسازگار باشند warning می‌دهد.
NORMAL: بدون critical/high، بدون Full Analysis، بدون advanced details.
PRO: همهٔ tierها + Full Analysis + real-time + advanced intelligence.

## ۵. PRO Features
* **Real-time Intelligence** → `dispatcher.AlertDispatcher.run()` (حلقهٔ مستقل،
  `BOT_DISPATCH_INTERVAL_SECONDS`، پیش‌فرض ۲۰ ثانیه) + task جداگانه در `main.py`.
* **Search** → `bot_repository.search()` روی News/Events/Assets/Sources، فیلترشده با tier در SQL.
* **Watchlist** → جدول `bot_watchlist` با kindهای ASSET/EVENT/PROJECT/INSTITUTION/SOURCE/TYPE.
* **Full Analysis** → `views.full_analysis()` شامل Importance, Alert Priority, Novelty,
  Asset Exposure, Price Impact, Mechanism, Risks, Evidence, Sources (+ cross-check notes).
* **Related Events** → از متد موجود `repository_base.related_events()` استفاده شد (بازنویسی نشد).
* **Custom Filters** → `bot_user_preferences` + `/filters assets= types= min=` با شورتکات‌های
  security/regulation/etf/institutional/macro.
* **Advanced Intelligence** → `/intel` روی `intelligence_summary()`.
* **Critical Alerts** → بند ۶.

## ۶. Critical Alert به‌عنوان Message
هر رویدادی که Alert Policy آن را `CRITICAL` کند (یا `heavy.is_critical` باشد) در
`bot_alert_delivery` صف می‌شود و dispatcher آن را با `views.critical_alert()` می‌فرستد؛
دقیقاً با همان چیدمان اسپک (🚨 CRITICAL EVENT / 🧠 NeuroPulse / نوع رویداد / عنوان /
خط جداکننده / Importance / Priority / Novelty / Why it matters / Key Risks / Sources /
Detected) و دکمه‌های `🔎 Full Analysis`, `🌐 Sources`, `👁 Watch Event`.
این مسیر مستقل از News است و منتظر ورود کاربر نمی‌ماند.
تست: `test_critical_event_is_pushed_as_a_telegram_message`.

## ۷. چه کسی Critical می‌گیرد
`access_policy.critical_recipient_plans()` + `should_push()`:
* پیش‌فرض: فقط PRO.
* `BOT_CRITICAL_ALERTS_FOR_NORMAL=true` → NORMAL هم پیام Critical می‌گیرد، اما بدنهٔ پیام
  برای NORMAL بدون Key Risks و بدون دکمهٔ Full Analysis رندر می‌شود.
* PRO می‌تواند `min_priority` شخصی داشته باشد؛ حتی با real-time خاموش، CRITICAL می‌رسد.
تست‌ها: `test_critical_recipients_are_configurable`, `test_push_eligibility`,
`test_normal_critical_push_hides_pro_detail_when_enabled`.

## ۸. Channel Membership
`BOT_REQUIRE_CHANNEL=true/false`. بررسی از طریق Telegram API با `getChatMember`
(`membership.MembershipChecker`) و کش کوتاه‌مدت در `bot_channel_membership`
(`BOT_MEMBERSHIP_TTL_SECONDS`). Adminها مستثنا هستند. خطای شبکه **دسترسی نمی‌دهد**.
پیام و دکمه‌ها: `📢 Channel Membership Required` + `📢 Join Channel` + `✅ Check Membership`.
تست‌ها: سه حالت off / on+member / on+non-member + admin exempt + failure.

## ۹. User Dashboard
`keyboards.NORMAL_MENU` و `keyboards.PRO_MENU` مو‌به‌مو مطابق اسپک؛ دکمهٔ Admin فقط برای
adminها append می‌شود. تست: `test_dashboards_match_the_specification`.

## ۱۰. Admin Panel
`app/telegram/admin.py`. مجوز **فقط** از `TELEGRAM_ADMIN_IDS` (هرگز از DB) و در هر action
دوباره چک می‌شود. بخش‌ها: 👥 Users، 💳 PRO Users، 📡 Live System، 🤖 AI Models، 📰 Events،
🔔 Alerts، 📜 Logs، 📊 Analytics. مدیریت کاربر: Normal↔PRO، Extend، Expire، Ban/Unban،
View activity. برای کاربر غیرادمین پاسخ عمداً `❓ Unknown command.` است تا وجود پنل لو نرود
و تلاش در `bot_logs` ثبت می‌شود. هیچ عدد ساختگی نمایش داده نمی‌شود: همه از DB/Router
خوانده می‌شود و اگر accuracy وجود نداشته باشد «unknown» گفته می‌شود نه صفر.

## ۱۱. Subscription
`bot_subscriptions`: plan (فقط PRO)، status (ACTIVE/EXPIRED/CANCELLED)، activated_at،
expires_at، reference (اطلاعات پرداخت در صورت وجود)، granted_by، notes.
NORMAL هیچ رکوردی لازم ندارد (نبودِ اشتراک = حساب پیش‌فرض). انقضا **در لحظهٔ خواندن**
اعمال می‌شود (`_snapshot`)، پس یک PRO منقضی‌شده حتی بدون cron هم دسترسی ندارد.
`BOT_PRO_DEFAULT_DAYS` قابل تنظیم است.

## ۱۲. Sticker / UX
`stickers.py`: CRITICAL 🚨، HIGH 🔥، NORMAL 🟡، Security 🔐، Regulation ⚖️،
Institutional 🏦/🏢، Bullish 🚀، Bearish 🔻. حداکثر **یک** sticker در هر alert
(priority اولویت دارد)، به‌صورت پیش‌فرض خاموش و کاملاً configurable
(`BOT_STICKERS_ENABLED`, `BOT_STICKER_*`). کاربر هم می‌تواند در Settings خاموش کند.

## ۱۴. Anti-spam
`antispam.material_fingerprint()` روی priority + bucket اهمیت (۰.۵) + is_critical +
status + novelty + مجموعهٔ material_changes. timestamp/article_count/analysis_id عمداً
حذف شده‌اند تا هر re-crawl «خبر جدید» شمرده نشود. قواعد:
same → suppress، material update → UPDATE، priority upgrade → ESCALATION،
critical + update → CRITICAL_UPDATE.
دوام و idempotency با `UNIQUE(user_id, event_id, fingerprint)` روی `bot_alert_delivery`
تأمین می‌شود؛ replay بعد از crash دوباره نمی‌فرستد.
تست‌ها: `test_same_event_is_not_delivered_twice`, `test_material_update_and_escalation_notify`,
`test_dispatch_is_idempotent_across_replays`, `test_fingerprint_ignores_volatile_noise`.

## ۱۵. Security
* authorization سمت سرور: هر خواندن از `BotService` رد می‌شود و plan از DB دوباره
  محاسبه می‌شود؛ فیلتر tier در SQL است نه در UI.
* admin authorization: فقط `TELEGRAM_ADMIN_IDS`، در هر callback مجدد.
* subscription authorization: انقضا در لحظهٔ خواندن + یک بار دیگر در لحظهٔ ارسال alert.
* callback authorization: payload با HMAC (کلید مشتق از bot token) امضا و whitelist
  action دارد؛ payload جعلی اجرا نمی‌شود. امضا جای مجوز را نمی‌گیرد، فقط tamper را می‌بندد.
* cross-user leakage: همهٔ query‌ها به `user_id` جاری مقید هستند؛ NORMAL هرگز متن PRO_ONLY
  را حتی در حافظه نمی‌گیرد.
* rate limiting: token bucket per user (`BOT_RATE_LIMIT_PER_MINUTE`).
* channel membership: server-side.
* secrets: نه در UI، نه در log (`redaction.py`)، نه در DB. در پنل AI Models فقط index و
  available بودن کلیدها نشان داده می‌شود، هرگز مقدار کلید.
* system health واقعی است (شمارش زندهٔ DB/queue/router)، هیچ متن ثابت «همه چیز سالم است».
* پیام خطا به کاربر هرگز stack trace یا نوع exception ندارد.

## ۱۶. Compatibility
هیچ‌کدام از این‌ها تغییر نکرد: RSS، Ingestor، Event Identity، Stage0، Heavy Analysis،
Alert Policy، Provider Router، impact_policy، formatter.py، models.py، repository.py،
repository_base.py. تلگرام از همان Event/Analysis/Alert موجود استفاده می‌کند:
* `access_policy.classify_pipeline_output()` روی خروجی `impact_policy.apply_policy` و
  `alert_policy.AlertDecision.as_dict()` کار می‌کند.
* رتبه‌بندی priority از `alert_policy.PRIORITIES/rank` گرفته می‌شود (کپی نشده).
* guard عددی متن از `impact_policy.qualitative_text` استفاده می‌کند (کپی نشده).
* `related_events` و `performance_report` و `stats/batch_stats` موجود دوباره ساخته نشدند.
* `TelegramBot.send_alert(text)` با همان امضا حفظ شد تا outbox خبری pipeline دست‌نخورده کار کند،
  و دستورات اپراتور `/status /stats /performance /last /keys` با همان محدودیت alert chat ماندند.
تنها تغییر در orchestrator دو فراخوانی additive و ایمن (`_project_access`) است که در
try/except است و هرگز نمی‌تواند تحلیل را fail کند.

## ۱۷. Database
اول schema فعلی بررسی شد؛ هیچ جدول یا ستونی حذف/تغییر نشد. جدول‌های افزوده:
`bot_users`, `bot_subscriptions`, `bot_user_preferences`, `bot_watchlist`, `bot_logs`,
`bot_alert_delivery`, `bot_channel_membership` و یک **index مشتق** به نام
`bot_event_access`. آخری داده تکراری نیست: متن خبر/تحلیل/منابع همان‌جا در `events` و
`analyses` می‌ماند و این جدول فقط (importance, alert_priority, tier, fingerprint) را نگه
می‌دارد تا فیلتر دسترسی در SQL انجام شود. مقدار آن همیشه از خروجی pipeline بازتولید
می‌شود و دستی ویرایش نمی‌شود.
Migration: `BotDatabase.ensure_bot_schema()` فقط جدول/ستون **اضافه** می‌کند
(`ALTER TABLE ADD COLUMN`)، هر بار بوت idempotent است، و برای رویدادهای قدیمی
`backfill_event_access()` از Analysis ذخیره‌شده استفاده می‌کند.

## ۱۸. Testing
`tests/test_bot_policy.py` (بدون DB و بدون تلگرام، ۴۰+ تست) و
`tests/test_bot_repository.py` (سطح SQL، نیازمند SQLAlchemy). پوشش:
NORMAL (low visible / medium-high-critical hidden)، PRO (همه visible)،
importance=8 + price impact=LOW (NORMAL نمی‌بیند، PRO می‌بیند)، تولید پیام Critical،
anti-spam (تکراری نه / material update بله)، سه حالت Channel، و Admin (رد برای کاربر
عادی و PRO، قبول برای admin id).

## ۱۹. مهم‌ترین نکته
هیچ برچسب دستی وجود ندارد. جست‌وجو کنید: در کل پکیج نه `is_premium` هست و نه
`PREMIUM = true`. مسیر تصمیم دقیقاً این است:

```
RSS → Ingestor → Stage0/Identity → Heavy Analysis (AI)
      → event_importance
      → Alert Policy → priority (LOW/NORMAL/HIGH/CRITICAL)
      → access_policy.classify() → PUBLIC | PRO_ONLY
      → NORMAL: فقط PUBLIC   |   PRO: همه + Full Analysis
      → CRITICAL: پیام فوری تلگرام (dispatcher)
```
