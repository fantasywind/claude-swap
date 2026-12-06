"""Idle detection: the newest Claude Code transcript write."""

from __future__ import annotations

import os
from pathlib import Path

from claude_swap.claude_activity import latest_transcript_mtime


def _touch(path: Path, mtime: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n")
    os.utime(path, (mtime, mtime))


def test_missing_projects_dir_is_unknown(tmp_path: Path):
    assert latest_transcript_mtime(tmp_path) is None


def test_no_transcripts_is_unknown(tmp_path: Path):
    _touch(tmp_path / "projects" / "p" / "notes.txt", 500)
    assert latest_transcript_mtime(tmp_path) is None


def test_newest_across_projects_and_subagents(tmp_path: Path):
    _touch(tmp_path / "projects" / "a" / "s1.jsonl", 1000)
    _touch(tmp_path / "projects" / "b" / "s2.jsonl", 2000)
    _touch(tmp_path / "projects" / "b" / "s2" / "subagents" / "agent-x.jsonl", 3000)
    assert latest_transcript_mtime(tmp_path) == 3000


def test_only_jsonl_counts(tmp_path: Path):
    _touch(tmp_path / "projects" / "a" / "s1.jsonl", 1000)
    _touch(tmp_path / "projects" / "a" / "other.log", 9000)
    assert latest_transcript_mtime(tmp_path) == 1000


def test_default_honours_claude_config_dir(tmp_path: Path, monkeypatch):
    _touch(tmp_path / "projects" / "a" / "s.jsonl", 1234)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert latest_transcript_mtime() == 1234
