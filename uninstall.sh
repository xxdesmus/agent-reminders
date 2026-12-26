#!/usr/bin/env bash
# Remove what install.sh added: the copied CLI, skill links that point into a remind
# checkout, and the managed crontab block. Leaves the state dir (~/.local/state/remind)
# untouched so pending reminders and failed/ files are not lost. Run before uninstalling
# the herdr plugin. Safe to re-run.
set -euo pipefail

BIN="${HOME}/.local/bin"
BEGIN="# >>> agent-reminders (managed: do not edit between these markers)"
END="# <<< agent-reminders"

if [ -f "$BIN/remind" ] && [ ! -L "$BIN/remind" ]; then
  rm -f -- "$BIN/remind"
  echo "removed $BIN/remind"
elif [ -L "$BIN/remind" ]; then
  # legacy symlink install
  if [ -f "$(dirname "$(readlink -f "$BIN/remind" 2>/dev/null || echo /nonexistent)")/herdr-plugin.toml" ]; then
    rm -f -- "$BIN/remind"
    echo "removed $BIN/remind"
  fi
fi

for dir in "${HOME}/.agents/skills" "${HOME}/.claude/skills" "${HOME}/.codex/skills" \
           "${HOME}/.config/opencode/skills" "${HOME}/.gemini/config/skills"; do
  link="$dir/remind"
  if [ -L "$link" ]; then
    target="$(readlink -f "$link" 2>/dev/null || true)"
    raw="$(readlink "$link" 2>/dev/null || true)"
    if { [ -n "$target" ] && [ -f "$(dirname "$target")/herdr-plugin.toml" ]; } \
       || { [ -z "$target" ] && [ "$(basename "$raw")" = "skill" ]; }; then
      rm -f -- "$link"
      echo "removed $link"
    fi
  fi
done

existing="$(crontab -l 2>/dev/null || true)"
legacy="$(printf '%s\n' "$existing" | grep -vE '^# (universalRemind|agent-reminders): deliver due agent reminders \(see |^\* \* \* \* \* PATH=[^'"'"'].*HERDR_SOCKET_PATH=.*REMIND_DIR=.* remind fire-due >> ' \
  | sed -e 's/^# >>> universalRemind (managed.*/# >>> agent-reminders (managed: do not edit between these markers)/' -e 's/^# <<< universalRemind$/# <<< agent-reminders/' || true)"
managed="$(printf '%s\n' "$legacy" | awk -v b="$BEGIN" -v e="$END" '
  $0 == b { skip = 1; next } $0 == e { skip = 0; next } !skip { print }')"
if [ "$managed" != "$existing" ]; then
  if [ -n "$managed" ]; then printf '%s\n' "$managed" | crontab -
  else crontab -r 2>/dev/null || true; fi
  echo "removed cron entry"
fi
