# The Godfather (1972) — Run Report / گزارش اجرای سناریوی گادفر

Date / تاریخ: 2026-12-13 · Server / سرور: s52 (172.30.0.133) · Container / کانتینر: `filmer`
Total runtime / مجموع زمان اجرا: 1279.6 s · Errors / خطاها: none

## Scenario / سناریو

The Godfather is run as a new Filmer scenario with **two** critiques, both searching
the **same single English movie index** (per user instruction — the Persian critique
is also matched against the English subtitle / «از روی همان انگلیسی»):

| Scenario / سناریو | Narration m4a / نریشن | ASR SRT entries | Collection / کلکسیون |
|---|---|---|---|
| `en_crit` (English critique) / نقد انگلیسی | `How_4K_TVs_Ruin_The_Godfather.m4a` (16,927,054 B, 1388.25 s) | 202 | `godfather_en` |
| `fa_crit` (Persian critique) / نقد فارسی | `راز_هک_سیستم_عصبی_در_پدرخوانده` (14,517,720 B, 1190.44 s) | 171 | `godfather_en` |

## Source media / رسانه‌های ورودی

| File / فایل | Size / اندازه | Note |
|---|---|---|
| `films/godfather/godfather_source.webm` | 2,416,062,009 B (2.26 GB) | h264 1080p in webm, 9363.987 s |
| `films/godfather/godfather_720p.mp4` | 1,711,040,594 B (1.58 GB) | 720p render, CRF20 veryfast, 9363.99 s |
| `films/godfather/godfather_en.srt` | 6,742 B | English **FORCED** SRT |
| `films/godfather/narration_en_crit.m4a` / `.srt` | 16,927,054 B / 202 entries | ASR-transcribed |
| `films/godfather/narration_fa_crit.m4a` / `.srt` | 14,517,720 B / 171 entries | ASR-transcribed |

Host: `/home/saber/saberprojects/filmer/films/godfather/` (bind-mounted at `/app/films/godfather/`)

### ⚠ SRT coverage note / یادداشت پوشش زیرنویس
The movie SRT is the **forced** track: 102 entries, **00:42:32 → 02:06:15** (2552.07 s →
7575.9 s). The first ~42 minutes of the film have no subtitle coverage, so scene search
(and therefore all output cuts) is limited to the 42:32–02:06:15 span.
زیرنویس انگلیسی FORCED است؛ از 42:32 تا 02:06:15. ۴۲ دقیقه اول فیلم بدون زیرنویس است
و بنابراین برش‌ها فقط از این بازه انتخاب می‌شوند.

## Movie index / ایندکس فیلم

Qdrant collection `godfather_en` (Qwen3-Embedding-0.6B via LiteLLM, dim 1024,
3-sentence chunks): **102 SRT entries → 102 chunks → 102 points**.
کلکسیون `godfather_en` در Qdrant (172.30.0.133:6333): 102 نقطه.

## ASR language finding / یافته بررسی زبان ASR

The ASR gateway (asr-ismc via LiteLLM) **ignores the language parameter**:

- `narration_en_crit` (English audio): reported_lang=`fa`; produced SRT is
  **FA-PERSIAN (Arabic script)** — 15,707 Arabic chars, 0 Latin. Sample:
  «آیا تا به حال فکر کرده اید که چگونه امروز یک فیلم کلاسیک را تماشا می‌کنید»
- `narration_fa_crit`: reported_lang=`fa`; FA-PERSIAN — 11,375 Arabic chars (as expected).

دروازه ASR پارامتر زبان را نادیده می‌گیرد؛ صدای انگلیسی نقد هم به متن فارسی (حروف
عربی) تبدیل شد. متن انگلیسیِ صحنه‌ها از خود زیرنویس انگلیسی فیلم می‌آید، نه از ASR.

## Pipeline options / گزینه‌های خط تولید

`max_duration=None` · `max_scene_repeats=2` · `segment_duration_mode=random`
(3–7 s, seed=42) · `interval_seconds=4.0` · `min_time_gap=30.0` · `n_results_per_chunk=3` ·
`similarity_threshold=0.75` + `ignore_threshold=True`

## Results / نتایج

| | `en_crit` | `fa_crit` |
|---|---|---|
| Narration / نریشن | 202 entries, 1388.25 s (23.1 min) | 171 entries, 1190.43 s (19.8 min) |
| Search matches / نتایج جستجو | 606 (202 chunks × 3) | 513 (171 chunks × 3) |
| Timeline segments / سگمنت‌ها | 72 (Σ 352.8 s) | 67 (Σ 324.1 s) |
| Score avg / min / max | 0.6975 / 0.5903 / 0.7704 | 0.6852 / 0.6110 / 0.7722 |
| **max scene repeats observed** | **2** (cap 2 ✓) | **2** (cap 2 ✓) |
| post-slice cap: kept/sub/drop | 67 / 5 / 4 → 72 final | 61 / 6 / 6 → 67 final |
| substitutions (cap / gap) | 44 / 9 (Σ53) | 41 / 13 (Σ54) |
| dropped (exhausted / no-cand) | 205 / 37 | 164 / 30 |
| final-filter sub / drop | 7 / 30 | 4 / 30 |
| replay verified vs timeline | **True** | **True** |

The scene-cap fix (multi-cluster absorption in `enforce_final_scene_cap`) holds: no scene
appears more than `max_scene_repeats=2` times in either output.
اصلاح کپ تکرار صحنه حفظ شد؛ هیچ صحنه‌ای بیشتر از ۲ بار تکرار نشده است.

## Outputs / خروجی‌ها

Host paths (container paths = same files under `/app/projects/godfather/outputs/`):

| File | Size | Duration |
|---|---|---|
| `projects/godfather/outputs/final_gf_en_crit.mp4` | 94,956,633 B (90.56 MB) | 353.00 s |
| `projects/godfather/outputs/final_gf_en_crit_light.mp4` | 19,552,738 B (18.65 MB) | 353.03 s |
| `projects/godfather/outputs/final_gf_fa_crit.mp4` | 84,425,190 B (80.51 MB) | 323.97 s |
| `projects/godfather/outputs/final_gf_fa_crit_light.mp4` | 19,670,955 B (18.76 MB) | 324.00 s |

Full-quality = CRF 18; light = adaptive bitrate, < 20 MB. Audio = the original critique m4a.
Also on disk: `timeline_gf_{en,fa}_crit.json`, `search_gf_{en,fa}_crit.json`,
`godfather_run_report.{json,txt}`, `gf_pre_report.json`.

## Delivery backend / بکند دانلود

`GET /api/outputs/{filename}` (`/app/api/routes/delivery.py`, **already implemented**)
streams any final video from any project's `outputs/` dir (extension allow-list,
path-traversal rejected). Verified:

- ranged GET → **HTTP 206** `video/mp4` for all 4 files
- traversal (`..%2F`) → HTTP 404 · unknown ext → 400
- full download of all 4 files byte-exact via the LAN tunnel (see below)

### LAN access / دسترسی از شبکه

Direct LAN URL pattern:

```
http://172.30.0.133:8510/api/outputs/final_gf_en_crit_light.mp4
http://172.30.0.133:8510/api/outputs/final_gf_fa_crit_light.mp4
http://172.30.0.133:8510/api/outputs/final_gf_en_crit.mp4
http://172.30.0.133:8510/api/outputs/final_gf_fa_crit.mp4
```

**Finding / یافته شبکه:** port 8510 is currently **blocked by the server firewall for
external hosts** — from the workstation, ports 22 and 4000 connect but 6333 and 8510 do
not. The listener is correct (`0.0.0.0:8510`, docker `8510:8500`) and the API answers on
the server itself. The account `saber` has no sudo, so the rule can't be changed from here.
For direct LAN access an admin needs: `sudo ufw allow 8510/tcp` (firewalld is inactive;
ufw/nftables suspected — not verifiable without root).

**Verified workaround / راه‌حل تأییدشده (SSH tunnel):**

```
ssh -N -L 8510:127.0.0.1:8510 s52
```

then browse / download `http://127.0.0.1:8510/api/outputs/<file>` — tested from the
workstation: `/api/health` → 200 and all 4 files downloaded byte-exact.
تونل SSH تست شد: هر ۴ فایل بدون خطا دانلود شدند.

## Where to view on the server / محل مشاهده در سرور

- Outputs (host): `/home/saber/saberprojects/filmer/projects/godfather/outputs/`
- Outputs (container): `/app/projects/godfather/outputs/`
- Media (host): `/home/saber/saberprojects/filmer/films/godfather/`
- Reports (host): `/home/saber/saberprojects/filmer/projects/godfather/outputs/godfather_run_report.{json,txt}`
  (machine-readable full stats: `godfather_run_report.json`)

## Runners / اسکریپت‌های اجرا

- `gf_pre.py` (repo root) — builds `godfather_en` index + ASR transcribes both m4as +
  language check. Run:
  `docker exec -d filmer sh -c 'python3 -u /app/gf_pre.py > /app/projects/godfather/outputs/gf_pre_stdout.txt 2>&1'`
- `run_godfather.py` (repo root) — waits for the 720p video + preconditions, then for
  each scenario: search → timeline (stats + replay verification) → render CRF18 →
  make_light → reports. Run:
  `docker exec -d filmer sh -c 'python3 -u /app/run_godfather.py > /app/projects/godfather/outputs/godfather_run_stdout.txt 2>&1'`

Both read keys from the environment (`LITELLM_API_KEY`, `QDRANT_API_KEY`) with the same
fallback pattern as `run_chef_full.py`; no secrets hardcoded.

## Verification / اعتبارسنجی

- 720p transcode complete: ffprobe duration 9363.99 s == source 9363.987 s ✓
- `godfather_en` = 102 points == 102 chunks ✓
- Scene cap: `max_scene_repeats_observed=2` in both outputs; replay-vs-timeline verified
  `True` in both ✓
- Delivery: HTTP 206 ranged + 404 traversal + full byte-exact downloads ✓
- `errors: []` in `godfather_run_report.json` ✓
