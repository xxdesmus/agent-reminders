# AGENTS.md

Orientation for coding agents working on **agent-reminders** (CLI name `remind`).

## What this is (30 seconds)

A single stdlib-only Python script, `remind`, that lets a coding agent running inside a
herdr pane or tmux pane schedule a prompt back to **its own session** ("check back in 3
hours"), surviving session exit, terminal restart, and reboot. A cron tick
(`remind fire-due`, every minute) finds the agent's live pane by **session id** and
prompts it; if the pane is gone it reopens the session in a new herdr workspace or tmux
window. Recurring reminders (`remind every mon 09:00 "..."`) start a fresh agent when
the original pane is gone and then follow it.

It is not a general cron wrapper: one-shots are relative durations only, and delivery is
always into an agent session (claude / omp / agy), never a shell.

## Quick start

```bash
python3 test_remind.py          # 69 checks, stdlib only, no herdr/tmux needed
ruff check remind               # lint (optional; no config file, defaults are fine)
./install.sh                    # copy remind to ~/.local/bin, link skill dirs, install cron
remind 1m "smoke test"          # from inside a herdr or tmux pane with an agent
remind ls                       # pending / firing / reopened / retrying / failed / corrupt
./uninstall.sh                  # removes CLI copy, skill links, managed cron block
```

Run `remind` from inside the pane whose agent should receive the reminder: it reads
`HERDR_PANE_ID`, else `TMUX_PANE`, and detects the agent + session id itself.

## Files

| File | What |
|---|---|
| `remind` | The whole tool (~1000 lines). Everything else is packaging/docs. |
| `test_remind.py` | Self-checks: `python3 test_remind.py` prints `ok`/`FAIL` per test. |
| `skill/SKILL.md` | Agent-facing skill telling an agent when/how to call `remind`. |
| `install.sh` / `uninstall.sh` | Installer and its inverse (idempotent; marker-block cron). |
| `herdr-plugin.toml` | Herdr marketplace manifest (actions: list, install, uninstall). |
| `README.md` | User docs: why, usage, how it works, limits. |

## How a reminder flows

1. `remind <dur> <text>` → `capture()` (herdr) or `_tmux_capture()` (tmux) reads the
   pane's agent, session id, cwd, title → `add()` writes `<id>.json` into the spool
   (`$REMIND_DIR`, default `~/.local/state/remind`, dir 0700 / files 0600).
2. Cron runs `remind fire-due` every minute → `fire_due()` takes an exclusive `flock`
   on `<spool>/.lock`, then `_deliver_due()`:
   - unreadable files → `quarantine()` (move to `failed/` + email);
   - `due_files()` lists due `.json` + stale `.firing` (older than 10 min);
   - `claim()` links `<id>.json` → `<id>.firing` (atomic, never clobbers another claim);
   - `_attempt()` → `deliver()` (herdr) or `_tmux_deliver()` (tmux):
     - live pane with that session: prompt only if status is `idle`/`done`, else retry;
     - pane gone: `reopen()` / `_tmux_reopen()` in the same cwd, store `reopened_pane`,
       email, and prompt on a later tick once idle;
     - series: `reschedule()` to the next occurrence; one-shot: `<id>.done` then unlink.
   - 24 h overdue → `failed/` + give-up email.
3. States in `remind ls`: `pending`, `firing`, `reopened`, `retrying`, `failed`,
   `corrupt`.

## Invariants — do not break these

- **Stdlib only.** No new dependencies. One script (`remind`); don't split modules.
- **Never shell out through a shell.** Every subprocess takes an argv list. Exception:
  `herdr pane run` types into the pane's shell, so its command is built with
  `shlex.join`.
- **tmux format escaping.** Every value tmux format-expands (`-c` cwd, `-n` window
  name) goes through `_tmux_escape` (`#` → `##`): `#(cmd)` in a path is shell exec.
- **tmux paste is stdin-only.** `tmux load-buffer -` then `paste-buffer -p -d` +
  `send-keys Enter`. Embedded `ESC[200~`/`ESC[201~` are stripped before buffering.
- **Only an affirmative `idle`/`done` status gets a prompt.** Unknown/`None` waits
  (both backends). A reopened pane that exists but has no agent yet waits — never
  reopen it again.
- **Never drop a reminder silently.** Every path ends delivered, retried, or in
  `failed/` with an email. Read every reminder through `_load()`, which returns
  `(reminder, error)` and never raises; one bad file must not abort a tick or hide
  from `remind ls`. `_load()` requires `id == file stem`, finite numeric `created`/
  `due`, known `agent` (`claude`/`omp`/`agy`), `backend` in `{None,"herdr","tmux"}`,
  integer `repeat.days`, valid `tz`/`HH:MM`.
- **Spool state is private and atomic.** Dir 0700, files 0600, `_write()` is tmp +
  fsync + `os.replace` with `O_EXCL|O_NOFOLLOW` on the tmp path.
- **Cancel wins.** `release()` must not resurrect a reminder whose `.firing` vanished
  (post-write check). `cancel <id>` accepts only a bare stem (`[A-Za-z0-9][\w-]{0,63}`)
  and clears every state, `failed/` included.
- **`fire_due` holds the flock for the whole tick.** Keep state mutations inside
  `_deliver_due`/`_attempt`, and release the same `rem` dict the attempt mutated.
  `claim()` links rather than renames.
- **Reminders are keyed on agent session id, not pane id** (pane ids change).
- **Backends never mix.** A tmux reminder records `backend: "tmux"`; missing = herdr.
  `sibling_pane()` compares `backend`, `repeat` semantics, and pane liveness.
- **Session id sources.** claude: `~/.claude/sessions/<pid>.json` (validated against
  `/proc/<pid>/stat` `procStart`); omp: the main transcript `<ts>_<uuid>.jsonl` the
  process holds open (never a subagent side-car); agy: the
  `presence/<uuid>.lock` fd (log tail is fallback only).
- **Linux only for tmux** (`/proc` walk); without `/proc` raise a clean `HerdrError`.
- **Installer.** Copies `remind` to `~/.local/bin` (not a symlink into a managed plugin
  checkout), refuses to clobber files/dirs it doesn't own without `--force`, quotes
  env values for cron (`%` escaped), manages cron in a marker block
  (`# >>> agent-reminders`), migrates the old `universalRemind` line/markers.
- **Live install is a copy.** After editing `remind`, run `./install.sh` to refresh
  `~/.local/bin/remind` (or test with `python3 test_remind.py` and `./remind`). Don't
  leave the script broken — cron runs the installed copy every minute.

## Testing

- `python3 test_remind.py` — all tests must print `ok` (no framework, no deps).
- Stubs: reassign `R.herdr` / `R.emailme` (see `Fake`, `install()`), tmux via
  `R.tmux` + `R._tmux_agent` (see `fake_tmux`). Tests run against a temp `REMIND_DIR`.
- Add a regression test for every bug fix; keep tests deterministic and isolated.
- `ruff check remind` for lint. `bash -n install.sh uninstall.sh` after installer edits.

## Where to change what

- New CLI verb or option → `main()` + `parse_*` helpers + tests.
- Delivery/retry/reopen logic → `deliver`, `_tmux_deliver`, `_attempt`, `reschedule`.
- Agent detection → `_agent_of`, `_omp_status`, `_agy_status`, `_tmux_agent`.
- Spool validation/state → `_load`, `_write`, `claim`, `release`, `quarantine`, `rows`.
- Docs for users → `README.md`; for agents using the CLI → `skill/SKILL.md`; for
  agents editing the repo → this file.

## Design notes

- Design rationale: `README.md` ("How it works", "Limits").
- Dependabot alerts + security fixes are on for the GitHub repo. No
  `.github/dependabot.yml`: there are no package ecosystems (stdlib only, no Actions).
  Add one if that changes.
