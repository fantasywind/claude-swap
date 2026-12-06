# Automatic switching: the exact rules

Reference for `cswap auto`, and for the menu bar's auto-switch, which runs the same engine. Everyday use is in the [README](../README.md#automatic-switching).

## Strategies

Set with `--strategy`, or `cswap config set autoswitch.strategy`.

- `best` (default) stays put until the active account nears its limit, then moves to the account with the most quota left.
- `weekly-first` switches at the same lines as `best`, with the same landing rules and hysteresis margin, but among the accounts that qualify it lands on the one whose **weekly window resets soonest** (most quota left breaks ties), so weekly quota that would otherwise expire unused gets spent first. Its at-limit and failover escapes, and the all-over-the-lines case, rank by quota left exactly as `best` does.
- `consume-first` proactively keeps you on the account whose **weekly window resets soonest** — use-it-or-lose-it — switching to a sooner-resetting account (with room to spare) even below the threshold, so perishable weekly quota isn't wasted.
- `priority-consume-first` follows your own ranking first (see *Account priority tiers* below), then the soonest weekly reset within a tier.

## Cooldown and hysteresis

A cooldown (default 5 min) and a hysteresis margin stop it flip-flopping near the threshold: a proactive switch only lands on an account that's below the threshold *and* better than the current one by the margin — a candidate that clears the margin is always taken, but two accounts hovering at the line never ping-pong. When every account is already over its switch lines, it moves to the one with the most quota left before a limit (the lowest usage on its fullest window, whatever line that window carries) under `best`, `weekly-first` and `consume-first` alike, once that account has twice the current one's remaining quota or 3 points more than it, whichever is less. When every account is exhausted it keeps checking on a bounded slow cadence, waking sooner for an imminent reset. `priority-consume-first` does neither: it holds rather than land on an account over its lines (see [Account priority tiers](#account-priority-tiers)).

Under `consume-first` the margin (10 points by default, `autoswitch.hysteresisPct`) is instead the room a landing needs. A move made below the threshold only lands on an account with at least that many points left under every one of its lines, each window against its own line: the cooldown that move starts would otherwise hold it on an account that crosses its line minutes later. Setting the margin to 0 removes that bar. A move forced by the active account's line prefers targets with that room, under `weekly-first` too, and still takes the soonest reset when none has it. An at-limit or failover escape lands on an account below its lines before one over them under every strategy; under `consume-first` it keeps the soonest-reset order only among accounts with that room, and otherwise takes the one with the most quota left.

## Switch budget

Every switch makes each running Claude Code session rewrite its prompt cache (valid for an hour) on the new account, which costs tokens on every session at once. `autoswitch.maxSwitchesPerHour` (`--max-switches-per-hour`, 0–60, default 0 = no limit) caps how many switches the engine makes for itself in a rolling hour. Once that many have happened, the proactive, `consume-first`, priority and `active-stale` moves wait and report `switch-budget` with the time the next one is allowed; the same check runs again under the state lock, so two engines share one budget. Escapes from an account that cannot be used, `at-limit` and `failover`, are never held. The times are kept in `autoswitch_state.json` (`recentSwitchAt`, last hour only); a manual `cswap switch` is not counted. Under `--dry-run` nothing is recorded.

## Switching early while idle

Off by default. Set with `--quiet-band 5 --quiet-seconds 600`, or `cswap config set autoswitch.quietBandPct 5` and `autoswitch.quietSeconds 600`.

When the active account is within `quietBandPct` points under its switch line (the window nearest its line, `[line - band, line)`) and no Claude Code transcript on the machine has been written for `quietSeconds`, the switch happens now instead of at the line, so it lands at a break in the work rather than in the middle of a task. The switch reports trigger `quiet-early`.

- Idle is read from the newest modification time of `projects/**/*.jsonl` (subagent transcripts included) under the Claude config directory, `CLAUDE_CONFIG_DIR` honoured. Only names and times are read, and only while the account is inside the band. A missing or unreadable directory counts as busy.
- The target is chosen as for a proactive move: below every one of its lines, and under `best` and `weekly-first` better than the active account by the hysteresis margin. Under `consume-first` and `priority-consume-first` the active account is treated as at its line, so the best-ranked usable account wins even where the normal ordering would have kept the active one.
- It honours the cooldown and the switch budget. With no qualifying target it stays and reports `quiet-early-no-target`; that is not a block.
- Band 0 leaves every other behaviour unchanged.

The saving is limited, which is why it is opt-in. On one machine's 21 days of transcripts, the main conversation's prompt cache used the 1-hour TTL (`usage.cache_creation.ephemeral_1h_input_tokens`) with a median of 9 sessions warm at once, and each warm session rewrites its whole context on its next request after an account switch. Gaps of 10 minutes or more with no request anywhere came about 11 times a day. A simulation put the saving at roughly 0-16% of the switch cost.

## A separate line for the weekly windows

Set with `--weekly-threshold 97`, or `cswap config set autoswitch.weeklyThreshold 97`.

One threshold compared against the busiest window forces the same number on windows that want different ones — the 5-hour window recycles in hours (an overshoot costs one interrupted turn), while the weekly window is the budget (quota unspent before its reset is gone). With a weekly line, the 7-day window and any per-model window (`--model`) are judged against it and the threshold keeps governing the 5-hour window; every window is compared against its own line, so 7d 93% under a 97 line holds while 5h 95% under an 85 line switches, and the log names the window it measured (`7d 93% < 97%`). Points on different windows are not the same amount of work — the lines are comparable, the clocks are not.

## Per-account threshold

`cswap threshold <num|email> <pct>` gives one account its own switch-away line (40–99.9) in place of the global one: auto-switch leaves that account when *its* line is reached and prefers candidates still under *theirs*, with ranking and the hysteresis margin counting room under each account's own line rather than raw headroom. Like the global threshold it is a switch-away line, not a hard cap — with nothing under its line, or the active account at its limit, it still lands somewhere rather than stall (`priority-consume-first` is the exception: it holds, see below). With a weekly line set, the override applies to the 5-hour window only. Accounts without one keep the global threshold. `cswap threshold` alone lists the default and every override, `--unset` clears one, and the [TUI](../README.md#interactive-dashboard-tui) shows a `th 85%` badge.

## Account priority tiers

`cswap priority <num|email> <tier>` ranks an account for the `priority-consume-first` strategy: higher tiers are used first, accounts without one are tier 0 (valid tiers are 0–1000), and within a tier the account whose weekly window resets soonest goes first. It moves back to a higher tier as soon as that account is usable again (after the cooldown), and it never lands on an account at or over its switch lines — when nothing qualifies, even at the limit, it holds and keeps polling instead of relaxing them. Tiers alone change nothing; `best`, `weekly-first`, `consume-first`, and manual switching ignore them. It uses neither the hysteresis margin nor the exhausted slow cadence described above: equal tiers and reset times keep the active account, and a blocked state keeps polling at the normal interval. `cswap priority` lists every account's tier and `--unset` clears one.

## Holding an account out of rotation

To hold an account out of rotation yourself — a work account you don't want touched, one you're resting — run `cswap disable <num|email>`; `cswap enable <num|email>` puts it back. Disabled accounts are skipped by auto-switch, bare `cswap switch`, and the `best` / `next-available` strategies, but stay fully managed and remain a valid explicit `cswap switch <num|email>` target. They show a `(disabled)` marker in `cswap list`, in the [TUI](../README.md#interactive-dashboard-tui), and in the [menu bar](../README.md#menu-bar-macos) — both of which also let you toggle the state in place (TUI: menu → *Disable / enable account…*; menu bar: *Disable / enable account*).

## Acting on a limit the moment Claude Code hits it

Set with `--limit-hit-watch`, or `cswap config set autoswitch.limitHitWatch true`. Off by default.

Usage is read every few minutes, so the account can run out between two readings. When it does, Claude Code gets a 429 and records it in the session's transcript under `~/.claude/projects` (subagents' included). A subagent that gets one ends its turn and does not retry. With this on, each check looks at the transcripts written since the last one, and a new "You've hit your … limit" 429 makes the active account count as at its limit: it switches at once, without waiting for the next reading, ignoring the cooldown and landing as an at-limit escape does (`priority-consume-first` included, which still lands only below the lines). The event's trigger is `limit-hit`, with a `detail` saying a transcript 429 was the reason.

- It closes the gap of seconds to minutes after the limit and before the switch. A subagent that already got its 429 is not brought back, so keep the threshold low enough to switch before the limit.
- A 429 counts for the active account only if it was written more than 60 seconds after the last switch (on macOS a running Claude Code can keep the previous token for about 30 seconds) and no more than 10 minutes ago. Each 429 acts once (`limitHitSeenAt` in `autoswitch_state.json`); `--dry-run` writes none.
- A 429 is attributed by the session-owner record Claude Code writes into the same transcript. `cswap run` profiles share `~/.claude/projects` (`run.shareHistory`), so a session pinned to another account writes its 429s there too; a 429 whose owner is a different account (by account uuid, else organization uuid) is ignored. One with no owner record is attributed by time alone.
- Only the tail of recently written transcript files is read. Nothing in them is logged.
- The record format was read from Claude Code 2.1.322 to 2.1.334; see `claude_limit_watch.py`.

## Per-model limits

By default only the account-wide 5h/7d windows drive switching. If you work on one model and hit its **weekly per-model limit** first (e.g. Fable), add `--model Fable` (or `cswap config set autoswitch.model Fable`) to fold that model's window into the decision, so it switches off an account whose model quota is spent even while its 5h/7d windows still have room.

**Model names** are Anthropic's own per-model `display_name`s, matched case-insensitively. The exact strings for your accounts are the per-model rows in `cswap list` (e.g. a line reading `Fable: 100%`).

A setup-token account (`cswap add-token`) has a Fable row only with `usage.fableProbe` on, next to `usage.headerProbe`. Without it, `--model Fable` leaves that account's reading shown but not used for switching.

## Accounts with no 5-hour window

When the usage API reports no `five_hour` window for an account (verified Ultra accounts have no 5-hour limit), cswap judges it on its 7-day window and any `--model` window alone and shows no 5h row. A setup-token read through the rate-limit headers (`usage.headerProbe`) is judged the same way when its response carries no 5-hour headers at all; a 5-hour header without a usable utilization fails the reading instead.

## Usage polling

Usage polling is adaptive — a couple of accounts per check, busy alternates watched more closely, and exhausted ones checked about every ten minutes (or slower after 429s) — so API traffic stays flat no matter how many accounts you manage.

## When something fails

It fails safe: if a usage check errors it keeps trusting the last-known numbers, for a bounded time, while retries back off, and an expired token on an idle machine makes it hold rather than fail over (Claude Code refreshes the token on your next message).

The active account is the exception while its usage checks are being rate-limited (a 429). It is the one being used, so its last-known numbers only show how far it had got: enough to act on once they reach a switch line, not enough to stay on. Once they are more than five minutes old the check reports `active-usage-stale`, and after `autoswitch.unhealthyTicks` such checks (about eight minutes after the last good reading by default) it moves, once the cooldown allows, to an account it has just read with at least the hysteresis margin of room under every one of its lines. While no account qualifies it stays and reports `no-verified-target`. An ordinary switch straight back to the account it just left waits until that account's usage has been read again. One refused check is enough to start this, so an account that was fine can be left early.

An account whose refresh token has died is quarantined and reported until you either sign it in again with `cswap login N`, or replace its stored credentials from a known-good export — a plain `cswap import backup.cswap` replaces dead-token slots on its own (`--force` is still required to replace other existing accounts; note a stale export can carry an already-superseded token). When the new login is the active one, a later usage check saves it without `cswap add`, once the profile endpoint confirms it belongs to that account; until then the account stays reported and the check is retried with the usual backoff. API-key accounts are never rotated onto unless you pass `--include-api-key-accounts`.

## Running alongside Claude Code

Runs safely alongside Claude Code: switches take the same credential locks Claude Code uses, so a swap never collides with a token refresh.

Recent Claude Code versions tie an open session to the account that started it. When the login changes under a session, Claude Code can stop it with "This session belongs to another account" until you answer, and background agents running in it can be ended rather than left waiting. So by default an open session does not carry on unattended across an automatic switch. Sessions started after the switch are not affected.

To let open sessions carry on, run `cswap config set claude.disableAccountDialog true`. It sets `CLAUDE_CODE_DISABLE_ACCOUNT_DIALOG=1` in the `env` block of Claude Code's own `~/.claude/settings.json`, which you can also do by hand or in your shell; a project's `.claude/settings.json` cannot set it. It applies to Claude Code sessions started afterwards. Scripted `claude -p` runs that resume an earlier conversation can be stopped the same way, and the same setting lets them continue.

Claude Code asks because continuing shares the conversation's history with the account you switched to, so leave the check on if your accounts should not see each other's work. `cswap auto` reminds you of the setting when it starts; `cswap config set claude.disableAccountDialog false` keeps the check and hides that reminder. Answering the dialog with "don't ask again" does the same as the setting for one pair of accounts, in one direction.

This behaviour is recent and still changing; Claude Code's [changelog](https://github.com/anthropics/claude-code/blob/main/CHANGELOG.md) has the details for your version.

## Cron and systemd timers

For cron/systemd timers, `--once` reports the outcome in its exit code (`0` switched, `1` error, `2` nothing to do, `3` blocked — no viable target), and `--json` emits one JSON event per line:

```bash
*/5 * * * * cswap auto --once --json >> ~/.cswap-auto.log 2>&1
```

## Defaults

Defaults like the threshold and cooldown are configurable with `cswap config set autoswitch.threshold 80` — flags override them (see [Configuration](../README.md#configuration)).
