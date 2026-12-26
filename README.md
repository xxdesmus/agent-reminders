# agent-reminders

**Reminders for coding agents.** Lets an agent on a headless box say "check back on X in
3 hours" and actually get re-prompted, in the same session, 3 hours later. Survives
session exit, herdr/tmux restart, and reboot.

```bash
remind 3h "check whether the deploy finished; if green, close the PR"
```

- **An agent using `remind`:** read [`skill/SKILL.md`](skill/SKILL.md) — when to use it,
  the exact commands, and what the prompt back looks like. `./install.sh` links it into
  every harness's skills dir so agents pick it up automatically.
- **An agent editing this repo:** read [`AGENTS.md`](AGENTS.md) — 30-second overview,
  file map, delivery flow, invariants, and how to run the tests.

## Why

Agents here run as Claude Code, omp or Antigravity (`agy`) sessions inside
[herdr](https://herdr.dev) panes or plain `tmux` panes (both backends are
detected automatically: `HERDR_PANE_ID`, else `TMUX_PANE`).
Claude Code's own scheduling doesn't cover this:

| Tool | Why it fails here |
|---|---|
| `CronCreate` | In-memory, session-only; gone when the session exits. |
| `ScheduleWakeup` | Only works inside `/loop`. |
| `/schedule` (routines) | Runs in Anthropic's cloud; can't reach this machine. |

A Cloudflare Worker was considered and dropped: the box has no inbound path, so
it would need a local poller anyway. A local cron + files on disk is enough.

## Usage

Run from inside an agent's herdr or tmux pane (the agent normally does this itself via the
`remind` skill):

```bash
remind 3h "check X"      # durations: 30m, 3h, 1d, 1h30m
remind every mon 09:00 "weekly check"            # repeats; days: mon..sun, mon,thu, day, weekday, weekend
remind every weekday 08:30 --tz Europe/London "…"   # zone override, right before the text
remind ls                # all tracked reminders + state (alias: list)
remind cancel <id>       # ends a whole series too; clears a failed/corrupt entry
remind fire-due          # what cron runs every minute
```

`remind ls`:

```
ID        DUE (UTC)         WHEN        STATE     AGENT                   TEXT
56c7b845  2026-11-16 17:00  in 21h58m   pending   claude@agent-reminders ↻ mon 09:00 weekly check
b10fda8b  2026-11-16 17:29  in 23h58m   pending   claude@my-app           re-check the soak test …
```

Repeats show `↻ <rule>` before the text. States: `pending` (waiting), `firing` (being delivered now), `reopened` (session
resumed in a new pane, waiting for it to go idle), `retrying` (delivery failing,
user emailed), `failed` (gave up after 24h, or its file was unreadable), `corrupt`
(a file that no longer parses — it is quarantined to `failed/` on the next tick and
emailed, so it can never sit in the spool looking like it will still fire).
`remind cancel <id>` deletes the entry in every state, `failed/` included. A reminder
cancelled while a tick is mid-delivery may still get that one prompt (the tick already
had it), but it is not written back: it never reappears.

### Recurring reminders

- **Zone:** `REMIND_TZ` from the environment, else `~/.config/remind/env`
  (`REMIND_TZ=Europe/London`, say), else UTC with a warning. Each
  series stores its zone when created and follows daylight saving (a nonexistent
  02:30 fires at 03:30; an ambiguous 01:30 fires once). `--tz ZONE` must sit
  directly before the reminder text; a `--tz` anywhere else is an error rather
  than a silently ignored option or a word eaten out of your text.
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

1. `remind <dur> <text>` reads `HERDR_PANE_ID` (or `TMUX_PANE`), asks the terminal
   backend for that pane's agent (`claude`/`omp`/`agy`), its **session id**, cwd and
   title, and writes `~/.local/state/remind/<id>.json`. In tmux the agent is found from
   the pane's process tree (claude: `~/.claude/sessions/<pid>.json`; omp: the session
   file it holds open; agy: its log's conversation id), with idle/busy read from the
   same source.
2. Cron runs `remind fire-due` every minute. The whole tick takes an exclusive `flock`
   on `~/.local/state/remind/.lock`: a tick can outlive its minute (a herdr call is
   allowed 180s), and two overlapping ticks could otherwise both reopen the same dead
   session or race a claim against a release. The later tick then skips — it says so on
   stderr and the running tick handles what is due. For each overdue reminder:
   - **Claim** it by linking to `<id>.firing` and dropping `<id>.json` (atomic, and it
     never clobbers a claim another tick holds; a `.firing` older than 10 min is assumed
     orphaned and re-picked). A delivered
     one-shot is renamed to `<id>.done` *before* it is unlinked, so a tick that dies
     in that instant can't resend it; stray `.done` files are cleaned up next tick.
   - **Unreadable file** (bad JSON, missing fields): moved to `failed/` with an email.
     One bad file can never abort a tick or hide from `remind ls`.
   - **Live pane** with that session (looked up by session, since pane ids change):
     prompt it if `idle`/`done`; any other status (including unknown) retries next minute.
     In tmux a reopened pane that exists but has no detectable agent yet also waits —
     it never opens a second window for the same reminder.
   - **Pane gone:** open a new herdr workspace (or, for a tmux reminder, a new tmux
     window) in the same cwd, run
     `claude --resume <id>` / `omp --resume <path>` / `agy --resume <id>`, email the user, and prompt
     that pane on a later tick once it's idle. Two reminders for the same dead
     session share one reopened pane (never two agents on one session) — but only
     when they want the same kind of pane: a one-shot resumes that session, a series
     starts a fresh agent, and those are not interchangeable.
   - **Error** (herdr/tmux down, etc.): retry every minute; email once on first failure.
   - **24h overdue:** email a give-up notice, move to `failed/`.

Every write is atomic (`tmp` + `rename`) and fsynced (file and directory), so a reminder
the CLI confirmed survives a power cut, not just a clean reboot.

Emails go through a command named `emailme` (`emailme -s <subject>`, body on stdin; skipped
if it is not installed) and are best-effort; they never block delivery.

State is private: the spool dir is `0700` and reminder files `0600` (reminder text can
carry URLs, tokens, or anything else you pasted into a prompt).

## Install

Requires: Python 3 (stdlib only), cron, and optionally `emailme`, plus **either** herdr
**or** tmux (remind uses whichever pane you run it in; `install.sh` only needs one of
them on PATH). The tmux backend reads `/proc`, so it is Linux-only; herdr mode works on
macOS.

`install.sh` copies `remind` to `~/.local/bin` and links the skill dirs; it refuses to
replace a file or directory it does not own unless you pass `--force`. `uninstall.sh`
removes the CLI copy, the skill links, and the managed crontab block, leaving the state
dir (pending reminders, `failed/`) intact. Run it before uninstalling the herdr plugin.

```bash
./install.sh
```

Idempotent. It copies `remind` into `~/.local/bin`, symlinks `skill/` into each
harness's own user skills dir, and adds the every-minute cron entry (inside a managed
marker block) with `PATH`,
`HERDR_SOCKET_PATH` and `REMIND_DIR` set (cron has no shell env, so a custom
`REMIND_DIR` must be pinned here or cron would read the default spool and never fire
anything). Re-running repairs a stale entry (if `HOME`/`PATH`/`HERDR_SOCKET_PATH`/
`REMIND_DIR` moved) without touching your other cron lines.

Skill dirs, and why each is separate (a home-level `~/.claude/skills` is **not** enough —
omp's claude/codex/opencode providers read those dirs from a project root only, never
from home, so a skill linked only there is invisible to omp, Codex, opencode, Pi and agy):

| Dir | Harnesses that read it |
|---|---|
| `~/.agents/skills` | omp (`agents` provider), Pi, Gemini CLI, Copilot, Grok |
| `~/.claude/skills` | Claude Code |
| `~/.codex/skills` | Codex CLI (`$CODEX_HOME/skills`, plus `~/.agents/skills`) |
| `~/.config/opencode/skills` | opencode |
| `~/.gemini/config/skills` | Antigravity (`agy`); `~/.gemini/antigravity-cli/skills` is not scanned |

A dir whose harness is not installed is skipped. `omp skill list` must show `remind`
after installing.

## Files

| Path | What |
|---|---|
| `remind` | The whole tool (single Python script). |
| `herdr-plugin.toml` | Herdr marketplace manifest (`herdr plugin install xxdesmus/agent-reminders`). |
| `test_remind.py` | Self-checks, herdr/emailme stubbed: `python3 test_remind.py`. |
| `skill/SKILL.md` | Tells agents when/how to use `remind`. |
| `install.sh` | Installer. |
| `uninstall.sh` | Removes the CLI copy, skill links and managed cron block. |
| `~/.local/state/remind/` | Runtime: reminders, `failed/`, `remind.log`, `.lock` (tick lock). |

## Troubleshooting

- **Nothing fires:** `tail ~/.local/state/remind/remind.log`; check `crontab -l | grep remind`.
- **Stuck in `reopened`:** the resumed agent is waiting on a prompt (e.g. Claude's
  "trust this folder?" for an untrusted cwd). Answer it in that pane; the reminder
  lands on the next tick.
- **Stuck in `pending` past due:** the agent is busy (`working`/`blocked`). It's
  delivered once the agent goes idle.
- **Cancel a stuck one:** `remind cancel <id>` (also clears its `failed/` copy).
- **`corrupt` in `remind ls`:** the file doesn't parse, so it can't be delivered. It was
  moved to `~/.local/state/remind/failed/` and you were emailed; inspect or
  `remind cancel <id>` it. Re-create the reminder if you still need it.

## Limits (deliberate)

No clock-time one-shots, no cron syntax or intervals or monthly rules, no skip-once,
one host only. Add when needed.

Delivery is **at-least-once**: if herdr accepts a prompt but the call then fails, or the
tick dies before the reminder file is retired, the reminder is sent again. A duplicate
prompt is the deliberate price of never losing one silently.

`failed/` grows until you clear it (`remind cancel <id>` removes one failed entry).
`remind.log` rotates on its own: past 1 MiB the tick renames it to `remind.log.1`
(one old file kept). A reminder is only ever in a `.json`, `.firing`, `.done` or
`failed/` file, and `.lock` is the tick lock — nothing else lives in the spool.

A reminder's 24h give-up is checked *before* any delivery attempt: a reminder that
became overdue more than 24h ago (box down) is moved to `failed/` and emailed without
ever prompting, even if the agent is now available. Agents: `claude`, `omp`, `agy`.
