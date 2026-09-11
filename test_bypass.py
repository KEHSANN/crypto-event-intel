from apify_client import ApifyClient

# ۱. توکنی که از سایت Apify کپی کردید را حتماً اینجا بین کوتیشن‌ها قرار دهید
API_TOKEN = "apify_api_vSOtRpCN7VOPshFuPsUfpKM8TUPJ2z3V8o1o"
client = ApifyClient(API_TOKEN)

# ۲. لینکی که ارور 429 می‌داد
target_url = "https://www.coindesk.com/policy/2026/08/18/r"

run_input = {
    "startUrls": [{"url": target_url}],
    "maxCrawlPages": 1,
}

print(f"🌐 در حال ارسال درخواست به سرورهای Apify...")
print(f"صبور باشید، دور زدن Cloudflare ممکن است حدود 30 تا 60 ثانیه طول بکشد...\n")

try:
    # ۳. اجرای ربات رسمی برای دور زدن سایت
    run = client.actor("apify/website-content-crawler").call(run_input=run_input)

    # ۴. پیدا کردن آیدی دیتاست به روشی که ارور ندهد (سازگار با نسخه جدید)
    dataset_id = None
    if hasattr(run, 'defaultDatasetId'):
        dataset_id = run.defaultDatasetId
    elif hasattr(run, 'default_dataset_id'):
        dataset_id = run.default_dataset_id
    elif isinstance(run, dict):
        dataset_id = run.get('defaultDatasetId')

    if not dataset_id:
        print("❌ خطا: نتوانستم آیدی خروجی را پیدا کنم.")
        exit()

    # ۵. دریافت اطلاعات از دیتاست خروجی
    items = client.dataset(dataset_id).list_items().items

    if items and len(items) > 0:
        article_data = items[0]
        
        # استخراج تیتر و متن
        title = article_data.get("metadata", {}).get("title", "بدون تیتر")
        text = article_data.get("text", "")
        
        print("============================================================")
        print("✅ عملیات موفق! سد امنیتی CoinDesk شکسته شد.")
        print("============================================================\n")
        print(f"📌 تیتر خبر: {title}\n")
        print(f"📝 متن خبر (نمایش ۵۰۰ حرف اول):\n\n{text[:500]}...\n")
        print("============================================================")
        print("🎯 تبریک! شما توانستید خروجی کامل را بگیرید.")
    else:
        print("⚠️ سایت با موفقیت دور زده شد، اما متنی داخل صفحه پیدا نشد.")

except Exception as e:
    print(f"❌ یک خطای سیستمی رخ داد: {e}")
