#!/usr/bin/env bash
# uninstall.sh -- remove the Claude Code <-> Telegram bridge for the current user.
#
#   ./uninstall.sh            stop and remove the service, the CLI and the hooks; keep the token, chat id and messages
#   ./uninstall.sh --purge    also delete the token, chat id, settings and all saved messages
set -euo pipefail
CFG="${CTB_CONFIG_DIR:-$HOME/.config/claude-telegram-bot}"
DATA="${CTB_DATA_DIR:-$HOME/.local/share/claude-telegram-bot}"
UNIT=claude-telegram-bot.service

systemctl --user disable --now "$UNIT" >/dev/null 2>&1 || true
rm -f "$HOME/.config/systemd/user/$UNIT" "$HOME/.local/bin/claude-telegram"
systemctl --user daemon-reload || true

python3 - <<'PY'
import json, os, shutil, time
p = os.path.expanduser("~/.claude/settings.json")
if os.path.exists(p):
    shutil.copy2(p, f"{p}.bak_ctb_{time.strftime('%Y%m%d_%H%M%S')}")
    s = json.load(open(p))
    hooks = s.get("hooks", {})
    for ev in list(hooks):
        hooks[ev] = [g for g in hooks[ev]
                     if not any("claude_telegram_bot.py" in h.get("command", "") for h in g.get("hooks", []))]
        if not hooks[ev]:
            del hooks[ev]
    json.dump(s, open(p, "w"), ensure_ascii=False, indent=2)
    print("hooks removed from", p)
PY

if [ "${1:-}" = "--purge" ]; then
  rm -rf "$CFG" "$DATA"
  echo "removed: service, CLI, hooks, $CFG, $DATA"
else
  rm -f "$DATA/claude_telegram_bot.py"
  echo "removed: service, CLI, hooks (kept $CFG and the messages in $DATA; --purge deletes them)"
fi
