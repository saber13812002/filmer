"""CHEF FULL-PODCAST RUN — no 10-minute cap.

Runs the complete pipeline for the full Persian and full English critique
podcasts against both movie collections (chef_en / chef_fa):

  * FRESH search over the COMPLETE narration SRTs (all chunks, no cap)
  * TimelineOptions:
      - max_duration      = None      (full podcast, previously 180.0 s)
      - max_scene_repeats = 2         (scene reuse cap, default)
      - segment_duration_mode = "random" (each segment 3-7 s, seed=42)
  * Scene-repeat statistics: max repeats per scene, next-ranked
    substitutions (cap vs gap), dropped intervals
  * Render: full-quality (CRF 18) + lightweight < 20 MB (adaptive bitrate)
  * Reports on disk:
      /app/projects/chef/outputs/full_run_report.json   (machine)
      /app/projects/chef/outputs/full_run_report.txt    (human, FA+EN)

Run: docker exec -d filmer sh -c 'python3 -u /app/run_chef_full.py > /app/projects/chef/outputs/full_run_stdout.txt 2>&1'
"""
import sys, os, json, time, re, subprocess
sys.path.insert(0, "/app")
os.chdir("/app")
from pathlib import Path

OUT = Path("/app/projects/chef/outputs")
OUT.mkdir(parents=True, exist_ok=True)
LOG = OUT / "full_run_log.txt"


def log(m):
    line = f"[{time.strftime('%H:%M:%S')}] {m}"
    print(line, flush=True)
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def _key_from(pattern):
    m = re.search(pattern, Path("/app/run_chef_search.py").read_text(encoding="utf-8"))
    return m.group(1) if m else ""


CHEF = "/app/films/chef"
VIDEO = f"{CHEF}/chef_720p.mp4"
NARR = {
    "en_en": f"{CHEF}/narration_en.srt", "en_fa": f"{CHEF}/narration_en.srt",
    "fa_en": f"{CHEF}/narration_fa.srt", "fa_fa": f"{CHEF}/narration_fa.srt",
}
NARR_M4A = {
    "en_en": f"{CHEF}/narration_en.m4a", "en_fa": f"{CHEF}/narration_en.m4a",
    "fa_en": f"{CHEF}/narration_fa.m4a", "fa_fa": f"{CHEF}/narration_fa.m4a",
}
NARR_LANG = {"en_en": "en", "en_fa": "en", "fa_en": "fa", "fa_fa": "fa"}
COLLECTION = {"en_en": "chef_en", "en_fa": "chef_fa",
              "fa_en": "chef_en", "fa_fa": "chef_fa"}

LITELLM_URL = "http://172.30.0.133:4000"
LITELLM_KEY = os.environ.get("LITELLM_API_KEY", "").strip() or _key_from(r"LITELLM_KEY\s*=\s*\"([^\"]+)\"")
os.environ.setdefault("LITELLM_API_KEY", LITELLM_KEY)
QDRANT_URL = "http://172.30.0.133:6333"
QDRANT_KEY = _key_from(r"QDRANT_KEY\s*=\s*\"([^\"]+)\"")
EMBED_MODEL = "Qwen3-Embedding-0.6B"
EMBED_DIM = 1024

REPORT_JSON = OUT / "full_run_report.json"
report = {
    "project": "chef", "movie": "Chef (2014)",
    "run": "FULL-PODCAST (no 10-minute cap)",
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
    "narration_sources": {
        "en": {"srt": NARR["en_en"], "m4a": NARR_M4A["en_en"],
               "note": "timeline/search stage uses the SRT; m4a used as output audio"},
        "fa": {"srt": NARR["fa_en"], "m4a": NARR_M4A["fa_en"],
               "note": "timeline/search stage uses the SRT; m4a used as output audio"},
    },
    "combinations": {},
    "outputs": [],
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
    except Exception as e:
        return None


def save_report():
    REPORT_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")


def main():
    log("=== CHEF FULL-PODCAST RUN (no cap) ===")
    from src.pipeline import (
        search_narration, build_matches_by_narration, count_points,
        render_timeline, make_light, srt_first_last,
    )
    from src.core.timeline_stats import replay_selection_stats, scene_usage_report
    from src.core.timeline_builder import build_timeline_for_narration_intervals, save_timeline_json
    from src.contracts.models.timeline import TimelineOptions

    # ── 0. preconditions ────────────────────────────────────────────────
    en_cnt = count_points("chef_en", QDRANT_URL, QDRANT_KEY)
    fa_cnt = count_points("chef_fa", QDRANT_URL, QDRANT_KEY)
    log(f"collections: chef_en={en_cnt} chef_fa={fa_cnt}")
    report["index_counts"] = {"chef_en": en_cnt, "chef_fa": fa_cnt}
    if not (en_cnt == 1988 and fa_cnt == 1988):
        report["errors"].append(f"indexing incomplete: chef_en={en_cnt} chef_fa={fa_cnt}")
        log("ERROR: indexing incomplete — aborting before search")
        save_report()
        return

    for lang in ("en", "fa"):
        srt = NARR[f"en_{lang}" if lang == "en" else "fa_en"]
        info = srt_first_last(srt)
        report["narration_sources"][lang]["srt_info"] = info
        report["narration_sources"][lang]["m4a_duration_sec"] = ffprobe_dur(NARR_M4A[f"en_en"] if lang == "en" else "fa_en")
        log(f"narration {lang}: {info}")
    report["movie_video_duration_sec"] = ffprobe_dur(VIDEO)
    save_report()

    from src.utils.srt_parser import parse_srt_file
    from src.core.matching import Match

    t_all = time.time()
    for lab in ("en_en", "en_fa", "fa_en", "fa_fa"):
        srt = NARR[lab]
        coll = COLLECTION[lab]
        log(f"--- combo {lab}: {Path(srt).name} -> {coll} ---")
        try:
            t0 = time.time()
            matches = search_narration(
                srt, coll,
                qdrant_url=QDRANT_URL, qdrant_key=QDRANT_KEY,
                embed_url=LITELLM_URL, embed_key=LITELLM_KEY,
                embed_model=EMBED_MODEL, dimension=EMBED_DIM, n_results=3,
                checkpoint_path=OUT / f"ckpt_full_{lab}.json", log=log,
            )
            (OUT / f"search_fullrun_{lab}.json").write_text(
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
                narration_audio_path=NARR_M4A[lab],
                output_video_path=str(OUT / f"final_full_{lab}.mp4"),
                interval_seconds=4.0,
                min_time_gap=30.0,
                project_id=f"chef_full_{lab}",
                options=opts,
            )
            save_timeline_json(tl, OUT / f"timeline_full_{lab}.json")

            # ── instrumented replay (same inputs) for repeat stats ──
            filtered, stats = replay_selection_stats(
                entries, mbn, cap=2, interval_seconds=4.0, min_time_gap=30.0)

            # verify replay == real timeline: independently re-run the full
            # post-selection pipeline (duration mode + post-slice scene-cap
            # pass) with the same seed and compare segment starts/counts.
            from src.core.timeline_builder import (
                _apply_duration_mode, enforce_final_scene_cap,
                final_candidates_for,
            )
            from src.contracts.models.timeline import Segment as _Seg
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
                "timeline_file": str(OUT / f"timeline_full_{lab}.json"),
                "search_file": str(OUT / f"search_fullrun_{lab}.json"),
            }
            fc = tl.metadata.final_cap_stats if tl.metadata else {}
            log(f"    timeline {lab}: {len(tl.segments)} segs, "
                f"max_scene_repeats_observed={scene['max_scene_repeats_observed']}, "
                f"post-slice-cap: applied={fc.get('applied')} sub={fc.get('substitutions')} "
                f"drop={fc.get('drops')}, "
                f"substitutions={stats['substitutions']} "
                f"(cap={stats['substitutions_due_to_cap']}, gap={stats['substitutions_due_to_gap']}), "
                f"dropped_exhausted={stats['dropped_all_exhausted']}, "
                f"dropped_no_cand={stats['dropped_no_candidates']}, "
                f"final_filter: sub={stats['final_filter_substitutions']} drop={stats['final_filter_drops']}")

            # ── render full-quality ──────────────────────────────────────
            t0 = time.time()
            full_out = render_timeline(OUT / f"timeline_full_{lab}.json",
                                       NARR_M4A[lab], OUT / f"final_full_{lab}.mp4", log=log)
            full_size = full_out.stat().st_size / 1048576
            full_dur = ffprobe_dur(full_out)
            log(f"    FULL {lab}: {full_size:.2f} MB, {full_dur}s in {time.time() - t0:.0f}s")

            # ── render lightweight < 20 MB ───────────────────────────────
            t0 = time.time()
            light_out, light_mb = make_light(full_out, OUT / f"final_full_{lab}_light.mp4",
                                             cap_mb=19.5, log=log)
            light_dur = ffprobe_dur(light_out)
            log(f"    LIGHT {lab}: {light_mb:.2f} MB, {light_dur}s in {time.time() - t0:.0f}s")

            combo["outputs"] = [
                {"file": str(full_out), "kind": "full-quality (CRF18)",
                 "size_mb": round(full_size, 2), "duration_s": full_dur},
                {"file": str(light_out), "kind": "lightweight (<20MB)",
                 "size_mb": round(light_mb, 2), "duration_s": light_dur},
            ]
            report["outputs"].extend(combo["outputs"])
            report["combinations"][lab] = combo
        except Exception as e:
            import traceback
            err = f"{lab}: {type(e).__name__}: {e}\n{traceback.format_exc()[-800:]}"
            report["errors"].append(err)
            log(f"    ERROR {lab}: {e}")
        save_report()

    # ── merge ASR language check (produced by asr_lang_check.py) ────────
    asr_p = OUT / "asr_lang_check.json"
    if asr_p.exists():
        try:
            report["asr_language_check"] = json.loads(asr_p.read_text(encoding="utf-8"))
        except Exception as e:
            report["errors"].append(f"asr_lang_check.json unreadable: {e}")
    else:
        report["asr_language_check"] = {"status": "not_found",
                                        "note": "asr_lang_check.json missing at report time"}
    report["total_runtime_s"] = round(time.time() - t_all, 1)
    save_report()

    # ── human report (Persian + English) ────────────────────────────────
    L = ["=" * 92, "CHEF (2014) FULL-PODCAST RUN — گزارش اجرای کامل پادکست فارسی و انگلیسی",
         "=" * 92, ""]
    L.append(f"زمان اجرا: {report['generated_at']}")
    L.append(f"فیلم: {VIDEO} ({report.get('movie_video_duration_sec')} s)")
    for lang in ("en", "fa"):
        ns = report["narration_sources"][lang]
        si = ns.get("srt_info", {})
        L.append(f"نریشن {lang}: {ns['srt']} — {si.get('entries')} زیرنویس، "
                 f"{si.get('minutes')} دقیقه، اسکریپت: {si.get('script_hint')} | m4a: {ns.get('m4a_duration_sec')} s")
    L.append("")
    L.append("گزینه‌های این اجرا:")
    o = report["options"]
    L.append(f"  max_duration={o['max_duration']} (بدون سقف ۱۸۰ ثانیه) | max_scene_repeats={o['max_scene_repeats']} | "
             f"segment_duration_mode={o['segment_duration_mode']} (بازه {o['segment_duration_range_s'][0]}-{o['segment_duration_range_s'][1]}s, seed={o['segment_duration_seed']})")
    L.append("")
    L.append(f"{'ترکیب':<10} {'زیرنویس':>5} {'چانک':>5} {'اسکور':>12} {'سگمنت':>7} {'بیشینه تکرار صحنه':>8} "
             f"{'جایگزینی(کپ)':>10} {'جایگزینی(gap)':>10} {'حذف(تمام اشباع)':>8} {'حذف(بدون کاندید)':>8} {'جایگزینی نهایی':>8} {'حذف نهایی':>7}")
    L.append("-" * 150)
    for lab, c in report["combinations"].items():
        st = c["scene_repeat_stats"]
        sc = c["scene_usage_final"]
        L.append(f"{lab:<10} {c['narration_entries']:>5} {c['search_chunks']:>5} "
                 f"{(str(c['avg_score'])):>12} {c['timeline_segments']:>7} "
                 f"{sc['max_scene_repeats_observed']:>8} {st['substitutions_due_to_cap']:>10} "
                 f"{st['substitutions_due_to_gap']:>10} {st['dropped_all_exhausted']:>8} "
                 f"{st['dropped_no_candidates']:>8} {st['final_filter_substitutions']:>8} {st['final_filter_drops']:>7}")
    L.append("")
    L.append("خروجی‌ها:")
    for out in report["outputs"]:
        L.append(f"  {out['file']}  [{out['kind']}]  {out['size_mb']} MB  ({out['duration_s']} s)")
    L.append("")
    L.append("بررسی زبان ASR (asr_lang_check.json):")
    a = report.get("asr_language_check")
    if isinstance(a, dict) and a.get("checks"):
        for name, e in a["checks"].items():
            L.append(f"  {name}:")
            for k, v in e.items():
                if k == "existing_srt":
                    L.append(f"    SRT موجود: اسکریپت={v.get('script')} — {str(v.get('first_block'))[:120]!r}")
                elif k.startswith("asr_"):
                    L.append(f"    {k}: ok={v.get('ok')} reported_lang={v.get('reported_language')} "
                             f"script={v.get('script')} err={str(v.get('error'))[:120]}")
                    if v.get("text_sample"):
                        L.append(f"      نمونه: {v['text_sample'][:160]!r}")
    else:
        L.append(f"  {a}")
    if report["errors"]:
        L.append("")
        L.append("خطاها:")
        for e in report["errors"]:
            L.append(f"  {str(e)[:300]}")
    L.append("")
    L.append(f"مجموع زمان اجرا: {report.get('total_runtime_s')} s")
    (OUT / "full_run_report.txt").write_text("\n".join(L), encoding="utf-8")
    log(f"Reports written: {REPORT_JSON} , {OUT / 'full_run_report.txt'}")
    log("=== FULL RUN DONE ===")


if __name__ == "__main__":
    main()
