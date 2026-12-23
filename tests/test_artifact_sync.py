"""Tests for pure-HTTPS cross-account Claude Artifact sharing & auto-acceptance.

Exercises URL/slug parsing, SessionVault persistence (plus read-only fallback
to chrome_web_sessions.json), add_session_key verification, ArtifactSyncState
caching, settings.json persistence, owner/target streaming orchestration with
progress callbacks, and ArtifactSyncRunner switch/periodic hooks without
touching any real network.
"""

from __future__ import annotations

import json
import stat
import sys
import time
from pathlib import Path

import pytest

from claude_swap import artifact_sync as art
from claude_swap.settings import (
    load_artifact_settings,
    set_artifact_sync_enabled,
    unrecognized_keys,
)


def _seed_store(root: Path, accounts: list[tuple[str, str, str, float | None]]) -> None:
    seq = {"activeAccountNumber": 1, "accounts": {}}
    vault = art.SessionVault(root)
    for slot, email, org, exp in accounts:
        seq["accounts"][slot] = {"email": email, "organizationUuid": org}
        if exp is not None:
            vault.put(
                slot,
                session_key=f"sk-ant-sid01-{slot}",
                email=email,
                account_uuid=f"acc-{slot}",
                org_uuid=org,
                expires_at=exp,
            )
    (root / "sequence.json").write_text(json.dumps(seq), encoding="utf-8")


@pytest.mark.parametrize(
    ("slug", "expected_uuid"),
    [
        ("1RQPLGDWF3VJSxMwK89UJe", "03684313-ca04-4bc1-bc47-d8460e51013b"),
        ("91nkgPmS6ZkD4QfTRcFfkW", "40e54e3d-4fee-4776-b915-b5744ac73a13"),
    ],
)
def test_base58_slug_roundtrip(slug: str, expected_uuid: str):
    assert art.decode_artifact_slug(slug) == expected_uuid
    assert art.encode_artifact_slug(expected_uuid) == slug


def test_parse_artifact_ref_variants():
    fid, org = art.parse_artifact_ref(
        "https://claude.ai/artifact/1RQPLGDWF3VJSxMwK89UJe#page-5634c5cea0db"
    )
    assert fid == "03684313-ca04-4bc1-bc47-d8460e51013b"
    assert org == ""

    fid2, org2 = art.parse_artifact_ref(
        "https://claude.ai/artifact/91nkgPmS6ZkD4QfTRcFfkW?org=16bc9f86-430b-4278-893c-24f382255e58"
    )
    assert fid2 == "40e54e3d-4fee-4776-b915-b5744ac73a13"
    assert org2 == "16bc9f86-430b-4278-893c-24f382255e58"

    fid3, org3 = art.parse_artifact_ref(
        "https://claude.ai/chat/e829334a-12e1-4cf6-a3c4-8aa2bfcc30fd"
        "?artifact=03684313-ca04-4bc1-bc47-d8460e51013b&frame_layout=expanded"
    )
    assert fid3 == "03684313-ca04-4bc1-bc47-d8460e51013b"
    assert org3 == ""

    fid4, _ = art.parse_artifact_ref("03684313-CA04-4BC1-BC47-D8460E51013B")
    assert fid4 == "03684313-ca04-4bc1-bc47-d8460e51013b"

    fid5, _ = art.parse_artifact_ref("1RQPLGDWF3VJSxMwK89UJe")
    assert fid5 == "03684313-ca04-4bc1-bc47-d8460e51013b"


@pytest.mark.parametrize("bad", ["", "   ", "https://claude.ai/artifacts", "not-base58-0OIl"])
def test_parse_artifact_ref_rejects_invalid(bad: str):
    with pytest.raises(ValueError):
        art.parse_artifact_ref(bad)


def test_session_vault_roundtrip_and_mode(tmp_path: Path):
    vault = art.SessionVault(tmp_path)
    assert vault.get("1") is None
    vault.put("1", session_key="sk-1", email="a@example.com", account_uuid="acc-1", org_uuid="org-1")
    entry = vault.get("1")
    assert entry is not None and entry["email"] == "a@example.com"
    assert vault.slot_numbers() == {"1"}
    if sys.platform != "win32":
        mode = stat.S_IMODE((tmp_path / art.SESSIONS_FILENAME).stat().st_mode)
        assert mode == 0o600
    assert vault.delete("1") is True
    assert vault.delete("1") is False
    assert vault.get("1") is None


def test_load_artifact_accounts_reads_legacy_web_vault_fallback(tmp_path: Path):
    future = time.time() + 10 * 86400
    (tmp_path / "sequence.json").write_text(
        json.dumps({"accounts": {"1": {"email": "a@example.com", "organizationUuid": "11111111-1111-1111-1111-111111111111"}}}),
        encoding="utf-8",
    )
    (tmp_path / art.LEGACY_WEB_VAULT_FILENAME).write_text(
        json.dumps({
            "1": {
                "email": "a@example.com",
                "accountUuid": "acc-1",
                "cookies": [
                    {"name": "sessionKey", "value": "sk-from-web", "expires": future},
                    {"name": "lastActiveOrg", "value": "11111111-1111-1111-1111-111111111111"},
                ],
            }
        }),
        encoding="utf-8",
    )
    accounts = art.load_artifact_accounts(tmp_path)
    assert len(accounts) == 1
    assert accounts[0].has_session() is True
    assert accounts[0].session_key == "sk-from-web"
    assert 9.0 < (accounts[0].days_until_expiry() or 0) <= 10.1


def test_load_artifact_accounts_prefers_slot_org_over_stale_last_active_org(tmp_path: Path):
    slot_org = "11111111-1111-1111-1111-111111111111"
    other_org = "99999999-9999-9999-9999-999999999999"
    (tmp_path / "sequence.json").write_text(
        json.dumps({"accounts": {"1": {"email": "a@example.com", "organizationUuid": slot_org}}}),
        encoding="utf-8",
    )
    (tmp_path / art.LEGACY_WEB_VAULT_FILENAME).write_text(
        json.dumps({
            "1": {
                "email": "a@example.com",
                "cookies": [
                    {"name": "lastActiveOrg", "value": other_org, "url": "https://claude.ai/"},
                    {"name": "sessionKey", "value": "sk-from-web", "domain": ".claude.ai"},
                    {"name": "lastActiveOrg", "value": slot_org, "domain": ".claude.ai"},
                ],
            }
        }),
        encoding="utf-8",
    )
    accounts = art.load_artifact_accounts(tmp_path)
    assert accounts[0].org_uuid == slot_org


def test_add_session_key_verifies_and_matches_slot(tmp_path: Path):
    (tmp_path / "sequence.json").write_text(
        json.dumps({"accounts": {"2": {"email": "b@example.com", "organizationUuid": "22222222-2222-2222-2222-222222222222"}}}),
        encoding="utf-8",
    )

    def fake_req(method, url, sk, **kw):
        assert method == "GET" and url.endswith("/api/account")
        if sk == "sk-good":
            return 200, {"uuid": "acc-2", "email_address": "b@example.com"}
        return 401, {"error": "unauthorized"}

    slot, email = art.add_session_key(tmp_path, "sessionKey=sk-good", requester=fake_req)
    assert (slot, email) == ("2", "b@example.com")
    stored = art.SessionVault(tmp_path).get("2")
    assert stored is not None and stored["sessionKey"] == "sk-good"

    bad_slot, reason = art.add_session_key(tmp_path, "sk-bad", requester=fake_req)
    assert bad_slot is None and "rejected" in reason


def test_artifact_sync_state_roundtrip_and_new_account_invalidation(tmp_path: Path):
    st = art.ArtifactSyncState(tmp_path)
    fid = "03684313-ca04-4bc1-bc47-d8460e51013b"
    assert not st.is_covered(fid, ["b@example.com"])

    st.record(fid, owner_slot="1", title="Demo", accepted_emails={"b@example.com"})
    if sys.platform != "win32":
        mode = stat.S_IMODE((tmp_path / art.STATE_FILENAME).stat().st_mode)
        assert mode == 0o600

    assert st.is_covered(fid, ["B@EXAMPLE.COM"])
    assert not st.is_covered(fid, ["b@example.com", "c@example.com"])

    st.record(fid, owner_slot="1", title="Demo", accepted_emails={"c@example.com"})
    assert st.is_covered(fid, ["b@example.com", "c@example.com"])
    assert st.summary()["count"] == 1


def test_artifact_sync_state_tolerates_corrupt_json(tmp_path: Path):
    (tmp_path / art.STATE_FILENAME).write_text("{corrupt", encoding="utf-8")
    st = art.ArtifactSyncState(tmp_path)
    assert st.summary() == {"count": 0, "lastUpdatedAt": 0}
    assert st.synced_emails("03684313-ca04-4bc1-bc47-d8460e51013b") == set()


def test_artifact_settings_roundtrip_and_recognized_by_config(tmp_path: Path):
    assert load_artifact_settings(tmp_path).enabled is False
    set_artifact_sync_enabled(tmp_path, True)
    assert load_artifact_settings(tmp_path).enabled is True
    assert unrecognized_keys(tmp_path) == []

    set_artifact_sync_enabled(tmp_path, False)
    assert load_artifact_settings(tmp_path).enabled is False


def test_share_artifact_invites_and_accepts_with_progress(tmp_path: Path):
    future = time.time() + 20 * 86400
    _seed_store(
        tmp_path,
        [
            ("1", "a@example.com", "11111111-1111-1111-1111-111111111111", future),
            ("2", "b@example.com", "22222222-2222-2222-2222-222222222222", future),
            ("3", "c@example.com", "33333333-3333-3333-3333-333333333333", future),
        ],
    )
    events: list[art.ProgressEvent] = []
    calls: list[tuple[str, str, str]] = []

    def fake_req(method, url, sk, *, body=None, timeout=15.0):
        calls.append((method, sk, url))
        if method == "GET" and "/api/frame/invites/" in url:
            assert sk == "sk-ant-sid01-1"
            return 200, {
                "invites": [
                    {"id": "inv-c", "email": "c@example.com", "status": "accepted", "role": "editor"},
                ]
            }
        if method == "POST" and "/api/frame/invite/" in url:
            assert sk == "sk-ant-sid01-1"
            assert body == {"email": "b@example.com", "role": "editor"}
            return 200, {
                "created": True,
                "invite": {"id": "inv-b-1", "email": "b@example.com", "status": "pending", "role": "editor"},
            }
        if method == "POST" and "/api/frame/invitation/inv-b-1/accept" in url:
            assert sk == "sk-ant-sid01-2"
            assert "org=22222222-2222-2222-2222-222222222222" in url
            return 200, {"slug": "03684313-ca04-4bc1-bc47-d8460e51013b", "role": "editor"}
        pytest.fail(f"unexpected request: {method} {url}")

    rep = art.share_artifact(
        tmp_path,
        "https://claude.ai/artifact/1RQPLGDWF3VJSxMwK89UJe#page-5634c5cea0db",
        owner_ref="1",
        on_progress=events.append,
        requester=fake_req,
    )
    assert rep.ok
    assert rep.invited == 1
    assert rep.accepted == 1
    assert rep.already_synced == 1
    assert [(e.phase, e.account, e.current, e.total) for e in events] == [
        ("invite", "a@example.com", 0, 1),
        ("invite", "a@example.com", 1, 1),
        ("accept", "b@example.com", 0, 1),
        ("accept", "b@example.com", 1, 1),
    ]
    st = art.ArtifactSyncState(tmp_path)
    assert st.is_covered("03684313-ca04-4bc1-bc47-d8460e51013b", ["b@example.com", "c@example.com"])


def test_sync_artifacts_streams_progress_and_skips_cached_on_second_pass(tmp_path: Path):
    future = time.time() + 20 * 86400
    _seed_store(
        tmp_path,
        [
            ("1", "a@example.com", "11111111-1111-1111-1111-111111111111", future),
            ("2", "b@example.com", "22222222-2222-2222-2222-222222222222", future),
        ],
    )
    events: list[art.ProgressEvent] = []
    invite_gets = 0

    def fake_req(method, url, sk, *, body=None, timeout=15.0):
        nonlocal invite_gets
        if method == "GET" and "/api/frame/artifacts?" in url:
            return 200, {
                "artifacts": [
                    {"id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "title": "A1", "rel": "mine"},
                    {"id": "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb", "title": "A2", "rel": "mine"},
                    {"id": "cccccccc-cccc-cccc-cccc-cccccccccccc", "title": "Other", "rel": "shared"},
                ]
            }
        if method == "GET" and "/api/frame/invites/" in url:
            invite_gets += 1
            return 200, {"invites": []}
        if method == "POST" and "/api/frame/invite/" in url:
            fid = url.split("/invite/")[1].split("?")[0]
            return 200, {"created": True, "invite": {"id": f"inv-{fid[:4]}", "email": body["email"], "status": "pending", "role": "editor"}}
        if method == "POST" and "/accept?" in url:
            return 200, {"role": "editor"}
        pytest.fail(f"unexpected request: {method} {url}")

    rep1 = art.sync_artifacts(tmp_path, owner_ref="1", on_progress=events.append, requester=fake_req)
    assert rep1.ok
    assert rep1.accepted == 2
    assert invite_gets == 2
    assert [(e.phase, e.current, e.total, e.label) for e in events] == [
        ("list", 0, 0, "fetching artifacts"),
        ("invite", 0, 2, ""),
        ("invite", 1, 2, "A1"),
        ("invite", 2, 2, "A2"),
        ("accept", 0, 2, ""),
        ("accept", 1, 2, "A1"),
        ("accept", 2, 2, "A2"),
    ]

    rep2 = art.sync_artifacts(tmp_path, owner_ref="1", requester=fake_req)
    assert rep2.ok
    assert rep2.artifacts_checked == 0
    assert invite_gets == 2  # No redundant /invites calls for cached artifacts!


def test_sync_artifacts_reports_expired_session_without_crashing(tmp_path: Path):
    future = time.time() + 20 * 86400
    _seed_store(
        tmp_path,
        [
            ("1", "a@example.com", "11111111-1111-1111-1111-111111111111", future),
            ("2", "b@example.com", "22222222-2222-2222-2222-222222222222", future),
        ],
    )

    def fake_req(method, url, sk, *, body=None, timeout=15.0):
        if sk == "sk-ant-sid01-2":
            return 401, {"error": "expired"}
        if "/api/frame/artifacts?" in url:
            return 200, {"artifacts": [{"id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "title": "A1", "rel": "mine"}]}
        if "/api/frame/invites/" in url:
            return 200, {"invites": []}
        if "/api/frame/invite/" in url:
            return 200, {"created": True, "invite": {"id": "inv-1", "email": body["email"], "status": "pending", "role": "editor"}}
        pytest.fail(f"unexpected request: {method} {url}")

    rep = art.sync_artifacts(tmp_path, owner_ref="1", requester=fake_req)
    assert not rep.ok
    assert rep.expired_accounts == ["b@example.com"]
    assert rep.accepted == 0


def test_share_artifact_auto_detects_owner(tmp_path: Path):
    future = time.time() + 20 * 86400
    _seed_store(
        tmp_path,
        [
            ("1", "a@example.com", "11111111-1111-1111-1111-111111111111", future),
            ("2", "b@example.com", "22222222-2222-2222-2222-222222222222", future),
        ],
    )

    def fake_req(method, url, sk, *, body=None, timeout=15.0):
        if method == "GET" and "/api/frame/invites/" in url:
            return (200, {"invites": []}) if sk == "sk-ant-sid01-1" else (403, {})
        if method == "POST" and "/api/frame/invite/" in url:
            return 200, {"created": True, "invite": {"id": "inv-1", "email": "b@example.com", "status": "pending", "role": "editor"}}
        if method == "POST" and "/accept?" in url:
            return 200, {"role": "editor"}
        pytest.fail(f"unexpected request: {method} {url}")

    rep = art.share_artifact(tmp_path, "1RQPLGDWF3VJSxMwK89UJe", active_slot="2", requester=fake_req)
    assert rep.ok
    assert rep.accepted == 1


def test_artifact_runner_switch_and_periodic_hooks(tmp_path: Path, monkeypatch):
    called: list[str] = []
    monkeypatch.setattr(art, "sync_after_switch", lambda root, settings, slot, **kw: called.append(slot))
    # Simulate a freshly booted machine (monotonic < PERIODIC_SYNC_INTERVAL_S).
    monkeypatch.setattr(art.time, "monotonic", lambda: 10.0)

    runner = art.ArtifactSyncRunner(art.ArtifactSyncSettings(enabled=True), tmp_path)
    runner.follow_switch(outgoing_account="1", target_account="2")
    assert called == ["1"]

    called.clear()
    runner.follow_switch(outgoing_account="2", target_account="2")
    assert called == []

    runner.background = True
    runner.maybe_sync_artifacts("3")
    assert runner.wait_idle(timeout=5.0)
    assert called == [art.ALL_ACCOUNTS]

    called.clear()
    runner.maybe_sync_artifacts("3")
    assert runner.wait_idle(timeout=5.0)
    assert called == []

    disabled = art.ArtifactSyncRunner(art.ArtifactSyncSettings(enabled=False), tmp_path)
    disabled.follow_switch(outgoing_account="1", target_account="2")
    assert called == []


_FRAME = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"


class _FakeFrameApi:
    """One owned artifact whose invitations are answered by ``invite``."""

    def __init__(self, invite: tuple[int, dict]):
        self.invite = invite
        self.updated_at = "2026-12-17T03:43:29Z"
        self.listed = True
        self.exists = True
        self.posts: list[str] = []

    def __call__(self, method, url, sk, *, body=None, timeout=15.0):
        if method == "GET" and "/api/frame/artifacts?" in url:
            item = {"id": _FRAME, "title": "Proto", "rel": "mine", "updated_at": self.updated_at}
            return 200, {"artifacts": [item] if self.listed else []}
        if method == "GET" and "/api/frame/invites/" in url:
            return (200, {"invites": []}) if self.exists else (404, None)
        if method == "POST" and "/api/frame/invite/" in url:
            self.posts.append(body["email"])
            return self.invite
        if method == "POST" and "/accept?" in url:
            return 200, {"role": "editor"}
        pytest.fail(f"unexpected request: {method} {url}")


_UNSCANNABLE = (409, {"error": "cannot be reviewed", "path": "index.html", "reason": "unscannable"})
_INVITED = (200, {"created": True, "invite": {"id": "inv-1", "status": "pending", "role": "editor"}})


def _seed_three(root: Path) -> None:
    future = time.time() + 20 * 86400
    _seed_store(
        root,
        [(str(n), f"{c}@example.com", f"{n}" * 8 + "-1111-1111-1111-111111111111", future)
         for n, c in ((1, "a"), (2, "b"), (3, "c"))],
    )


def test_unscannable_version_is_tried_once_until_a_new_version(tmp_path: Path):
    _seed_three(tmp_path)
    api = _FakeFrameApi(_UNSCANNABLE)

    rep = art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    assert api.posts == ["b@example.com"]  # refused for everyone, so asked once
    assert len(rep.errors) == 1 and "index.html" in rep.errors[0]
    entry = art.ArtifactSyncState(tmp_path).failures()[_FRAME]
    assert (entry["title"], entry["reason"], entry["path"]) == ("Proto", "unscannable", "index.html")

    rep = art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    assert rep.ok and rep.blocked == 1 and rep.artifacts_checked == 0
    assert len(api.posts) == 1

    api.updated_at, api.invite = "2026-12-17T05:00:00Z", _INVITED
    rep = art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    assert rep.ok and rep.accepted == 2 and rep.blocked == 0
    assert art.ArtifactSyncState(tmp_path).failures() == {}


def test_force_retries_unscannable_and_forgets_deleted_artifact(tmp_path: Path):
    _seed_three(tmp_path)
    api = _FakeFrameApi(_UNSCANNABLE)
    art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    art.sync_artifacts(tmp_path, owner_ref="1", force=True, requester=api)
    assert len(api.posts) == 2

    api.listed = api.exists = False
    art.sync_artifacts(tmp_path, owner_ref="1", force=True, requester=api)
    assert art.ArtifactSyncState(tmp_path).failures() == {}


def test_other_invite_failures_are_recorded_but_retried(tmp_path: Path):
    _seed_three(tmp_path)
    api = _FakeFrameApi((429, {"reason": "invite_daily_cap"}))
    for _ in range(2):
        rep = art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
        assert len(rep.errors) == 2 and rep.blocked == 0
    assert len(api.posts) == 4
    entry = art.ArtifactSyncState(tmp_path).failures()[_FRAME]
    assert "daily invitation limit" in art.describe_failure(entry)


def test_status_lists_artifacts_that_could_not_be_shared(temp_home: Path, capsys):
    from claude_swap import cli, paths

    root = paths.get_backup_root()
    root.mkdir(parents=True, exist_ok=True)
    _seed_three(root)
    art.sync_artifacts(root, owner_ref="1", requester=_FakeFrameApi(_UNSCANNABLE))
    cli._artifact_command(["status"])
    out = capsys.readouterr().out
    assert "not shared (1)" in out
    assert "Proto" in out and "cannot review index.html" in out
    assert f"https://claude.ai/artifact/{art.encode_artifact_slug(_FRAME)}" in out


def test_remote_text_cannot_carry_control_characters(tmp_path: Path):
    _seed_three(tmp_path)
    api = _FakeFrameApi((409, {"reason": "unscannable", "path": "a\x1b[2J\r\nb.html"}))

    def requester(method, url, sk, **kw):
        status, data = api(method, url, sk, **kw)
        for item in (data or {}).get("artifacts", []):
            item["title"] = "Pro\x1b]0;x\x07\nto\x9b"
        return status, data

    rep = art.sync_artifacts(tmp_path, owner_ref="1", requester=requester)
    entry = art.ArtifactSyncState(tmp_path).failures()[_FRAME]
    for text in (*rep.errors, entry["title"], entry["path"]):
        assert text.isprintable()


class _RevokedApi(_FakeFrameApi):
    """Answers 401 for the given session keys."""

    def __init__(self, revoked: set[str]):
        super().__init__(_INVITED)
        self.revoked = revoked

    def __call__(self, method, url, sk, **kw):
        if sk in self.revoked:
            return 401, {"error": "unauthorized"}
        return super().__call__(method, url, sk, **kw)


def _rejected_slots(root: Path) -> list[str]:
    return [a.slot for a in art.load_artifact_accounts(root) if a.rejected]


@pytest.mark.parametrize("owner", ["1", "2"])
def test_refused_session_is_remembered_and_logged_once(tmp_path: Path, caplog, owner: str):
    """Slot 1's key is refused, whether it owns the artifact or is invited to it."""
    _seed_three(tmp_path)
    api = _RevokedApi({"sk-ant-sid01-1"})
    settings = art.ArtifactSyncSettings(enabled=True)
    with caplog.at_level("WARNING", logger="claude-swap"):
        for _ in range(3):
            art.sync_after_switch(tmp_path, settings, owner, requester=api)
    assert _rejected_slots(tmp_path) == ["1"]
    assert sum("rejected the session of a@example.com" in r.message for r in caplog.records) == 1
    assert "sk-ant" not in caplog.text
    assert "sk-ant" not in (tmp_path / art.STATE_FILENAME).read_text(encoding="utf-8")


def test_network_failure_is_not_a_refused_session(tmp_path: Path):
    _seed_three(tmp_path)
    art.sync_artifacts(tmp_path, requester=lambda *a, **k: (0, {"error": "offline"}))
    assert _rejected_slots(tmp_path) == []


def test_refused_session_clears_with_a_new_key_or_an_accepted_request(tmp_path: Path):
    _seed_three(tmp_path)
    api = _RevokedApi({"sk-ant-sid01-1"})
    art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    assert _rejected_slots(tmp_path) == ["1"]

    api.revoked = set()
    art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    assert _rejected_slots(tmp_path) == []

    api.revoked = {"sk-ant-sid01-1"}
    art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    vault = art.SessionVault(tmp_path)
    vault.put("1", session_key="sk-ant-sid01-new", email="a@example.com")
    assert _rejected_slots(tmp_path) == []


def test_refused_session_is_announced_once_per_key(tmp_path: Path):
    _seed_three(tmp_path)
    api = _RevokedApi({"sk-ant-sid01-1", "sk-ant-sid01-new"})
    assert art.take_unnotified_rejections(tmp_path) == []
    art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    assert [a.slot for a in art.take_unnotified_rejections(tmp_path)] == ["1"]
    art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    assert art.take_unnotified_rejections(tmp_path) == []

    org = art.load_artifact_accounts(tmp_path)[0].org_uuid
    art.SessionVault(tmp_path).put(
        "1", session_key="sk-ant-sid01-new", email="a@example.com", org_uuid=org)
    art.sync_artifacts(tmp_path, owner_ref="1", requester=api)
    assert [a.slot for a in art.take_unnotified_rejections(tmp_path)] == ["1"]


def test_status_shows_a_refused_session_with_a_future_expiry(temp_home: Path, capsys):
    from claude_swap import cli, paths

    root = paths.get_backup_root()
    root.mkdir(parents=True, exist_ok=True)
    _seed_three(root)
    art.sync_artifacts(root, owner_ref="1", requester=_RevokedApi({"sk-ant-sid01-1"}))
    cli._artifact_command(["status"])
    lines = capsys.readouterr().out.splitlines()
    row = next(line for line in lines if "a@example.com" in line)
    assert "rejected by claude.ai" in row and "add-session --account 1" in row
    assert "valid" not in row
    assert "valid" in next(line for line in lines if "b@example.com" in line)


def test_renew_hint_names_the_browser_when_the_key_came_from_it():
    acc = art.ArtifactAccount(slot="3", email="c@example.com", org_uuid="o", from_browser=True)
    assert "`cswap chrome capture 3`" in acc.renew_hint()


class _PerOwnerApi:
    """Each account owns one artifact; invitations and acceptances are recorded."""

    def __init__(self, revoked: set[str] = frozenset(), capped: set[str] = frozenset(), owned: int = 1):
        self.revoked, self.capped, self.owned = set(revoked), set(capped), owned
        self.posts: list[tuple[str, str]] = []
        self.accepted: set[tuple[str, str]] = set()
        self.broken: str | None = None

    def __call__(self, method, url, sk, *, body=None, timeout=15.0):
        me = sk[-1]
        if me in self.revoked:
            return 401, {"error": "unauthorized"}
        if "/api/frame/artifacts?" in url:
            if me == self.broken:
                raise RuntimeError("boom")
            return 200, {"artifacts": [
                {"id": f"{me}{i}" + "a" * 6 + "-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "rel": "mine", "title": f"{me}{i}"}
                for i in range(self.owned)]}
        if "/api/frame/invites/" in url:
            return 200, {"invites": []}
        if "/accept?" in url:
            self.accepted.add((url.split("/invitation/")[1][0], me))
            return 200, {"role": "editor"}
        if "/api/frame/invite/" in url:
            self.posts.append((me, body["email"]))
            if body["email"] in self.capped:
                return 429, {"reason": "invite_daily_cap"}
            return 200, {"created": True, "invite": {"id": f"{me}-{body['email']}", "status": "pending"}}
        pytest.fail(f"unexpected request: {method} {url}")


_ALL_PAIRS = {(a, b) for a in "123" for b in "123" if a != b}


def _periodic(root: Path, api) -> None:
    art.sync_after_switch(root, art.ArtifactSyncSettings(enabled=True), art.ALL_ACCOUNTS, requester=api)


def test_a_refused_account_does_not_hold_up_the_others_and_catches_up(tmp_path: Path):
    _seed_three(tmp_path)
    api = _PerOwnerApi(revoked={"3"})
    _periodic(tmp_path, api)
    assert api.accepted == {("1", "2"), ("2", "1")}
    assert _rejected_slots(tmp_path) == ["3"]

    api.posts.clear()
    _periodic(tmp_path, api)
    assert api.posts == []  # no invitation is spent on the refused account

    api.revoked = set()
    _periodic(tmp_path, api)  # its own pass succeeds and clears the mark
    _periodic(tmp_path, api)
    assert _rejected_slots(tmp_path) == []
    assert api.accepted == _ALL_PAIRS


def test_an_unexpected_error_in_one_owner_pass_leaves_the_others_running(tmp_path: Path):
    _seed_three(tmp_path)
    api = _PerOwnerApi()
    api.broken = "1"
    rep = art.sync_artifacts(tmp_path, requester=api)
    assert api.accepted == {p for p in _ALL_PAIRS if p[0] != "1"}
    assert rep.errors == ["owner a@example.com: boom"]


def test_daily_invitation_limit_stops_only_that_invitee_and_backs_off(tmp_path: Path, monkeypatch):
    _seed_three(tmp_path)
    api = _PerOwnerApi(capped={"c@example.com"}, owned=3)
    _periodic(tmp_path, api)
    assert api.accepted == {("1", "2"), ("2", "1"), ("3", "1"), ("3", "2")}
    assert api.posts.count(("1", "c@example.com")) == 1
    assert len(art.ArtifactSyncState(tmp_path).failures()) == 6

    api.posts.clear()
    _periodic(tmp_path, api)
    assert api.posts == []

    api.capped = set()
    later = time.time() + art.INVITE_CAP_RETRY_S + 60
    monkeypatch.setattr(art.time, "time", lambda: later)
    _periodic(tmp_path, api)
    assert api.accepted == _ALL_PAIRS
    assert art.ArtifactSyncState(tmp_path).failures() == {}


def test_manual_sync_retries_the_invitation_limit_at_once(tmp_path: Path):
    _seed_three(tmp_path)
    api = _PerOwnerApi(capped={"c@example.com"})
    art.sync_artifacts(tmp_path, requester=api)
    api.capped = set()
    art.sync_artifacts(tmp_path, requester=api)
    assert api.accepted == _ALL_PAIRS
