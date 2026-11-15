#!/usr/bin/env bash
# Install remind: CLI on PATH, agent skill, every-minute cron. Safe to re-run.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${HOME}/.local/bin"
STATE="${REMIND_DIR:-${HOME}/.local/state/remind}"
SKILLS="${HOME}/.claude/skills"   # Claude Code, OpenCode and omp all load this dir
SOCK="${HERDR_SOCKET_PATH:-${HOME}/.config/herdr/herdr.sock}"

mkdir -p "$BIN" "$STATE" "$SKILLS"
ln -sfn "$REPO/remind" "$BIN/remind"
echo "linked $BIN/remind -> $REPO/remind"
ln -sfn "$REPO/skill" "$SKILLS/remind"
echo "linked $SKILLS/remind -> $REPO/skill"

CRON="* * * * * PATH=${BIN}:/usr/local/bin:/usr/bin:/bin HERDR_SOCKET_PATH=${SOCK} HOME=${HOME} remind fire-due >> ${STATE}/remind.log 2>&1"
if crontab -l 2>/dev/null | grep -qF "remind fire-due"; then
  echo "cron entry already present"
else
  { crontab -l 2>/dev/null || true
    echo "# universalRemind: deliver due agent reminders (see ${REPO})"
    echo "$CRON"; } | crontab -
  echo "added cron entry"
fi

command -v herdr >/dev/null || echo "warning: herdr not on PATH; remind needs it"
command -v emailme >/dev/null || echo "warning: emailme not on PATH; fallback/failure emails will be skipped"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "warning: $BIN is not on your PATH" ;; esac
