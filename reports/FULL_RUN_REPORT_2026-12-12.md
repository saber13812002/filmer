# گزارش اجرای کامل پادکست (فارسی + انگلیسی) — Chef (2014)
# Full-Run Report: Full Persian & English Critique Podcasts

- تاریخ اجرا / Run date: 2026-12-12 (14:08–14:52 UTC)
- مخزن / Repo: ~/saberprojects/filmer (server s52, container `filmer`, image rag.ai.ismc.ir/filmer:2026.12.04)
- رانر / Runner: `run_chef_full.py` (کامل، بدون سقف ۱۸۰ ثانیه)
- کل اجرای ۴ ترکیب: 2683.4 ثانیه (~45 دقیقه)
- فایل گزارش روی دیسک: `/app/projects/chef/outputs/full_run_report.json` و `full_run_report.txt` و `full_run_stdout.txt`

## 1. تنظیمات اجرا / Run options
```
max_duration = None          # کل پادکست، بدون برش ۱۰ دقیقه‌ای
max_scene_repeats = 2
segment_duration_mode = random
segment_duration_range_s = [3.0, 7.0]   # seed = 42
similarity_threshold = 0.75 (ignore_threshold = true)
interval_seconds = 4.0, min_time_gap = 30.0, n_results_per_chunk = 3
```

## 2. منابع نریشن / Narration sources (کامل)
| | SRT | م4A | زمان |
|---|---|---|---|
| en | `/app/films/chef/narration_en.srt` — 164 قلم | `/app/films/chef/narration_en.m4a` | 1136.08 s (18.93 min) |
| fa | `/app/films/chef/narration_fa.srt` — 217 قلم | `/app/films/chef/narration_fa.m4a` | 1379.36 s (22.99 min) |

فیلم: `/app/films/chef/chef_720p.mp4` — 6185.64 s
ایندکس‌ها: `chef_en = 1988` نقطه، `chef_fa = 1988` نقطه (رانر در هر شمارش دیگر، متوقف می‌شود).

## 3. یافته ASR — مهم / ASR language finding (verbatim)
درخواست ASR روی `narration_en.m4a` با `language=en` (سرور `asr-ismc` از طریق LiteLLM)
**همچنان فارسی با حروف عربی برمی‌گرداند**: `reported_lang=en` ولی
`script=FA-PERSIAN(ARABIC-SCRIPT)`، **681 حرف عربی، 0 حرف لاتین** (نمونه ۶۰ ثانیه‌ای، ۱۲ سگمنت).
بنابراین درگاه ASR پارامتر زبان را نادیده می‌گیرد.
**منبع مورد استفاده برای بخش انگلیسی (timeline/search): `narration_en.srt`** —
که خود یک زیرنویس فارسی‌زبان از پادکست انگلیسی است (اسکریپت FA-PERSIAN).
سکشن `asr_language_check` در `full_run_report.json` شواهد کامل را دارد.

## 4. آمار تکرار صحنه‌ها — با سقف اعمال‌شده 2 / Scene-repeat stats (cap=2 enforced)

**نکته مهم:** در اجرای قبل از ۱۴:۰۸ یک باگ در `enforce_final_scene_cap` وجود داشت
(جزئیات در بخش ۶) که باعث می‌شد صحنه‌ها تا ۴ بار تکرار شوند. این اجرا **با کد اصلاح‌شده**
انجام شده و در **هر ۴ ترکیب بیشینه تکرار مشاهده‌شده = 2** است (طبق
`scene_usage_final.max_scene_repeats_observed` از شمارش 50%-overlap روی سگمنت‌های نهایی).

| ترکیب | سگمنت نهایی | بیشینه تکرار صحنه | صحنه‌های ۲+ بار | جایگزینی کپ (final) | حذف (final) | جایگزینی گپ | حذف اشباع | حذف بدون کاندید |
|---|---|---|---|---|---|---|---|---|
| en_en | 190 | **2** | 55 | 19 | 13 | 55 | 28 | 31 |
| en_fa | 199 | **2** | 51 | 28 | 11 | 53 | 20 | 31 |
| fa_en | 231 | **2** | 72 | 28 | 15 | 54 | 19 | 37 |
| fa_fa | 250 | **2** | 75 | 29 | 11 | 58 | 23 | 37 |

`final_cap_stats` (پس از slice و اعمال مدت ۳–۷ ثانیه‌ای):
- en_en: kept=171, substitutions=19, drops=13, final_segments=190
- en_fa: kept=171, substitutions=28, drops=11, final_segments=199
- fa_en: kept=203, substitutions=28, drops=15, final_segments=231
- fa_fa: kept=221, substitutions=29, drops=11, final_segments=250

## 5. خروجی‌ها — مسیر دقیق روی سرور / Exact server paths, sizes, durations
| مسیر (در کانتینر) | نوع | حجم | مدت |
|---|---|---|---|
| `/app/projects/chef/outputs/final_full_en_en.mp4` | full-quality (CRF18) | **236.98 MB** | 938.12 s |
| `/app/projects/chef/outputs/final_full_en_en_light.mp4` | lightweight | **19.35 MB** | 938.12 s |
| `/app/projects/chef/outputs/final_full_en_fa.mp4` | full-quality (CRF18) | **249.61 MB** | 972.76 s |
| `/app/projects/chef/outputs/final_full_en_fa_light.mp4` | lightweight | **19.39 MB** | 972.76 s |
| `/app/projects/chef/outputs/final_full_fa_en.mp4` | full-quality (CRF18) | **274.27 MB** | 1117.56 s |
| `/app/projects/chef/outputs/final_full_fa_en_light.mp4` | lightweight | **18.10 MB** | 1117.56 s |
| `/app/projects/chef/outputs/final_full_fa_fa.mp4` | full-quality (CRF18) | **306.58 MB** | 1215.16 s |
| `/app/projects/chef/outputs/final_full_fa_fa_light.mp4` | lightweight | **18.11 MB** | 1215.16 s |

مسیر میزبان (bind-mount): `/home/saber/saberprojects/filmer/projects/chef/outputs/...`
تمام نسخه‌های light زیر 20 MB هستند (بیت‌ریت تطبیقی `make_light`, سقف 19.5 MB با پاس دوم ایمنی).
`errors = []` — هیچ خطایی در اجرا ثبت نشده.

## 6. باگ و اصلاح سقف تکرار صحنه / Scene-cap bug fix
- **باگ:** `enforce_final_scene_cap` از `_find_scene_cluster` (فردی) استفاده می‌کرد که فقط
**اولین** کلاستر هم‌صحنه را برمی‌گرداند؛ صحنه‌ی ترانزیتی که در چند کلاستر محاسباتی تکه‌تکه شده بود
فقط با یک کلاستر شمارش می‌شد → سقف ۲ رعایت نمی‌شد (بیشینه مشاهده‌شده ۴).
- **اصلاح:** `src/core/timeline_builder.py` — تابع جدید `_find_scene_clusters` (همه کلاسترهای هم‌صحنه)،
`_scene_size` (اندازه ترکیبی همه‌ی کلاسترهای هم‌صحنه)، `_cluster_ok` (بررسی سقف روی اندازه ترکیبی) و
`_absorb` (ادغام همه‌ی کلاسترهای هم‌صحنه هنگام ثبت کلید پذیرفته‌شده).
- **تست‌ها:** ۳ تست رگرسیونی اضافه شد به `tests/test_postslice_scene_cap.py`
(حذف با اندازه ترکیبی، جایگزینی با کاندیدای رنک بعدی، و ۴۰ توالی تصادفی با seed ثابت: هیچ صحنه‌ای سقف را عبور ندهد).
- **نتیجه تست‌ها (در کانتینر، Python 3.12):** `76 passed` (73 قبلی + 3 جدید).
- **تأیید تجربی:** اسکریپت `_verify_cap.py` روی ۴ تایم‌لاین واقعی نشان داد نسخه باگ‌دار max=4
و نسخه اصلاح‌شده max=2 (با حذف 4/4/0/5 سگمنت برای en_en/en_fa/fa_en/fa_fa).

## 7. فایل‌های گزارش/مستندات روی دیسک / On-disk report files
- `/app/projects/chef/outputs/full_run_report.json` — آمار کامل ماشینی
- `/app/projects/chef/outputs/full_run_report.txt` — گزارش فارسی/انگلیسی انسانی
- `/app/projects/chef/outputs/full_run_stdout.txt` — لاگ کامل اجرای رانر
- `/app/projects/chef/outputs/timeline_full_{en_en,en_fa,fa_en,fa_fa}.json` — تایم‌لاین‌های نهایی
- `reports/WEB_SERVICE_REPORT.md` — گزارش بخش ۲ (وب‌سرویس، ۱۹ ردیف ماتریس وضعیت)
- این فایل: `reports/FULL_RUN_REPORT_2026-12-12.md`

## 8. نتیجه‌گیری بخش ۲ (خلاصه) / Part-2 conclusion (summary)
**همه‌ی مراحل ۰ تا ۱۰۰ با وب‌سرویس قابل انجام است.** ماتریس ۱۹ ردیفی (اندپوینت + وضعیت)
در `reports/WEB_SERVICE_REPORT.md` است؛ دو اندپوینت جدید (تنظیمات پروژه + بچ‌جاب) پیاده‌سازی
و تست شده‌اند (76 تست). فرانت‌اند آماده می‌تواند روی پورت جدید (مثلاً 8520→8500 با
`docker compose up -d --force-recreate`) وصل شود؛ CORS `*` است و قرارداد API کامل در همان گزارش آمده است.
