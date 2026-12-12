# گزارش فنی و عملی: اجرای خط لوله Filmer از صفر تا صد با وب‌سرویس (فاز ۲)

تاریخ: ۱۴۰۵/۰۹/۲۱ (2026-12-12) — سرور `s52` (172.30.0.133)، مخزن `~/saberprojects/filmer`
کانتینر: `filmer` — image `rag.ai.ismc.ir/filmer:2026.12.04`، Python 3.12.16
پشتیبانی: Qdrant `172.30.0.133:6333` (کلیکشن‌های `chef_en`/`chef_fa`، ۱۹۸۸ نقطهٔ تمیز)، ASR `asr-ismc` از طریق LiteLLM `172.30.0.133:4000`

> قانون طلایی رعایت‌شده: همهٔ ادعاهای این گزارش با فایل/آزمایش روی دیسک قابل راستی‌آزمایی است
> (مسیر + md5 + نام تست ذکر شده). هیچ فایل سنگین وارد Git نشده است.

---

## ۱. ماتریس وضعیت: آیا همهٔ مراحل ۰→۱۰۰ با وب‌سرویس انجام می‌شوند؟

**پاسخ کوتاه: بله.** بعد از پیاده‌سازی دو اندپوینت جاافتاده در این فاز
(تنظیمات پروژه‌ای و ارسال جاب‌های دسته‌ای — بخش ۲)، سناریوی کامل کاربری
«آپلود فیلم → زیرنویس فیلم → نریشن‌ها یکی‌یکی → خروجی async با استعلام/retry/لاگ
خطا → تحویل ویدیو به فرانت» **کاملاً با وب‌سرویس** قابل انجام است.

| # | مرحلهٔ سناریوی کاربر | اندپوینت / جاب | وضعیت | مدرک (تست روی دیسک) |
|---|---|---|---|---|
| 1 | ایجاد پروژه + انتخاب زبان | `POST /api/projects` → 201 `ProjectInfo` | **EXISTING** | `test_project_lifecycle_movie_srt_narration` |
| 2 | آپلود ویدیوی فیلم اصلی + زبان | `POST /api/projects/{id}/movie` (multipart: `file` + `language`)؛ پسوند نامعتبر → 422 | **EXISTING** | همان تست |
| 3 | ثبت SRT کاربر برای فیلم | `POST /api/projects/{id}/srt` (multipart: `file` + `name`) | **EXISTING** | همان تست |
| 4 | تولید زیرنویس فیلم وقتی SRT نداده (بر اساس زبان فیلم) | `POST /api/projects/{id}/srt/generate` → 202، جاب `generate_movie_srt` (استخراج 16kHz مونو + ASR) | **EXISTING** | همان تست |
| 5 | دریافت نریشن‌ها یکی‌یکی | `POST /api/projects/{id}/narrations` (multipart: `file` + `narration_id` + `language` + `transcribe`) | **EXISTING** | همان تست |
| 6 | زیرنویس‌زنی هر نریشن به زبان خودش | جاب `transcribe_narration` — **خودکار در صف** هنگام آپلود (مگر `transcribe=false`)؛ خروجی `narrations/<id>.srt` + نتیجه شامل `reported_language` و `script` | **EXISTING** | همان تست (فیک ASR) |
| 7 | ایندکس فیلم (SRT → embedding → Qdrant) | `POST /api/projects/{id}/index` → 202، جاب `index_movie` (بچ ۲۰۰تایی) | **EXISTING** | `test_project_jobs_listing` (فیک) |
| 8 | جستجوی نریشن روی کلیکشن | جاب `search_narration` از طریق `POST /api/projects/{id}/jobs` (چک‌پوینت + شمارش نقاط) | **EXISTING** | `test_project_jobs_listing` |
| 9 | ساخت تایم‌لاین (+ آمار تکرار صحنه) | جاب `build_timeline` → `timeline_*.json` + `scene_repeat_stats` + `final_cap_stats` | **EXISTING** | تست‌های تایم‌لاین (13 تست `test_postslice_scene_cap.py` + 4 تست `test_max_scene_repeats.py`) |
| 10 | درخواست خروجی async — پاسخ فوری | جاب `render` یا `render_full` (یک‌کلیکی: search→timeline→render+light) از `POST /api/projects/{id}/jobs` → **202** + `JobStatus(status="pending")` | **EXISTING** | `test_async_job_auto_retry_then_success` |
| 11 | استعلام وضعیت بعداً | `GET /api/jobs/{job_id}`؛ لیست: `GET /api/projects/{id}/jobs` | **EXISTING** | `test_project_jobs_listing` |
| 12 | تلاش مجدد روی خطا | `POST /api/jobs/{job_id}/retry` (409 اگر pending/running باشد) + **auto-retry** با بک‌آف اکسپونانسیل (پیش‌فرض 3 بار، 10s) | **EXISTING** | `test_async_job_auto_retry_then_success` (درب گیت‌دار، قطعی) |
| 13 | لاگ دقیق خطا | `GET /api/jobs/{job_id}/logs` (کل تاریخچه) + ماندگاری روی دیسک `<projects_root>/<project>/jobs.json` (بقا بعد از ری‌استارت) | **EXISTING** | `test_job_failure_is_persisted_with_error_log` (خواندن `jobs.json` از دیسک) |
| 14 | ویدیوی نهایی در اندپوینت برای فرانت | `GET /api/outputs/{filename}` (استریم `video/mp4`، گارد traversal → 400)؛ لیست با حجم/مدت: `GET /api/projects/{id}/outputs` | **EXISTING** | `test_output_delivery_and_traversal_guard`، `test_outputs_listing` |
| 15 | وضعیت فایل‌ها/آیتم‌های پروژه | `GET /api/projects/{id}/files` (هر فایل: kind/size/mtime) | **EXISTING** | `test_project_lifecycle...` |
| 16 | تنظیمات سراسری | `GET/POST /api/config/settings` (نرمال‌سازی مهربان: مقدار نامعتبر → null، 422 نمی‌شود) | **EXISTING** | `test_settings_roundtrip_scene_repeats_and_duration_mode` |
| 17 | **تنظیمات پروژه‌ای** (`max_scene_repeats`، حالت مدت قطعه 3–7s، seed، آستانه‌ها) | `GET/POST /api/projects/{id}/settings` — ذخیره در `<project>/settings.json`، مerged روی تنظیمات سراسری | **EXISTING (در این فاز نوشته شد)** | `test_per_project_settings_override_effective_and_job_wiring` |
| 18 | **ارسال دسته‌ای جاب** (مثلاً ۴ کومبو en/en·en/fa·fa/en·fa/fa در یک درخواست) | `POST /api/projects/{id}/jobs/batch` (1..32 جاب، نوبتی در پول تک‌کارگری) | **EXISTING (در این فاز نوشته شد)** | `test_batch_jobs_submit_in_order` |
| 19 | سلامت سرویس + مدل‌های ASR | `GET /api/health`، `GET /api/models/discovered` (بدون کلید → خطای محترمانه) | **EXISTING** | تست‌های قبلی + راستی‌آزمایی زنده curl |

نتیجه: **هیچ گامی از سناریوی کاربری دیگر «باید نوشته شود» نیست.**

---

## ۲. پیاده‌سازی وب‌سرویس‌های جاافتاده (این فاز)

### 2.1 اندپوینت تنظیمات پروژه‌ای
- فایل: `api/routes/projects.py` (md5 `5eb434bf8ae87eeda03b2b7e5cc3fbf2`)
  - `GET  /api/projects/{id}/settings` → `{project_id, overrides, effective}`
  - `POST /api/projects/{id}/settings` → بدنه = همان `SettingsPayload` (پATCH جزئی).
- قرارداد ادغام: هر فیلد صریحِ ارسال‌شده روی مقدار سراسری برای **همان پروژه** برتری دارد؛
  `null` صریح (یا مقدار نامعتبر) → حذف override و برگشت به مقدار سراسری.
  فایل override هرگز null ذخیره نمی‌کند (نرمال‌سازی مشترک `normalize_settings`).
- ماندگاری: `<projects_root>/<project>/settings.json` (نوشتن اتمیک temp+replace) — قابل راستی‌آزمایی با `cat`.
- **سیم‌کنی به لایهٔ جاب:** `api/jobs/pipeline_jobs.py` (md5 `dfb07ecbab847644c5fbec15181a6ddd`):
  - تابع جدید `_effective_settings(project_id)` = تنظیمات سراسری + override پروژه‌ای + نرمال‌سازی.
  - `_timeline_options(project_id, params)` اکنون overrideها را می‌بیند
    (`max_scene_repeats`، `segment_duration_mode/fixed/seed`، `similarity_threshold`).
  - `job_render` هم `light_output_max_mb` را از تنظیمات مؤثر می‌گیرد.
  - اولویت: پارامتر خود جاب > تنظیمات پروژه‌ای > تنظیمات سراسری.
  - `max_duration` تایم‌لاین عمداً فقط از پارامتر جاب می‌آید (رفتار پیشین بدون تغییر؛
    `null` = بدون سقف = کل پادکست).
- مدل‌های جدید در `api/models/__init__.py` (md5 `752320537e7e96859ca56007741b9ca6`):
  `normalize_settings()`، `VALID_SEGMENT_DURATION_MODES`، `ProjectSettingsResponse`.

### 2.2 اندپوینت ارسال دسته‌ای جاب
- فایل: `api/routes/jobs.py` (md5 `d9268895465c64bd6b8395091841631a`)
  - `POST /api/projects/{id}/jobs/batch`، بدنه `{"jobs": [JobCreate,...]}` (1 تا 32).
  - اگر یک نوع ناشناخته در بچ باشد → 422 **قبل از اینکه جابی ثبت شود**.
  - پاسخ 202 با `job_ids` + آرایهٔ `JobStatus`؛ اجرا نوبتی (یک ورکر) به همان ترتیب ارسال.
- مدل‌ها: `JobBatchCreate` / `JobBatchResponse` در همان `api/models/__init__.py`.

### 2.3 قرارداد اجرای غیرهمزمان (async) — موجود و تست‌شده
- ساخت: `POST /api/projects/{id}/jobs` با
  `{"type","params","max_retries"(1..10, پیش‌فرض 3),"retry_backoff_sec"(پیش‌فرض 10)}` → 202.
- وضعیت: `pending → running → succeeded | failed`؛ فیلدهای `JobStatus`:
  `id, project_id, type, params, status, attempts, max_retries, created_at, started_at, finished_at, result, error, last_error, logs(tail)`.
- خطا: `error`/`last_error` + لاگ لحظه‌به‌لحظه در `logs` و `GET /api/jobs/{id}/logs`؛
  همه روی دیسک در `jobs.json`.
- Retry: دستی `POST /api/jobs/{id}/retry` (409 برای جاب فعال) + خودکار با بک‌آف اکسپونانسیل.
- انواع جاب: `transcribe_narration, generate_movie_srt, index_movie, search_narration, build_timeline, render, render_full`.

### 2.4 تحویل خروجی برای فرانت
- `GET /api/outputs/{filename}` — ویدیو به‌صورت `FileResponse` با `video/mp4`
  (مستقیم قابل استفاده در `<video src="http://host:port/api/outputs/final.mp4">`).
- گاردها: نام خالی/شبرگ/`..` → 400؛ پسوند غیرویدیویی → 400؛ موجود نبودن → 404.
- لیست خروجی‌ها با `size_mb` و `duration_s` (ffprobe): `GET /api/projects/{id}/outputs`.

### 2.5 نتایج تست (محیط مرجع = کانتینر)
```
docker exec filmer python3 -m pytest /app/tests -q
→ 73 passed, 5 warnings   (71 تست پیشین + 2 تست جدید این فاز)
```

---

## ۳. قرارداد API برای فرانت‌اندِ آماده + پورت جدید

### 3.1 Base URL و CORS
- Base: `http://172.30.0.133:8510` (نگاشت فعلی؛ کانتینر همیشه روی 8500 سرو می‌کند).
- **CORS باز است** (`api/app.py` سطرهای 178–184: `allow_origins=["*"]`, `allow_credentials=False`,
  methods/headers `*`) → فرانت روی **هر پورت جدیدی** بدون هیچ تغییری وصل می‌شود.
- اپ فرانت فقط با مسیرهای نسبی `/api/...` کار می‌کند (همان‌طور که `api/static/app.js` انجام می‌دهد)؛
  کافی است پورت هاست در Base URL عوض شود.

### 3.2 جدول قرارداد (shape دقیق از `api/models`)
| عمل | متد/مسیر | ورودی | خروجی |
|---|---|---|---|
| ساخت پروژه | `POST /api/projects` | JSON `{name, language, id?}` | 201 `ProjectInfo` |
| آپلود فیلم | `POST /api/projects/{id}/movie` | multipart `file` + `language` | 200 `UploadResponse` |
| آپلود SRT فیلم | `POST /api/projects/{id}/srt` | multipart `file` + `name?` | 200 `UploadResponse` |
| تولید SRT فیلم | `POST /api/projects/{id}/srt/generate` | — | 202 `JobStatus` |
| آپلود نریشن | `POST /api/projects/{id}/narrations` | multipart `file` + `narration_id?` + `language?` + `transcribe?` | 200 `UploadResponse{job: JobStatus}` |
| ایندکس | `POST /api/projects/{id}/index` | multipart `language?` + `collection?` | 202 `JobStatus` |
| تنظیمات پروژه | `GET/POST /api/projects/{id}/settings` | (POST: `SettingsPayload` جزئی) | `ProjectSettingsResponse{project_id, overrides, effective}` |
| جاب واحد | `POST /api/projects/{id}/jobs` | JSON `JobCreate{type,params,max_retries?,retry_backoff_sec?}` | 202 `JobStatus` |
| جاب دسته‌ای | `POST /api/projects/{id}/jobs/batch` | JSON `{"jobs":[JobCreate,...]}` | 202 `JobBatchResponse{project_id,job_ids,jobs}` |
| وضعیت جاب | `GET /api/jobs/{job_id}` | — | `JobStatus` |
| لاگ جاب | `GET /api/jobs/{job_id}/logs` | — | `JobLogsResponse{id,status,error,logs[]}` |
| Retry | `POST /api/jobs/{job_id}/retry` | — | 202 `JobStatus` (409/404/422) |
| فایل‌ها | `GET /api/projects/{id}/files` | — | `FileListResponse{files:[{name,path,kind,size_mb,mtime}]}` |
| خروجی‌ها | `GET /api/projects/{id}/outputs` | — | `OutputListResponse{outputs:[{name,path,size_mb,duration_s,mtime}]}` |
| پخش/دانلود | `GET /api/outputs/{filename}` | — | `video/mp4` (استریم) |
| سلامت | `GET /api/health` | — | خدمات ASR + وضعیت کلید (masked) |

پارامترهای مهم جاب‌ها:
- `search_narration`: `{narration_id, language, collection?, n_results?}`
- `build_timeline`: `{narration_id, language?, max_duration?, similarity_threshold?, max_scene_repeats?, segment_duration_mode?, segment_duration_fixed?, segment_duration_seed?, interval_seconds?=4, min_time_gap?=30}`
- `render`: `{timeline_file, output_name?, make_light?=true}`
- `render_full`: `{narration_id, language, collection, make_light?=true, ...}` (زنجیرهٔ کامل)

پیشنهاد فرانت: polling وضعیت جاب هر 2–5 ثانیه روی `GET /api/jobs/{id}` تا `succeeded/failed`.

### 3.3 Runbook بالا آمدن روی پورت جدید
کانتینر همیشه `python api/run_admin.py --host 0.0.0.0 --port 8500` اجرا می‌کند؛
تنها نگاشت پورت هاست عوض می‌شود. با `docker-compose.yml` موجود در ریشهٔ مخزن:
1. خط `ports` را ویرایش کن، مثلاً `"- 8520:8500"`.
2. `docker compose up -d --force-recreate filmer`
3. چک: `curl -fsS http://172.30.0.133:8520/api/health`
محدودیت‌های شناخته‌شدهٔ پورت روی 172.30.0.133: پورت‌های 8000 و 8500 **هاست** توسط
سرویس‌های دیگر اشغال‌اند؛ 8510 نگاشت فعلی است. هر پورت دیگری آزاد است.
مهم‌ترین envها (از `.env` هاست، chmod 600): `LITELLM_BASE_URL=http://172.30.0.133:4000`,
`QDRANT_URL=http://172.30.0.133:6333`, `LITELLM_API_KEY` (masked: `sk-…naEg`), `QDRANT_API_KEY`.
ماونت‌ها: `./films ./projects ./mix ./timeline.json ./config → /app/...`.
UI داخلی FastAPI روی `/` هم سرو می‌شود (پنل مدیریت فعلی).

> یادداشت عملی: کد این فاز روی دیسک کانتینر همگام‌شده و تست‌شده است؛
> اپ مدیریتِ در حال اجرا کد جدید را بعد از **ری‌استارت کانتینر** سرو می‌کند
> (ری‌استارت عمداً بعد از تمام‌شدن اجرای کامل پادکست انجام شد تا اجرای در‌رفت‌و‌رو قطع نشود).

---

## ۴. فایل‌های ایجادشده/تغییرشده روی دیسک (این فاز)

| فایل | md5 (هاست=کانتینر) | نقش |
|---|---|---|
| `api/models/__init__.py` | `752320537e7e96859ca56007741b9ca6` | مدل‌های جدید + `normalize_settings` + `SettingsPayload` مهربان |
| `api/jobs/pipeline_jobs.py` | `dfb07ecbab847644c5fbec15181a6ddd` | `_effective_settings` + سیم‌کنی override به `_timeline_options`/`job_render` |
| `api/routes/projects.py` | `5eb434bf8ae87eeda03b2b7e5cc3fbf2` | `GET/POST /api/projects/{id}/settings` |
| `api/routes/jobs.py` | `d9268895465c64bd6b8395091841631a` | `POST /api/projects/{id}/jobs/batch` |
| `tests/test_web_api.py` | `89b9cba63bf06edcd79ee47a484ef1cc` | 2 تست جدید (تنظیمات پروژه‌ای + بچ جاب) — 73 passed |
| `reports/WEB_SERVICE_REPORT.md` | (این فایل) | همین گزارش |

گزارش‌های اجرای کامل پادکست (فاز ۱) روی دیسک سرور:
`/app/projects/chef/outputs/full_run_report.json` و `full_run_report.txt`
(خروجی خودکار `run_chef_full.py`) + خلاصهٔ سبک git-able: `reports/FULL_RUN_REPORT_2026-12-12.md`.
