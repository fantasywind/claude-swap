"""Find the usage-limit 429s Claude Code records in its session transcripts.

When the account in use reaches a limit, the request in flight is refused with
HTTP 429 and Claude Code appends an error record to the transcript of the
session, or of the subagent, that made it: one JSON object per line under
``<config home>/projects/**/*.jsonl`` (``subagents/`` included). A subagent
that gets such a reply ends its turn and does not retry, so the record is the
earliest sign, ahead of the next usage reading, that the account just ran out.

The record, as written by Claude Code 2.1.322 through 2.1.334 (read from
transcripts on one machine; the keys below were present on every one)::

    {"type": "assistant", "isApiErrorMessage": true, "apiErrorStatus": 429,
     "error": "rate_limit", "timestamp": "2026-11-21T16:53:02.123Z",
     "message": {"content": [{"type": "text",
                 "text": "You've hit your weekly limit · resets 3am (...)"}]},
     "quotaLimits": {...}, ...}

The 5-hour limit reads "You've hit your 5-hour limit". Other 429 records carry
different text ("Usage credits ran out ...") and are not limit hits here.

:class:`LimitHitWatcher` keeps what it has already read, so a scan costs one
directory walk plus a read of the tail of each file written since the last
one. It never raises: a missing or unreadable directory finds nothing.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

# The last part of a file that is read. A record is appended as it happens, so
# one written since the previous scan is near the end; the first, partial line
# of the slice is dropped.
TAIL_BYTES = 64 * 1024

# A file untouched for this long cannot hold a record anyone still acts on.
DEFAULT_MAX_AGE_S = 15 * 60

KIND_WEEKLY = "weekly"
KIND_FIVE_HOUR = "five-hour"
KIND_OTHER = "other"


@dataclass(frozen=True)
class LimitHit:
    """The newest limit 429 found: when it was written and which limit."""

    timestamp: float  # epoch seconds
    kind: str  # KIND_WEEKLY | KIND_FIVE_HOUR | KIND_OTHER


def _parse_timestamp(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _record_text(record: dict) -> str:
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            block["text"]
            for block in content
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        )
    return ""


def parse_limit_hit(line: bytes | str) -> LimitHit | None:
    """The limit hit one transcript line records, or None for any other line."""
    try:
        record = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    if (
        not isinstance(record, dict)
        or not record.get("isApiErrorMessage")
        or record.get("apiErrorStatus") != 429
    ):
        return None
    text = _record_text(record).lower()
    if "hit your" not in text or "limit" not in text:
        return None
    stamp = _parse_timestamp(record.get("timestamp"))
    if stamp is None:
        return None
    if "weekly" in text:
        kind = KIND_WEEKLY
    elif "5-hour" in text or "5 hour" in text:
        kind = KIND_FIVE_HOUR
    else:
        kind = KIND_OTHER
    return LimitHit(timestamp=stamp, kind=kind)


def _tail_lines(path: str, size: int) -> list[bytes]:
    with open(path, "rb") as handle:
        start = max(0, size - TAIL_BYTES)
        handle.seek(start)
        data = handle.read()
    lines = data.split(b"\n")
    return lines[1:] if start > 0 else lines


def _transcripts(root: str):
    """Yield ``(path, DirEntry stat)`` for every ``.jsonl`` under ``root``."""
    stack = [root]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.name.endswith(".jsonl") and entry.is_file():
                            yield entry.path, entry.stat()
                    except OSError:
                        continue
        except OSError:
            continue


class LimitHitWatcher:
    """Remembers what it has read and reports the newest limit hit seen."""

    def __init__(
        self,
        projects_dir: Path,
        *,
        max_age_s: float = DEFAULT_MAX_AGE_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._root = str(projects_dir)
        self._max_age_s = max_age_s
        self._clock = clock
        self._seen: dict[str, tuple[int, int]] = {}
        self._latest: LimitHit | None = None

    def scan(self) -> LimitHit | None:
        """Read the files written since the last scan; return the newest hit."""
        cutoff = self._clock() - self._max_age_s
        present: dict[str, tuple[int, int]] = {}
        try:
            for path, st in _transcripts(self._root):
                if st.st_mtime < cutoff:
                    continue
                stamp = (st.st_mtime_ns, st.st_size)
                present[path] = stamp
                if self._seen.get(path) == stamp:
                    continue
                try:
                    lines = _tail_lines(path, st.st_size)
                except OSError:
                    # Retry on the next scan rather than remember it as read.
                    present.pop(path)
                    continue
                for line in lines:
                    if b"429" not in line:
                        continue
                    hit = parse_limit_hit(line)
                    if hit and (
                        self._latest is None or hit.timestamp > self._latest.timestamp
                    ):
                        self._latest = hit
        except Exception:  # noqa: BLE001 - a watcher must never break a tick
            return None
        self._seen = present
        return self._latest
