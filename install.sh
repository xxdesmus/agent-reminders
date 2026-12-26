#!/usr/bin/env bash
# Install remind: CLI on PATH, agent skill in every harness's skills dir, every-minute cron. Safe to re-run.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${HOME}/.local/bin"
STATE="${REMIND_DIR:-${HOME}/.local/state/remind}"
SOCK="${HERDR_SOCKET_PATH:-${HOME}/.config/herdr/herdr.sock}"
FORCE="${1:-}"

case "$HOME$STATE$SOCK" in
  *$'\n'*) echo "error: HOME/REMIND_DIR/HERDR_SOCKET_PATH must not contain a newline" >&2; exit 2 ;;
esac

# A destination is ours only if absent or already a symlink pointing into this checkout
# (or another remind checkout). Refuse to clobber an unrelated file or directory.
link_into() {  # link_into <source> <dest> <what>
  local src="$1" dst="$2" what="$3"
  if [ -e "$dst" ] && [ ! -L "$dst" ]; then
    if [ "$FORCE" = "--force" ]; then
      echo "replacing existing $dst (--force)" >&2
      rm -rf -- "$dst"
    else
      echo "error: $dst exists and is not a symlink ($what); re-run with --force to replace it" >&2
      exit 1
    fi
  fi
  if [ -L "$dst" ]; then
    # Ours if it points at a remind checkout (a dir holding herdr-plugin.toml), or a
    # dangling link left when the checkout moved (still named like our source).
    tgt="$(readlink -f "$dst" 2>/dev/null || true)"
    if [ -z "$tgt" ]; then
      tgt="$(readlink "$dst" 2>/dev/null || true)"
      if [ "$(basename "$tgt")" != "$(basename "$src")" ]; then
        if [ "$FORCE" = "--force" ]; then rm -f -- "$dst"
        else echo "error: $dst is a dangling symlink to $tgt, not ours (--force to replace)" >&2; exit 1; fi
      fi
    elif [ ! -f "$(dirname "$tgt")/herdr-plugin.toml" ]; then
      if [ "$FORCE" = "--force" ]; then rm -f -- "$dst"
      else echo "error: $dst is a symlink to $(readlink "$dst"), not ours (--force to replace)" >&2; exit 1; fi
    fi
  fi
  ln -sfn -- "$src" "$dst"
}

# Install a copy, not a symlink into the plugin root: herdr manages (and later removes)
# versioned plugin checkouts, so a symlink there would break on update/uninstall.
install_file() {  # install_file <source> <dest>
  local src="$1" dst="$2"
  if [ -e "$dst" ] && [ ! -L "$dst" ] && ! cmp -s "$src" "$dst" && [ "$FORCE" != "--force" ]; then
    echo "error: $dst exists and differs; re-run with --force to overwrite it" >&2
    exit 1
  fi
  mkdir -p "$(dirname "$dst")"
  cp -f --remove-destination -- "$src" "$dst"
  chmod 755 "$dst"
}

mkdir -p "$BIN" "$STATE"
chmod 700 "$STATE"   # reminder text can carry secrets
install_file "$REPO/remind" "$BIN/remind"
echo "installed $BIN/remind (copy of $REPO/remind)"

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
  if [ -d "$dir/remind" ] && [ ! -L "$dir/remind" ]; then
    if [ "$FORCE" = "--force" ]; then rm -rf -- "$dir/remind"
    else echo "error: $dir/remind is a directory, not a symlink; re-run with --force to replace it" >&2; exit 1; fi
  fi
  link_into "$REPO/skill" "$dir/remind" "skill"
  echo "linked $dir/remind -> $REPO/skill"
}
link_skill "${HOME}/.agents/skills" ""                                    # omp, Pi, Gemini CLI, Copilot, Grok
link_skill "${HOME}/.claude/skills" "${HOME}/.claude"                     # Claude Code
link_skill "${HOME}/.codex/skills" "${HOME}/.codex"                       # Codex CLI
link_skill "${HOME}/.config/opencode/skills" "${HOME}/.config/opencode"   # opencode
link_skill "${HOME}/.gemini/config/skills" "${HOME}/.gemini/config"       # Antigravity (agy)

# Quote each value for the shell and escape % (cron turns an unescaped % into a newline).
shq() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }
cronq() { shq "$1" | sed 's/%/\\%/g'; }
CRON="* * * * * PATH=$(cronq "${BIN}:/usr/local/bin:/usr/bin:/bin") HERDR_SOCKET_PATH=$(cronq "$SOCK") REMIND_DIR=$(cronq "$STATE") HOME=$(cronq "$HOME") remind fire-due >> $(cronq "${STATE}/remind.log") 2>&1"
BEGIN="# >>> agent-reminders (managed: do not edit between these markers)"
END="# <<< agent-reminders"
# Re-running must repair a stale entry (HOME/PATH/HERDR_SOCKET_PATH may have moved).
# Only our own marker block is replaced; every other crontab line is kept byte-for-byte.
existing="$(crontab -l 2>/dev/null || true)"
stale_markers=0
printf '%s\n' "$existing" | grep -q '^# >>> universalRemind' && stale_markers=1
# Drop the pre-marker entry older versions wrote (exact old shape only: a user's own
# "remind fire-due" line without our env assignments is left alone).
# (the legacy line had an unquoted PATH=/...; the new marker line is quoted, so it stays)
existing="$(printf '%s\n' "$existing" | grep -vE '^# (universalRemind|agent-reminders): deliver due agent reminders \(see |^\* \* \* \* \* PATH=[^'"'"'].*HERDR_SOCKET_PATH=.*REMIND_DIR=.* remind fire-due >> ' \
  | sed -e 's/^# >>> universalRemind (managed.*/# >>> agent-reminders (managed: do not edit between these markers)/' -e 's/^# <<< universalRemind$/# <<< agent-reminders/' || true)"
managed="$(printf '%s\n' "$existing" | awk -v b="$BEGIN" -v e="$END" '
  $0 == b { skip = 1; next } $0 == e { skip = 0; next } !skip { print }')"
block="$(printf '%s\n' "$existing" | awk -v b="$BEGIN" -v e="$END" '
  $0 == b { skip = 1; next } $0 == e { skip = 0; next } skip { print }')"
if [ "$block" = "$CRON" ] && [ "$stale_markers" = 0 ]; then
  echo "cron entry already present"
else
  {
    if [ -n "$managed" ]; then printf '%s\n' "$managed"; fi
    echo "$BEGIN"
    echo "$CRON"
    echo "$END"
  } | crontab -
  echo "cron entry installed/updated"
fi

command -v herdr >/dev/null || command -v tmux >/dev/null || echo "warning: neither herdr nor tmux on PATH; remind needs one of them"
command -v emailme >/dev/null || echo "warning: emailme not on PATH; fallback/failure emails will be skipped"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "warning: $BIN is not on your PATH" ;; esac
