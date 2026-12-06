"""Engine behaviour for ``autoswitch.limitHitWatch`` (transcript 429 -> limit-hit)."""

from __future__ import annotations

import pytest

from claude_swap.autoswitch import (
    LIMIT_HIT_GRACE_S,
    LIMIT_HIT_MAX_AGE_S,
    NoSwitchEvent,
    SwitchEvent,
    TickOutcome,
)
from claude_swap.claude_limit_watch import KIND_WEEKLY, LimitHit
from tests.test_autoswitch import EngineHarness, _usage


class Watch:
    """An injected scan: returns whatever hit the test sets, counts its calls."""

    def __init__(self) -> None:
        self.hits: list[LimitHit] = []
        self.calls = 0

    @property
    def hit(self) -> LimitHit | None:
        return self.hits[0] if self.hits else None

    @hit.setter
    def hit(self, value: LimitHit | None) -> None:
        self.hits = [] if value is None else [value]

    def __call__(self) -> list[LimitHit]:
        self.calls += 1
        return self.hits


def build(temp_home, *, watch: bool = True, **settings):
    h = EngineHarness(temp_home, limit_hit_watch=watch, **settings)
    h.seed(1, "a@example.com")
    h.seed(2, "b@example.com")
    h.seed(3, "c@example.com")
    h.make_live("a@example.com", 1)
    scan = Watch()
    h.engine = h._make_engine(limit_watch=scan)
    return h, scan


def hit_at(h: EngineHarness, seconds_ago: float) -> LimitHit:
    return LimitHit(timestamp=h.clock() - seconds_ago, kind=KIND_WEEKLY)


def low_usage() -> dict:
    # The usage reading has not caught up: the active account looks fine.
    return {"1": _usage(10), "2": _usage(20), "3": _usage(30)}


def switches(h: EngineHarness) -> list[SwitchEvent]:
    return [e for e in h.events if isinstance(e, SwitchEvent)]


def test_new_429_switches_with_limit_hit_trigger(temp_home):
    h, scan = build(temp_home)
    scan.hit = hit_at(h, 5)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    [event] = switches(h)
    assert event.trigger == "limit-hit"
    assert "transcript" in event.detail and "429" in event.detail
    assert event.to_json()["detail"] == event.detail
    assert h.active_number() == 2
    assert h.state()["limitHitSeenAt"] == scan.hit.timestamp


def test_ignores_the_cooldown(temp_home):
    h, scan = build(temp_home)
    h.engine._mutate_state(lambda s: s.update(lastSwitchAt=h.clock() - 100))
    scan.hit = hit_at(h, 5)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    assert switches(h)[0].trigger == "limit-hit"


@pytest.mark.parametrize("age_after_switch", [-30.0, 0.0, LIMIT_HIT_GRACE_S])
def test_429_within_the_grace_after_a_switch_is_not_this_accounts(
    temp_home, age_after_switch
):
    h, scan = build(temp_home)
    switched_at = h.clock() - 20
    h.engine._mutate_state(lambda s: s.update(lastSwitchAt=switched_at))
    scan.hit = LimitHit(switched_at + age_after_switch, KIND_WEEKLY)
    assert h.tick_with_usage(low_usage()) is TickOutcome.NO_ACTION
    assert not switches(h)


def test_429_just_past_the_grace_counts(temp_home):
    h, scan = build(temp_home)
    switched_at = h.clock() - 100
    h.engine._mutate_state(lambda s: s.update(lastSwitchAt=switched_at))
    scan.hit = LimitHit(switched_at + LIMIT_HIT_GRACE_S + 1, KIND_WEEKLY)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED


def test_old_429_is_ignored(temp_home):
    h, scan = build(temp_home)
    scan.hit = hit_at(h, LIMIT_HIT_MAX_AGE_S + 1)
    assert h.tick_with_usage(low_usage()) is TickOutcome.NO_ACTION
    assert not switches(h)


def test_one_429_triggers_once(temp_home):
    h, scan = build(temp_home)
    scan.hit = hit_at(h, 5)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    # Even once the grace has passed and the account is active again.
    h.make_live("a@example.com", 1)
    h.engine._mutate_state(lambda s: s.update(lastSwitchAt=h.clock() - 1000))
    h.clock.advance(1)
    assert h.tick_with_usage(low_usage()) is TickOutcome.NO_ACTION
    assert len(switches(h)) == 1


def test_a_newer_429_triggers_again(temp_home):
    h, scan = build(temp_home)
    scan.hit = hit_at(h, 5)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    h.make_live("a@example.com", 1)
    h.engine._mutate_state(lambda s: s.update(lastSwitchAt=h.clock() - 1000))
    h.clock.advance(100)
    scan.hit = hit_at(h, 5)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    assert len(switches(h)) == 2


def test_off_by_default_never_scans(temp_home):
    h, scan = build(temp_home, watch=False)
    scan.hit = hit_at(h, 5)
    assert h.tick_with_usage(low_usage()) is TickOutcome.NO_ACTION
    assert scan.calls == 0
    assert not switches(h)


def test_no_scan_result_changes_nothing(temp_home):
    h, scan = build(temp_home)
    assert h.tick_with_usage(low_usage()) is TickOutcome.NO_ACTION
    assert scan.calls == 1
    assert [e.reason for e in h.events if isinstance(e, NoSwitchEvent)] == [
        "below-threshold"
    ]


def test_lands_on_an_account_below_its_lines_first(temp_home):
    h, scan = build(temp_home)
    scan.hit = hit_at(h, 5)
    usage = {"1": _usage(10), "2": _usage(95), "3": _usage(40)}
    assert h.tick_with_usage(usage) is TickOutcome.SWITCHED
    assert h.active_number() == 3


def test_no_candidate_is_blocked_like_at_limit(temp_home):
    h, scan = build(temp_home)
    scan.hit = hit_at(h, 5)
    usage = {"1": _usage(10), "2": _usage(100), "3": _usage(100)}
    assert h.tick_with_usage(usage) is TickOutcome.BLOCKED
    assert h.active_number() == 1
    assert "limitHitSeenAt" not in h.state()


def test_dry_run_reports_and_writes_no_state(temp_home):
    h, scan = build(temp_home)
    h.engine = h._make_engine(limit_watch=scan, dry_run=True)
    scan.hit = hit_at(h, 5)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    [event] = switches(h)
    assert event.dry_run and event.trigger == "limit-hit" and event.detail
    assert h.state() == {}
    assert h.active_number() == 1


def test_priority_strategy_leaves_a_ready_active_account(temp_home):
    h, scan = build(
        temp_home,
        strategy="priority-consume-first",
        weekly_threshold=99.9,
        cooldown_seconds=0,
    )
    h.switcher.set_account_priority("1", 100)
    # Without the 429, account 1 is the top tier and ready: nothing to do.
    assert h.tick_with_usage(low_usage()) is TickOutcome.NO_ACTION
    scan.hit = hit_at(h, 5)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    assert switches(h)[0].trigger == "limit-hit"
    assert h.active_number() != 1


def test_priority_strategy_with_no_ready_candidate_holds(temp_home):
    h, scan = build(
        temp_home,
        strategy="priority-consume-first",
        weekly_threshold=99.9,
        cooldown_seconds=0,
    )
    scan.hit = hit_at(h, 5)
    usage = {"1": _usage(10), "2": _usage(95), "3": _usage(100)}
    assert h.tick_with_usage(usage) is TickOutcome.BLOCKED
    assert h.active_number() == 1


def owned(h: EngineHarness, seconds_ago: float, account: str | None, org=None):
    return LimitHit(
        timestamp=h.clock() - seconds_ago, kind=KIND_WEEKLY,
        account_uuid=account, organization_uuid=org,
    )


def test_hit_of_another_account_is_ignored(temp_home):
    h, scan = build(temp_home)
    scan.hit = owned(h, 5, "uuid-2")
    assert h.tick_with_usage(low_usage()) is TickOutcome.NO_ACTION
    assert not switches(h)
    assert "limitHitSeenAt" not in h.state()


def test_hit_of_the_active_account_triggers(temp_home):
    h, scan = build(temp_home)
    scan.hit = owned(h, 5, "uuid-1")
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    assert switches(h)[0].trigger == "limit-hit"


def test_hit_without_an_owner_is_attributed_by_time(temp_home):
    h, scan = build(temp_home)
    scan.hit = owned(h, 5, None)
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED


def test_organization_decides_when_there_is_no_account_uuid(temp_home):
    h, scan = build(temp_home)
    data = h.switcher._get_sequence_data()
    data["accounts"]["1"]["organizationUuid"] = "org-1"
    h.switcher._write_json(h.switcher.sequence_file, data)
    scan.hit = owned(h, 5, None, "org-other")
    assert h.tick_with_usage(low_usage()) is TickOutcome.NO_ACTION
    scan.hit = owned(h, 5, None, "org-1")
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED


def test_newer_hit_of_another_account_does_not_hide_this_ones(temp_home):
    h, scan = build(temp_home)
    scan.hits = [owned(h, 2, "uuid-2"), owned(h, 30, "uuid-1")]
    assert h.tick_with_usage(low_usage()) is TickOutcome.SWITCHED
    assert h.state()["limitHitSeenAt"] == scan.hits[1].timestamp
