# AGENTS.md

- Whole tool is `remind` (Python 3, **stdlib only** — don't add deps).
- Run checks after any change: `python3 test_remind.py` (all must print `ok`).
  Tests stub `herdr`/`emailme` by reassigning `R.herdr` / `R.emailme`.
- All subprocess calls take argv lists, never a shell. Exception: `herdr pane run`
  types into the pane's shell, so its command is built with `shlex.join`.
- Never drop a reminder silently: every path ends delivered, retried, or moved to
  `failed/` with an email.
- Reminders are keyed on agent **session id**, not pane id (pane ids change).
- Live install is symlinks (`install.sh`), so edits here take effect immediately,
  including on the next cron tick. Don't leave the script broken.
- Design rationale: `README.md`.
- Dependabot alerts + security fixes are on for the GitHub repo. No `.github/dependabot.yml`: there are no package ecosystems (stdlib only, no Actions). Add one if that changes.
