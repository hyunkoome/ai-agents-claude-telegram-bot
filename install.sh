#!/usr/bin/env bash
# install.sh -- set up the Claude Code <-> Telegram bridge for the current user on this PC (Linux, systemd).
#
#   ./install.sh                     interactive: asks for the bot token, finds your chat id, installs everything
#   ./install.sh --token-file F      read the bot token from file F instead of asking
#   ./install.sh --chat-id N         use this chat id instead of detecting it
#   ./install.sh --lang en           the bot's own messages in English (default ko)
#   ./install.sh --no-autoresume     do not resume a Claude session headless when nobody listens
#   ./install.sh --no-hooks          do not touch ~/.claude/settings.json (add the hooks yourself)
#   ./install.sh --reset-bot         connect a different bot: ask the token and find the chat id again (messages kept)
#
# Safe to run again: it keeps the existing token, chat id, settings and inbox, and updates the code, the
# service and the hooks. Undo with ./uninstall.sh.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="${CTB_CONFIG_DIR:-$HOME/.config/claude-telegram-bot}"
DATA="${CTB_DATA_DIR:-$HOME/.local/share/claude-telegram-bot}"
BIN="$HOME/.local/bin"
UNIT=claude-telegram-bot.service
UNIT_FILE="$HOME/.config/systemd/user/$UNIT"
TOOL="$DATA/claude_telegram_bot.py"

TOKEN_FILE="" CHAT_ID="" LANG_OPT="" AUTORESUME="" HOOKS=1 RESET=0
while [ $# -gt 0 ]; do
  case "$1" in
    --token-file) TOKEN_FILE="$2"; shift 2 ;;
    --chat-id) CHAT_ID="$2"; shift 2 ;;
    --lang) LANG_OPT="$2"; shift 2 ;;
    --no-autoresume) AUTORESUME=false; shift ;;
    --no-hooks) HOOKS=0; shift ;;
    --reset-bot) RESET=1; shift ;;
    -h|--help) sed -n '2,13p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

say() { printf '\033[1m==> %s\033[0m\n' "$*"; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# ---- 1. requirements
say "Checking requirements"
command -v python3 >/dev/null || die "python3 is needed"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' || die "python3 3.8 or newer is needed"
command -v systemctl >/dev/null || die "systemd is needed (systemctl --user)"
systemctl --user show-environment >/dev/null 2>&1 || die "no systemd user session (log in normally, or: loginctl enable-linger \$USER)"
command -v curl >/dev/null || die "curl is needed"
if ! command -v claude >/dev/null && [ ! -x "$HOME/.local/bin/claude" ]; then
  echo "  warning: the 'claude' command was not found. Install Claude Code first, or auto-resume will not work."
fi

mkdir -p "$CFG" "$DATA" "$BIN" "$(dirname "$UNIT_FILE")"
chmod 700 "$CFG" "$DATA"

# ---- 2. bot token (stored 600, never printed)
if [ "$RESET" = 1 ]; then   # another bot: the old token, chat id and Telegram offset no longer apply
  systemctl --user stop "$UNIT" 2>/dev/null || true
  rm -f "$CFG/bot_token" "$CFG/chat_id" "$DATA/offset"
  echo "  the previous bot was disconnected (saved messages kept)"
fi
if [ -n "$TOKEN_FILE" ]; then
  install -m 600 "$TOKEN_FILE" "$CFG/bot_token"
elif [ ! -s "$CFG/bot_token" ]; then
  say "Bot token"
  echo "  Make a bot with @BotFather in Telegram (/newbot) and paste its token here (input hidden)."
  read -r -s -p "  token: " T; echo
  [ -n "$T" ] || die "no token given"
  umask 077; printf '%s\n' "$T" > "$CFG/bot_token"; unset T
fi
chmod 600 "$CFG/bot_token"
TOKEN="$(cat "$CFG/bot_token")"
ME=$(curl -fsS "https://api.telegram.org/bot${TOKEN}/getMe" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["result"]["username"] if d.get("ok") else "")' 2>/dev/null || true)
[ -n "$ME" ] || die "Telegram did not accept the token in $CFG/bot_token"
echo "  bot: @$ME"

# ---- 3. chat id (the one chat the bot accepts)
if [ -n "$CHAT_ID" ]; then
  printf '%s\n' "$CHAT_ID" > "$CFG/chat_id"
elif [ ! -s "$CFG/chat_id" ]; then
  if systemctl --user is-active --quiet "$UNIT"; then systemctl --user stop "$UNIT"; fi   # it would eat the update
  say "Chat id"
  echo "  Open Telegram, find @$ME and send it any message (e.g. hello). Waiting up to 3 minutes..."
  ID=""
  for _ in $(seq 1 18); do
    ID=$(curl -fsS "https://api.telegram.org/bot${TOKEN}/getUpdates?timeout=10" | python3 -c '
import json, sys
d = json.load(sys.stdin)
ids = [u["message"]["chat"]["id"] for u in d.get("result", []) if u.get("message", {}).get("chat", {}).get("type") == "private"]
print(ids[-1] if ids else "")' 2>/dev/null || true)
    [ -n "$ID" ] && break
  done
  [ -n "$ID" ] || die "no message reached the bot; run again, or pass --chat-id"
  printf '%s\n' "$ID" > "$CFG/chat_id"
  echo "  chat id: $ID"
fi
chmod 600 "$CFG/chat_id"
unset TOKEN

# ---- 4. settings (kept when present; options override)
python3 - "$CFG/settings.json" "$LANG_OPT" "$AUTORESUME" <<'PY'
import json, os, sys
p, lang, auto = sys.argv[1], sys.argv[2], sys.argv[3]
s = {}
if os.path.exists(p):
    try:
        s = json.load(open(p))
    except ValueError:
        s = {}
s.setdefault("lang", "ko"); s.setdefault("autoresume", True); s.setdefault("resume_gap_s", 600)
s.setdefault("resume_permission_mode", "auto"); s.setdefault("claude_bin", "")
if lang:
    s["lang"] = lang
if auto == "false":
    s["autoresume"] = False
json.dump(s, open(p, "w"), ensure_ascii=False, indent=2)
PY
chmod 600 "$CFG/settings.json"

# ---- 5. code + CLI
say "Installing the bridge"
install -m 700 "$HERE/claude_telegram_bot.py" "$TOOL"
sed -e "s|@TOOL@|$TOOL|g" -e "s|@UNIT@|$UNIT|g" -e "s|@CFG@|$CFG|g" "$HERE/claude-telegram.in" > "$BIN/claude-telegram"
chmod 755 "$BIN/claude-telegram"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "  note: add $BIN to PATH to use the 'claude-telegram' command" ;; esac

# ---- 6. systemd user service (also at boot)
say "Registering the service ($UNIT)"
cat > "$UNIT_FILE" <<EOF
[Unit]
Description=Telegram chat -> inbox for Claude Code sessions (claude-telegram-bot)
After=network-online.target
Wants=network-online.target

[Service]
Environment=CTB_CONFIG_DIR=$CFG
Environment=CTB_DATA_DIR=$DATA
Environment=PATH=$BIN:/usr/local/bin:/usr/bin:/bin
ExecStart=/usr/bin/env python3 $TOOL poll
Restart=always
RestartSec=20

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable "$UNIT" >/dev/null 2>&1
systemctl --user restart "$UNIT"
if command -v loginctl >/dev/null && [ "$(loginctl show-user "$USER" -p Linger --value 2>/dev/null)" != "yes" ]; then
  loginctl enable-linger "$USER" 2>/dev/null && echo "  linger on: the service runs after reboot without a login" \
    || echo "  note: run 'sudo loginctl enable-linger $USER' so the service runs after reboot without a login"
fi

# ---- 7. Claude Code hooks (~/.claude/settings.json, merged, with a backup)
if [ "$HOOKS" = 1 ]; then
  say "Adding the Claude Code hooks"
  python3 - "$TOOL" "$CFG" "$DATA" <<'PY'
import json, os, shutil, sys, time
tool, cfg, data = sys.argv[1:4]
p = os.path.expanduser("~/.claude/settings.json")
os.makedirs(os.path.dirname(p), exist_ok=True)
s = {}
if os.path.exists(p):
    shutil.copy2(p, f"{p}.bak_ctb_{time.strftime('%Y%m%d_%H%M%S')}")
    s = json.load(open(p))
env = "" if (cfg, data) == (os.path.expanduser("~/.config/claude-telegram-bot"),
                            os.path.expanduser("~/.local/share/claude-telegram-bot")) else f"CTB_CONFIG_DIR={cfg} CTB_DATA_DIR={data} "
hooks = s.setdefault("hooks", {})
for ev in ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd"):
    cmd = f"{env}python3 {tool} hook {ev} 2>/dev/null || true"
    groups = [g for g in hooks.get(ev, []) if not any("claude_telegram_bot.py" in h.get("command", "") for h in g.get("hooks", []))]
    groups.append({"hooks": [{"type": "command", "command": cmd, "timeout": 10}]})
    hooks[ev] = groups
tmp = p + ".tmp"
json.dump(s, open(tmp, "w"), ensure_ascii=False, indent=2)
os.replace(tmp, p)
print(f"  hooks: SessionStart, UserPromptSubmit, Stop, SessionEnd -> {p}")
PY
fi

# ---- 8. check
sleep 2
systemctl --user is-active --quiet "$UNIT" || die "the service did not start: journalctl --user -u $UNIT -n 30"
say "Done"
"$BIN/claude-telegram" status || true
cat <<EOF

Next:
  - Send /status to @$ME in Telegram: the bot answers at once.
  - Open Claude Code (any folder, any terminal). It sees unread messages and keeps one session listening.
  - Manage it with: claude-telegram on|off|status|log|list|autoresume on|off
EOF
