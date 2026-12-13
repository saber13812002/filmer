"""GODFATHER PRE-RUN: movie index + ASR transcription + language check.

  1. Build Qdrant collection 'godfather_en' from the ENGLISH forced SRT
     (godfather_en.srt — 102 entries, 00:42:32 -> 02:06:12).
     Both critique scenarios (English + Persian) will search this SAME
     collection, per user instruction.
  2. Transcribe both critique m4as to SRT via the ASR gateway
     (narration_en_crit.m4a, narration_fa_crit.m4a).
  3. Record ASR language/script check (the gateway is known to ignore the
     language parameter and return Persian Arabic-script text even for
     English audio — verified here on the produced SRTs).

Outputs (on disk, bind-mounted):
    /app/projects/godfather/outputs/gf_pre_report.json
    /app/films/godfather/narration_en_crit.srt
    /app/films/godfather/narration_fa_crit.srt

Run:
  docker exec -d filmer sh -c 'python3 -u /app/gf_pre.py > /app/projects/godfather/outputs/gf_pre_stdout.txt 2>&1'
"""
import sys, os, json, time, re
sys.path.insert(0, "/app")
os.chdir("/app")
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

GF = "/app/films/godfather"
OUT = Path("/app/projects/godfather/outputs")
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "gf_pre_log.txt"


def log(m):
    line = f"[{time.strftime('%H:%M:%S')}] {m}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _key_from(pattern):
    try:
        m = re.search(pattern, Path("/app/run_chef_search.py").read_text(encoding="utf-8"))
        return m.group(1) if m else ""
    except Exception:
        return ""


LITELLM_URL = "http://172.30.0.133:4000"
LITELLM_KEY = os.environ.get("LITELLM_API_KEY", "").strip() or _key_from(r"LITELLM_KEY\s*=\s*\"([^\"]+)\"")
os.environ.setdefault("LITELLM_API_KEY", LITELLM_KEY)
QDRANT_URL = "http://172.30.0.133:6333"
QDRANT_KEY = os.environ.get("QDRANT_API_KEY", "").strip() or _key_from(r"QDRANT_KEY\s*=\s*\"([^\"]+)\"")
EMBED_MODEL = "Qwen3-Embedding-0.6B"
EMBED_DIM = 1024
COLLECTION = "godfather_en"

report = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
          "index": None, "asr": {}, "errors": []}


def ffprobe_dur(p):
    import subprocess
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
            capture_output=True, text=True, timeout=120).stdout.strip()
        return round(float(out), 2)
    except Exception:
        return None


def srt_last_end(srt_path):
    from src.utils.srt_parser import parse_srt_file
    es = parse_srt_file(Path(srt_path))
    return round(es[-1].end_time, 2) if es else None


def embed_text(text, max_retries=10):
    import urllib.request
    payload = json.dumps({'model': EMBED_MODEL, 'input': [text]}).encode('utf-8')
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(
                f"{LITELLM_URL}/v1/embeddings", data=payload,
                headers={"Content-Type": "application/json",
                         "Authorization": f"Bearer {LITELLM_KEY}"})
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode('utf-8'))['data'][0]['embedding']
        except Exception as e:
            wait = min(30, 2 * (attempt + 1))
            if attempt == 0 or (attempt + 1) % 5 == 0:
                log(f"    embed err ({attempt + 1}/{max_retries}): {e}, retry in {wait}s")
            time.sleep(wait)
    raise RuntimeError("embedding failed after retries")


def script_stats(text):
    a = sum(1 for c in text if "\u0600" <= c <= "\u06FF")
    l = sum(1 for c in text if "a" <= c.lower() <= "z")
    if not text.strip():
        lab = "EMPTY"
    elif a > l * 2:
        lab = "FA-PERSIAN(ARABIC-SCRIPT)"
    elif l > a * 2:
        lab = "EN-ENGLISH(LATIN-SCRIPT)"
    else:
        lab = "MIXED"
    return a, l, lab


def build_index():
    from src.utils.srt_parser import parse_srt_file
    from src.core.chunking import chunk_srt_entries_3_sentence
    from src.adapters.qdrant_adapter import QdrantAdapter

    srt = f"{GF}/godfather_en.srt"
    entries = parse_srt_file(Path(srt))
    chunks = chunk_srt_entries_3_sentence(entries)
    log(f"index: {len(entries)} srt entries -> {len(chunks)} 3-sentence chunks")
    texts = [c.text for c in chunks]
    metas = []
    for c in chunks:
        center = c.entries[len(c.entries) // 2]
        metas.append({
            "start_time": round(center.start_time, 3),
            "end_time": round(center.end_time, 3),
            "srt_start": round(c.start_time, 3),
            "srt_end": round(c.end_time, 3),
            "movie": "godfather", "lang": "en",
        })

    ckpt_f = OUT / "ckpt_gf_index.json"
    embeddings, start_idx = [], 0
    if ckpt_f.exists():
        ck = json.loads(ckpt_f.read_text(encoding="utf-8"))
        embeddings = ck["embeddings"]
        start_idx = ck["count"]
        if len(embeddings) != start_idx:
            start_idx = len(embeddings)
        log(f"    resume index at {start_idx}/{len(chunks)}")

    def work(i):
        return embed_text(texts[i])
    with ThreadPoolExecutor(max_workers=3) as ex:
        for emb in ex.map(work, range(start_idx, len(chunks))):
            embeddings.append(emb)
            if len(embeddings) % 25 == 0 or len(embeddings) == len(chunks):
                ckpt_f.write_text(
                    json.dumps({"count": len(embeddings), "embeddings": embeddings}),
                    encoding="utf-8")
                log(f"    embedded {len(embeddings)}/{len(chunks)}")

    ids = [f"gf_chunk_{i:04d}" for i in range(len(chunks))]
    db = QdrantAdapter(collection_name=COLLECTION, url=QDRANT_URL,
                       api_key=QDRANT_KEY, dimension=EMBED_DIM)
    db.upsert_chunks(texts, embeddings, metas, ids)
    n = db.count()
    db.close()
    ckpt_f.unlink(missing_ok=True)
    log(f"index: {COLLECTION} -> {n} points")
    report["index"] = {
        "collection": COLLECTION, "srt": srt,
        "srt_entries": len(entries), "chunks": len(chunks), "points": n,
        "srt_first_start_s": round(entries[0].start_time, 2) if entries else None,
        "srt_last_end_s": round(entries[-1].end_time, 2) if entries else None,
        "note": ("ENGLISH FORCED (sparse) SRT: starts at 00:42:32, ends 02:06:12. "
                 "No subtitle coverage for the first ~42 minutes of the film; "
                 "scene search is therefore limited to the 42:32-02:06:12 span."),
    }


def asr_one(name):
    from src.adapters.asr_adapter import ASRAdapter, ASRServiceConfig
    audio = f"{GF}/{name}.m4a"
    srt_out = f"{GF}/{name}.srt"
    svc = ASRServiceConfig(name="asr-ismc", base_url="http://172.30.0.133:4000/v1",
                           model="asr-ismc", api_key_env="LITELLM_API_KEY")
    adapter = ASRAdapter([svc])
    t0 = time.time()
    r = adapter.transcribe_to_srt(Path(audio), Path(srt_out), language="auto")
    log(f"asr {name}: {r['entries']} entries in {time.time() - t0:.0f}s "
        f"(service={r['service']!r}, reported_lang={r['language']!r})")
    text = Path(srt_out).read_text(encoding="utf-8")
    txt = re.sub(r"^\s*\d+\s*$|[0-9]{2}:[0-9]{2}:[0-9]{2},[0-9]{3}\s*-\s*"
                 r"[0-9]{2}:[0-9]{2}:[0-9]{2},[0-9]{3}", "", text, flags=re.M)
    a, l, lab = script_stats(txt)
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
    lines = [ln for ln in lines if not ln.isdigit() and ":" not in ln]
    first_block = lines[0] if lines else ""
    report["asr"][name] = {
        "m4a": audio, "srt": srt_out, "entries": r["entries"],
        "m4a_duration_s": ffprobe_dur(audio),
        "srt_last_end_s": srt_last_end(srt_out),
        "service": r["service"], "reported_language": r["language"],
        "arabic_chars": a, "latin_chars": l, "script": lab,
        "text_sample": first_block[:160],
    }


def main():
    log("=== GODFATHER PRE-RUN (index + ASR) ===")
    try:
        build_index()
    except Exception as e:
        import traceback
        report["errors"].append(f"index: {type(e).__name__}: {e}\n{traceback.format_exc()[-600:]}")
        log(f"ERROR index: {e}")
    for name in ("narration_en_crit", "narration_fa_crit"):
        try:
            asr_one(name)
        except Exception as e:
            import traceback
            report["errors"].append(f"asr {name}: {type(e).__name__}: {e}\n{traceback.format_exc()[-600:]}")
            log(f"ERROR asr {name}: {e}")
    report["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    (OUT / "gf_pre_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"pre-report: {OUT / 'gf_pre_report.json'}")
    log("=== GF PRE DONE ===")


if __name__ == "__main__":
    main()
