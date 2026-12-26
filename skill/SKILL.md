---
name: remind
description: Use when you need to check back on something later — "check back on X in 3 hours", "remind me tomorrow", "look at the deploy in 30 minutes", "follow up on this PR later", "every Monday morning check Y" (recurring), or any time you'd wait on a slow external thing (CI, deploy, DNS, a reply). Schedules a prompt back into THIS agent session via the `remind` CLI; survives session exit, herdr restart, and reboot. Installed for every harness on the host (Claude Code, Oh My Pi, Antigravity, Codex, opencode, Pi, Gemini CLI).
---

# Reminders back to this session

This machine is headless. `CronCreate`, `ScheduleWakeup`, and `/schedule` do **not**
work for this: the first two die with the session, `/schedule` runs in the cloud
and can't reach this machine. Use `remind` instead.

```bash
remind 3h "check whether the deploy finished; if green, close the PR"
remind 90m "re-run the flaky test suite"
remind 1d "see if upstream merged the fix"
remind every mon 09:00 "weekly: review open Dependabot PRs in this repo"
remind every weekday 08:30 --tz Europe/London "..."   # days: mon..sun, mon,thu, day, weekday, weekend
remind ls          # all tracked reminders + state (alias: list)
remind cancel <id>
```

- One-shot durations: `30m`, `3h`, `1d`, `1h30m`. There is no absolute-date form: express a
  named time ("tomorrow 09:00") as a duration from now, or use a systemd timer + a mail command.
- Repeats: `every <days> <HH:MM>` (24-hour), read in the user's zone (`REMIND_TZ`,
  e.g. `Europe/London`; `--tz` overrides). No cron syntax, no
  intervals, no monthly rules.
- A repeat goes to you if your pane is still open, otherwise to a **fresh** agent
  in the same folder (not a resume), which then owns the series. Missed occurrences
  fire once, late. `remind cancel <id>` ends a whole series.
- Run it from your own pane; it detects the herdr or tmux pane + session itself.
- When it fires you get a prompt: `⏰ Reminder (set <time>): <text>`.
  Write the text so future-you can act cold: what to check, how, what to do next.
- If your pane is gone by then, a one-shot reopens your session in a new herdr
  workspace or tmux window (resume) and emails the user; a series starts a fresh
  agent in the same folder instead (and then follows it).
- If you're busy, it waits until you're idle. After 24h undeliverable it emails
  the user and gives up.
- If a reminder file can't be read, it is parked in `failed/` and the user is emailed;
  `remind ls` shows it as `failed`/`corrupt` and `remind cancel <id>` clears it.
- Fallback and failure emails contain the reminder text (plus agent kind, session id
  and cwd). Keep secrets out of reminder text you would not email.
- Tell the user the reminder id and due time when you set one.

Log: `~/.local/state/remind/remind.log`.

Maintaining `remind` itself (not just using it)? See the repo's `AGENTS.md`.
