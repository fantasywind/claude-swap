"""When Claude Code last wrote a transcript, anywhere on this machine.

Claude Code appends every conversation turn to a ``.jsonl`` transcript under
``<config home>/projects/<project>/``, and a subagent's turns to
``.../<session>/subagents/``. The newest modification time among them says how
long the whole machine has been quiet, which is what the engine's
``quiet-early`` switch waits for (see ``autoswitch.AutoSwitchEngine``).

Why quiet matters, measured on one machine over 21 days of transcripts: the
main conversation's prompt cache uses the 1-hour TTL
(``usage.cache_creation.ephemeral_1h_input_tokens``), a median of 9 sessions
had a live cache at the same time, and after an account switch each of them
rewrites its whole context on its next request. Gaps of 10 minutes or more
with no request anywhere came about 11 times a day. Switching in such a gap
mostly avoids switching in the middle of work; a simulation put the saving at
roughly 0-16% of the switch cost, which is why the feature is opt-in.

Only file names and modification times are read, never transcript contents.
"""

from __future__ import annotations

import os
from pathlib import Path

from claude_swap import paths

TRANSCRIPT_SUFFIX = ".jsonl"
PROJECTS_DIRNAME = "projects"


def latest_transcript_mtime(config_home: Path | None = None) -> float | None:
    """Newest ``.jsonl`` modification time under ``<config home>/projects``.

    ``config_home`` defaults to ``paths.get_claude_config_home()``, which
    honours ``CLAUDE_CONFIG_DIR``. Returns ``None`` when the answer is not
    known: the directory is missing or unreadable, or it holds no transcript.
    A subdirectory that cannot be read, or a file that vanishes mid-scan, is
    skipped; the scan does not follow symlinked directories.
    """
    root = (config_home or paths.get_claude_config_home()) / PROJECTS_DIRNAME
    newest: float | None = None
    pending = [root]
    first = True
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            pending.append(Path(entry.path))
                        elif entry.name.endswith(TRANSCRIPT_SUFFIX):
                            mtime = entry.stat(follow_symlinks=False).st_mtime
                            if newest is None or mtime > newest:
                                newest = mtime
                    except OSError:
                        continue
        except OSError:
            if first:
                return None
        first = False
    return newest
