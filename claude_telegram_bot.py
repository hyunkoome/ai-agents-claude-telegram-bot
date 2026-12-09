#!/usr/bin/env python3
"""
claude_telegram_bot.py -- your Telegram chat as an inbox for the Claude Code sessions on this PC.

One bot, one chat (yours); messages from any other chat are dropped. Python 3.8+ standard library only.

Service (systemd user unit, installed by install.sh):
    claude_telegram_bot.py poll                  long-poll Telegram, save each message to inbox/, answer by session state

Used by Claude (the hooks tell it how):
    claude_telegram_bot.py list [--brief|--settle]  unread messages (brief = one line each, silent when empty;
                                                 settle = first wait until the chat goes quiet, like wait)
    claude_telegram_bot.py wait                  block until an unread message exists, wait until the chat goes quiet
                                                 (more messages may follow), then print them all as one batch
    claude_telegram_bot.py ack ID [ID ...] [TEXT]  mark read: reply "got it" (or TEXT) to each, move to done/
    claude_telegram_bot.py reply ID TEXT         answer one message (the result when the work is done)
    claude_telegram_bot.py send TEXT             send a text to the chat
    claude_telegram_bot.py send-file PATH [CAPTION]
    claude_telegram_bot.py status                sessions and what each works on, the queue (one line per unread message)
    claude_telegram_bot.py doing TEXT            note what this session works on now (shown by /status; empty clears)
    claude_telegram_bot.py progress DONE NOW LEFT  done so far / in progress / still to do (three /status lines)
    claude_telegram_bot.py hook EVENT            Claude Code hook (stdin = hook JSON): SessionStart | UserPromptSubmit | Stop | SessionEnd

How a message is answered:
    a session is listening (`wait` runs)        -> nothing; that session acks it within seconds
    a session is running a turn (busy)          -> "queued"; its Stop hook makes it read the inbox when the turn ends
    no session listening and none busy          -> resume the last session headless (claude -p --resume, forked when
                                                   that session is still open in a terminal) to handle the inbox
The Stop hook keeps a session from going idle while nobody listens, so some session always re-arms `wait`.
Batches: several messages sent in a row reach Claude as one batch (`wait` holds until no new message came for
batch_quiet_s, at most batch_max_s). With more than one message the batch comes with a note: group related messages
into one task (this session, in order, keeping the conversation's context), and give each independent group to its
own sub-agent so they run at the same time; every message is still acked at once and answered with its own result.
Chat commands answered by the service itself (Claude is not woken): /status, /help.
/status lists each session (folder, state, minutes, its `doing` line or the last terminal prompt, the Telegram messages
it took and finished) and the queue. A session's tasks come from ack (open) and a later reply (done).

Paths: config = $CTB_CONFIG_DIR (default ~/.config/claude-telegram-bot): bot_token, chat_id, settings.json
       data   = $CTB_DATA_DIR   (default ~/.local/share/claude-telegram-bot): inbox/ done/ files/ waiters/ sessions/ ...
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

CFG = os.path.expanduser(os.environ.get("CTB_CONFIG_DIR", "~/.config/claude-telegram-bot"))
BASE = os.path.expanduser(os.environ.get("CTB_DATA_DIR", "~/.local/share/claude-telegram-bot"))
INBOX, DONE, FILES, WAITERS, SESSIONS = (os.path.join(BASE, d) for d in ("inbox", "done", "files", "waiters", "sessions"))
OFFSET = os.path.join(BASE, "offset")
LAST = os.path.join(BASE, "last_session.json")
HEARTBEAT = os.path.join(BASE, "poll.alive")
RESUME_PID = os.path.join(BASE, "resume.pid")
RESUME_LOG = os.path.join(BASE, "resume.log")
SELF = os.path.abspath(__file__)

DEFAULTS: Dict[str, Any] = {
    "lang": "ko",                       # ko | en: the language of the bot's own messages
    "autoresume": True,                 # resume the last session headless when nobody listens
    "resume_gap_s": 600,                # at most one auto-resume start per this many seconds
    "resume_permission_mode": "auto",   # claude --permission-mode for the headless resume
    "claude_bin": "",                   # path to claude; empty = found on PATH or ~/.local/bin/claude
    "batch_quiet_s": 20,                # wait/list --settle: hand over the batch once no new message came for this long
    "batch_max_s": 90,                  # ... but never hold the first message longer than this
}

MSG = {
    "ko": {
        "ack": "읽었어요. 처리 시작할게요.",
        "queued": "받았어요. Claude 세션이 작업 중이라 큐에 넣었어요{extra}. 지금 작업이 끝나면 이어서 처리해요. /status 로 상태를 볼 수 있어요.",
        "queued_headless": "(자동 재개 세션 처리 중)",
        "resumed": "받았어요. 듣고 있는 Claude 세션이 없어서 마지막 세션을 자동으로 다시 열었어요. 곧 처리해요.",
        "resumed_fork": "받았어요. 열린 세션 {n}개가 모두 입력 대기 중이라 깨울 수 없어서, 마지막 세션을 복사해 자동으로 열었어요. 곧 처리해요.",
        "no_resume": "받았어요. 열린 Claude 세션이 없고 자동 재개도 못 했어요({why}). PC 에서 세션을 열면 처리해요.",
        "why_off": "자동 재개 꺼짐", "why_gap": "조금 전에 이미 한 번 재개함", "why_none": "재개할 세션 기록 없음",
        "why_claude": "claude 실행 파일을 못 찾음",
        "st_head": "텔레그램 브리지: {svc}",
        "st_counts": "Claude 세션 {n}개 — 작업 중 {busy} · 입력 대기 {idle} · 텔레그램 듣는 중 {w}",
        "st_ok": "동작 중", "st_down": "멈춤(서비스 확인 필요)",
        "st_none": "→ 열린 세션 없음: 메시지가 오면 마지막 세션을 자동으로 다시 열어요",
        "st_idle": "→ 듣는 세션 없음, 모두 입력 대기: 메시지가 오면 마지막 세션을 복사해 자동으로 열어요",
        "st_off": " (자동 재개 꺼짐)",
        "st_row": "\n[{k}] {dir} — {state} {mins}분째",
        "st_doing": "  지금: {text} ({mins}분 전 기록)",
        "st_did": "  한 것: {text}",
        "st_next": "  남은 것: {text}",
        "st_prompt": "  마지막 지시(터미널{ago}): {text}",
        "st_ago": ", {mins}분 전",
        "st_stale": "  답 안 한 옛 메시지 {n}건(12시간 넘음)",
        "st_task": "  처리 중 #{id} {at} {text}",
        "st_done": "  최근 끝낸 것 {n}건: {items}",
        "st_queue": "\n큐(안 읽은 메시지) {n}건",
        "st_files": " [+파일 {n}]",
        "st_more": "  … 그 밖 {n}건",
        "st_cut": "\n…(잘림)",
        "busy": "작업 중", "idle": "입력 대기", "headless": "자동 재개(헤드리스)",
        "help": "이 봇은 PC 의 Claude Code 세션에 메시지를 전달해요.\n/status = 세션마다 상태 · 지금 하는 일 · 맡은 메시지, 그리고 큐(안 읽은 메시지)\n"
                "그 밖의 글 = Claude 에게 지시. 세션이 듣고 있으면 바로, 작업 중이면 끝난 뒤, 세션이 없으면 마지막 세션을 자동으로 다시 열어 처리해요.",
        "hook_unread": "[Telegram] 안 읽은 메시지 {n}건. 이 세션이 처리한다면: list 로 읽고 바로 ack <id>, 일을 시작하면 doing \"<지금 하는 일 한 줄>\" 로 적고(/status 에 보임), 끝나면 reply <id> 결과(무엇을 만들어 달라는 지시면 "
                       "만든 파일을 send-file 로 보낸다), 그리고 wait 를 백그라운드로 다시 건다 (도구 = python3 {tool}). 다른 세션이 이미 ack 했으면 inbox 에서 사라진다:",
        "batch_note": "[Telegram] 메시지 {n}건이 한 묶음으로 왔다. 먼저 전부 ack 하고 나눈다: 서로 관계있는 메시지(같은 일·같은 파일·같은 저장소, 앞 지시를 고치거나 잇는 글)는 "
                      "한 작업으로 묶어 이 세션이 대화 맥락대로 순서대로 처리하고, 서로 독립인 묶음은 묶음마다 서브에이전트(Agent 도구) 하나에 맡겨 동시에 돌린다 "
                      "(서브에이전트 지시문에 그 메시지 원문과 필요한 맥락을 다 적는다, 같은 파일을 고칠 두 묶음은 동시에 돌리지 않는다). "
                      "묶음마다 doing 에 한 줄, 끝나면 메시지마다 reply 로 자기 결과를 답한다.",
        "stop_block": "[Telegram] 지금 텔레그램을 듣는 Claude 세션이 없다. 이대로 멈추면 오너 메시지가 '큐/세션 없음' 답만 받는다. {unread}"
                      "`python3 {tool} wait` 를 Bash 의 run_in_background 로 걸고 멈춰라.",
        "stop_unread": "안 읽은 메시지 {n}건이 있으니 list 로 읽고 처리한 뒤, ",
        "resume_prompt": "[텔레그램 자동 재개] 열린 세션이 없을 때 텔레그램으로 온 메시지를 처리한다. `python3 {tool} list --settle` 로 읽고(연달아 온 메시지를 한 묶음으로), "
                         "각 메시지를 바로 ack 하고, 여러 건이면 관계있는 것끼리 묶어 한 작업으로, 독립인 묶음은 서브에이전트에 맡겨 동시에 처리하고, 일을 시작할 때 doing \"<한 줄>\" 로 지금 하는 일을 적고, 할 수 있는 일은 하고 결과를 reply 로 답한다. 무엇을 만들어 달라는 지시면 만든 파일을 send-file 로 보낸다. wait 는 걸지 않는다(이 실행은 끝나면 종료). "
                         "처리 중에 새 메시지가 오면 list 로 다시 보고 처리한 뒤 끝낸다.",
    },
    "en": {
        "ack": "Got it. Starting on it.",
        "queued": "Received. A Claude session is busy, so this is queued{extra}. It will be handled when the current work ends. /status shows the state.",
        "queued_headless": " (an auto-resumed session is working)",
        "resumed": "Received. No Claude session was listening, so the last session was resumed automatically. Working on it.",
        "resumed_fork": "Received. All {n} open sessions are idle at their prompt and cannot be woken, so a copy of the last session was started. Working on it.",
        "no_resume": "Received. No Claude session is open and auto-resume did not start ({why}). It will be handled when a session opens.",
        "why_off": "auto-resume is off", "why_gap": "resumed a moment ago already", "why_none": "no session to resume yet",
        "why_claude": "claude executable not found",
        "st_head": "Telegram bridge: {svc}",
        "st_counts": "Claude sessions {n} — busy {busy} · idle {idle} · listening to Telegram {w}",
        "st_ok": "running", "st_down": "stopped (check the service)",
        "st_none": "-> No session open: the next message resumes the last session automatically",
        "st_idle": "-> Nobody listening, all sessions idle: the next message starts a copy of the last session",
        "st_off": " (auto-resume off)",
        "st_row": "\n[{k}] {dir} — {state} for {mins} min",
        "st_doing": "  Now: {text} (noted {mins} min ago)",
        "st_did": "  Done: {text}",
        "st_next": "  Left: {text}",
        "st_prompt": "  Last prompt (terminal{ago}): {text}",
        "st_ago": ", {mins} min ago",
        "st_stale": "  {n} old message(s) never answered (over 12 h)",
        "st_task": "  Working on #{id} {at} {text}",
        "st_done": "  Recently done {n}: {items}",
        "st_queue": "\nQueue (unread messages) {n}",
        "st_files": " [+{n} file(s)]",
        "st_more": "  … {n} more",
        "st_cut": "\n…(cut)",
        "busy": "busy", "idle": "idle", "headless": "auto-resumed (headless)",
        "help": "This bot passes your messages to the Claude Code sessions on your PC.\n/status = each session's state, what it works on and the messages it took, then the queue (unread messages)\n"
                "Anything else = an instruction for Claude: handled at once if a session listens, after the current turn if one is busy, "
                "otherwise the last session is resumed automatically.",
        "hook_unread": "[Telegram] {n} unread message(s). If this session handles them: `list` to read, `ack <id>` at once, when you start the work `doing \"<one line>\"` (shown by /status), `reply <id>` with the "
                       "result (when asked to make something, send what you made with send-file), then re-arm `wait` in the background (tool = python3 {tool}). Messages another session acked leave the inbox:",
        "batch_note": "[Telegram] {n} messages came as one batch. Ack them all first, then group them: related messages (same work, same "
                      "files or repo, a message that corrects or continues an earlier one) are one task this session handles in order with the "
                      "conversation's context; each independent group goes to its own sub-agent (Agent tool) so they run at the same time (put the "
                      "messages and the context it needs into the sub-agent's prompt; two groups that edit the same files do not run at once). "
                      "One `doing` line per group; when done, reply to each message with its own result.",
        "stop_block": "[Telegram] No Claude session is listening to Telegram. If you stop now, messages only get a 'queued' answer. {unread}"
                      "Run `python3 {tool} wait` with Bash run_in_background, then stop.",
        "stop_unread": "There are {n} unread message(s): read them with `list` and handle them first, then ",
        "resume_prompt": "[Telegram auto-resume] Handle the Telegram messages that arrived while no session was open: read them with "
                         "`python3 {tool} list --settle` (messages sent in a row come as one batch), ack each at once, group related ones into one task "
                         "and give independent groups to sub-agents that run at the same time, note what you start with `doing \"<one line>\"`, do what you can and answer with reply; when asked to make something, send the file with send-file. Do not run wait (this run ends "
                         "when done). If new messages arrive meanwhile, list again and handle them before ending.",
    },
}


# ---------------------------------------------------------------- basics

def _read(path: str) -> str:
    """@param path: file. @return: its stripped text."""
    with open(path) as f:
        return f.read().strip()


def _settings() -> Dict[str, Any]:
    """@return: settings.json over the defaults (a broken file falls back to the defaults)."""
    s = dict(DEFAULTS)
    try:
        with open(os.path.join(CFG, "settings.json")) as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    return s


def _t(key: str, **kw: Any) -> str:
    """@param key: message key. @param kw: format fields. @return: the message in the configured language."""
    lang = _settings().get("lang", "ko")
    return MSG.get(lang, MSG["en"])[key].format(**kw)


def _token() -> str:
    """@return: the bot token (never printed)."""
    return _read(os.path.join(CFG, "bot_token"))


def _chat() -> int:
    """@return: the one chat this inbox accepts."""
    return int(_read(os.path.join(CFG, "chat_id")))


def _api(method: str, params: Optional[Dict[str, Any]] = None, timeout: int = 70) -> Any:
    """
    Call the Bot API with form data.
    @param method: API method. @param params: form fields. @param timeout: seconds.
    @return: the result field. Raises RuntimeError on an API error.
    """
    data = urllib.parse.urlencode(params or {}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{_token()}/{method}", data=data)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = json.load(r)
    if not body.get("ok"):
        raise RuntimeError(f"{method}: {body.get('description')}")
    return body["result"]


def _say(text: str, reply_to: Optional[int] = None) -> None:
    """@param text: message. @param reply_to: message id to quote (optional)."""
    p: Dict[str, Any] = {"chat_id": _chat(), "text": text}
    if reply_to:
        p.update(reply_to_message_id=reply_to, allow_sending_without_reply="true")
    _api("sendMessage", p)


def _touch(path: str) -> None:
    """@param path: file whose mtime is set to now (created when missing)."""
    with open(path, "a"):
        os.utime(path, None)


def _write_json(path: str, rec: Dict[str, Any]) -> None:
    """@param path: target. @param rec: JSON record (written atomically)."""
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ---------------------------------------------------------------- the service

def _download(file_id: str, name: str) -> str:
    """
    Save a file you sent (photo, document) under files/.
    @param file_id: Telegram file id. @param name: suggested name. @return: local path.
    """
    info = _api("getFile", {"file_id": file_id})
    url = f"https://api.telegram.org/file/bot{_token()}/{info['file_path']}"
    safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in name)[:80] or "file"
    out = os.path.join(FILES, f"{int(time.time())}_{safe}")
    with urllib.request.urlopen(url, timeout=120) as r, open(out, "wb") as f:
        f.write(r.read())
    return out


def _save(u: Dict[str, Any]) -> None:
    """
    Write one message of your chat to inbox/<update_id>.json (atomic).
    @param u: the update.
    """
    m = u.get("message") or u.get("edited_message") or {}
    if (m.get("chat") or {}).get("id") != _chat():
        return
    rec = {"id": u["update_id"], "message_id": m.get("message_id"), "date": m.get("date"),
           "edited": "edited_message" in u, "text": m.get("text") or m.get("caption") or "", "files": []}
    try:
        if m.get("document"):
            d = m["document"]
            rec["files"].append(_download(d["file_id"], d.get("file_name") or "document"))
        if m.get("photo"):
            rec["files"].append(_download(m["photo"][-1]["file_id"], "photo.jpg"))
    except Exception as e:  # keep the text even when a download fails
        rec["files"].append(f"(download failed: {e})")
    tmp = os.path.join(INBOX, f".{uuid.uuid4().hex}")
    with open(tmp, "w") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(INBOX, f"{u['update_id']}.json"))


def poll() -> None:
    """The service loop: long-poll, answer chat commands, save, answer by session state; back off on errors."""
    off = int(_read(OFFSET)) if os.path.exists(OFFSET) else 0
    while True:
        try:
            _touch(HEARTBEAT)
            ups = _api("getUpdates", {"offset": off + 1 if off else 0, "timeout": 50,
                                      "allowed_updates": json.dumps(["message", "edited_message"])})
            for u in ups:
                m = u.get("message") or {}
                mine = (m.get("chat") or {}).get("id") == _chat()
                cmd = (m.get("text") or "").strip().split(" ")[0].split("@")[0].lower() if mine else ""
                if cmd in ("/status", "/help", "/start"):
                    _say(_status_text() if cmd == "/status" else _t("help"), m.get("message_id"))
                elif mine or u.get("edited_message"):
                    _save(u)
                    if mine:
                        _on_message(m.get("message_id"))
                off = u["update_id"]
                with open(OFFSET, "w") as f:
                    f.write(str(off))
        except (urllib.error.URLError, TimeoutError, OSError, RuntimeError, ValueError) as e:
            print(f"poll: {e}", file=sys.stderr, flush=True)
            time.sleep(15)


def _on_message(mid: Optional[int]) -> None:
    """
    Answer a new message by session state (see the module docstring).
    @param mid: the message id to quote.
    """
    if _waiting():
        return                       # a listening session acks it itself within seconds
    live = _sessions()
    busy = [x for x in live if x.get("state") == "busy" or x.get("headless")]
    if busy:                         # a turn is running: its Stop hook makes it read the inbox and re-arm wait
        extra = _t("queued_headless") if any(x.get("headless") for x in busy) else ""
        _say(_t("queued", extra=extra), mid)
        return
    started, why = _auto_resume()    # idle sessions at their prompt cannot be woken from outside
    if started:
        _say(_t("resumed_fork", n=len(live)) if live else _t("resumed"), mid)
    else:
        _say(_t("no_resume", why=why), mid)


# ---------------------------------------------------------------- sessions

def _comm(pid: int) -> str:
    """@param pid: process id. @return: its command name ("" when gone)."""
    try:
        return _read(f"/proc/{pid}/comm")
    except OSError:
        return ""


def _claude_pid() -> int:
    """@return: the pid of the Claude Code process this process runs under (walks the parents), 0 when none."""
    pid = os.getppid()
    for _ in range(12):
        if pid <= 1:
            return 0
        if _comm(pid) == "claude":
            return pid
        try:
            pid = int(_read(f"/proc/{pid}/stat").rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            return 0
    return 0


def _sessions() -> List[Dict[str, Any]]:
    """@return: the live Claude sessions' records (records of dead pids are removed)."""
    out = []
    for n in os.listdir(SESSIONS):
        p = os.path.join(SESSIONS, n)
        try:
            with open(p) as f:
                r = json.load(f)
            if _comm(int(r["pid"])) == "claude":
                out.append(r)
                continue
        except (OSError, ValueError, KeyError):
            pass
        try:
            os.remove(p)
        except OSError:
            pass
    return out


def _waiting() -> int:
    """@return: how many sessions are listening now (live `wait` pids in waiters/; dead ones are removed)."""
    n = 0
    for p in os.listdir(WAITERS):
        try:
            os.kill(int(p), 0)
            n += 1
        except (ValueError, ProcessLookupError, PermissionError):
            try:
                os.remove(os.path.join(WAITERS, p))
            except OSError:
                pass
    return n


def _heartbeat_ok() -> bool:
    """@return: the poll service ran within the last 3 minutes."""
    try:
        return time.time() - os.path.getmtime(HEARTBEAT) < 180
    except OSError:
        return False


def hook(event: str) -> int:
    """
    The Claude Code hook: register the session, show unread messages, and on Stop keep one session listening.
    @param event: SessionStart | UserPromptSubmit | Stop | SessionEnd. Reads the hook JSON from stdin.
    @return: exit code (always 0; a Stop block is printed as JSON).
    """
    try:
        h = json.load(sys.stdin)
    except ValueError:
        h = {}
    pid = _claude_pid()
    headless = os.environ.get("CTB_HEADLESS") == "1"
    if pid:
        p = os.path.join(SESSIONS, f"{pid}.json")
        if event == "SessionEnd":
            try:
                os.remove(p)
            except OSError:
                pass
        else:
            rec = _session_rec(pid)                  # merged: keeps doing / tasks / prompt across events
            state = "busy" if event == "UserPromptSubmit" or (event == "SessionStart" and headless) else "idle"
            rec.setdefault("started", int(time.time()))   # the session's place in /status (it never moves)
            if rec.get("state") != state or "since" not in rec:
                rec["since"] = int(time.time())      # minutes in this state, not since the last hook
            rec.update(pid=pid, session_id=h.get("session_id", "") or rec.get("session_id", ""),
                       cwd=h.get("cwd", "") or rec.get("cwd", ""), headless=headless, state=state)
            ptxt = " ".join(str(h.get("prompt") or "").split())
            if event == "UserPromptSubmit" and ptxt and not ptxt.startswith(("<", "[SYSTEM", "[Telegram]")):
                rec["prompt"] = ptxt[:160]           # what the person last asked this session in the terminal
                rec["prompt_at"] = int(time.time())   # a newer prompt than the `doing` line is what it works on now
            _write_json(p, rec)
            if h.get("session_id") and h.get("cwd") and not headless:   # a resume never moves the target
                _write_json(LAST, {"session_id": h["session_id"], "cwd": h["cwd"], "at": rec["since"]})
    if event in ("SessionStart", "UserPromptSubmit"):
        show(True)
    elif event == "Stop" and not headless and not h.get("stop_hook_active") and _heartbeat_ok() and not _waiting():
        n = len(_unread())
        print(json.dumps({"decision": "block", "reason": _t("stop_block", tool=SELF,
                                                             unread=_t("stop_unread", n=n) if n else "")},
                         ensure_ascii=False))
    return 0


def _session_rec(pid: int) -> Dict[str, Any]:
    """@param pid: claude pid. @return: that session's record ({} when none)."""
    try:
        with open(os.path.join(SESSIONS, f"{pid}.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _update_session(fn: Callable[[Dict[str, Any]], None]) -> bool:
    """
    Change the calling Claude session's record.
    @param fn: function(record) that edits it in place. @return: a session was found.
    """
    pid = _claude_pid()
    if not pid:
        return False
    rec = _session_rec(pid) or {"pid": pid, "state": "busy", "since": int(time.time())}
    fn(rec)
    _write_json(os.path.join(SESSIONS, f"{pid}.json"), rec)
    return True


def progress(did: str, now_: str, left: str) -> None:
    """
    Note what this session has done, works on now and has left (shown by /status as three lines).
    @param did: done so far. @param now_: in progress (the `doing` line). @param left: still to do. "" leaves one out.
    """
    t = int(time.time())
    clean = lambda v: " ".join(v.split())[:300]
    ok = _update_session(lambda r: r.update(did=clean(did), doing=clean(now_), left=clean(left), doing_at=t))
    print("noted" if ok else "not inside a Claude session")


def doing(text: str) -> None:
    """@param text: one line on what this session works on now ("" clears it), shown by /status."""
    ok = _update_session(lambda r: r.update(doing=" ".join(text.split())[:160], doing_at=int(time.time())))
    print("noted" if ok else "not inside a Claude session")


def _mark_task(i: str, text: str, done: bool) -> None:
    """
    Remember a Telegram message this session took (ack) or answered (reply) for /status; keeps the last 8.
    @param i: update id. @param text: the message text. @param done: answered.
    """
    def edit(r: Dict[str, Any]) -> None:
        old = next((t for t in r.get("tasks", []) if str(t.get("id")) == str(i)), {})
        ts = [t for t in r.get("tasks", []) if str(t.get("id")) != str(i)]
        ts.append({"id": int(i), "text": " ".join((text or old.get("text", "")).split())[:80],
                   "at": old.get("at", int(time.time())), "done": done})
        r["tasks"] = ts[-8:]
    _update_session(edit)


def _claude_bin() -> str:
    """@return: the claude executable ("" when not found)."""
    c = _settings().get("claude_bin") or ""
    if c and os.access(c, os.X_OK):
        return c
    for d in os.environ.get("PATH", "").split(os.pathsep) + [os.path.expanduser("~/.local/bin")]:
        p = os.path.join(d, "claude")
        if os.access(p, os.X_OK):
            return p
    return ""


def _auto_resume() -> Tuple[bool, str]:
    """
    Resume the last Claude session headless to handle the inbox (forked when that session is still open).
    @return: (started, reason when not).
    """
    s = _settings()
    if not s.get("autoresume", True):
        return False, _t("why_off")
    try:
        rp = int(_read(RESUME_PID))
        if _comm(rp) == "claude":
            return True, ""
        if time.time() - os.path.getmtime(RESUME_PID) < int(s.get("resume_gap_s", 600)):
            return False, _t("why_gap")
    except (OSError, ValueError):
        pass
    try:
        with open(LAST) as f:
            last = json.load(f)
    except (OSError, ValueError):
        return False, _t("why_none")
    claude = _claude_bin()
    if not claude:
        return False, _t("why_claude")
    open_now = any(x.get("session_id") == last["session_id"] and not x.get("headless") for x in _sessions())
    fork = ["--fork-session"] if open_now else []      # never two writers on one conversation
    log = open(RESUME_LOG, "a")
    log.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} resume {last['session_id']} in {last['cwd']} fork={bool(fork)}\n")
    log.flush()
    pr = subprocess.Popen([claude, "-p", "--resume", last["session_id"], *fork,
                           "--permission-mode", str(s.get("resume_permission_mode", "auto")), _t("resume_prompt", tool=SELF)],
                          cwd=last["cwd"] if os.path.isdir(last["cwd"]) else os.path.expanduser("~"),
                          stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                          env={**os.environ, "CTB_HEADLESS": "1"})
    with open(RESUME_PID, "w") as f:
        f.write(str(pr.pid))
    return True, ""


def _label(x: Dict[str, Any], live: List[Dict[str, Any]]) -> str:
    """
    A session's name in /status: its folder, with as many parent folders as it takes to tell it from the other live
    sessions (two checkouts named greneta-aeropyle-app both showed as "greneta-aeropyle-app").
    @param x: the session's record. @param live: all live records. @return: the name ("?" when no folder).
    """
    parts = [p for p in (x.get("cwd") or "").split("/") if p]
    if not parts:
        return "?"
    others = [[p for p in (o.get("cwd") or "").split("/") if p] for o in live if o is not x and o.get("cwd") != x.get("cwd")]
    n = 1
    while n < len(parts) and any(o[-n:] == parts[-n:] for o in others):
        n += 1
    return "/".join(parts[-n:])


def _status_text() -> str:
    """@return: the /status answer: sessions and what each works on, then the queue (one line per message), under 3900 chars."""
    live, w, unread = _sessions(), _waiting(), _unread()
    busy = [x for x in live if x.get("state") == "busy" or x.get("headless")]
    now = time.time()
    lines = [_t("st_head", svc=_t("st_ok") if _heartbeat_ok() else _t("st_down")),
             _t("st_counts", n=len(live), busy=len(busy), idle=len(live) - len(busy), w=w)]
    off = "" if _settings().get("autoresume", True) else _t("st_off")
    if not live:
        lines.append(_t("st_none") + off)
    elif not w and not busy:
        lines.append(_t("st_idle") + off)
    # numbered in the order the sessions started, so "[2]" names the same session from one /status to the next (it
    # was the order of their last state change: a session going idle moved and the owner's "the 2nd one" meant another)
    for k, x in enumerate(sorted(live, key=lambda r: (r.get("started", r.get("since", 0)), r.get("pid", 0))), 1):
        st = _t("headless") if x.get("headless") else _t("busy" if x.get("state") == "busy" else "idle")
        lines.append(_t("st_row", k=k, dir=_label(x, live), state=st, mins=int((now - x.get("since", now)) // 60)))
        # what it works on: its `doing` line while that is newer than its last terminal prompt or under 6 h old (a
        # `doing` noted days ago is not what it does now), and the last terminal prompt with its age under it
        d_at, p_at = x.get("doing_at", 0), x.get("prompt_at", 0)
        if x.get("doing") and (("prompt_at" in x and d_at >= p_at) or now - d_at < 6 * 3600):
            if x.get("did"):
                lines.append(_t("st_did", text=x["did"]))
            lines.append(_t("st_doing", text=x["doing"], mins=int((now - d_at) // 60)))
            if x.get("left"):
                lines.append(_t("st_next", text=x["left"]))
        if x.get("prompt"):
            lines.append(_t("st_prompt", text=x["prompt"][:100],
                            ago=_t("st_ago", mins=int((now - p_at) // 60)) if "prompt_at" in x else ""))
        tasks = x.get("tasks", [])
        stale = [t for t in tasks if not t.get("done") and now - t.get("at", now) > 12 * 3600]
        if stale:
            lines.append(_t("st_stale", n=len(stale)))
        for t in [t for t in tasks if not t.get("done") and t not in stale][-5:]:
            lines.append(_t("st_task", id=t["id"], at=time.strftime("%H:%M", time.localtime(t.get("at", 0))),
                            text=t.get("text", "")[:60]))
        done_t = [t for t in tasks if t.get("done")]
        if done_t:
            lines.append(_t("st_done", n=len(done_t), items=" / ".join(t.get("text", "")[:25] for t in done_t[-3:])))
    lines.append(_t("st_queue", n=len(unread)) + (":" if unread else ""))
    for r in unread[:10]:
        t = " ".join(r["text"].split())
        lines.append(f"  #{r['id']} {time.strftime('%H:%M', time.localtime(r['date'] or 0))} {t[:60]}{'…' if len(t) > 60 else ''}"
                     + (_t("st_files", n=len(r["files"])) if r["files"] else ""))
    if len(unread) > 10:
        lines.append(_t("st_more", n=len(unread) - 10))
    out = "\n".join(lines)
    if len(out) < 3900:
        return out
    cut = _t("st_cut")
    return out[:3899 - len(cut)] + cut


# ---------------------------------------------------------------- the inbox

def _unread() -> List[Dict[str, Any]]:
    """@return: unread records, oldest first."""
    out = []
    for n in sorted(os.listdir(INBOX), key=lambda s: int(s.split(".")[0]) if s[0].isdigit() else 0):
        if n.endswith(".json") and not n.startswith("."):
            with open(os.path.join(INBOX, n)) as f:
                out.append(json.load(f))
    return out


def show(brief: bool) -> int:
    """@param brief: one line each, silent when empty. @return: count."""
    rs = _unread()
    if brief:
        if rs:
            print(_t("hook_unread", n=len(rs), tool=SELF))
            for r in rs:
                t = r["text"].replace("\n", " ")
                print(f"  #{r['id']} {time.strftime('%m-%d %H:%M', time.localtime(r['date'] or 0))} "
                      f"{t[:120]}{' …' if len(t) > 120 else ''}{' [+%d file(s)]' % len(r['files']) if r['files'] else ''}")
        return len(rs)
    if len(rs) > 1:
        print(_t("batch_note", n=len(rs)))
    for r in rs:
        print(f"--- #{r['id']} {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['date'] or 0))}"
              f"{' (edited)' if r['edited'] else ''}")
        print(r["text"])
        for p in r["files"]:
            print(f"  file: {p}")
    if not rs:
        print("(no unread messages)")
    return len(rs)


def _unread_ids() -> List[str]:
    """@return: the ids of the unread messages (file names only, cheap)."""
    return sorted(n for n in os.listdir(INBOX) if n.endswith(".json") and not n.startswith("."))


def settle(quiet_s: Optional[float] = None, max_s: Optional[float] = None,
           sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.monotonic) -> int:
    """
    Hold while messages keep arriving, so a burst reaches Claude as one batch.
    @param quiet_s: hand over once no new message came for this long (default settings batch_quiet_s).
    @param max_s: never hold longer than this (default settings batch_max_s).
    @param sleep: sleep function (tests pass a fake). @param now: monotonic clock (tests pass a fake).
    @return: how many messages are unread when it returns.
    """
    s = _settings()
    quiet = float(s.get("batch_quiet_s", 20) if quiet_s is None else quiet_s)
    cap = float(s.get("batch_max_s", 90) if max_s is None else max_s)
    start = last = now()
    seen = _unread_ids()
    while seen and now() - last < quiet and now() - start < cap:
        sleep(1)
        ids = _unread_ids()
        if not ids:
            return 0                                      # another session took them
        if set(ids) - set(seen):
            last = now()                                  # a new message: the batch is still growing
        seen = ids
    return len(seen)


def wait() -> None:
    """Block until an unread message exists (cheap directory check every 5 s), let the batch settle, then print it."""
    me = os.path.join(WAITERS, str(os.getpid()))
    with open(me, "w") as f:
        f.write(str(_claude_pid()))
    try:
        while True:
            while not _unread():
                time.sleep(5)
            if settle():
                break
    finally:
        os.remove(me)
    show(False)


def reply(i: str, text: str) -> None:
    """
    Answer one message as a Telegram reply (quoted), wherever it is (inbox or done).
    @param i: update id. @param text: the answer.
    """
    for d in (INBOX, DONE):
        p = os.path.join(d, f"{i}.json")
        if os.path.exists(p):
            with open(p) as f:
                r = json.load(f)
            _say(text, r["message_id"])
            if d == DONE and not _acking:
                _mark_task(i, r.get("text", ""), True)     # a result answer: the task is done
            print(f"#{i}: replied")
            return
    print(f"#{i}: unknown")


_acking = False   # True while ack() sends its courtesy reply (that reply does not finish the task)


def ack(ids: List[str], text: str) -> None:
    """
    Mark messages read: answer each with a reply, move the record to done/ (the chat message stays) and note it as an
    open task of the calling session (/status).
    @param ids: update ids. @param text: the reply text.
    """
    global _acking
    for i in ids:
        src = os.path.join(INBOX, f"{i}.json")
        if not os.path.exists(src):
            print(f"#{i}: not in the inbox")
            continue
        _acking = True
        try:
            reply(i, text)
        except Exception as e:  # the record still moves: the reply is a courtesy, not the state
            print(f"#{i}: reply failed ({e})")
        finally:
            _acking = False
        with open(src) as f:
            msg = json.load(f).get("text", "")
        os.replace(src, os.path.join(DONE, f"{i}.json"))
        _mark_task(i, msg, False)                         # this session took it: /status shows it in progress
        print(f"#{i}: read")


def send_file(path: str, cap: str) -> None:
    """@param path: file to send. @param cap: caption (may be empty)."""
    boundary = uuid.uuid4().hex
    with open(path, "rb") as f:
        blob = f.read()
    parts = [f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{_chat()}\r\n".encode()]
    if cap:
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{cap}\r\n".encode())
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"document\"; filename=\"{os.path.basename(path)}\"\r\n"
                 f"Content-Type: application/octet-stream\r\n\r\n".encode() + blob + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    req = urllib.request.Request(f"https://api.telegram.org/bot{_token()}/sendDocument", data=b"".join(parts),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=600) as r:
        print("sent" if json.load(r).get("ok") else "failed")


def main(argv: List[str]) -> int:
    """@param argv: arguments. @return: exit code."""
    for d in (INBOX, DONE, FILES, WAITERS, SESSIONS):
        os.makedirs(d, mode=0o700, exist_ok=True)
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "poll":
        poll()
    elif cmd == "list":
        if "--settle" in argv:
            settle()
        show("--brief" in argv)
    elif cmd == "wait":
        wait()
    elif cmd == "status":
        print(_status_text())
    elif cmd == "progress":
        a = (argv[2:] + ["", "", ""])[:3]
        progress(a[0], a[1], a[2])
    elif cmd == "doing":
        doing(" ".join(argv[2:]))
    elif cmd == "hook" and len(argv) > 2:
        return hook(argv[2])
    elif cmd == "ack" and len(argv) > 2:
        ids = [a for a in argv[2:] if a.isdigit()]
        ack(ids, " ".join(a for a in argv[2:] if not a.isdigit()) or _t("ack"))
    elif cmd == "reply" and len(argv) > 3:
        reply(argv[2], " ".join(argv[3:]))
    elif cmd == "send" and len(argv) > 2:
        _say(" ".join(argv[2:]))
        print("sent")
    elif cmd == "send-file" and len(argv) > 2:
        send_file(argv[2], " ".join(argv[3:]))
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
