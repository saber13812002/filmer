"""ASR language verification for narration_en.m4a / narration_fa.m4a.

Transcribes the first 60 s of each podcast with language=auto (and, for the
"en" file, also language=en) and records:
  * the language the service reports,
  * the script of the returned text (Persian/Arabic vs Latin),
  * a text sample,
plus the script of the *existing* SRT files (the sources actually used by the
timeline stage).  Output: /app/projects/chef/outputs/asr_lang_check.json

Run: docker exec -d filmer sh -c 'python3 -u /app/asr_lang_check.py > /app/projects/chef/outputs/asr_lang_check_stdout.txt 2>&1'
"""
import sys, os, json, time, re, subprocess
sys.path.insert(0, "/app")
os.chdir("/app")
from pathlib import Path

OUT = Path("/app/projects/chef/outputs")
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "asr_lang_check_log.txt"


def log(m):
    line = f"[{time.strftime('%H:%M:%S')}] {m}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def script_stats(t):
    a = sum(1 for c in t if "\u0600" <= c <= "\u06FF")
    l = sum(1 for c in t if "a" <= c.lower() <= "z")
    if not t.strip():
        lab = "EMPTY"
    elif a > l * 2:
        lab = "FA-PERSIAN(ARABIC-SCRIPT)"
    elif l > a * 2:
        lab = "EN-ENGLISH(LATIN-SCRIPT)"
    else:
        lab = "MIXED"
    return a, l, lab


def _get_key(pattern):
    m = re.search(pattern, Path("/app/run_chef_search.py").read_text(encoding="utf-8"))
    return m.group(1) if m else ""


key = os.environ.get("LITELLM_API_KEY", "").strip() or _get_key(r"LITELLM_KEY\s*=\s*\"([^\"]+)\"")
os.environ["LITELLM_API_KEY"] = key

SAMPLE_SECS = 60
result = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
          "sample_seconds": SAMPLE_SECS, "checks": {}}

for name in ("narration_en", "narration_fa"):
    path = f"/app/films/chef/{name}.m4a"
    entry = {}
    srt = f"/app/films/chef/{name}.srt"
    if Path(srt).exists():
        txt = Path(srt).read_text(encoding="utf-8", errors="replace")
        first_block = txt.split("\n\n")[0]
        a, l, lab = script_stats(first_block)
        entry["existing_srt"] = {
            "path": srt,
            "first_block": first_block[:400],
            "script": lab,
            "arabic_chars": a, "latin_chars": l,
        }
        log(f"{name}.srt first block script={lab} :: {first_block[:160]!r}")
    langs = ["auto", "en"] if name == "narration_en" else ["auto"]
    for lang in langs:
        tag = f"asr_{lang}"
        sample = OUT / f"asr_check_{name}_{lang}.mp3"
        r = subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", "0", "-t", str(SAMPLE_SECS),
             "-i", path, "-ac", "1", "-ar", "16000", "-c:a", "libmp3lame", "-q:a", "4",
             str(sample)],
            capture_output=True, text=True)
        if r.returncode != 0 or not sample.exists():
            entry[tag] = {"ok": False, "error": f"ffmpeg sample failed: {r.stderr[-300:]}"}
            log(f"{name} {lang}: sample failed {r.stderr[:200]}")
            continue
        last_err = None
        for attempt in range(4):
            try:
                from src.adapters.asr_adapter import ASRAdapter, ASRServiceConfig
                svc = ASRServiceConfig(
                    name="asr-ismc",
                    base_url="http://172.30.0.133:4000/v1",
                    model="asr-ismc",
                    api_key_env="LITELLM_API_KEY",
                    default_language="fa",
                    timeout=180.0,
                )
                ad = ASRAdapter([svc])
                res = ad.transcribe(sample, language=lang)
                text = (res.get("text") or "").strip()
                a, l, lab = script_stats(text)
                entry[tag] = {
                    "ok": True,
                    "requested_language": lang,
                    "reported_language": res.get("language"),
                    "text_sample": text[:600],
                    "arabic_chars": a, "latin_chars": l, "script": lab,
                    "segments": len(res.get("segments") or []),
                    "service": "asr-ismc",
                }
                log(f"{name} {lang}: OK reported={res.get('language')!r} script={lab} :: {text[:150]!r}")
                last_err = None
                break
            except Exception as e:
                last_err = str(e)[:300]
                log(f"{name} {lang}: attempt {attempt + 1}/4 failed: {last_err}")
                time.sleep(15 * (attempt + 1))
        if last_err and tag not in entry:
            entry[tag] = {"ok": False, "error": last_err}
    result["checks"][name] = entry

(OUT / "asr_lang_check.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
log("SAVED asr_lang_check.json")
