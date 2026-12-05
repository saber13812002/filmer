"""CLI script for running full pipeline"""

import argparse
import sys
from pathlib import Path

# Add src to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.stages.ingest import IngestStage
from src.stages.index import IndexStage
from src.stages.search import SearchStage
from src.stages.timeline import TimelineStage
from src.stages.render import RenderStage
from src.stages.transcribe import TranscribeStage
from src.utils.logging_config import setup_logging


def _map_device(value: str):
    """Map CLI --device value to a stage-level value.

    'auto' maps to None so adapters auto-detect CUDA availability.
    """
    if value is None or value == "auto":
        return None
    return value


def main():
    parser = argparse.ArgumentParser(description="Run full pipeline")
    parser.add_argument("--project-id", required=True, help="Project identifier")
    parser.add_argument("--ffmpeg-path", help="Path to FFmpeg executable")
    parser.add_argument("--embedding-model", default="sentence-transformers/all-MiniLM-L6-v2", help="Embedding model name")
    parser.add_argument("--project-root", type=Path, help="Project root directory")
    parser.add_argument("--stages", nargs="+",
                        choices=["transcribe", "ingest", "index", "search", "timeline", "render"],
                        default=["ingest", "index", "search", "timeline", "render"],
                        help="Stages to run (default: ingest,index,search,timeline,render). "
                             "Add 'transcribe' to run Whisper transcription first.")
    parser.add_argument("--device", choices=["auto", "cuda", "cpu"], default="auto",
                        help="Device for index/search stages (default: auto)")
    parser.add_argument("--whisper-model", default="base",
                        help="faster-whisper model size for the transcribe stage (default: base)")
    parser.add_argument("--transcribe-language", default="fa",
                        help="Language for the transcribe stage (default: fa). Use 'auto' for auto-detect.")
    parser.add_argument("--asr-config", default=None,
                        help="ASR (LiteLLM gateway) config JSON for the transcribe stage. "
                             "When set, the transcribe stage uses the remote ASR backend instead "
                             "of local faster-whisper (falls back to local if the gateway fails). "
                             "Default: config/asr.json")
    parser.add_argument("--skip-render", action="store_true", help="Skip render stage (only generate timeline.json)")
    parser.add_argument("--vector-db", choices=["chromadb", "qdrant"], default=None,
                        help="Vector-DB backend for index/search (default: value in "
                             "config/settings.json 'vector_db', else chromadb)")
    parser.add_argument("--qdrant-url", default=None,
                        help="Qdrant server URL (default: env QDRANT_URL, else http://localhost:6333). "
                             "Only used when --vector-db qdrant.")
    parser.add_argument("--qdrant-api-key", default=None,
                        help="Qdrant API key (default: env QDRANT_API_KEY). Never hardcoded. "
                             "Only used when --vector-db qdrant.")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])

    args = parser.parse_args()

    # Setup logging
    log_file = None
    if args.project_root:
        log_file = args.project_root / "projects" / args.project_id / "logs" / "pipeline.log"
    setup_logging(log_file=log_file, level=getattr(__import__("logging"), args.log_level))

    # Determine stages to run
    stages_to_run = list(args.stages)
    if args.skip_render and "render" in stages_to_run:
        stages_to_run = [s for s in stages_to_run if s != "render"]

    device = _map_device(args.device)

    # Resolve the vector-DB backend: CLI flag overrides config/settings.json.
    vector_db = args.vector_db
    if vector_db is None:
        try:
            import json as _json
            _settings_path = Path(args.project_root or ".") / "config" / "settings.json"
            if not _settings_path.exists():
                _settings_path = Path("config") / "settings.json"
            if _settings_path.exists():
                with open(_settings_path, "r", encoding="utf-8") as _f:
                    vector_db = _json.load(_f).get("vector_db", "chromadb")
        except Exception:
            vector_db = "chromadb"
    vector_db = vector_db or "chromadb"

    # Initialize stages
    stages = {
        "transcribe": TranscribeStage(
            project_root=args.project_root,
            model_size=args.whisper_model,
            device=device,
            backend="asr" if args.asr_config else "local",
            asr_config_path=Path(args.asr_config) if args.asr_config else None,
        ),
        "ingest": IngestStage(project_root=args.project_root),
        "index": IndexStage(project_root=args.project_root, embedding_model=args.embedding_model, device=device,
                            vector_db=vector_db, qdrant_url=args.qdrant_url, qdrant_api_key=args.qdrant_api_key),
        "search": SearchStage(project_root=args.project_root, embedding_model=args.embedding_model, device=device,
                              vector_db=vector_db, qdrant_url=args.qdrant_url, qdrant_api_key=args.qdrant_api_key),
        "timeline": TimelineStage(project_root=args.project_root),
        "render": RenderStage(project_root=args.project_root, ffmpeg_path=args.ffmpeg_path)
    }

    # Order transcribe first if requested (it produces the narration SRT
    # that ingest then validates).
    ordered = []
    if "transcribe" in stages_to_run:
        ordered.append("transcribe")
    for name in stages_to_run:
        if name != "transcribe":
            ordered.append(name)
    stages_to_run = ordered

    # Run pipeline
    print(f"Running pipeline for project {args.project_id}...")
    print(f"Stages: {', '.join(stages_to_run)}")
    print(f"Device: {args.device}")

    for stage_name in stages_to_run:
        stage = stages[stage_name]
        try:
            print(f"\n{'='*60}")
            print(f"Running {stage_name} stage...")
            print(f"{'='*60}")

            if stage_name == "transcribe":
                result = stage.run(args.project_id, config={"language": args.transcribe_language})
            else:
                result = stage.run(args.project_id)
            output_path = stage.save_output(args.project_id, result)

            print(f"\u2713 {stage_name} completed successfully")
            print(f"  Output: {output_path}")
        except Exception as e:
            print(f"\n\u2717 {stage_name} failed: {e}", file=sys.stderr)
            sys.exit(1)

    print(f"\n{'='*60}")
    print("Pipeline completed successfully!")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
