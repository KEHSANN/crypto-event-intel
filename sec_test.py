import os
import requests
from dotenv import load_dotenv

# 1. خواندن اطلاعات از فایل .env
load_dotenv()

# 2. دریافت User-Agent از فایل
user_agent = os.getenv("ARTICLE_FETCH_USER_AGENT")

# اگر به هر دلیلی فایل .env خوانده نشد، از یک مقدار پیش‌فرض استفاده کند
if not user_agent:
    user_agent = "MyTestApp/1.0 (dasf@gmail.com)"
    print("⚠️ هشدار: فایل .env پیدا نشد. از User-Agent پیش‌فرض استفاده می‌شود.")

# 3. تنظیم هدرها (SEC دقیقاً این ساختار را می‌خواهد)
headers = {
    "User-Agent": user_agent,
    "Accept-Encoding": "gzip, deflate"
}

# 4. آدرس یکی از فایل‌های عمومی SEC (لیست نماد شرکت‌ها)
url = "https://www.sec.gov/files/company_tickers.json"

print(f"🌐 در حال اتصال به SEC با شناسه:\n{user_agent}\n...")

try:
    # 5. ارسال درخواست به سایت
    response = requests.get(url, headers=headers)
    
    # 6. بررسی وضعیت پاسخ سرور (کد 200 یعنی همه چیز عالیه)
    if response.status_code == 200:
        print("✅ اتصال موفقیت‌آمیز بود! سرور SEC اجازه دسترسی داد.\n")
        
        # تبدیل اطلاعات دریافت شده به فرمت قابل خواندن (JSON)
        data = response.json()
        
        # چاپ اطلاعات اولین شرکت در لیست به عنوان نمونه
        first_company = data['0']
        print("📄 نمونه‌ای از اطلاعات دریافت شده:")
        print(f"نام شرکت: {first_company['title']}")
        print(f"نماد در بورس: {first_company['ticker']}")
        print(f"شناسه CIK شرکت: {first_company['cik_str']}")
        
    else:
        print(f"❌ سرور اجازه نداد! کد خطا: {response.status_code}")
        print("دلیل احتمالی: مسدود شدن آی‌پی یا اشتباه بودن فرمت User-Agent")

except Exception as e:
    print(f"⚠️ یک خطای سیستمی رخ داد: {e}")
