import os
"""Fix: Upsert chef_en in batches from checkpoint, then do FA + search + timeline.
Run: docker exec -i filmer python3 -u -
"""
import sys, os, json, time, urllib.request
sys.path.insert(0, '/app')
os.chdir('/app')

from pathlib import Path
from src.utils.srt_parser import parse_srt_file
from src.core.chunking import chunk_srt_entries_3_sentence
from src.adapters.qdrant_adapter import QdrantAdapter

CHEF_DIR = "/app/films/chef"
EN_SRT = f"{CHEF_DIR}/chef_en.srt"
FA_SRT = f"{CHEF_DIR}/chef_fa.srt"
EN_NARR_SRT = f"{CHEF_DIR}/narration_en.srt"
FA_NARR_SRT = f"{CHEF_DIR}/narration_fa.srt"
PROJECT = "chef"
OUT = Path(f"/app/projects/{PROJECT}/outputs")
OUT.mkdir(parents=True, exist_ok=True)

LITELLM_URL = "http://172.30.0.133:4000"
LITELLM_KEY = os.environ.get("LITELLM_API_KEY", "").strip()
QDRANT_URL = "http://172.30.0.133:6333"
QDRANT_KEY = os.environ.get("QDRANT_API_KEY", "").strip()
EMBED_DIM = 1024
EMBED_MODEL = "Qwen3-Embedding-0.6B"

LOG_FILE = OUT / "pipeline_log.txt"

def log(msg):
    ts = time.strftime('%H:%M:%S')
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    with open(LOG_FILE, 'a', encoding='utf-8') as f:
        f.write(line + "\n")

def embed_text(text, max_retries=10):
    payload = json.dumps({'model': EMBED_MODEL, 'input': [text]}).encode('utf-8')
    for attempt in range(max_retries):
        try:
            req = urllib.request.Request(
                f"{LITELLM_URL}/v1/embeddings",
                data=payload,
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {LITELLM_KEY}"},
            )
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.loads(resp.read().decode('utf-8'))['data'][0]['embedding']
        except Exception as e:
            wait = min(30, 2 * (attempt + 1))
            if attempt == 0 or (attempt + 1) % 5 == 0:
                log(f"    Embed error (attempt {attempt+1}/{max_retries}): {e}, retrying in {wait}s")
            time.sleep(wait)
    raise RuntimeError(f"Embedding failed after {max_retries} attempts")

def batch_upsert(collection_name, chunks, embeddings, metadatas, ids, batch_size=200):
    """Upsert in batches to avoid Qdrant 32MB payload limit."""
    db = QdrantAdapter(collection_name=collection_name, url=QDRANT_URL, api_key=QDRANT_KEY, dimension=EMBED_DIM)
    total = len(chunks)
    for start in range(0, total, batch_size):
        end = min(start + batch_size, total)
        db.upsert_chunks(
            chunks=[c.text for c in chunks[start:end]],
            embeddings=embeddings[start:end],
            metadatas=metadatas[start:end],
            ids=ids[start:end]
        )
        log(f"    Upserted {end}/{total} to {collection_name}")
    log(f"    All {total} chunks upserted to {collection_name}")

def index_srt_with_batch(srt_path, collection_name, checkpoint_file):
    """Index SRT with checkpointing + batch upsert."""
    log(f"  Indexing {srt_path} -> {collection_name}")
    entries = parse_srt_file(Path(srt_path))
    chunks = chunk_srt_entries_3_sentence(entries)
    total = len(chunks)
    log(f"    {len(entries)} entries, {total} chunks")
    
    # Check for checkpoint
    embeddings = []
    start_idx = 0
    if checkpoint_file.exists():
        ckpt = json.loads(checkpoint_file.read_text(encoding='utf-8'))
        embeddings = ckpt["embeddings"]
        start_idx = ckpt["count"]
        log(f"    Resuming from checkpoint at {start_idx}/{total}")
    
    t0 = time.time()
    for i in range(start_idx, total):
        embeddings.append(embed_text(chunks[i].text))
        if (i + 1) % 100 == 0:
            elapsed = time.time() - t0
            rate = (i + 1 - start_idx) / elapsed if elapsed > 0 else 0
            eta = (total - i - 1) / rate if rate > 0 else 0
            log(f"    Embedded {i+1}/{total} ({rate:.2f}/s, ETA {eta/60:.1f}min)")
            checkpoint_file.write_text(json.dumps({"count": i + 1, "embeddings": embeddings}), encoding='utf-8')
    
    # Save final checkpoint
    checkpoint_file.write_text(json.dumps({"count": total, "embeddings": embeddings}), encoding='utf-8')
    
    # Build metadatas
    metadatas, ids = [], []
    for i, chunk in enumerate(chunks):
        metadatas.append({
            "start_time": chunk.current_start_time,
            "end_time": chunk.current_end_time,
            "center_time": (chunk.current_start_time + chunk.current_end_time) / 2.0,
            "duration": chunk.current_duration,
            "word_count": chunk.word_count,
            "sentence_index": i,
            "sentence_count": len(chunk.entries),
        })
        ids.append(f"chef_{i:06d}")
    
    # Batch upsert
    batch_upsert(collection_name, chunks, embeddings, metadatas, ids)
    log(f"    Indexed {total} chunks in {time.time()-t0:.0f}s")
    checkpoint_file.unlink(missing_ok=True)
    return total

def search_narration(narration_srt_path, collection_name, checkpoint_file):
    """Search narration with checkpointing."""
    log(f"  Search: {Path(narration_srt_path).name} -> {collection_name}")
    entries = parse_srt_file(Path(narration_srt_path))
    chunks = chunk_srt_entries_3_sentence(entries)
    total = len(chunks)
    db = QdrantAdapter(collection_name=collection_name, url=QDRANT_URL, api_key=QDRANT_KEY, dimension=EMBED_DIM)
    
    all_matches = []
    start_idx = 0
    if checkpoint_file.exists():
        ckpt = json.loads(checkpoint_file.read_text(encoding='utf-8'))
        all_matches = ckpt["matches"]
        start_idx = ckpt["count"]
        log(f"    Resuming search from {start_idx}/{total}")
    
    t0 = time.time()
    for i in range(start_idx, total):
        chunk = chunks[i]
        center = chunk.entries[len(chunk.entries)//2] if chunk.entries else None
        nt = center.start_time if center else chunk.start_time
        qe = embed_text(chunk.text)
        res = db.query(embedding=qe, n_results=3)
        
        for j, id_val in enumerate(res["ids"][0]):
            md = res["metadatas"][0][j]
            all_matches.append({
                "segment_id": id_val, "start_time": md["start_time"], "end_time": md["end_time"],
                "similarity_score": 1.0 - res["distances"][0][j],
                "narration_text": chunk.text, "narration_file_id": Path(narration_srt_path).stem,
                "narration_time": nt, "chunk_index": i, "result_rank": j,
            })
        if (i+1) % 50 == 0:
            elapsed = time.time() - t0
            rate = (i + 1 - start_idx) / elapsed if elapsed > 0 else 0
            eta = (total - i - 1) / rate if rate > 0 else 0
            log(f"    Searched {i+1}/{total} ({rate:.2f}/s, ETA {eta/60:.1f}min)")
            checkpoint_file.write_text(json.dumps({"count": i + 1, "matches": all_matches}), encoding='utf-8')
    
    checkpoint_file.write_text(json.dumps({"count": total, "matches": all_matches}), encoding='utf-8')
    log(f"    {len(all_matches)} matches in {time.time()-t0:.0f}s")
    checkpoint_file.unlink(missing_ok=True)
    return all_matches

def build_timeline(narration_srt_path, matches, label):
    from src.core.matching import Match
    from src.core.timeline_builder import build_timeline_for_narration_intervals, save_timeline_json
    from src.contracts.models.timeline import TimelineOptions
    
    entries = parse_srt_file(Path(narration_srt_path))
    entries.sort(key=lambda e: e.start_time)
    
    mbn = {}
    for m in matches:
        nt = m.get("narration_time", 0.0)
        ei = 0
        for i, e in enumerate(entries):
            if e.start_time <= nt <= e.end_time:
                ei = i; break
        match = Match(segment_id=m["segment_id"], start_time=m["start_time"], end_time=m["end_time"],
                      similarity_score=m["similarity_score"], narration_text=m.get("narration_text",""),
                      narration_time=nt, narration_file_id=m.get("narration_file_id"))
        mbn.setdefault(ei, []).append(match)
    for idx in mbn:
        mbn[idx].sort(key=lambda m: m.similarity_score, reverse=True)
    
    opts = TimelineOptions(max_duration=180.0, similarity_threshold=0.75, ignore_threshold=True,
                           segment_duration_mode="subtitle_sync")
    tl = build_timeline_for_narration_intervals(
        narration_entries=entries, matches_by_narration=mbn,
        input_video_path="/app/films/chef/chef_720p.mp4",
        narration_audio_path=narration_srt_path,
        output_video_path=str(OUT / f"final_{label}.mp4"),
        interval_seconds=4.0, min_time_gap=30.0, project_id=f"{PROJECT}_{label}", options=opts)
    
    save_timeline_json(tl, OUT / f"timeline_{label}.json")
    scores = [s.score for s in tl.segments if s.score is not None]
    td = sum(s.end - s.start for s in tl.segments)
    log(f"  {label}: {len(tl.segments)} segs, {td:.1f}s, avg={sum(scores)/len(scores):.4f}" if scores else f"  {label}: 0 segs")
    return {"label": label, "segment_count": len(tl.segments), "total_duration": round(td,1),
            "avg_score": round(sum(scores)/len(scores),4) if scores else None,
            "min_score": round(min(scores),4) if scores else None, "max_score": round(max(scores),4) if scores else None,
            "timeline_file": str(OUT / f"timeline_{label}.json"),
            "segments": [{"start":round(s.start,3),"end":round(s.end,3),"score":round(s.score,4) if s.score else None} for s in tl.segments]}

# =====================================================================
log("=== CHEF PIPELINE FIX (batch upsert) ===")

log("=== INDEX (with batch upsert) ===")
t0 = time.time()
# EN: checkpoint exists with all 1988 embeddings, just need to upsert in batches
en_c = index_srt_with_batch(EN_SRT, "chef_en", OUT / "ckpt_en.json")
# FA: needs full embedding
fa_c = index_srt_with_batch(FA_SRT, "chef_fa", OUT / "ckpt_fa.json")
log(f"Index done: {time.time()-t0:.0f}s ({en_c}+{fa_c} chunks)")

log("=== SEARCH ===")
t0 = time.time()
m1 = search_narration(EN_NARR_SRT, "chef_en", OUT / "ckpt_s1.json")
(OUT/"search_en_en.json").write_text(json.dumps(m1,indent=2,ensure_ascii=False),encoding='utf-8')
m2 = search_narration(EN_NARR_SRT, "chef_fa", OUT / "ckpt_s2.json")
(OUT/"search_en_fa.json").write_text(json.dumps(m2,indent=2,ensure_ascii=False),encoding='utf-8')
m3 = search_narration(FA_NARR_SRT, "chef_en", OUT / "ckpt_s3.json")
(OUT/"search_fa_en.json").write_text(json.dumps(m3,indent=2,ensure_ascii=False),encoding='utf-8')
m4 = search_narration(FA_NARR_SRT, "chef_fa", OUT / "ckpt_s4.json")
(OUT/"search_fa_fa.json").write_text(json.dumps(m4,indent=2,ensure_ascii=False),encoding='utf-8')
log(f"Search done: {time.time()-t0:.0f}s")

log("=== TIMELINE ===")
r = {}
r["en_en"] = build_timeline(EN_NARR_SRT, m1, "en_en")
r["en_fa"] = build_timeline(EN_NARR_SRT, m2, "en_fa")
r["fa_en"] = build_timeline(FA_NARR_SRT, m3, "fa_en")
r["fa_fa"] = build_timeline(FA_NARR_SRT, m4, "fa_fa")

report = {
    "project": "chef", "movie": "Chef (2014)",
    "movie_video": "/app/films/chef/chef_720p.mp4",
    "movie_srt_en": EN_SRT, "movie_srt_fa": FA_SRT,
    "narration_en_srt": EN_NARR_SRT, "narration_fa_srt": FA_NARR_SRT,
    "en_chunks": en_c, "fa_chunks": fa_c,
    "combinations": r, "duration_mode": "subtitle_sync",
}
(OUT/"chef_report.json").write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')

lines = ["="*90,"CHEF (2014) DUAL-LANGUAGE PIPELINE REPORT","="*90,""]
lines.append(f"Movie: Chef (2014) - {en_c} entries, ~1h49m")
lines.append(f"Video: /app/films/chef/chef_720p.mp4")
lines.append("")
lines.append(f"EN narration: 164 segments | FA narration: 217 segments")
lines.append("")
lines.append(f"{'Combination':<12} {'Segs':>6} {'Total':>10} {'Avg':>8} {'Min':>8} {'Max':>8}")
lines.append("-"*56)
for l, d in r.items():
    lines.append(f"{l:<12} {d['segment_count']:>6} {d['total_duration']:>8.1f}s {d['avg_score']:>8.4f} {d['min_score']:>8.4f} {d['max_score']:>8.4f}")
lines.append("")
(OUT/"chef_review.txt").write_text('\n'.join(lines),encoding='utf-8')
log(f"\nReport: {OUT/'chef_report.json'}")
log(f"Review: {OUT/'chef_review.txt'}")
log("=== DONE ===")
