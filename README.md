# universalRemind

Lets a coding agent on a headless box say "check back on X in 3 hours" and actually
get re-prompted, in the same session, 3 hours later.

```bash
remind 3h "check whether the deploy finished; if green, close the PR"
```

## Why

Agents here run as Claude Code or omp sessions inside [herdr](https://herdr.dev) panes.
Claude Code's own scheduling doesn't cover this:

| Tool | Why it fails here |
|---|---|
| `CronCreate` | In-memory, session-only; gone when the session exits. |
| `ScheduleWakeup` | Only works inside `/loop`. |
| `/schedule` (routines) | Runs in Anthropic's cloud; can't reach this machine. |

A Cloudflare Worker was considered and dropped: the box has no inbound path, so
it would need a local poller anyway. A local cron + files on disk is enough.

## Usage

Run from inside an agent's herdr pane (the agent normally does this itself via the
`remind` skill):

```bash
remind 3h "check X"      # durations: 30m, 3h, 1d, 1h30m
remind every mon 09:00 "weekly check"            # repeats; days: mon..sun, mon,thu, day, weekday, weekend
remind every weekday 08:30 --tz Europe/London "…"   # zone override
remind ls                # all tracked reminders + state (alias: list)
remind cancel <id>       # ends a whole series too
remind fire-due          # what cron runs every minute
```

`remind ls`:

```
ID        DUE (UTC)         WHEN        STATE     AGENT                   TEXT
56c7b845  2026-11-16 17:00  in 21h58m   pending   claude@universalRemind  ↻ mon 09:00 weekly check
b10fda8b  2026-11-16 17:29  in 23h58m   pending   claude@my-app           re-check the soak test …
```

Repeats show `↻ <rule>` before the text. States: `pending` (waiting), `firing` (being delivered now), `reopened` (session
resumed in a new pane, waiting for it to go idle), `retrying` (delivery failing,
user emailed), `failed` (gave up after 24h).

### Recurring reminders

- **Zone:** `REMIND_TZ` from the environment, else `~/.config/remind/env`
  (`REMIND_TZ=Europe/London`, say), else UTC with a warning. Each
  series stores its zone when created and follows daylight saving (a nonexistent
  02:30 fires at 03:30; an ambiguous 01:30 fires once).
- **Delivery:** to the original agent if its pane is open (waiting while busy),
  otherwise a **fresh** agent in the same folder, which the series then follows.
- **Missed occurrences** (box down, agent busy) fire once, late, then the next one
  after now is scheduled. A series gives up an occurrence after 24h of failed
  attempts (email) and moves on; only `cancel` ends it.

The agent receives:

```
⏰ Reminder (set 2026-11-15 17:29 UTC): check X
⏰ Reminder (every mon 09:00 America/Los_Angeles, due 2026-11-16 09:00): weekly check
```

## How it works

1. `remind <dur> <text>` reads `HERDR_PANE_ID`, asks herdr for that pane's agent
   (`claude`/`omp`), its **session id**, cwd and title, and writes
   `~/.local/state/remind/<id>.json`.
2. Cron runs `remind fire-due` every minute. For each overdue reminder:
   - **Claim** it by renaming to `<id>.firing` (overlapping ticks can't double-send;
     a `.firing` older than 10 min is assumed orphaned and re-picked).
   - **Live pane** with that session (looked up by session, since pane ids change):
     prompt it if `idle`/`done`; if `working`/`blocked`, retry next minute.
   - **Pane gone:** open a new herdr workspace in the same cwd, run
     `claude --resume <id>` / `omp --resume <path>`, email the user, and prompt
     that pane on a later tick once it's idle.
   - **Error** (herdr down, etc.): retry every minute; email once on first failure.
   - **24h overdue:** email a give-up notice, move to `failed/`.

Emails go through a command named `emailme` (`emailme -s <subject>`, body on stdin; skipped\nif it is not installed) and are best-effort; they never block delivery.

## Install

Requires: Python 3 (stdlib only), herdr, cron, and optionally `emailme`.

```bash
./install.sh
```

Idempotent. It symlinks `remind` into `~/.local/bin`, symlinks `skill/` to
`~/.claude/skills/remind` (Claude Code, OpenCode and omp all load that dir), and
adds the every-minute cron entry with `PATH` and `HERDR_SOCKET_PATH` set.

## Files

| Path | What |
|---|---|
| `remind` | The whole tool (single Python script). |
| `test_remind.py` | Self-checks, herdr/emailme stubbed: `python3 test_remind.py`. |
| `skill/SKILL.md` | Tells agents when/how to use `remind`. |
| `install.sh` | Installer. |
***REMOVED******REMOVED***| `~/.local/state/remind/` | Runtime: reminders, `failed/`, `remind.log`. |

## Troubleshooting

- **Nothing fires:** `tail ~/.local/state/remind/remind.log`; check `crontab -l | grep remind`.
- **Stuck in `reopened`:** the resumed agent is waiting on a prompt (e.g. Claude's
  "trust this folder?" for an untrusted cwd). Answer it in that pane; the reminder
  lands on the next tick.
- **Stuck in `pending` past due:** the agent is busy (`working`/`blocked`). It's
  delivered once the agent goes idle.
- **Cancel a stuck one:** `remind cancel <id>`.

## Limits (deliberate)

No clock-time one-shots, no cron syntax or intervals or monthly rules, no skip-once,
one host only. Add when needed.
***REMOVED***