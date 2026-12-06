"""Tests for claude_limit_watch: finding limit 429s in Claude Code transcripts."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

from claude_swap.claude_limit_watch import (
    KIND_FIVE_HOUR,
    KIND_OTHER,
    KIND_WEEKLY,
    TAIL_BYTES,
    LimitHitWatcher,
    parse_limit_hit,
)

NOW = 1_800_000_000.0


def _iso(epoch: float) -> str:
    return (
        datetime.fromtimestamp(epoch, timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _record(
    at: float,
    text: str = "You've hit your weekly limit · resets 3am (Asia/Taipei)",
    *,
    status: int = 429,
    api_error: bool = True,
) -> dict:
    return {
        "type": "assistant",
        "isApiErrorMessage": api_error,
        "apiErrorStatus": status,
        "error": "rate_limit",
        "timestamp": _iso(at),
        "message": {"content": [{"type": "text", "text": text}]},
    }


def _write(path: Path, *lines: str | dict, mtime: float = NOW) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n"
    )
    os.utime(path, (mtime, mtime))
    return path


def _watcher(root: Path) -> LimitHitWatcher:
    return LimitHitWatcher(root, clock=lambda: NOW)


def _newest(hits):
    return hits[0] if hits else None


def _owner(account: str | None, org: str | None = None) -> dict:
    return {
        "type": "session-owner",
        "accountUuid": account,
        "organizationUuid": org,
        "sessionId": "s",
    }


def _padding_lines() -> list[str]:
    pad = json.dumps({"type": "user", "pad": "x" * 1000})
    return [pad] * ((TAIL_BYTES // 1000) + 10)


class TestParse:
    def test_weekly(self):
        hit = parse_limit_hit(json.dumps(_record(NOW)))
        assert hit is not None
        assert hit.kind == KIND_WEEKLY
        assert abs(hit.timestamp - NOW) < 0.001

    def test_five_hour(self):
        hit = parse_limit_hit(json.dumps(_record(NOW, "You've hit your 5-hour limit")))
        assert hit is not None and hit.kind == KIND_FIVE_HOUR

    def test_other_limit_text(self):
        hit = parse_limit_hit(json.dumps(_record(NOW, "You've hit your Opus limit")))
        assert hit is not None and hit.kind == KIND_OTHER

    def test_text_as_plain_string(self):
        record = _record(NOW)
        record["message"]["content"] = "You've hit your weekly limit"
        assert parse_limit_hit(json.dumps(record)) is not None

    def test_other_status_ignored(self):
        assert parse_limit_hit(json.dumps(_record(NOW, status=500))) is None

    def test_not_flagged_as_api_error_ignored(self):
        assert parse_limit_hit(json.dumps(_record(NOW, api_error=False))) is None

    def test_429_without_limit_text_ignored(self):
        text = "API Error: Usage credits ran out before the response was finished."
        assert parse_limit_hit(json.dumps(_record(NOW, text))) is None

    def test_bad_json_and_bad_timestamp_ignored(self):
        assert parse_limit_hit("{not json") is None
        assert parse_limit_hit(b"\xff\xfe") is None
        assert parse_limit_hit("[1, 2]") is None
        record = _record(NOW)
        record["timestamp"] = "yesterday"
        assert parse_limit_hit(json.dumps(record)) is None


class TestScan:
    def test_missing_directory(self, tmp_path):
        assert _watcher(tmp_path / "nope").scan() == []

    def test_finds_newest_across_files_including_subagents(self, tmp_path):
        _write(tmp_path / "p" / "s1.jsonl", _record(NOW - 120))
        _write(tmp_path / "p" / "s1" / "subagents" / "a.jsonl", _record(NOW - 30))
        hit = _newest(_watcher(tmp_path).scan())
        assert hit is not None and abs(hit.timestamp - (NOW - 30)) < 0.001

    def test_ignores_files_older_than_the_window(self, tmp_path):
        _write(tmp_path / "old.jsonl", _record(NOW - 3600), mtime=NOW - 3600)
        assert _watcher(tmp_path).scan() == []

    def test_ignores_non_jsonl(self, tmp_path):
        _write(tmp_path / "notes.txt", _record(NOW))
        assert _watcher(tmp_path).scan() == []

    def test_skips_bad_lines_and_non_errors(self, tmp_path):
        _write(
            tmp_path / "s.jsonl",
            "{broken 429",
            _record(NOW - 5, status=500),
            {"type": "user", "message": {"content": "hit your limit 429"}},
            _record(NOW - 1),
        )
        hit = _newest(_watcher(tmp_path).scan())
        assert hit is not None and abs(hit.timestamp - (NOW - 1)) < 0.001

    def test_reads_only_files_changed_since_the_last_scan(self, tmp_path, monkeypatch):
        quiet = _write(tmp_path / "quiet.jsonl", _record(NOW - 50))
        busy = _write(tmp_path / "busy.jsonl", {"type": "user"})
        watcher = _watcher(tmp_path)
        assert watcher.scan()

        with busy.open("a") as handle:
            handle.write(json.dumps(_record(NOW - 2)) + "\n")
        os.utime(busy, (NOW + 1, NOW + 1))

        opened: list[str] = []
        real_open = open

        def spy(path, *args, **kwargs):
            opened.append(str(path))
            return real_open(path, *args, **kwargs)

        monkeypatch.setattr("builtins.open", spy)
        hit = _newest(watcher.scan())
        monkeypatch.undo()
        assert opened == [str(busy)]
        assert str(quiet) not in opened
        assert hit is not None and abs(hit.timestamp - (NOW - 2)) < 0.001

    def test_keeps_the_latest_hit_when_nothing_changes(self, tmp_path):
        _write(tmp_path / "s.jsonl", _record(NOW - 10))
        watcher = _watcher(tmp_path)
        first = watcher.scan()
        assert first
        assert watcher.scan() == first

    def test_reads_the_tail_of_a_large_file(self, tmp_path):
        _write(
            tmp_path / "big.jsonl",
            _record(NOW - 100), *_padding_lines(), _record(NOW - 3),
        )
        hit = _newest(_watcher(tmp_path).scan())
        assert hit is not None and abs(hit.timestamp - (NOW - 3)) < 0.001

    def test_a_record_before_the_tail_is_not_read(self, tmp_path):
        _write(tmp_path / "big.jsonl", _record(NOW - 100), *_padding_lines())
        assert _watcher(tmp_path).scan() == []

    def test_unreadable_file_is_retried(self, tmp_path, monkeypatch):
        path = _write(tmp_path / "s.jsonl", _record(NOW - 4))
        watcher = _watcher(tmp_path)
        real_open = open

        def failing(p, *args, **kwargs):
            if str(p) == str(path):
                raise PermissionError
            return real_open(p, *args, **kwargs)

        monkeypatch.setattr("builtins.open", failing)
        assert watcher.scan() == []
        monkeypatch.undo()
        assert watcher.scan()


class TestOwner:
    def test_hit_carries_the_latest_owner_before_it(self, tmp_path):
        _write(
            tmp_path / "s.jsonl",
            _owner("uuid-old", "org-old"), _owner("uuid-1", "org-1"),
            _record(NOW - 5),
        )
        [hit] = _watcher(tmp_path).scan()
        assert (hit.account_uuid, hit.organization_uuid) == ("uuid-1", "org-1")

    def test_owner_after_the_hit_does_not_apply(self, tmp_path):
        _write(tmp_path / "s.jsonl", _record(NOW - 5), _owner("uuid-2", "org-2"))
        [hit] = _watcher(tmp_path).scan()
        assert hit.account_uuid is None and hit.organization_uuid is None

    def test_no_owner_in_the_file_is_none(self, tmp_path):
        _write(tmp_path / "s.jsonl", _record(NOW - 5))
        [hit] = _watcher(tmp_path).scan()
        assert hit.account_uuid is None

    def test_owner_is_remembered_for_a_later_tail(self, tmp_path):
        path = _write(tmp_path / "s.jsonl", _owner("uuid-1", "org-1"))
        watcher = _watcher(tmp_path)
        assert watcher.scan() == []
        with path.open("a") as handle:
            handle.write(json.dumps(_record(NOW - 2)) + "\n")
        os.utime(path, (NOW + 1, NOW + 1))
        [hit] = watcher.scan()
        assert hit.account_uuid == "uuid-1"

    def test_a_newer_hit_of_another_owner_does_not_hide_an_older_one(self, tmp_path):
        _write(tmp_path / "a.jsonl", _owner("uuid-1"), _record(NOW - 50))
        _write(tmp_path / "b.jsonl", _owner("uuid-2"), _record(NOW - 5))
        hits = _watcher(tmp_path).scan()
        assert [h.account_uuid for h in hits] == ["uuid-2", "uuid-1"]

    def test_the_newest_per_owner_is_kept(self, tmp_path):
        _write(
            tmp_path / "a.jsonl",
            _owner("uuid-1"), _record(NOW - 50), _record(NOW - 20),
        )
        [hit] = _watcher(tmp_path).scan()
        assert abs(hit.timestamp - (NOW - 20)) < 0.001
