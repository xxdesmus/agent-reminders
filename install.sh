#!/usr/bin/env bash
# Install remind: CLI on PATH, agent skill in every harness's skills dir, every-minute cron. Safe to re-run.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${HOME}/.local/bin"
STATE="${REMIND_DIR:-${HOME}/.local/state/remind}"
SOCK="${HERDR_SOCKET_PATH:-${HOME}/.config/herdr/herdr.sock}"

mkdir -p "$BIN" "$STATE"
chmod 700 "$STATE"   # reminder text can carry secrets
ln -sfn "$REPO/remind" "$BIN/remind"
echo "linked $BIN/remind -> $REPO/remind"

# The skill has to sit in each harness's *own* user skills dir. A home-level ~/.claude/skills
# is read by Claude Code only: omp's claude/codex/opencode providers load those dirs from a
# project root and never from home (so linking there left omp, Codex, opencode, Pi and agy
# with no skill at all), and agy reads ~/.gemini/config/skills — its binary names that path,
# while ~/.gemini/antigravity-cli/skills is deliberately not scanned. ~/.agents/skills is the
# shared one: omp's `agents` provider, Pi, the Gemini CLI, Copilot and Grok all read it.
# Second argument is the dir that proves the harness is installed; "" for the shared dir.
link_skill() {
  local dir="$1" installed="$2"
  if [ -n "$installed" ] && [ ! -d "$installed" ]; then
    echo "skipped $dir/remind (no $(basename "$installed") here)"
    return 0
  fi
  mkdir -p "$dir"
  ln -sfn "$REPO/skill" "$dir/remind"
  echo "linked $dir/remind -> $REPO/skill"
}
link_skill "${HOME}/.agents/skills" ""                                    # omp, Pi, Gemini CLI, Copilot, Grok
link_skill "${HOME}/.claude/skills" "${HOME}/.claude"                     # Claude Code
link_skill "${HOME}/.codex/skills" "${HOME}/.codex"                       # Codex CLI
link_skill "${HOME}/.config/opencode/skills" "${HOME}/.config/opencode"   # opencode
link_skill "${HOME}/.gemini/config/skills" "${HOME}/.gemini/config"       # Antigravity (agy)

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

command -v herdr >/dev/null || command -v tmux >/dev/null || echo "warning: neither herdr nor tmux on PATH; remind needs one of them"
command -v emailme >/dev/null || echo "warning: emailme not on PATH; fallback/failure emails will be skipped"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "warning: $BIN is not on your PATH" ;; esac
