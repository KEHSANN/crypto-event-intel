# NeuroPulse — بازطراحی Telegram Subsystem

این پکیج فقط شامل فایل‌های **جدید و تغییر‌یافته** است. ساختار پوشه‌ها عیناً همان پروژه است؛
فایل‌ها را روی ریشهٔ `crypto-event-intel` کپی کنید (overwrite).

## نصب

```bash
cp -r app main.py tests /path/to/crypto-event-intel/
cat .env.bot.example >> /path/to/crypto-event-intel/.env   # سپس مقادیر را ویرایش کنید
python -m pytest tests/test_bot_policy.py tests/test_bot_repository.py
python main.py
```

هیچ dependency جدیدی لازم نیست (`python-telegram-bot` و `SQLAlchemy` از قبل در
`requirements.txt` هستند).

## فایل‌ها

| فایل | وضعیت | نقش |
|---|---|---|
| `app/telegram/plans.py` | جدید | فقط دو Plan: NORMAL / PRO + ماتریس feature |
| `app/telegram/access_policy.py` | جدید | **قلب سیستم**: Importance + Alert Priority → User Access Tier |
| `app/telegram/antispam.py` | جدید | fingerprint مادی + قواعد تکرار/آپدیت/ارتقا |
| `app/telegram/service.py` | جدید | Authorization + دادهٔ هندلرها (بدون import تلگرام) |
| `app/telegram/dispatcher.py` | جدید | fan-out + ارسال Real-time/Critical (idempotent) |
| `app/telegram/views.py` | جدید | رندر پیام‌ها (NORMAL / PRO / Critical) |
| `app/telegram/keyboards.py` | جدید | داشبورد NORMAL / PRO / Admin |
| `app/telegram/callbacks.py` | جدید | callback data امضاشده (HMAC) |
| `app/telegram/membership.py` | جدید | بررسی server-side عضویت کانال |
| `app/telegram/ratelimit.py` | جدید | token bucket per-user |
| `app/telegram/stickers.py` | جدید | emoji/sticker policy (حداکثر یک sticker) |
| `app/telegram/redaction.py` | جدید | حذف secret از log |
| `app/telegram/admin.py` | جدید | Admin Panel با دادهٔ واقعی |
| `app/telegram/bot.py` | بازنویسی | wiring تلگرام؛ `send_alert` و دستورات اپراتور حفظ شد |
| `app/db/bot_models.py` | جدید | جدول‌های additive |
| `app/db/bot_repository.py` | جدید | `BotDatabase(Database)` + migration additive |
| `app/config.py` | تغییر جزئی | متغیرهای `BOT_*` و `TELEGRAM_ADMIN_IDS` |
| `app/pipeline/orchestrator.py` | تغییر جزئی | دو hook برای ساخت access index |
| `main.py` | تغییر جزئی | `BotDatabase` + task dispatcher |
| `tests/test_bot_policy.py` | جدید | ۴۰+ تست، بدون DB و بدون تلگرام |
| `tests/test_bot_repository.py` | جدید | تست‌های DB (نیاز به SQLAlchemy) |

بدون تغییر: `RSS`, `Ingestor`, `Event Identity`, `Stage0`, `Heavy Analysis`,
`Alert Policy`, `Provider Router`, `impact_policy`, `formatter.py`, `repository.py`,
`repository_base.py`, `models.py`.

## قانون اصلی دسترسی

```
AI / Heavy Analysis   →  Event Importance
Alert Policy          →  Alert Priority
access_policy.py      →  User Access Tier  (PUBLIC | PRO_ONLY)
```

`Price Impact` هرگز ورودی این تصمیم نیست. `importance=8 + price_impact=LOW` همچنان
`PRO_ONLY` است. هیچ فیلد `is_premium` در هیچ جدولی وجود ندارد.

## نکتهٔ مهم تنظیم آستانه‌ها

`HEAVY_MIN_IMPORTANCE=7.0` است، پس رویدادهای با اهمیت پایین هرگز Heavy Analysis
نمی‌گیرند و Alert Priority ندارند. اگر فقط رویدادهای تحلیل‌شده را در News می‌گذاشتیم،
News کاربر NORMAL خالی می‌ماند. بنابراین orchestrator رویدادهای **evidence-only** را هم
به access index می‌فرستد؛ آن‌ها priority=NONE دارند و دقیقاً همان «خبرهای کم‌اهمیتی» هستند
که Alert Policy مهم تشخیص نداده است.

پیش‌فرض `BOT_NORMAL_MAX_IMPORTANCE` هاردکد نشده: `min(CRITICAL_MIN_IMPORTANCE,
HEAVY_MIN_IMPORTANCE)` که با تنظیمات فعلی همان **5.0** است (برابر مقدار پیشنهادی شما).
`access_policy.alignment_notes()` هنگام بوت هر ناسازگاری آستانه‌ها را warning می‌دهد.
