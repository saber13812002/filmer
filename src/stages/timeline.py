"""Stage 4: Timeline generation"""

import logging
logger = logging.getLogger(__name__)

from pathlib import Path
from typing import Dict, Any, Optional
import json

from src.stages.base import BaseStage, StageExecutionError
from src.contracts.models.timeline import Timeline, TimelineOptions
from src.contracts.models.stage_outputs import SearchOutput, SearchMatch
from src.core.matching import filter_by_similarity_threshold, remove_severe_overlaps
from src.core.filtering import merge_nearby_segments
from src.core.timeline_builder import build_timeline, save_timeline_json

import json as _json


def _load_global_settings() -> dict:
    """Best-effort read of config/settings.json for global pipeline defaults."""
    try:
        from pathlib import Path as _P
        cfg = _P(__file__).resolve().parent.parent.parent / "config" / "settings.json"
        if cfg.exists():
            return _json.loads(cfg.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


class TimelineStage(BaseStage):
    """Timeline stage: generates timeline JSON from search matches"""
    
    def run(self, project_id: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute timeline generation stage"""
        # Load search output
        search_data = self.load_input(project_id)
        search_output = SearchOutput(**search_data)
        
        # Load ingest output for file paths
        ingest_output_path = self.get_outputs_path(project_id) / "ingest_output.json"
        with open(ingest_output_path, 'r', encoding='utf-8') as f:
            ingest_data = json.load(f)
        
        # Load project config for options
        project_config_path = self.get_configs_path(project_id) / "project.json"
        project_config = None
        if project_config_path.exists():
            with open(project_config_path, 'r', encoding='utf-8') as f:
                project_config = json.load(f)
        
        # Load narration SRT files to build intervals
        from src.utils.srt_parser import parse_srt_file
        narration_srt_files = ingest_data.get("narration_srt_files", [])
        if not narration_srt_files:
            narration_srt_path = ingest_data.get("narration_srt_path")
            if narration_srt_path:
                narration_srt_files = [narration_srt_path]
        
        # Parse all narration entries
        all_narration_entries = []
        for narration_file in narration_srt_files:
            entries = parse_srt_file(Path(narration_file))
            all_narration_entries.extend(entries)
        
        # Sort narration entries by time
        all_narration_entries.sort(key=lambda e: e.start_time)
        
        # Organize matches by narration entry index
        from src.core.matching import Match
        matches_by_narration = {}
        
        def _match_get(m, key, default=None):
            if isinstance(m, dict):
                return m.get(key, default)
            return getattr(m, key, default)

        # Use raw dicts from search_data (not search_output.matches) because
        # the SearchMatch Pydantic model drops chunk_index, narration_time,
        # and result_rank. We need those fields to map matches to narration
        # entries.
        raw_match_dicts = search_data.get("matches", [])
        
        for match_data in raw_match_dicts:
            # match_data is always a dict here (from JSON)
            chunk_index = match_data.get("chunk_index", 0)
            narration_time = match_data.get("narration_time", 0.0)
            
            # Find narration entry index
            entry_index = 0
            for i, entry in enumerate(all_narration_entries):
                if entry.start_time <= narration_time <= entry.end_time:
                    entry_index = i
                    break
            
            match = Match(
                segment_id=match_data.get("segment_id"),
                start_time=match_data.get("start_time"),
                end_time=match_data.get("end_time"),
                similarity_score=match_data.get("similarity_score"),
                narration_text=match_data.get("narration_text", ""),
                narration_time=narration_time,
                narration_file_id=match_data.get("narration_file_id")
            )
            
            if entry_index not in matches_by_narration:
                matches_by_narration[entry_index] = []
            matches_by_narration[entry_index].append(match)
        
        # Sort matches by similarity score (best first)
        for entry_index in matches_by_narration:
            matches_by_narration[entry_index].sort(key=lambda m: m.similarity_score, reverse=True)
        
        # Apply similarity threshold (configurable + bypassable)
        global_settings = _load_global_settings()
        similarity_threshold = 0.75
        ignore_threshold = False
        if project_config and project_config.get("options"):
            similarity_threshold = project_config["options"].get("similarity_threshold", similarity_threshold)
            ignore_threshold = project_config["options"].get("ignore_threshold", False)
        else:
            # Fall back to global settings.json
            similarity_threshold = global_settings.get("similarity_threshold", similarity_threshold)
            ignore_threshold = global_settings.get("ignore_threshold", False)

        if ignore_threshold:
            logger.info("ignore_threshold=True: skipping similarity threshold filter")
            # No filtering — keep all matches, best rank goes to timeline
        else:
            for entry_index in matches_by_narration:
                matches_by_narration[entry_index] = [
                    m for m in matches_by_narration[entry_index]
                    if m.similarity_score >= similarity_threshold
                ]
            logger.info("similarity_threshold=%.4f: filtered matches", similarity_threshold)
        
        # Build timeline using interval-based approach
        input_video = ingest_data.get("movie_video_path") or ingest_data.get("movie_srt_path") or "films/input/movie.mp4"
        narration_audio = ingest_data.get("narration_audio_path") \
            or (ingest_data.get("narration_audio_files") or [None])[0] \
            or "films/narration/narration.m4a"
        output_video = str(self.get_outputs_path(project_id) / "final.mp4")
        
        timeline_options = None
        min_time_gap = 30.0
        max_duration = global_settings.get("max_duration", 180.0)
        if project_config and project_config.get("options"):
            opts = project_config["options"]
            timeline_options = TimelineOptions(
                spoiler_safe_mode=opts.get("spoiler_safe_mode", False),
                spoiler_risk_threshold=opts.get("spoiler_risk_threshold", 0.3),
                max_duration=opts.get("max_duration", max_duration),
                min_segment_length=opts.get("min_segment_length", 3.0),
                similarity_threshold=opts.get("similarity_threshold", similarity_threshold),
                ignore_threshold=opts.get("ignore_threshold", ignore_threshold)
            )
            min_time_gap = opts.get("copyright_min_gap", 30.0)
        else:
            # Always create options with global defaults so max_duration
            # truncation is applied.
            timeline_options = TimelineOptions(
                max_duration=max_duration,
                similarity_threshold=similarity_threshold,
                ignore_threshold=ignore_threshold,
            )
        
        from src.core.timeline_builder import build_timeline_for_narration_intervals
        
        timeline = build_timeline_for_narration_intervals(
            narration_entries=all_narration_entries,
            matches_by_narration=matches_by_narration,
            input_video_path=input_video,
            narration_audio_path=narration_audio,
            output_video_path=output_video,
            interval_seconds=4.0,  # 3-5 second intervals
            min_time_gap=min_time_gap,
            project_id=project_id,
            movie_id=project_config.get("movie_id") if project_config else None,
            options=timeline_options
        )
        
        # Save timeline JSON
        timeline_path = self.get_outputs_path(project_id) / "timeline.json"
        save_timeline_json(timeline, timeline_path)

        # Collect the 2nd/3rd ranked (rank 1 and 2) matches for each
        # narration chunk and write them to alternative.json so downstream
        # consumers can offer fallback segments.
        #
        # NOTE: we use the raw `search_data["matches"]` (list of dicts) rather
        # than `search_output.matches` (list of SearchMatch objects) because
        # the SearchMatch Pydantic model does not carry the `result_rank`
        # field — it is only present in the raw JSON written by SearchStage.
        #
        # The `search_data` dict comes from `load_input()` (the on-disk
        # `search_output.json`), so its `matches` entries are plain dicts.
        # `search_output.matches` (from `SearchOutput(**search_data)`) are
        # SearchMatch model instances, which is why we must NOT use that here.
        raw_matches = search_data.get("matches", [])
        self._write_alternatives(project_id, raw_matches)

        return timeline.model_dump()

    def _write_alternatives(self, project_id: str, matches) -> Path:
        """Write alternative (rank 1 and 2) matches to alternative.json."""
        alternatives = []
        for match in matches:
            rank = match.get("result_rank") if isinstance(match, dict) else getattr(match, "result_rank", 0)
            if rank not in (1, 2):
                continue
            entry = {
                "segment_id": match.get("segment_id") if isinstance(match, dict) else match.segment_id,
                "start_time": match.get("start_time") if isinstance(match, dict) else match.start_time,
                "end_time": match.get("end_time") if isinstance(match, dict) else match.end_time,
                "similarity_score": match.get("similarity_score") if isinstance(match, dict) else match.similarity_score,
                "narration_text": match.get("narration_text") if isinstance(match, dict) else match.narration_text,
                "narration_time": match.get("narration_time") if isinstance(match, dict) else getattr(match, "narration_time", None),
                "rank": rank,
            }
            alternatives.append(entry)

        output_path = self.get_outputs_path(project_id) / "alternative.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(alternatives, f, indent=2, ensure_ascii=False)
        return output_path
    
    def load_input(self, project_id: str) -> Dict[str, Any]:
        """Load search output"""
        search_output_path = self.get_outputs_path(project_id) / "search_output.json"
        
        if not search_output_path.exists():
            raise StageExecutionError(f"Search output not found: {search_output_path}")
        
        with open(search_output_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    
    def save_output(self, project_id: str, data: Dict[str, Any]) -> Path:
        """Save timeline output"""
        output_path = self.get_outputs_path(project_id) / "outputs" / "timeline.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        # Use Pydantic's JSON serialization which handles datetime
        from src.contracts.models.timeline import Timeline
        timeline = Timeline(**data)
        
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(timeline.model_dump_json(indent=2, exclude_none=True))
        
        return output_path
    
    def validate(self, config: Optional[Dict[str, Any]] = None) -> bool:
        """Validate timeline configuration"""
        return True

