"""SRT file writing utilities"""

from typing import List, Union, Tuple
from pathlib import Path
import re


def srt_timestamp(seconds: float) -> str:
    """Convert a time in seconds to SRT timestamp format (HH:MM:SS,mmm).

    Args:
        seconds: Time in seconds (must be >= 0). Negative values are
            clamped to 0.

    Returns:
        A string in the format ``HH:MM:SS,mmm`` (e.g. ``01:23:45,678``).
    """
    if seconds < 0:
        seconds = 0.0
    total_millis = int(round(seconds * 1000))
    hours, rem = divmod(total_millis, 3600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _entry_times(entry) -> Tuple[float, float]:
    """Extract (start, end) from an entry that is either a tuple/list or
    an object with ``.start_time`` / ``.end_time`` attributes."""
    if isinstance(entry, (tuple, list)):
        if len(entry) == 2:
            return float(entry[0]), float(entry[1])
        if len(entry) >= 4:
            # (index, start, end, text) or (start, end, text, ...) forms:
            # prefer the (index, start, end, text) convention used by SRT.
            return float(entry[1]), float(entry[2])
        raise ValueError(f"Unsupported entry tuple length: {len(entry)}")
    start = getattr(entry, "start_time", None)
    end = getattr(entry, "end_time", None)
    if start is None or end is None:
        raise ValueError("Entry must have start_time and end_time attributes")
    return float(start), float(end)


def _entry_text(entry) -> str:
    """Extract the text from an entry."""
    if isinstance(entry, (tuple, list)):
        if len(entry) == 2:
            return ""
        # For (index, start, end, text) -> text is the 4th element.
        if len(entry) >= 4:
            return str(entry[3])
        # For (start, end, text) -> text is the 3rd element.
        if len(entry) == 3:
            return str(entry[2])
        return ""
    text = getattr(entry, "text", "")
    return str(text) if text is not None else ""


def write_srt(entries, output_path: Union[str, Path]) -> Path:
    """Write a list of entries to a standard SRT file.

    Args:
        entries: Iterable of entries. Each entry is either
            - an object with ``.start_time``, ``.end_time`` and ``.text``
              attributes (e.g. :class:`src.utils.srt_parser.SRTEntry`), or
            - a tuple/list. Supported tuple shapes:
              * ``(start, end)`` (no text)
              * ``(start, end, text)``
              * ``(index, start, end, text)``
        output_path: Destination path for the SRT file.

    Returns:
        The :class:`Path` the file was written to.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    blocks = []
    for i, entry in enumerate(entries, start=1):
        start, end = _entry_times(entry)
        text = _entry_text(entry)
        # Normalize text: collapse runs of newlines to a single newline.
        text = re.sub(r"\s*\n\s*", "\n", text.strip())
        blocks.append(
            f"{i}\n{srt_timestamp(start)} --> {srt_timestamp(end)}\n{text}\n"
        )

    content = "\n".join(blocks)
    if not content.endswith("\n"):
        content += "\n"

    with open(output_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)

    return output_path
