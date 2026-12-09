#!/usr/bin/env python3
"""
test_bridge.py -- offline tests of the bridge's decisions (no Telegram, no claude): how a message is answered in each
session state, the Stop hook, session registration, the inbox, task tracking and /status. Run: python3 tests/test_bridge.py
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def _j(path: str) -> dict:
    """@param path: JSON file. @return: its content."""
    with open(path) as f:
        return json.load(f)


def load(tmp: str):
    """@param tmp: scratch root (config + data). @return: the bridge module bound to it."""
    os.environ["CTB_CONFIG_DIR"] = os.path.join(tmp, "cfg")
    os.environ["CTB_DATA_DIR"] = os.path.join(tmp, "data")
    spec = importlib.util.spec_from_file_location("ctb", os.path.join(HERE, "..", "claude_telegram_bot.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    os.makedirs(m.CFG, exist_ok=True)
    for d in (m.INBOX, m.DONE, m.FILES, m.WAITERS, m.SESSIONS):
        os.makedirs(d, exist_ok=True)
    with open(os.path.join(m.CFG, "settings.json"), "w") as f:
        json.dump({"lang": "en"}, f)
    return m


class Answers(unittest.TestCase):
    """The service's answer to a new message, per session state."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.m = load(self.tmp.name)
        self.said = []
        self.m._say = lambda text, mid=None: self.said.append(text)
        self.resumed = 0

        def fake_resume():
            self.resumed += 1
            return True, ""
        self.m._auto_resume = fake_resume

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def answer(self, waiting: int, live: list) -> None:
        self.m._waiting = lambda: waiting
        self.m._sessions = lambda: live
        self.m._on_message(1)

    def test_listening_session_answers_itself(self) -> None:
        self.answer(1, [{"state": "busy"}])
        self.assertEqual(self.said, []); self.assertEqual(self.resumed, 0)

    def test_busy_session_queues(self) -> None:
        self.answer(0, [{"state": "busy"}])
        self.assertIn("queued", self.said[0]); self.assertEqual(self.resumed, 0)

    def test_idle_sessions_resume_a_copy(self) -> None:
        self.answer(0, [{"state": "idle"}, {"state": "idle"}])
        self.assertEqual(self.resumed, 1); self.assertIn("2 open sessions", self.said[0])

    def test_no_session_resumes(self) -> None:
        self.answer(0, [])
        self.assertEqual(self.resumed, 1); self.assertIn("resumed automatically", self.said[0])


class Hooks(unittest.TestCase):
    """Session registration and the Stop hook."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.m = load(self.tmp.name)
        self.m._claude_pid = lambda: os.getpid()
        self.m._comm = lambda pid: "claude"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_hook(self, event: str, payload: dict) -> str:
        out, old_in, old_out = io.StringIO(), sys.stdin, sys.stdout
        sys.stdin, sys.stdout = io.StringIO(json.dumps(payload)), out
        try:
            self.m.hook(event)
        finally:
            sys.stdin, sys.stdout = old_in, old_out
        return out.getvalue()

    def rec(self) -> dict:
        """@return: this test session's record."""
        return _j(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"))

    def test_prompt_is_stored_and_system_prompts_are_skipped(self) -> None:
        self.run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": "/", "prompt": "  fix\n the   build " + "x" * 300})
        self.assertTrue(self.rec()["prompt"].startswith("fix the build x"))
        self.assertEqual(len(self.rec()["prompt"]), 160)
        for p in ("<task-notification>done", "[SYSTEM] note", "[Telegram] 1 unread"):
            self.run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": "/", "prompt": p})
            self.assertTrue(self.rec()["prompt"].startswith("fix the build"))

    def test_state_merge_keeps_doing_and_tasks(self) -> None:
        self.run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": "/"})
        since = self.rec()["since"]
        out, old = io.StringIO(), sys.stdout
        sys.stdout = out
        try:
            self.m.doing("  write   the report ")
        finally:
            sys.stdout = old
        self.m._mark_task("5", "make a pdf", False)
        rec = self.rec()
        rec["since"] = since - 600
        self.m._write_json(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"), rec)
        self.run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": "/"})   # same state: since stays
        self.assertEqual(self.rec()["since"], since - 600)
        self.run_hook("Stop", {"session_id": "s1", "cwd": "/", "stop_hook_active": True})
        rec = self.rec()
        self.assertEqual(rec["state"], "idle"); self.assertGreater(rec["since"], since - 600)
        self.assertEqual(rec["doing"], "write the report"); self.assertEqual(rec["tasks"][0]["id"], 5)
        self.assertEqual(rec["session_id"], "s1")

    def test_tasks_keep_the_last_eight(self) -> None:
        for i in range(12):
            self.m._mark_task(str(i), f"t{i}", False)
        self.assertEqual([t["id"] for t in self.rec()["tasks"]], list(range(4, 12)))

    def test_prompt_marks_busy_and_records_the_resume_target(self) -> None:
        self.run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": self.tmp.name})
        rec = _j(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"))
        self.assertEqual(rec["state"], "busy")
        self.assertEqual(_j(self.m.LAST)["session_id"], "s1")

    def test_headless_run_does_not_move_the_resume_target(self) -> None:
        self.run_hook("UserPromptSubmit", {"session_id": "s1", "cwd": self.tmp.name})
        os.environ["CTB_HEADLESS"] = "1"
        try:
            self.run_hook("SessionStart", {"session_id": "fork", "cwd": "/"})
        finally:
            del os.environ["CTB_HEADLESS"]
        self.assertEqual(_j(self.m.LAST)["session_id"], "s1")

    def test_stop_blocks_when_nobody_listens(self) -> None:
        self.m._heartbeat_ok = lambda: True
        self.m._waiting = lambda: 0
        out = json.loads(self.run_hook("Stop", {"session_id": "s1", "cwd": "/"}))
        self.assertEqual(out["decision"], "block"); self.assertIn("wait", out["reason"])

    def test_stop_passes_when_someone_listens_or_already_blocked(self) -> None:
        self.m._heartbeat_ok = lambda: True
        self.m._waiting = lambda: 1
        self.assertEqual(self.run_hook("Stop", {}), "")
        self.m._waiting = lambda: 0
        self.assertEqual(self.run_hook("Stop", {"stop_hook_active": True}), "")

    def test_stop_passes_when_the_service_is_down(self) -> None:
        self.m._heartbeat_ok = lambda: False
        self.m._waiting = lambda: 0
        self.assertEqual(self.run_hook("Stop", {}), "")

    def test_session_end_removes_the_record(self) -> None:
        self.run_hook("SessionStart", {"session_id": "s1", "cwd": "/"})
        self.run_hook("SessionEnd", {"session_id": "s1"})
        self.assertEqual(os.listdir(self.m.SESSIONS), [])


class Inbox(unittest.TestCase):
    """ack moves a record to done/ and still works when the courtesy reply fails."""

    def test_ack_moves_even_if_the_reply_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = load(tmp)
            with open(os.path.join(m.INBOX, "7.json"), "w") as f:
                json.dump({"id": 7, "message_id": 70, "date": 0, "edited": False, "text": "hi", "files": []}, f)

            def boom(*a, **k):
                raise RuntimeError("offline")
            m._say = boom
            m._claude_pid = lambda: 0          # not inside a session: no task record, whatever runs the test
            out, old = io.StringIO(), sys.stdout
            sys.stdout = out
            try:
                m.ack(["7"], "ok")
            finally:
                sys.stdout = old
            self.assertTrue(os.path.exists(os.path.join(m.DONE, "7.json")))
            self.assertEqual(m._unread(), [])


class Tasks(unittest.TestCase):
    """ack opens a task of the calling session, a later reply closes it, and /status shows it."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.m = load(self.tmp.name)
        self.m._claude_pid = lambda: os.getpid()
        self.m._comm = lambda pid: "claude"
        self.m._waiting = lambda: 0
        self.m._heartbeat_ok = lambda: True
        self.said = []
        self.m._say = lambda text, mid=None: self.said.append(text)
        self.out, self.old = io.StringIO(), sys.stdout
        sys.stdout = self.out

    def tearDown(self) -> None:
        sys.stdout = self.old
        self.tmp.cleanup()

    def msg(self, i: int, text: str, files: int = 0) -> None:
        with open(os.path.join(self.m.INBOX, f"{i}.json"), "w") as f:
            json.dump({"id": i, "message_id": i * 10, "date": 0, "edited": False, "text": text,
                       "files": [f"/f{k}" for k in range(files)]}, f)

    def tasks(self) -> list:
        return _j(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"))["tasks"]

    def test_ack_opens_a_task_and_reply_closes_it(self) -> None:
        self.msg(7, "make a\n chart")
        self.m.ack(["7"], "ok")
        self.assertEqual(self.tasks(), [{"id": 7, "text": "make a chart", "at": self.tasks()[0]["at"], "done": False}])
        self.m.reply("7", "here it is")
        self.assertTrue(self.tasks()[0]["done"]); self.assertEqual(self.tasks()[0]["text"], "make a chart")
        self.assertEqual(self.said, ["ok", "here it is"])

    def test_status_shows_doing_open_task_and_each_unread_message(self) -> None:
        self.m.doing("porting the status page")
        self.msg(7, "first job")
        self.m.ack(["7"], "ok")
        self.msg(8, "second job", files=2)
        self.msg(9, "third job")
        st = self.m._status_text()
        self.assertIn("Now: porting the status page", st)
        self.assertIn("Working on #7", st); self.assertIn("first job", st)
        self.assertIn("Queue (unread messages) 2:", st)
        self.assertEqual(len([ln for ln in st.splitlines() if ln.startswith("  #8 ") or ln.startswith("  #9 ")]), 2)
        self.assertIn("[+2 file(s)]", st)
        self.assertIn("Claude sessions 1 — busy 1", st)

    def test_status_falls_back_to_the_terminal_prompt(self) -> None:
        self.m._write_json(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"),
                           {"pid": os.getpid(), "cwd": "/w/proj", "state": "idle", "since": 0, "prompt": "refactor x"})
        st = self.m._status_text()
        self.assertIn("refactor x", st); self.assertIn("Last prompt (terminal", st); self.assertIn("[1] proj", st)

    def test_numbers_follow_the_start_not_the_last_state_change(self) -> None:
        live = [{"pid": 1, "cwd": "/a", "state": "idle", "since": 900, "started": 10},
                {"pid": 2, "cwd": "/b", "state": "busy", "since": 100, "started": 20}]
        self.m._sessions = lambda: live
        st = self.m._status_text()
        self.assertIn("[1] a", st); self.assertIn("[2] b", st)

    def test_progress_shows_done_now_and_left(self) -> None:
        self.m._claude_pid = lambda: os.getpid()
        out, old = io.StringIO(), sys.stdout
        sys.stdout = out
        try:
            self.m.progress("built  the page", "testing it", "ship")
        finally:
            sys.stdout = old
        st = self.m._status_text()
        i, j, k = st.index("Done: built the page"), st.index("Now: testing it"), st.index("Left: ship")
        self.assertLess(i, j); self.assertLess(j, k)

    def test_two_checkouts_with_one_folder_name_are_told_apart(self) -> None:
        live = [{"pid": 1, "cwd": "/a/Close-Beta/app", "state": "busy", "since": 0},
                {"pid": 2, "cwd": "/b/Codes/app", "state": "busy", "since": 1},
                {"pid": 3, "cwd": "/c/other", "state": "idle", "since": 2}]
        self.m._sessions = lambda: live
        st = self.m._status_text()
        self.assertIn("[1] Close-Beta/app", st); self.assertIn("[2] Codes/app", st); self.assertIn("[3] other", st)

    def test_a_newer_terminal_prompt_wins_over_an_old_doing_line(self) -> None:
        now = int(__import__("time").time())
        rec = {"pid": os.getpid(), "cwd": "/w/proj", "state": "busy", "since": now, "doing": "old telegram job",
               "doing_at": now - 7200, "prompt": "new terminal job", "prompt_at": now - 60,
               "tasks": [{"id": 1, "text": "ancient", "at": now - 20 * 3600, "done": False},
                         {"id": 2, "text": "fresh", "at": now - 60, "done": False}]}
        self.m._write_json(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"), rec)
        st = self.m._status_text()
        self.assertIn("new terminal job", st); self.assertIn("old telegram job", st)   # 2 h old: still shown
        rec["doing_at"] = now - 8 * 3600
        self.m._write_json(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"), rec)
        st = self.m._status_text()
        self.assertIn("new terminal job", st); self.assertNotIn("old telegram job", st)
        self.assertIn("1 old message(s) never answered", st); self.assertIn("fresh", st); self.assertNotIn("ancient", st)
        rec["doing_at"] = now
        self.m._write_json(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"), rec)
        self.assertIn("Now: old telegram job", self.m._status_text())
        # a record from before prompt_at: a doing line older than 6 h gives way to the prompt
        del rec["prompt_at"]; rec["doing_at"] = now - 7 * 3600
        self.m._write_json(os.path.join(self.m.SESSIONS, f"{os.getpid()}.json"), rec)
        st = self.m._status_text()
        self.assertIn("Last prompt (terminal): new terminal job", st); self.assertNotIn("old telegram job", st)

    def test_status_lists_at_most_ten_unread(self) -> None:
        for i in range(1, 14):
            self.msg(i, f"job {i}")
        st = self.m._status_text()
        self.assertEqual(len([ln for ln in st.splitlines() if ln.startswith("  #")]), 10)
        self.assertIn("… 3 more", st)

    def test_status_is_capped_under_3900_chars(self) -> None:
        for k in range(40):
            self.m._write_json(os.path.join(self.m.SESSIONS, f"{100000 + k}.json"),
                               {"pid": 100000 + k, "cwd": "/w/" + "d" * 60, "state": "busy", "since": k,
                                "doing": "y" * 160, "doing_at": 0,
                                "tasks": [{"id": j, "text": "z" * 80, "at": 0, "done": j % 2 == 0} for j in range(8)]})
        st = self.m._status_text()
        self.assertLess(len(st), 3900); self.assertTrue(st.endswith("…(cut)"))

    def test_doing_outside_a_session_says_so(self) -> None:
        self.m._claude_pid = lambda: 0
        self.m.doing("x")
        self.assertIn("not inside a Claude session", self.out.getvalue())

    def test_korean_status_uses_the_korean_table(self) -> None:
        with open(os.path.join(self.m.CFG, "settings.json"), "w") as f:
            json.dump({"lang": "ko"}, f)
        self.m.doing("작업")
        self.msg(3, "hi")
        st = self.m._status_text()
        self.assertIn("지금: 작업", st); self.assertIn("큐(안 읽은 메시지) 1건:", st)

    def test_every_message_key_exists_in_both_languages(self) -> None:
        self.assertEqual(set(self.m.MSG["ko"]), set(self.m.MSG["en"]))


class Batches(unittest.TestCase):
    """Messages sent in a row reach Claude as one batch, with the grouping note when there is more than one."""

    @staticmethod
    def _msg(m, i: int, text: str = "hi") -> None:
        with open(os.path.join(m.INBOX, f"{i}.json"), "w") as f:
            json.dump({"id": i, "message_id": i * 10, "date": 0, "edited": False, "text": text, "files": []}, f)

    def test_settle_waits_for_the_burst_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = load(tmp)
            self._msg(m, 1)
            clock = [0.0]
            arrivals = {3: 2, 8: 3}                        # second 3: message 2, second 8: message 3

            def sleep(d: float) -> None:
                clock[0] += d
                if int(clock[0]) in arrivals:
                    self._msg(m, arrivals.pop(int(clock[0])))
            n = m.settle(quiet_s=5, max_s=60, sleep=sleep, now=lambda: clock[0])
            self.assertEqual(n, 3)
            self.assertEqual(clock[0], 13.0)               # 5 s of quiet after the last arrival at 8 s

    def test_settle_never_holds_past_the_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = load(tmp)
            self._msg(m, 1)
            clock = [0.0]
            k = [100]

            def sleep(d: float) -> None:                   # a new message every second, forever
                clock[0] += d
                k[0] += 1
                self._msg(m, k[0])
            m.settle(quiet_s=5, max_s=12, sleep=sleep, now=lambda: clock[0])
            self.assertEqual(clock[0], 12.0)

    def test_settle_returns_zero_when_another_session_took_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = load(tmp)
            self._msg(m, 1)
            clock = [0.0]

            def sleep(d: float) -> None:
                clock[0] += d
                os.remove(os.path.join(m.INBOX, "1.json"))
            self.assertEqual(m.settle(quiet_s=5, max_s=60, sleep=sleep, now=lambda: clock[0]), 0)

    def test_a_batch_comes_with_the_grouping_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = load(tmp)
            for i in (1, 2):
                self._msg(m, i, f"task {i}")
            out, old = io.StringIO(), sys.stdout
            sys.stdout = out
            try:
                m.show(False)
            finally:
                sys.stdout = old
            self.assertIn("sub-agent", out.getvalue())
            self.assertIn("task 2", out.getvalue())

    def test_one_message_has_no_note(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            m = load(tmp)
            self._msg(m, 1, "only")
            out, old = io.StringIO(), sys.stdout
            sys.stdout = out
            try:
                m.show(False)
            finally:
                sys.stdout = old
            self.assertNotIn("sub-agent", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
