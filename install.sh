#!/usr/bin/env bash
# Install remind: CLI on PATH, agent skill, every-minute cron. Safe to re-run.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${HOME}/.local/bin"
STATE="${REMIND_DIR:-${HOME}/.local/state/remind}"
SKILLS="${HOME}/.claude/skills"   # Claude Code, OpenCode and omp all load this dir
SOCK="${HERDR_SOCKET_PATH:-${HOME}/.config/herdr/herdr.sock}"

mkdir -p "$BIN" "$STATE" "$SKILLS"
chmod 700 "$STATE"   # reminder text can carry secrets
ln -sfn "$REPO/remind" "$BIN/remind"
echo "linked $BIN/remind -> $REPO/remind"
ln -sfn "$REPO/skill" "$SKILLS/remind"
echo "linked $SKILLS/remind -> $REPO/skill"

CRON="* * * * * PATH=${BIN}:/usr/local/bin:/usr/bin:/bin HERDR_SOCKET_PATH=${SOCK} REMIND_DIR=${STATE} HOME=${HOME} remind fire-due >> ${STATE}/remind.log 2>&1"
COMMENT="# universalRemind: deliver due agent reminders (see ${REPO})"
# Re-running must also repair a stale entry (HOME/PATH/HERDR_SOCKET_PATH may have moved),
# so drop any previous remind lines and re-add the current one. Other lines are kept.
existing="$(crontab -l 2>/dev/null || true)"
have="$(printf '%s\n' "$existing" | grep -cF "remind fire-due" || true)"
if [ "$have" = 1 ] && printf '%s\n' "$existing" | grep -qxF "$CRON" \
   && printf '%s\n' "$existing" | grep -qxF "$COMMENT"; then
  echo "cron entry already present"   # exact line, wherever it sits: leave the file alone
else
  # Replace (or add) our entry without touching any other line: re-running must also
  # repair a stale one, since HOME/PATH/HERDR_SOCKET_PATH may have moved.
  clean="$(printf '%s\n' "$existing" | grep -vF "remind fire-due" | grep -vF "universalRemind: deliver due" || true)"
  {
    if [ -n "$clean" ]; then printf '%s\n' "$clean"; fi
    echo "$COMMENT"
    echo "$CRON"
  } | crontab -
  echo "cron entry installed/updated"
fi

command -v herdr >/dev/null || echo "warning: herdr not on PATH; remind needs it"
command -v emailme >/dev/null || echo "warning: emailme not on PATH; fallback/failure emails will be skipped"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "warning: $BIN is not on your PATH" ;; esac
