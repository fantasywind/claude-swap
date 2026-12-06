"""``quiet-early``: leave an account inside the quiet band once the machine is idle."""

from __future__ import annotations

from claude_swap.autoswitch import NoSwitchEvent, SwitchEvent, TickOutcome
from tests.test_autoswitch import EngineHarness, _usage

QUIET = 600


class Probe:
    """Injected activity probe: counts scans, reports a fixed idle time."""

    def __init__(self, h: EngineHarness, idle_for: float | None):
        self.h = h
        self.idle_for = idle_for
        self.calls = 0

    def __call__(self) -> float | None:
        self.calls += 1
        return None if self.idle_for is None else self.h.clock() - self.idle_for


def _fleet(temp_home, idle_for: float | None = QUIET + 1, **settings):
    settings.setdefault("quiet_band_pct", 10.0)
    settings.setdefault("quiet_seconds", QUIET)
    h = EngineHarness(temp_home, **settings)
    for num in (1, 2, 3):
        h.seed(num, f"{num}@example.com")
    h.make_live("1@example.com", 1)
    probe = Probe(h, idle_for)
    h.engine = h._make_engine(activity_probe=probe)
    return h, probe


def _triggers(h):
    return [e.trigger for e in h.events if isinstance(e, SwitchEvent)]


def _reasons(h):
    return [e.reason for e in h.events if isinstance(e, NoSwitchEvent)]


def test_in_band_and_idle_switches(temp_home):
    h, probe = _fleet(temp_home)
    out = h.tick_with_usage({"1": _usage(85), "2": _usage(10), "3": _usage(40)})
    assert out is TickOutcome.SWITCHED
    assert _triggers(h) == ["quiet-early"]
    assert h.active_number() == 2
    assert probe.calls == 1


def test_in_band_but_busy_stays(temp_home):
    h, _ = _fleet(temp_home, idle_for=QUIET - 1)
    out = h.tick_with_usage({"1": _usage(85), "2": _usage(10), "3": _usage(40)})
    assert out is TickOutcome.NO_ACTION
    assert _reasons(h) == ["below-threshold"]


def test_unknown_activity_counts_as_busy(temp_home):
    h, _ = _fleet(temp_home, idle_for=None)
    out = h.tick_with_usage({"1": _usage(85), "2": _usage(10), "3": _usage(40)})
    assert out is TickOutcome.NO_ACTION


def test_outside_band_never_scans(temp_home):
    h, probe = _fleet(temp_home)
    out = h.tick_with_usage({"1": _usage(70), "2": _usage(10), "3": _usage(40)})
    assert out is TickOutcome.NO_ACTION
    assert probe.calls == 0


def test_band_zero_is_off(temp_home):
    h, probe = _fleet(temp_home, quiet_band_pct=0.0)
    out = h.tick_with_usage({"1": _usage(89), "2": _usage(10), "3": _usage(40)})
    assert out is TickOutcome.NO_ACTION
    assert probe.calls == 0


def test_cooldown_blocks(temp_home):
    h, _ = _fleet(temp_home)
    h.engine._mutate_state(lambda s: s.update(lastSwitchAt=h.clock() - 10))
    out = h.tick_with_usage({"1": _usage(85), "2": _usage(10), "3": _usage(40)})
    assert out is TickOutcome.NO_ACTION
    assert _reasons(h) == ["cooldown"]


def test_no_qualifying_target_is_not_blocked(temp_home):
    h, _ = _fleet(temp_home)
    out = h.tick_with_usage({"1": _usage(85), "2": _usage(88), "3": _usage(95)})
    assert out is TickOutcome.NO_ACTION
    assert _reasons(h) == ["quiet-early-no-target"]
    assert h.active_number() == 1


def test_hysteresis_still_applies(temp_home):
    h, _ = _fleet(temp_home)
    out = h.tick_with_usage({"1": _usage(85), "2": _usage(80), "3": _usage(95)})
    assert out is TickOutcome.NO_ACTION
    assert _reasons(h) == ["quiet-early-no-target"]


def test_priority_mode_moves_to_other_usable_account(temp_home):
    h, _ = _fleet(temp_home, strategy="priority-consume-first", cooldown_seconds=0)
    h.switcher.set_account_priority("1", 100)
    h.switcher.set_account_priority("2", 50)
    out = h.tick_with_usage({"1": _usage(85), "2": _usage(10), "3": _usage(10)})
    assert out is TickOutcome.SWITCHED
    assert _triggers(h) == ["quiet-early"]
    assert h.active_number() == 2


def test_consume_first_mode_moves(temp_home):
    h, _ = _fleet(temp_home, strategy="consume-first", cooldown_seconds=0)
    out = h.tick_with_usage({"1": _usage(85), "2": _usage(10), "3": _usage(40)})
    assert out is TickOutcome.SWITCHED
    assert _triggers(h) == ["quiet-early"]
