"""GODFATHER SCENARIO RUN — two critique scenarios, one movie index.

The Godfather (1972) has ONE movie subtitle file (English forced, 102
entries). Per user instruction BOTH critiques search that same English
collection:

  * en_crit : English critique (How_4K_TVs_Ruin_The_Godfather.m4a)
              ASR->SRT -> search 'godfather_en' -> timeline -> render
  * fa_crit : Persian critique (راز_هک_سیستم_عصبی_در_پدرخوانده, .m4a)
              ASR->SRT -> search 'godfather_en' -> timeline -> render

TimelineOptions (identical to the chef full run):
  max_duration=None | max_scene_repeats=2 | segment_duration_mode=random
  (3-7 s, seed=42) | interval_seconds=4.0 | min_time_gap=30.0 | n_results=3

Render: full-quality (CRF 18) + lightweight < 20 MB (adaptive bitrate).
Reports on disk:
  /app/projects/godfather/outputs/godfather_run_report.json
  /app/projects/godfather/outputs/godfather_run_report.txt
LAN download (delivery backend, GET /api/outputs/{filename}):
  http://172.30.0.133:8510/api/outputs/<final file>

Run:
  docker exec -d filmer sh -c 'python3 -u /app/run_godfather.py > /app/projects/godfather/outputs/godfather_run_stdout.txt 2>&1'
"""
import sys, os, json, time, re, subprocess
sys.path.insert(0, "/app")
os.chdir("/app")
from pathlib import Path

GF = "/app/films/godfather"
VIDEO = f"{GF}/godfather_720p.mp4"
OUT = Path("/app/projects/godfather/outputs")
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "godfather_run_log.txt"
LAN_BASE = "http://172.30.0.133:8510/api/outputs"

COMBOS = {
    # label: (narration srt, narration m4a, collection)
    "en_crit": (f"{GF}/narration_en_crit.srt", f"{GF}/narration_en_crit.m4a", "godfather_en"),
    "fa_crit": (f"{GF}/narration_fa_crit.srt", f"{GF}/narration_fa_crit.m4a", "godfather_en"),
}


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

EXPECTED_VIDEO_DUR = 9363.987  # source webm duration (ffprobe)

report = {
    "project": "godfather",
    "movie": "The Godfather (1972) — 1080p BluRay Farsi Dubbed (webm source), 720p render",
    "run": "GODFATHER scenario: English + Persian critique, one English movie index",
    "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    "options": {
        "max_duration": None,
        "max_scene_repeats": 2,
        "segment_duration_mode": "random",
        "segment_duration_range_s": [3.0, 7.0],
        "segment_duration_seed": 42,
        "similarity_threshold": 0.75,
        "ignore_threshold": True,
        "interval_seconds": 4.0,
        "min_time_gap": 30.0,
        "n_results_per_chunk": 3,
    },
    "movie_video": VIDEO,
    "movie_index": {
        "collection": "godfather_en",
        "srt": f"{GF}/godfather_en.srt",
        "note": ("Single English FORCED (sparse) SRT: 102 entries, "
                 "00:42:32 -> 02:06:12. Both scenarios search this same "
                 "collection (user instruction: Persian critique also "
                 "searched against the English subtitle). No subtitle "
                 "coverage for the first ~42 minutes."),
    },
    "narration_sources": {
        "en_crit": {"srt": COMBOS["en_crit"][0], "m4a": COMBOS["en_crit"][1],
                    "collection": "godfather_en",
                    "source": "How_4K_TVs_Ruin_The_Godfather.m4a (English critique)"},
        "fa_crit": {"srt": COMBOS["fa_crit"][0], "m4a": COMBOS["fa_crit"][1],
                    "collection": "godfather_en",
                    "source": "راز_هک_سیستم_عصبی_در_پدرخوانده (Persian critique)"},
    },
    "combinations": {},
    "outputs": [],
    "download_urls": {},
    "asr_language_check": None,
    "errors": [],
}


def ffprobe_dur(p):
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(p)],
            capture_output=True, text=True, timeout=120).stdout.strip()
        return round(float(out), 2)
    except Exception:
        return None


def save_report():
    (OUT / "godfather_run_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


def wait_for_video(max_wait_s=14400):
    """Poll until the 720p transcode is complete (moov atom + full duration)."""
    t0 = time.time()
    while time.time() - t0 < max_wait_s:
        dur = ffprobe_dur(VIDEO)
        if dur is not None and dur >= EXPECTED_VIDEO_DUR * 0.95:
            log(f"video ready: {VIDEO} duration={dur}s")
            return dur
        log(f"video not ready yet (dur={dur}), waiting 60s...")
        time.sleep(60)
    raise RuntimeError("video transcode did not finish within max wait")


def wait_for_pre(max_wait_s=7200):
    """Poll until the movie index + both narration SRTs exist."""
    t0 = time.time()
    while time.time() - t0 < max_wait_s:
        ok_coll = True
        try:
            from src.pipeline import count_points
            n = count_points("godfather_en", QDRANT_URL, QDRANT_KEY)
            ok_coll = n > 0
            log(f"godfather_en points: {n}")
        except Exception as e:
            ok_coll = False
            log(f"collection not ready: {e}")
        missing = [s for s, _, _ in COMBOS.values() if not Path(s).exists()]
        if ok_coll and not missing:
            return
        log(f"preconditions missing (coll={ok_coll}, missing={missing}), waiting 60s...")
        time.sleep(60)
    raise RuntimeError("preconditions (index + narration SRTs) not met in time")


def main():
    log("=== GODFATHER SCENARIO RUN (en_crit + fa_crit) ===")
    from src.pipeline import (
        search_narration, build_matches_by_narration, count_points,
        render_timeline, make_light, srt_first_last,
    )
    from src.core.timeline_stats import replay_selection_stats, scene_usage_report
    from src.core.timeline_builder import build_timeline_for_narration_intervals, save_timeline_json
    from src.core.timeline_builder import (
        _apply_duration_mode, enforce_final_scene_cap, final_candidates_for,
    )
    from src.contracts.models.timeline import TimelineOptions, Segment as _Seg

    report["movie_video_duration_sec"] = wait_for_video()

    wait_for_pre()
    idx_cnt = count_points("godfather_en", QDRANT_URL, QDRANT_KEY)
    report["index_counts"] = {"godfather_en": idx_cnt}
    try:
        pre = json.loads((OUT / "gf_pre_report.json").read_text(encoding="utf-8"))
        report["asr_language_check"] = pre.get("asr")
        if pre.get("index"):
            report["movie_index"].update({k: v for k, v in pre["index"].items()
                                          if k in ("srt_entries", "chunks", "points",
                                                    "srt_first_start_s", "srt_last_end_s")})
        report["errors"].extend(pre.get("errors", []))
    except Exception as e:
        report["errors"].append(f"gf_pre_report.json unreadable: {e}")
    save_report()

    t_all = time.time()
    for lab, (srt, m4a, coll) in COMBOS.items():
        log(f"--- combo {lab}: {Path(srt).name} -> {coll} ---")
        try:
            info = srt_first_last(srt)
            report["narration_sources"][lab]["srt_info"] = info
            report["narration_sources"][lab]["m4a_duration_sec"] = ffprobe_dur(m4a)
            log(f"narration {lab}: {info}")

            t0 = time.time()
            matches = search_narration(
                srt, coll,
                qdrant_url=QDRANT_URL, qdrant_key=QDRANT_KEY,
                embed_url=LITELLM_URL, embed_key=LITELLM_KEY,
                embed_model=EMBED_MODEL, dimension=EMBED_DIM, n_results=3,
                checkpoint_path=OUT / f"ckpt_gf_{lab}.json", log=log,
            )
            (OUT / f"search_gf_{lab}.json").write_text(
                json.dumps(matches, ensure_ascii=False, indent=1), encoding="utf-8")
            n_chunks = len({m["chunk_index"] for m in matches})
            log(f"    search {lab}: {len(matches)} matches / {n_chunks} chunks in {time.time() - t0:.0f}s")

            entries, mbn = build_matches_by_narration(srt, matches)

            opts = TimelineOptions(
                max_duration=None,
                similarity_threshold=0.75,
                ignore_threshold=True,
                segment_duration_mode="random",
                segment_duration_fixed=5.0,
                segment_duration_seed=42,
                max_scene_repeats=2,
            )
            tl = build_timeline_for_narration_intervals(
                narration_entries=entries,
                matches_by_narration=mbn,
                input_video_path=VIDEO,
                narration_audio_path=m4a,
                output_video_path=str(OUT / f"final_gf_{lab}.mp4"),
                interval_seconds=4.0,
                min_time_gap=30.0,
                project_id=f"godfather_{lab}",
                options=opts,
            )
            save_timeline_json(tl, OUT / f"timeline_gf_{lab}.json")

            # instrumented replay for repeat stats
            filtered, stats = replay_selection_stats(
                entries, mbn, cap=2, interval_seconds=4.0, min_time_gap=30.0)
            rep_segs = [_Seg(start=m.start_time, end=m.end_time,
                             score=m.similarity_score) for m in filtered]
            rep_segs = _apply_duration_mode(rep_segs, opts)
            rep_final = enforce_final_scene_cap(
                rep_segs, final_candidates_for(entries, mbn, filtered), 2)
            starts_tl = [round(s.start, 3) for s in tl.segments]
            starts_rp = [round(s.start, 3) for s in rep_final]
            verified = (len(starts_tl) == len(starts_rp)
                        and starts_tl == starts_rp)
            stats["replay_verified_against_timeline"] = verified
            if not verified:
                log(f"    WARN replay/timeline mismatch: tl={len(starts_tl)} rp={len(starts_rp)}")

            scene = scene_usage_report(tl.segments)
            scores = [s.score for s in tl.segments if s.score is not None]
            combo = {
                "narration_srt": srt,
                "narration_collection": coll,
                "narration_entries": len(entries),
                "search_chunks": n_chunks,
                "search_matches": len(matches),
                "timeline_segments": len(tl.segments),
                "timeline_sum_duration_s": round(sum(s.end - s.start for s in tl.segments), 1),
                "avg_score": round(sum(scores) / len(scores), 4) if scores else None,
                "min_score": round(min(scores), 4) if scores else None,
                "max_score": round(max(scores), 4) if scores else None,
                "scene_repeat_stats": stats,
                "scene_usage_final": scene,
                "final_cap_stats": (tl.metadata.final_cap_stats if tl.metadata else None),
                "timeline_file": str(OUT / f"timeline_gf_{lab}.json"),
                "search_file": str(OUT / f"search_gf_{lab}.json"),
            }
            fc = tl.metadata.final_cap_stats if tl.metadata else {}
            log(f"    timeline {lab}: {len(tl.segments)} segs, "
                f"max_scene_repeats_observed={scene['max_scene_repeats_observed']}, "
                f"post-slice-cap: applied={fc.get('applied')} sub={fc.get('substitutions')} "
                f"drop={fc.get('drops')}")

            # render full-quality
            t0 = time.time()
            full_out = render_timeline(OUT / f"timeline_gf_{lab}.json",
                                       m4a, OUT / f"final_gf_{lab}.mp4", log=log)
            full_size = full_out.stat().st_size / 1048576
            full_dur = ffprobe_dur(full_out)
            log(f"    FULL {lab}: {full_size:.2f} MB, {full_dur}s in {time.time() - t0:.0f}s")

            # render lightweight < 20 MB
            t0 = time.time()
            light_out, light_mb = make_light(full_out, OUT / f"final_gf_{lab}_light.mp4",
                                             cap_mb=19.5, log=log)
            light_dur = ffprobe_dur(light_out)
            log(f"    LIGHT {lab}: {light_mb:.2f} MB, {light_dur}s in {time.time() - t0:.0f}s")

            combo["outputs"] = [
                {"file": str(full_out), "kind": "full-quality (CRF18)",
                 "size_mb": round(full_size, 2), "duration_s": full_dur,
                 "download_url": f"{LAN_BASE}/{full_out.name}"},
                {"file": str(light_out), "kind": "lightweight (<20MB)",
                 "size_mb": round(light_mb, 2), "duration_s": light_dur,
                 "download_url": f"{LAN_BASE}/{light_out.name}"},
            ]
            for o in combo["outputs"]:
                report["download_urls"][o["file"].split("/")[-1]] = o["download_url"]
            report["outputs"].extend(combo["outputs"])
            report["combinations"][lab] = combo
        except Exception as e:
            import traceback
            err = f"{lab}: {type(e).__name__}: {e}\n{traceback.format_exc()[-800:]}"
            report["errors"].append(err)
            log(f"    ERROR {lab}: {e}")
        save_report()

    report["total_runtime_s"] = round(time.time() - t_all, 1)
    save_report()

    # ── human report (Persian + English) ─────────────────────────────────
    L = ["=" * 92, "THE GODFATHER (1972) — گزارش سناریوی نقد انگلیسی و فارسی",
         "The Godfather scenario: English + Persian critique, one English movie index",
         "=" * 92, ""]
    L.append(f"زمان اجرا: {report['generated_at']}")
    L.append(f"فیلم: {VIDEO} ({report.get('movie_video_duration_sec')} s)")
    mi = report.get("movie_index", {})
    L.append(f"ایندکس فیلم: کلکسیون {mi.get('collection')} — "
             f"{mi.get('srt_entries')} زیرنویس / {mi.get('chunks')} چانک / {mi.get('points')} نقطه")
    L.append("  نکته: زیرنویس انگلیسی FORCED است؛ از 00:42:32 تا 02:06:12. "
             "۴۲ دقیقه اول فیلم پوشش زیرنویس ندارد.")
    for lab in COMBOS:
        ns = report["narration_sources"][lab]
        si = ns.get("srt_info", {})
        L.append(f"نریشن {lab}: {ns['srt']} — {si.get('entries')} زیرنویس | "
                 f"m4a: {ns.get('m4a_duration_sec')} s")
    L.append("")
    L.append("گزینه‌های این اجرا: max_duration=None | max_scene_repeats=2 | "
             "segment_duration_mode=random (3-7s, seed=42) | interval=4s | gap=30s | n_results=3")
    L.append("")
    L.append(f"{'ترکیب':<10} {'زیرنویس':>7} {'چانک':>5} {'اسکور میانگین':>12} {'سگمنت':>7} "
             f"{'بیشینه تکرار صحنه':>10} {'جایگزینی(کپ)':>10} {'جایگزینی(gap)':>10} "
             f"{'حذف(اشباع)':>9} {'حذف(بدون‌کاندید)':>12}")
    L.append("-" * 130)
    for lab, c in report["combinations"].items():
        st = c["scene_repeat_stats"]
        sc = c["scene_usage_final"]
        L.append(f"{lab:<10} {c['narration_entries']:>7} {c['search_chunks']:>5} "
                 f"{str(c['avg_score']):>12} {c['timeline_segments']:>7} "
                 f"{sc['max_scene_repeats_observed']:>10} {st['substitutions_due_to_cap']:>10} "
                 f"{st['substitutions_due_to_gap']:>10} {st['dropped_all_exhausted']:>9} "
                 f"{st['dropped_no_candidates']:>12}")
    L.append("")
    L.append("خروجی‌ها + آدرس دانلود (LAN):")
    for out in report["outputs"]:
        L.append(f"  {out['file']}  [{out['kind']}]  {out['size_mb']} MB  ({out['duration_s']} s)")
        L.append(f"      دانلود: {out['download_url']}")
    L.append("")
    L.append("بررسی زبان ASR (از gf_pre_report.json):")
    a = report.get("asr_language_check")
    if isinstance(a, dict) and a:
        for name, e in a.items():
            L.append(f"  {name}: reported_lang={e.get('reported_language')!r} "
                     f"script={e.get('script')} (arabic={e.get('arabic_chars')}, latin={e.get('latin_chars')})")
            L.append(f"    نمونه: {e.get('text_sample', '')[:150]!r}")
        L.append("  یادداشت: درگاه ASR پارامتر زبان را نادیده می‌گیرد؛ نقد انگلیسی هم "
                 "به متن فارسی (حروف عربی) تبدیل شده است.")
    else:
        L.append(f"  {a}")
    if report["errors"]:
        L.append("")
        L.append("خطاها:")
        for e in report["errors"]:
            L.append(f"  {str(e)[:300]}")
    L.append("")
    L.append(f"مجموع زمان اجرا: {report.get('total_runtime_s')} s")
    (OUT / "godfather_run_report.txt").write_text("\n".join(L), encoding="utf-8")
    log(f"Reports written: {OUT / 'godfather_run_report.json'}, {OUT / 'godfather_run_report.txt'}")
    log("=== GODFATHER RUN DONE ===")


if __name__ == "__main__":
    main()
