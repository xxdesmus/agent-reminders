---
name: remind
description: Use when you need to check back on something later — "check back on X in 3 hours", "remind me tomorrow", "look at the deploy in 30 minutes", "follow up on this PR later", or any time you'd wait on a slow external thing (CI, deploy, DNS, a reply). Schedules a prompt back into THIS agent session via the `remind` CLI; survives session exit, herdr restart, and reboot. Works the same under Claude Code, OpenCode, and Oh My Pi (omp).
---

# Reminders back to this session

This machine is headless. `CronCreate`, `ScheduleWakeup`, and `/schedule` do **not**
work for this: the first two die with the session, `/schedule` runs in the cloud
and can't reach this machine. Use `remind` instead.

```bash
remind 3h "check whether the deploy finished; if green, close the PR"
remind 90m "re-run the flaky test suite"
remind 1d "see if upstream merged the fix"
remind ls          # all tracked reminders + state (alias: list)
remind cancel <id>
```

- Durations: `30m`, `3h`, `1d`, `1h30m`. No clock times, no repeats.
- Run it from your own pane; it detects the herdr pane + session itself.
- When it fires you get a prompt: `⏰ Reminder (set <time>): <text>`.
  Write the text so future-you can act cold: what to check, how, what to do next.
- If your pane is gone by then, it reopens your session in a new herdr
  workspace (resume) and emails the user.
- If you're busy, it waits until you're idle. After 24h undeliverable it emails
  the user and gives up.
- Tell the user the reminder id and due time when you set one.

Log: `~/.local/state/remind/remind.log`.
