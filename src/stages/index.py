"""Stage 2: Movie subtitle indexing"""

from pathlib import Path
from typing import Dict, Any, Optional
import json

from src.stages.base import BaseStage, StageExecutionError
from src.contracts.models.stage_outputs import IndexOutput
from src.utils.srt_parser import parse_srt_file
from src.core.chunking import chunk_srt_entries
from src.core.vector_db import create_vector_db
from src.adapters.embedding_adapter import EmbeddingAdapter


class IndexStage(BaseStage):
    """Index stage: chunks and indexes movie subtitles in a vector DB.

    The backend is selectable via ``vector_db`` ("chromadb" default, or
    "qdrant"). The ChromaDB path is unchanged for the default.
    """
    
    def __init__(
        self,
        project_root: Optional[Path] = None,
        embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2",
        device: Optional[str] = None,
        vector_db: str = "chromadb",
        qdrant_url: Optional[str] = None,
        qdrant_api_key: Optional[str] = None,
    ):
        super().__init__(project_root)
        self.embedding_model = embedding_model
        self.device = device
        self.vector_db = vector_db
        self.qdrant_url = qdrant_url
        self.qdrant_api_key = qdrant_api_key
    
    def run(self, project_id: str, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Execute index stage"""
        # Load ingest output
        ingest_data = self.load_input(project_id)
        
        movie_srt_path = ingest_data.get("movie_srt_path")
        if not movie_srt_path:
            raise StageExecutionError("Movie SRT path not found in ingest output")
        
        # Parse SRT file
        srt_entries = parse_srt_file(Path(movie_srt_path))
        
        # Use 3-sentence chunking strategy (prev + current + next)
        from src.core.chunking import chunk_srt_entries_3_sentence
        chunks = chunk_srt_entries_3_sentence(srt_entries)
        
        # Determine embedding dimension from model name or config
        embedding_dim = 1024 if "1024" in str(self.embedding_model) else 384
        if config and config.get("embedding_dim"):
            embedding_dim = config["embedding_dim"]
        # Also check global settings
        try:
            from pathlib import Path as _P
            _settings_path = _P("/app/config/settings.json")
            if _settings_path.exists():
                import json as _json
                _settings = _json.load(open(_settings_path))
                if _settings.get("embedding_dim"):
                    embedding_dim = _settings["embedding_dim"]
        except Exception:
            pass
        
        # Initialize vector-DB adapter (backend-selectable; chromadb default).
        index_path = self.get_project_path(project_id) / "index" / "chroma"
        if self.vector_db == "qdrant":
            db = create_vector_db(
                "qdrant",
                collection_name=f"movie_subtitles_{project_id}",
                url=self.qdrant_url,
                api_key=self.qdrant_api_key,
                dimension=embedding_dim,
            )
            index_backend = "qdrant"
        else:
            db = create_vector_db("chromadb", persist_directory=index_path)
            index_backend = "chromadb"
        
        cache_dir = self.get_project_path(project_id) / "index" / "embeddings_cache"
        embedding_adapter = EmbeddingAdapter(
            model_name=self.embedding_model,
            cache_dir=cache_dir,
            device=self.device
        )
        
        # Prepare data for ChromaDB
        collection_name = f"movie_subtitles_{project_id}"
        chunk_texts = [chunk.text for chunk in chunks]
        embeddings = embedding_adapter.embed_texts(chunk_texts)
        
        metadatas = []
        ids = []
        for i, chunk in enumerate(chunks):
            # Use the CURRENT entry's exact time range for metadata.
            # The full window (start_time/end_time) is still available on the
            # chunk for reference, but the recorded segment times must be
            # the current entry's so that timeline segments align precisely
            # with the subtitle in the SRT.
            center_time = (chunk.current_start_time + chunk.current_end_time) / 2.0

            metadatas.append({
                "start_time": chunk.current_start_time,
                "end_time": chunk.current_end_time,
                "center_time": center_time,
                "duration": chunk.current_duration,
                "word_count": chunk.word_count,
                "sentence_index": i,  # Index of center sentence
                "sentence_count": len(chunk.entries)  # Number of sentences in chunk (1-3)
            })
            ids.append(f"movie_{i:06d}")
        
        # Add to the vector DB (backend-agnostic upsert).
        if index_backend == "qdrant":
            db.upsert_chunks(
                chunks=chunk_texts,
                embeddings=embeddings,
                metadatas=metadatas,
                ids=ids
            )
        else:
            db.add_chunks(
                collection_name=collection_name,
                chunks=chunk_texts,
                embeddings=embeddings,
                metadatas=metadatas,
                ids=ids
            )
        
        total_duration = sum(chunk.duration for chunk in chunks)
        
        output = IndexOutput(
            collection_name=collection_name,
            chunks_indexed=len(chunks),
            total_duration=total_duration
        )
        
        result = output.model_dump()
        result["vector_db"] = index_backend
        return result
    
    def load_input(self, project_id: str) -> Dict[str, Any]:
        """Load ingest stage output"""
        ingest_output_path = self.get_outputs_path(project_id) / "ingest_output.json"
        
        if not ingest_output_path.exists():
            raise StageExecutionError(f"Ingest output not found: {ingest_output_path}")
        
        with open(ingest_output_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    
    def save_output(self, project_id: str, data: Dict[str, Any]) -> Path:
        """Save index output"""
        output_path = self.get_outputs_path(project_id) / "index_output.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        
        return output_path
    
    def validate(self, config: Optional[Dict[str, Any]] = None) -> bool:
        """Validate index configuration"""
        return True
