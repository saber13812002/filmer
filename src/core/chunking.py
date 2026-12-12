"""SRT chunking logic - time and word-based chunking"""

from typing import List, Optional
from src.utils.srt_parser import SRTEntry


class Chunk:
    """Represents a chunk of subtitle entries.

    A chunk may span multiple SRT entries (e.g. prev+current+next for context).
    The ``start_time``/``end_time`` cover the full window used for embedding.
    The ``current_start_time``/``current_end_time`` fields always refer to the
    *central* (current) entry so that downstream timeline / segment outputs
    record the exact subtitle timing of the entry being matched, not the
    stretched 3-sentence window.
    """

    def __init__(self, entries: List[SRTEntry]):
        self.entries = entries
        self.start_time = entries[0].start_time if entries else 0.0
        self.end_time = entries[-1].end_time if entries else 0.0
        # For the 3-sentence window the center is at index 1 (or 0 for 1-entry,
        # 1 for 3-entry).  For generic chunks we use the middle entry.
        mid_idx = len(entries) // 2 if entries else -1
        mid = entries[mid_idx] if entries else None
        self.current_start_time = mid.start_time if mid else 0.0
        self.current_end_time = mid.end_time if mid else 0.0
        self.text = ' '.join(entry.text for entry in entries)
        self.word_count = sum(entry.word_count for entry in entries)

    @property
    def duration(self) -> float:
        """Get chunk duration in seconds (full window)"""
        return self.end_time - self.start_time

    @property
    def current_duration(self) -> float:
        """Get the current (center) entry's duration in seconds"""
        return self.current_end_time - self.current_start_time


def chunk_srt_entries(
    entries: List[SRTEntry],
    min_duration: float = 10.0,
    max_duration: float = 20.0,
    min_words: int = 100,
    max_words: int = 200
) -> List[Chunk]:
    """Chunk SRT entries based on time and word constraints

    Priority is given to time-based constraints over word count.

    Args:
        entries: List of SRT entries to chunk
        min_duration: Minimum chunk duration in seconds (default: 10.0)
        max_duration: Maximum chunk duration in seconds (default: 20.0)
        min_words: Minimum word count per chunk (default: 100)
        max_words: Maximum word count per chunk (default: 200)

    Returns:
        List of Chunk objects
    """
    if not entries:
        return []

    chunks = []
    current_chunk = []
    current_duration = 0.0
    current_words = 0

    for entry in entries:
        entry_duration = entry.duration
        entry_words = entry.word_count

        # Check if adding this entry would exceed max constraints
        would_exceed_duration = (current_duration + entry_duration) > max_duration
        would_exceed_words = (current_words + entry_words) > max_words

        # Check if current chunk meets minimum requirements
        meets_min_duration = current_duration >= min_duration
        meets_min_words = current_words >= min_words

        # If we meet minimums and would exceed maximums, finalize chunk
        if (meets_min_duration or meets_min_words) and (would_exceed_duration or would_exceed_words):
            if current_chunk:
                chunks.append(Chunk(current_chunk))
                current_chunk = []
                current_duration = 0.0
                current_words = 0

        # Add entry to current chunk
        current_chunk.append(entry)
        current_duration += entry_duration
        current_words += entry_words

        # If we've reached max duration, finalize chunk
        if current_duration >= max_duration:
            chunks.append(Chunk(current_chunk))
            current_chunk = []
            current_duration = 0.0
            current_words = 0

    # Add remaining entries as final chunk
    if current_chunk:
        chunks.append(Chunk(current_chunk))

    return chunks


def chunk_srt_entries_3_sentence(entries: List[SRTEntry]) -> List[Chunk]:
    """Chunk SRT entries using 3-sentence window (prev + current + next)

    For each entry, creates a chunk containing:
    - Previous entry (if exists)
    - Current entry
    - Next entry (if exists)

    The ``Chunk.text`` contains all 3 sentences (for richer embedding context),
    but ``Chunk.current_start_time`` / ``Chunk.current_end_time`` always refer
    to the *current* (center) entry only, so that downstream timeline segments
    use the exact subtitle timing of the matched entry.

    Args:
        entries: List of SRT entries to chunk

    Returns:
        List of Chunk objects, each containing 3 sentences (or fewer at boundaries)
    """
    if not entries:
        return []

    chunks = []

    for i, entry in enumerate(entries):
        chunk_entries = []

        # Add previous entry if exists
        if i > 0:
            chunk_entries.append(entries[i - 1])

        # Add current entry
        chunk_entries.append(entry)

        # Add next entry if exists
        if i < len(entries) - 1:
            chunk_entries.append(entries[i + 1])

        # Create chunk with explicit current-entry timing
        chunk = Chunk(chunk_entries)
        # Override current times to be EXACTLY the center (current) entry
        chunk.current_start_time = entry.start_time
        chunk.current_end_time = entry.end_time

        chunks.append(chunk)

    return chunks
