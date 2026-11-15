# universalRemind

`remind 3h "check X"` from any herdr agent pane (Claude Code, omp) re-prompts that
same agent session later. Built because Claude Code's own scheduling
(`CronCreate`, `ScheduleWakeup`, `/schedule`) dies with the session or runs off-box.

```bash
remind 3h "check whether the deploy finished"
remind ls          # all tracked reminders + state (alias: list)
remind cancel <id>
```

- Reminders: JSON files in `~/.local/state/remind/`; log in `remind.log` there.
- Cron (root, every minute): `remind fire-due`.
- Live pane found by session id → prompt when idle. Pane gone → new herdr workspace,
  `claude|omp --resume`, prompt, email. Undeliverable → email once, retry, give up
  after 24h into `failed/`.
- Agent instructions: `~/.claude/skills/remind/SKILL.md`.
- Checks: `python3 test_remind.py`.
