"""Stage 3: Narration search"""

from pathlib import Path
from typing import Dict, Any, Optional, List
import json

from src.stages.base import BaseStage, StageExecutionError
from src.contracts.models.stage_outputs import SearchOutput, SearchMatch
from src.utils.srt_parser import parse_srt_file, SRTEntry
from src.core.vector_db import create_vector_db
from src.adapters.embedding_adapter import EmbeddingAdapter


class SearchStage(BaseStage):
    """Search stage: semantic search for narration in movie subtitles.

    The vector-DB backend is selectable via ``vector_db`` ("chromadb" default,
    or "qdrant"). The ChromaDB path is unchanged for the default.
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
        """Execute search stage"""
        # Load ingest and index outputs
        ingest_data = self.load_input(project_id)
        
        # Get multiple narration SRT files
        narration_srt_files = ingest_data.get("narration_srt_files", [])
        if not narration_srt_files:
            # Fallback to single file for backward compatibility
            narration_srt_path = ingest_data.get("narration_srt_path")
            if narration_srt_path:
                narration_srt_files = [narration_srt_path]
        
        if not narration_srt_files:
            raise StageExecutionError("No narration SRT files found in ingest output")
        
        # Determine embedding dimension from settings
        embedding_dim = 1024 if "1024" in str(self.embedding_model) else 384
        try:
            _settings_path = Path("/app/config/settings.json")
            if _settings_path.exists():
                _settings = json.load(open(_settings_path))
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
            search_backend = "qdrant"
        else:
            db = create_vector_db("chromadb", persist_directory=index_path)
            search_backend = "chromadb"
        
        
        cache_dir = self.get_project_path(project_id) / "index" / "embeddings_cache"
        embedding_adapter = EmbeddingAdapter(
            model_name=self.embedding_model,
            cache_dir=cache_dir,
            device=self.device
        )
        
        # Get collection name from index output
        index_output_path = self.get_outputs_path(project_id) / "index_output.json"
        with open(index_output_path, 'r', encoding='utf-8') as f:
            index_data = json.load(f)
        collection_name = index_data["collection_name"]
        
        # Process each narration file
        all_matches = []
        
        for narration_file_idx, narration_srt_path in enumerate(narration_srt_files):
            # Parse narration SRT
            narration_entries = parse_srt_file(Path(narration_srt_path))
            
            # Use 3-sentence window for each entry (prev + current + next)
            from src.core.chunking import chunk_srt_entries_3_sentence
            narration_chunks = chunk_srt_entries_3_sentence(narration_entries)
            
            # Search for each 3-sentence chunk
            for chunk_idx, chunk in enumerate(narration_chunks):
                # Get center entry for narration time
                center_entry = chunk.entries[len(chunk.entries) // 2] if chunk.entries else None
                narration_time = center_entry.start_time if center_entry else chunk.start_time
                
                # Embed query chunk (uses prev+current+next text for richer context)
                query_embedding = embedding_adapter.embed_text(chunk.text)
                
                # Query the vector DB (get top 3 results for fallback options).
                if search_backend == "qdrant":
                    results = db.query(embedding=query_embedding, n_results=3)
                else:
                    results = db.query(
                        collection_name=collection_name,
                        query_embeddings=[query_embedding],
                        n_results=3
                    )
                
                # Process results (both backends yield the same shape here).
                result_ids = (
                    results["ids"][0]
                    if (isinstance(results, dict) and results.get("ids"))
                    else [r["id"] for r in results]
                )
                if len(result_ids) > 0:
                    for i, id_val in enumerate(result_ids):
                        if isinstance(results, dict):
                            metadata = results["metadatas"][0][i]
                            similarity_score = 1.0 - results["distances"][0][i]
                        else:
                            metadata = results[i]["metadata"]
                            similarity_score = results[i]["score"]
                        
                        # start_time/end_time from metadata are the CURRENT
                        # entry's times (set by IndexStage using chunk.current_*)
                        match = SearchMatch(
                            segment_id=id_val,
                            start_time=metadata["start_time"],
                            end_time=metadata["end_time"],
                            similarity_score=similarity_score,
                            narration_text=chunk.text
                        )
                        # Add narration file identifier and tracking info
                        match_dict = match.model_dump()
                        match_dict["narration_file_id"] = f"narration_{narration_file_idx}"
                        match_dict["narration_time"] = narration_time
                        match_dict["chunk_index"] = chunk_idx
                        match_dict["result_rank"] = i  # 0=best, 1=second, 2=third
                        
                        all_matches.append(match_dict)
        
        output = SearchOutput(matches=all_matches)
        result = output.model_dump()
        result["vector_db"] = search_backend
        return result
    
    def load_input(self, project_id: str) -> Dict[str, Any]:
        """Load ingest output"""
        ingest_output_path = self.get_outputs_path(project_id) / "ingest_output.json"
        
        if not ingest_output_path.exists():
            raise StageExecutionError(f"Ingest output not found: {ingest_output_path}")
        
        with open(ingest_output_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    
    def save_output(self, project_id: str, data: Dict[str, Any]) -> Path:
        """Save search output"""
        output_path = self.get_outputs_path(project_id) / "search_output.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        
        with open(output_path, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        
        return output_path
    
    def validate(self, config: Optional[Dict[str, Any]] = None) -> bool:
        """Validate search configuration"""
        return True
