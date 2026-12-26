# Telegram Member Manager

پنل مدیریت و تحلیل اعضای گروه تلگرام مبتنی بر **Python** با پشتیبانی از **چند اکانت کاربری** و **ربات فرماندهی تلگرامی**.

## آنچه انجام می‌دهد

1. **اتصال چند اکانت**: هر اکانت با سشن مستقل (فایل `.session` یا `StringSession`) وارد می‌شود و استخر اکانت‌ها وضعیت، سهمیه و زمان Cooldown هرکدام را پیگیری می‌کند.
2. **عضویت در گروه‌های منبع**: با لینک خصوصی (`t.me/+...`) یا یوزرنیم عمومی، توسط اکانت‌های موجود در استخر وارد گروه‌های منبع می‌شود.
3. **جمع‌آوری ممبرهای فعال**: با اسکن تاریخچه پیام‌ها (نه لیست کامل اعضا) کاربرانی که واقعاً پیام داده‌اند شناسایی، شمارش و در دیتابیس ذخیره می‌شوند. اسکن به‌صورت **افزایشی (cursor)** است و تکراری‌ها نادیده گرفته می‌شوند.
4. **انتقال ممبر به گروه مقصد**: ربات دستور مهاجرت صادر می‌کند، ممبرها بین اکانت‌ها تقسیم می‌شوند و توسط worker با صف‌بندی، نرخ‌سنجی و مدیریت خطا به گروه مقصد اضافه می‌شوند.

---

## معماری

```
┌────────────────────────────┐
│  Telegram Control Bot      │  aiogram 3 (فقط ادمین‌ها)
│  /collect /migrate /run... │
└─────────────┬──────────────┘
              │Job
┌─────────────▼──────────────┐
│      Orchestrator          │
│  Joiner → Collector →      │
│         Migrator           │
└──┬──────────┬──────────┬───┘
   │          │          │
┌──▼───┐  ┌───▼───┐  ┌───▼────┐
│Acc #1│  │Acc #2 │  │Acc #N  │  Telethon (MTProto)
└──┬───┘  └───┬───┘  └───┬────┘
   └──────────┼───────────┘
        ┌─────▼─────┐     ┌──────────────────┐
        │ RateLimiter│     │ SQLite (WAL)     │
        │ Global+Per │     │ accounts/chats/  │
        │  Account   │     │ members/jobs/    │
        └───────────┘     │ job_items/logs   │
                          └──────────────────┘
```

---

## نصب و راه‌اندازی

### 1) پیش‌نیازها
- **API_ID / API_HASH**: از <https://my.telegram.org/apps> بگیرید.
- **BOT_TOKEN**: از `@BotFather` بگیرید.
- **ADMIN_IDS**: ID عددی تلگرام خودتان (مثلاً از `@userinfobot`).
- شماره تلفن اکانت‌های کاربری برای لاگین.

### 2) نصب وابستگی‌ها

با `uv` (توصیه‌شده):
```powershell
uv venv .venv --python 3.11
uv pip install -r requirements.txt
```
یا با pip:
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 3) تنظیم `.env`
```powershell
copy .env.example .env
```
سپس `.env` را ویرایش کنید و مقادیر واقعی را وارد نمایید.

> **توجه امنیتی**: مقدار پیش‌فرض `ENABLE_REAL_ACTIONS=false` است. در این حالت ربات فقط **پیش‌نمایش (DRY-RUN)** می‌دهد و هیچ عضویتی در گروه انجام نمی‌شود. پس از تأیید تنظیمات، آن را `true` کنید.

### 4) اضافه کردن اکانت‌ها
```powershell
.\.venv\Scripts\python.exe -m app.cli login +989123456789
```
کد تأیید تلگرام (و در صورت فعال‌بودن، رمز دو مرحله‌ای) را وارد کنید. هر اکانت تعداد دفعات دلخواه اضافه می‌شود.

برای انتقال به سرور می‌توانید سشن را استخراج کنید:
```powershell
.\.venv\Scripts\python.exe -m app.cli export-session +989123456789
.\.venv\Scripts\python.exe -m app.cli login +989123456789 --session-string "<STRING>"
```

### 5) اجرا
```powershell
.\.venv\Scripts\python.exe -m app
```
یا:
```powershell
.\run.bat
```

---

## دستورات ربات تلگرام

| دستور | توضیح |
|---|---|
| `/start`, `/help` | راهنما و وضعیت اجرا (LIVE / DRY-RUN) |
| `/accounts` | فهرست اکانت‌ها، وضعیت اتصال، سهمیه ساعتی/روزانه و زمان Flood |
| `/sources` | گروه‌های منبع + آخرین اسکن و cursor |
| `/target` | گروه مقصد فعلی |
| `/addsource <لینک>` | ثبت و عضویت در گروه منبع |
| `/settarget <لینک>` | تنظیم گروه مقصد (با بررسی ادمین‌بودن اکانت‌ها) |
| `/collect [روز]` | جمع‌آوری ممبرهای فعال طی N روز اخیر |
| `/migrate [تعداد]` | شروع مهاجرت ممبرهای جمع‌آوری‌شده به مقصد |
| `/run [تعداد]` | اجرای کامل: عضویت → جمع‌آوری → مهاجرت |
| `/status` | وضعیت job جاری، پیشرفت و آمار ممبرها |
| `/pause` / `/resume` / `/stop` | کنترل اجرا بدون قطع ربات |
| `/report` | گزارش کلی |

### دستورات CLI
```powershell
python -m app.cli check                      # بررسی تنظیمات و اتصالات
python -m app.cli add-source @group_link     # اضافه کردن منبع
python -m app.cli set-target @target_group   # تنظیم مقصد
python -m app.cli collect --days 30 --wait   # جمع‌آوری و انتظار تا پایان
python -m app.cli migrate --limit 50 --wait  # مهاجرت 50 نفر
python -m app.cli run --wait                 # کل پایپ‌لاین
python -m app.cli status
```

---

## مدیریت محدودیت‌های تلگرام (آنچه در کد پیاده‌سازی شده)

| محدودیت | راه‌حل پیاده‌شده |
|---|---|
| **FloodWait** | گیرنده اختصاصی با `flood_sleep_threshold=0`: اکانت تا Base هم Cooldown می‌خورد، آیتم برای اجرای دوباره زمان‌بندی می‌شود و سایر اکانت‌ها کار را ادامه می‌دهند. |
| **PeerFlood** | Cooldown بلندمدت (`PEER_FLOOD_COOLDOWN_SECONDS`) برای اکانت و فوراً واگذاری آیتم به اکانت دیگر. |
| **سهمیه اکانت** | شمارنده sliding-window ساعتی و روزانه در دیتابیس (`MAX_ADDS_PER_ACCOUNT_PER_HOUR` / `DAY`) + تاخیر سراسری و per-account + jitter. |
| **حریم خصوصی کاربران** | خطاهایی نظیر `UserPrivacyRestrictedError`، `UserNotMutualContactError`، `InputUserDeactivatedError` به‌عنوان «ردشده دائمی» ثبت و از تلاش مجدد خارج می‌شوند. |
| **دسترسی به لیست اعضا** | به‌جای `iter_participants`، ممبرهای فعال از روی پیام‌ها استخراج می‌شوند (هم دقیق‌تر، هم کم‌ریسک‌تر). |
| **عمومی‌نبودن گروه مقصد** | `OWNED_TARGET_ONLY=true` الزام می‌کند حداقل یک اکانت، ادمین گروه مقصد باشد. |
| **قطع شدن برنامه** | تمام jobها و آیتم‌ها در SQLite ذخیره می‌شوند؛ `/migrate` یا `/run` job ناتمام همان مقصد را از جایی که متوقف شده ادامه می‌دهد و `pause / resume / stop` در اختیار اپراتور است. |
| **لینک خصوصی در حالت DRY-RUN** | لینک‌هایی که پیش از فعال‌سازی اجرا ثبت می‌شوند در جدول «در انتظار» نگهداری و پس از `ENABLE_REAL_ACTIONS=true` خودکار عضویت و تنظیم می‌شوند. |
| **اسکن تکراری** | `UNIQUE(user_id, chat_id, message_id)` و `scan_cursor_id` مانع پردازش مجدد پیام‌ها می‌شود. |

> **نکته مهم**: اضافه‌کردن کاربران به گروه بدون رضایت آن‌ها می‌تواند خلاف قوانین تلگرام باشد و منجر به محدودیت یا مسدودی شماره‌ها شود. تنظیمات نرخ در `.env` برای کاهش ریسک طراحی شده‌اند؛ مقادیر تهاجمی توصیه نمی‌شود.

---

## ساختار پروژه

```
app/
├── __main__.py        # نقطه ورود ربات
├── cli.py             # ابزار خط فرمان + لاگین اکانت
├── runtime.py         # چرخه زندگی برنامه
├── config.py          # تنظیمات تایپ‌شده (pydantic-settings)
├── logging_setup.py   # لاگ کنسول + فایل چرخان
├── models.py          # مدل‌های دامنه
├── db.py              # لایه SQLite (WAL)
├── rate_limiter.py    # نرخ‌سنجی سراسری و per-account
├── account_manager.py # استخر اکانت‌ها، سهمیه، طبقه‌بندی خطاها
├── joiner.py          # عضویت در گروه‌ها
├── collector.py       # استخراج ممبرهای فعال
├── migrator.py        # صف مهاجرت و اضافه‌کردن
├── orchestrator.py    # هماهنگ‌کننده پایپ‌لاین و کنترل اجرا
└── bot.py             # پنل فرماندهی (aiogram)
config/
└── settings.example.json
tests/
├── test_db.py
└── test_parsing.py
```

## اجرای تست‌ها
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## عیب‌یابی
- **`No eligible account available`**: اکانت‌ها در Cooldown یا به سهمیه ساعتی/روزانه رسیده‌اند؛ `/accounts` را بررسی کنید.
- **`account is NOT authorized`**: مجدداً `python -m app.cli login <phone>` را اجرا کنید.
- **`Target chat error: ChatAdminRequiredError`**: اکانت مورد استفاده باید ادمین گروه مقصد و دارای مجوز «افزودن اعضا» باشد.
- **`Long FloodWait`**: صبر کنید تا زمان اعلام‌شده بگذرد؛ jobها قابل ادامه هستند.
