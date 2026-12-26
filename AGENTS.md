# AGENTS.md

- Whole tool is `remind` (Python 3, **stdlib only** — don't add deps).
- Run checks after any change: `python3 test_remind.py` (all must print `ok`).
  Tests stub `herdr`/`emailme` by reassigning `R.herdr` / `R.emailme`, and tmux via
  `R.tmux` + `R._tmux_agent` (see `fake_tmux`).
- Two backends: herdr (`HERDR_PANE_ID`, JSON CLI) and tmux (`TMUX_PANE`, `/proc` walk +
  `tmux` commands). Reminders record `backend: "tmux"` when set; missing = herdr. Never
  mix pane ids across backends (`sibling_pane` compares `backend`).
- tmux delivery pastes with `tmux load-buffer -` (stdin, never argv) then
  `paste-buffer -p -d` + `send-keys Enter`; only an affirmative `idle`/`done`
  status prompts (unknown waits). Embedded bracketed-paste delimiters are stripped.
- Every value tmux format-expands (`-c` cwd, `-n` window name) goes through
  `_tmux_escape` (`#` -> `##`): a `#(cmd)` in a path is a shell-exec injection.
- tmux discovery is Linux-only (`/proc`); macOS raises a clean `HerdrError`.
- omp session id = the main transcript `<ts>_<uuid>.jsonl` (never a subagent side-car);
  agy session id = the presence-lock uuid (log tail is a fallback only).
- `install.sh` copies `remind` into `~/.local/bin` (not a symlink into a managed plugin
  checkout), keeps unrelated crontab lines byte-for-byte (marker block), and refuses
  to clobber files it does not own without `--force`. `uninstall.sh` reverses it.
- Never shell out through a shell: every subprocess takes an argv list.
- All subprocess calls take argv lists, never a shell. Exception: `herdr pane run`
  types into the pane's shell, so its command is built with `shlex.join`.
- Never drop a reminder silently: every path ends delivered, retried, or moved to
  `failed/` with an email.
- Spool state is private (dir `0700`, files `0600`) and written atomically
  (`_write` → `os.replace`). Read every reminder through `_load()`, which returns
  `(reminder, error)` instead of raising: one bad file must never abort a cron tick
  or hide from `remind ls` (it gets quarantined to `failed/` + emailed).
- `remind cancel <id>` accepts only a bare stem (never a path) and clears the entry in
  every state, `failed/` included. `_load()` requires `id == file stem`, a numeric
  `created`, and integer `repeat.days`, so a bad file is quarantined rather than
  wedging a tick.
- `fire_due` runs the whole tick under an exclusive `flock` on `<spool>/.lock`: ticks
  overlap whenever a herdr call outlives the minute. Keep delivery state changes inside
  `_deliver_due`/`_attempt`, and release the same `rem` dict the attempt mutated (state
  set before a raise must reach disk). `claim()` links rather than renames so it can
  never clobber another tick's claim.
- Reminders are keyed on agent **session id**, not pane id (pane ids change).
- Live install is a copy (`install.sh` copies `remind` into `~/.local/bin`, so a managed
  plugin checkout can be removed without breaking the CLI). After editing `remind`, run
  `./install.sh` to refresh the installed copy. Don't leave the script broken.
- Design rationale: `README.md`.
- Dependabot alerts + security fixes are on for the GitHub repo. No `.github/dependabot.yml`: there are no package ecosystems (stdlib only, no Actions). Add one if that changes.
