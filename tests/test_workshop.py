"""Unit tests: python3 -m unittest discover -s tests"""

import json
import os
import signal
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_workshop import discovery, files, skills  # noqa: E402
from agent_workshop.service import WAIT_PROMPT, Workshop, UserError  # noqa: E402
from agent_workshop.discovery import CLOSED, DONE, IN_PROGRESS, NEEDS_INPUT, Transcript, classify  # noqa: E402
from agent_workshop.service import Workshop, UserError  # noqa: E402


class JsonStoreStub:
    def read(self):
        return {}

    def update(self, fn):
        fn({})


def ev(kind, content, **kw):
    msg = {"role": kind, "content": content}
    msg.update(kw.pop("msg", {}))
    return {"type": kind, "timestamp": "2026-10-30T10:00:00Z", "sessionId": "s1", "cwd": "/w", "gitBranch": "feat", "message": msg, **kw}


def usage(i=10, o=5, cr=100, cw=0):
    return {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": cr, "cache_creation_input_tokens": cw}


class TranscriptTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "s1.jsonl"

    def tearDown(self):
        self.dir.cleanup()

    def write(self, *events, partial=""):
        with self.path.open("a") as f:
            for e in events:
                f.write(json.dumps(e) + "\n")
            f.write(partial)

    def test_summary_and_usage_dedup(self):
        a = {"id": "m1", "model": "claude-x", "usage": usage(), "stop_reason": "end_turn"}
        self.write(
            {"type": "ai-title", "aiTitle": "Fix the bug"},
            ev("user", "please fix"),
            ev("assistant", [{"type": "thinking", "thinking": "."}], msg=a),
            ev("assistant", [{"type": "text", "text": "done"}], msg=a),  # same API message: count once
        )
        t = Transcript(self.path)
        t.refresh()
        self.assertEqual(t.title, "Fix the bug")
        self.assertEqual(t.first_prompt, "please fix")
        self.assertEqual(t.model, "claude-x")
        self.assertEqual(t.branch, "feat")
        self.assertEqual(t.context_tokens, 110)
        self.assertEqual(t.last_kind, "assistant_text")
        day = next(iter(t.tokens_by_day.values()))
        self.assertEqual(day["claude-x"]["output"], 5)
        self.assertEqual(sum(t.prompts_by_day.values()), 1)

    def test_incremental_with_partial_line(self):
        line = json.dumps(ev("user", "first"))
        self.write(partial=line[:20])
        t = Transcript(self.path)
        t.refresh()
        self.assertEqual(t.first_prompt, "")
        with self.path.open("a") as f:
            f.write(line[20:] + "\n")
        t.refresh()
        self.assertEqual(t.first_prompt, "first")
        self.write(ev("user", "second"))
        t.refresh()
        self.assertEqual(t.last_prompt, "second")
        self.assertEqual(sum(t.prompts_by_day.values()), 2)

    def test_question_menu_is_read_off_the_screen(self):
        from agent_workshop.discovery import screen_question
        screen = "←  ☐ Fruits  ✔ Submit  →\n\nWhich fruit?\n\n❯ 1. [ ] Apple\n       Crunchy.\n  2. [ ] Banana\n  3. [ ] Cherry\n\n  Enter to select\n"
        q = screen_question(screen)
        self.assertEqual(q["text"], "Which fruit?")
        self.assertTrue(q["questions"][0]["multi"])
        self.assertEqual([o["label"] for o in q["questions"][0]["options"]], ["Apple", "Banana", "Cherry"])
        self.assertEqual(q["questions"][0]["options"][0]["description"], "Crunchy.")
        self.assertIsNone(screen_question("nothing to answer here"))

    def test_pending_tools_and_questions(self):
        ask = {"type": "tool_use", "id": "t1", "name": "AskUserQuestion", "input": {"questions": [{"question": "Which DB?", "options": [{"label": "Postgres"}, {"label": "SQLite"}]}]}}
        self.write(ev("user", "go"), ev("assistant", [ask], msg={"id": "m1", "stop_reason": "tool_use"}))
        t = Transcript(self.path)
        t.refresh()
        q = t.pending_question()
        self.assertEqual(q["kind"], "question")
        self.assertEqual(q["options"], ["Postgres", "SQLite"])
        self.assertEqual(q["questions"], [{"text": "Which DB?", "header": "", "multi": False, "options": [{"label": "Postgres", "description": ""}, {"label": "SQLite", "description": ""}]}])
        self.write(ev("user", [{"type": "tool_result", "tool_use_id": "t1", "content": "Postgres"}]))
        t.refresh()
        self.assertIsNone(t.pending_question())
        self.assertEqual(sum(t.prompts_by_day.values()), 1)  # tool results are not prompts

    def test_sidechain_and_meta_ignored(self):
        self.write(ev("user", "real"), ev("user", "sub", isSidechain=True), ev("user", "meta", isMeta=True))
        t = Transcript(self.path)
        t.refresh()
        self.assertEqual(t.last_prompt, "real")

    def test_compaction_summary_is_not_a_prompt(self):
        summary = "This session is being continued from a previous conversation that ran out of context."
        self.write(
            ev("user", "real"),
            ev("user", summary, isCompactSummary=True, isVisibleInTranscriptOnly=True),
            ev("user", summary),  # older transcripts carry no flag, only the wording
        )
        t = Transcript(self.path)
        t.refresh()
        self.assertEqual(t.last_prompt, "real")
        self.assertNotIn("continued from a previous", t.prompt_text)
        self.assertEqual(sum(t.prompts_by_day.values()), 1)

    def test_pasted_message_is_a_prompt(self):
        pasted = '  <pasted_content id="6479"> okay there are a few things I want to change </pasted_content>'
        self.assertTrue(discovery.is_human_prompt(ev("user", pasted)))
        self.assertFalse(discovery.is_human_prompt(ev("user", "<local-command-stdout>ok</local-command-stdout>")))
        self.write(ev("user", "first"), ev("user", pasted))
        t = Transcript(self.path)
        t.refresh()
        self.assertEqual(sum(t.prompts_by_day.values()), 2)


class ClassifyTest(unittest.TestCase):
    def t(self, last_kind="assistant_text", pending=None, updated=None):
        t = Transcript(Path("/dev/null"))
        t.last_kind, t.last_stop = last_kind, "end_turn"
        t.updated = updated if updated is not None else time.time()
        t.pending = pending or {}
        return t

    def test_buckets(self):
        now = time.time()
        self.assertEqual(classify(self.t(), None, None, now)[0], CLOSED)
        self.assertEqual(classify(self.t(), {"status": "busy"}, None, now)[0], IN_PROGRESS)
        self.assertEqual(classify(self.t(), {"status": "idle"}, None, now)[0], DONE)
        self.assertEqual(classify(self.t(), {"status": "waiting_for_input"}, None, now)[0], NEEDS_INPUT)

    def test_permission_prompt_on_screen(self):
        b, q = classify(self.t(), {"status": "idle"}, "Bash: ls\nDo you want to proceed?\n❯ 1. Yes", time.time())
        self.assertEqual(b, NEEDS_INPUT)
        self.assertTrue(q["text"])

    def test_pending_tool_while_not_busy(self):
        now = time.time()
        pend = {"x": {"name": "Bash", "input": {"command": "rm -rf /tmp/x"}, "ts": now - 10}}
        b, q = classify(self.t("assistant_tool", pend), {"status": "idle"}, None, now)
        self.assertEqual(b, NEEDS_INPUT)
        self.assertIn("rm -rf", q["detail"])
        # While busy, a pending tool is just a running tool.
        self.assertEqual(classify(self.t("assistant_tool", pend), {"status": "busy"}, None, now)[0], IN_PROGRESS)

    def test_herdr_state_wins_but_questions_outrank_it(self):
        now = time.time()
        live = {"status": "idle"}
        self.assertEqual(classify(self.t(), live, None, now, "working")[0], IN_PROGRESS)
        self.assertEqual(classify(self.t(), live, None, now, "blocked")[0], NEEDS_INPUT)
        self.assertEqual(classify(self.t(), {"status": "busy"}, None, now, "done")[0], DONE)
        ask = {"x": {"name": "AskUserQuestion", "input": {"questions": [{"question": "Which?", "options": []}]}, "ts": now}}
        self.assertEqual(classify(self.t("assistant_tool", ask), live, None, now, "idle")[0], NEEDS_INPUT)
        # "unknown" falls back to the screen and transcript.
        b, _ = classify(self.t(), live, "Do you want to proceed?\n❯ 1. Yes", now, "unknown")
        self.assertEqual(b, NEEDS_INPUT)
        self.assertEqual(classify(self.t(), None, None, now, "working")[0], CLOSED)

    def test_pane_for_pid_walks_ancestors(self):
        from agent_workshop.mux import Mux
        panes = [{"pane_id": "w1:p2", "pids": [500, 400]}, {"pane_id": "%1", "pids": [900]}]
        self.assertEqual(Mux.pane_for_pid(700, panes, {700: 650, 650: 400})["pane_id"], "w1:p2")
        self.assertEqual(Mux.pane_for_pid(901, panes, {901: 900})["pane_id"], "%1")
        self.assertIsNone(Mux.pane_for_pid(42, panes, {42: 1}))


class FilesTest(unittest.TestCase):
    def test_safe_path(self):
        with tempfile.TemporaryDirectory() as d:
            os.mkdir(os.path.join(d, "a"))
            self.assertEqual(files.safe_path(d, "a"), Path(d).resolve() / "a")
            for bad in ("../etc", "a/../../x", "/../../etc/passwd"):
                with self.assertRaises(PermissionError):
                    files.safe_path(d, bad)
            os.symlink("/etc", os.path.join(d, "link"))
            with self.assertRaises(PermissionError):
                files.safe_path(d, "link/passwd")


class PasteTest(unittest.TestCase):
    def test_saves_image_outside_the_repo(self):
        import io
        with tempfile.TemporaryDirectory() as home:
            os.environ["AGENT_WORKSHOP_HOME"] = home
            path = files.save_paste(io.BytesIO(b"\x89PNGdata"), 8, "image/png")
            self.assertTrue(os.path.isabs(path))
            self.assertTrue(path.startswith(str(Path(home).resolve() / "pastes")))
            self.assertTrue(path.endswith(".png"))
            self.assertEqual(Path(path).read_bytes(), b"\x89PNGdata")
            self.assertNotEqual(path, files.save_paste(io.BytesIO(b"x"), 1, "image/png"))

    def test_refuses_non_images_and_big_files(self):
        import io
        with tempfile.TemporaryDirectory() as home:
            os.environ["AGENT_WORKSHOP_HOME"] = home
            with self.assertRaises(ValueError):
                files.save_paste(io.BytesIO(b"x"), 1, "text/html")
            with self.assertRaises(ValueError):
                files.save_paste(io.BytesIO(b""), files.MAX_UPLOAD + 1, "image/png")


class SkillsTest(unittest.TestCase):
    def test_install_uninstall_and_refuse_real_dirs(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as repo:
            os.environ["AGENT_WORKSHOP_CLAUDE_HOME"] = home
            skills.OTHER_AGENT_DIRS = []  # never touch the real ~/.codex etc.
            sk = Path(repo) / ".claude" / "skills" / "ship-pr"
            sk.mkdir(parents=True)
            (sk / "SKILL.md").write_text("---\nname: ship-pr\ndescription: Ship it\nflow: true\n---\nbody\n")
            ws = [{"name": "mono", "path": repo}]
            data = skills.scan(ws)
            s = data["repos"][0]["shared"][0]
            self.assertTrue(s["flow"])
            self.assertFalse(s["installed"])
            skills.install(ws, "mono", "ship-pr")
            self.assertTrue(skills.scan(ws)["repos"][0]["shared"][0]["installed"])
            skills.uninstall("ship-pr")
            self.assertFalse((Path(home) / "skills" / "ship-pr").exists())
            self.assertTrue(sk.exists())
            (Path(home) / "skills" / "real").mkdir(parents=True)
            with self.assertRaises(ValueError):
                skills.uninstall("real")
            with self.assertRaises(ValueError):
                skills.install(ws, "mono", "../x")
            del os.environ["AGENT_WORKSHOP_CLAUDE_HOME"]


class ModelTest(unittest.TestCase):
    def setUp(self):
        self.c = Workshop.__new__(Workshop)
        self.c.cfg = {
            "claude_cmd": "claude",
            "agents": {"other": "other"},
            "default_agent": "claude",
            "models": {"claude": ["haiku", "sonnet"]},
            "default_models": {"claude": "sonnet"},
        }
        self.c.settings = JsonStoreStub()
        self.launched = []
        self.c._launch = lambda cwd, extra, *a, **k: self.launched.append(extra)
        self.c.workspace_path = lambda *a: "/w"

    def test_new_chat_defaults_to_sonnet(self):
        self.c.new_session("w", "", "", "", "")
        self.assertEqual(self.launched[0][2:4], ["--model", "sonnet"])

    def test_chosen_model_is_used(self):
        self.c.new_session("w", "", "", "haiku", "")
        self.assertEqual(self.launched[0][2:4], ["--model", "haiku"])

    def test_task_buttons_use_the_default_model(self):
        self.c.names = JsonStoreStub()
        self.c._start_task("/w", "fix it", "t", "win")
        self.assertIn("sonnet", self.launched[0])

    def test_model_not_in_the_list_is_refused(self):
        with self.assertRaises(UserError):
            self.c.new_session("w", "", "", "gpt", "")

    def test_agent_with_no_models_gets_no_flag(self):
        self.c.new_session("w", "", "hi", "", "", "other")
        self.assertEqual(self.launched[0], ["hi"])


class LongFirstMessageTest(unittest.TestCase):
    """A terminal line holds ~1024 bytes, so a long first message is sent after launch."""

    def setUp(self):
        self.c = Workshop.__new__(Workshop)
        self.c.cfg = {"claude_cmd": "claude", "agents": {"other": "other"}, "default_agent": "claude",
                      "models": {}, "default_models": {}}
        self.c.settings = JsonStoreStub()
        self.c.names = JsonStoreStub()
        self.launched, self.deferred = [], []
        self.c._launch = lambda cwd, extra, *a, **k: (self.launched.append(extra), {"id": "sid", "pane_id": "p1"})[1]
        self.c._send_when_ready = lambda pane, text: self.deferred.append((pane, text))
        self.c.workspace_path = lambda *a: "/w"

    def test_short_prompt_goes_on_the_command_line(self):
        self.c.new_session("w", "", "hi", "", "")
        self.assertEqual(self.launched[0][-1], "hi")
        self.assertEqual(self.deferred, [])

    def test_long_prompt_starts_with_wait_then_sends_the_prompt(self):
        long = "word " * 2000
        self.c.new_session("w", "", long, "", "")
        self.assertEqual(self.launched[0][-1], WAIT_PROMPT)
        self.assertEqual(self.deferred, [("p1", long.strip())])

    def test_long_prompt_with_a_flow_keeps_the_flow_in_the_sent_text(self):
        long = "x" * 3000
        self.c.new_session("w", "", long, "", "ship-pr")
        self.assertEqual(self.deferred[0][1], "/ship-pr " + long)

    def test_other_agents_defer_too(self):
        self.c.new_session("w", "", "y" * 3000, "", "", "other")
        self.assertEqual(self.launched[0][-1], WAIT_PROMPT)
        self.assertEqual(len(self.deferred), 1)

    def test_multibyte_text_counts_bytes_not_characters(self):
        self.c.new_session("w", "", "é" * 600, "", "")  # 600 chars, 1200 bytes
        self.assertEqual(self.launched[0][-1], WAIT_PROMPT)


class AntigravityPromptTest(unittest.TestCase):
    """`agy` refuses a positional prompt; it needs --prompt-interactive."""

    def setUp(self):
        self.c = Workshop.__new__(Workshop)
        self.c.cfg = {"claude_cmd": "claude", "agents": {"antigravity": "agy", "other": "other"},
                      "default_agent": "antigravity", "models": {"antigravity": ["gem"]},
                      "default_models": {"antigravity": "gem"}}
        self.c.settings = JsonStoreStub()
        self.launched, self.deferred = [], []
        self.c._launch = lambda cwd, extra, *a, **k: (self.launched.append(extra), {"id": "sid", "pane_id": "p1"})[1]
        self.c._send_when_ready = lambda pane, text: self.deferred.append((pane, text))
        self.c.workspace_path = lambda *a: "/w"

    def test_message_follows_the_interactive_flag(self):
        self.c.new_session("w", "", "hi", "", "")
        self.assertEqual(self.launched[0], ["--model", "gem", "--prompt-interactive", "hi"])

    def test_no_message_means_no_flag(self):
        self.c.new_session("w", "", "", "", "")
        self.assertEqual(self.launched[0], ["--model", "gem"])

    def test_long_message_waits_behind_the_flag(self):
        long = "x" * 3000
        self.c.new_session("w", "", long, "", "")
        self.assertEqual(self.launched[0][-2:], ["--prompt-interactive", WAIT_PROMPT])
        self.assertEqual(self.deferred, [("p1", long)])

    def test_task_buttons_use_the_flag(self):
        self.c._start_task("/w", "fix it", "t", "win")
        self.assertEqual(self.launched[0], ["--model", "gem", "--prompt-interactive", "fix it"])

    def test_path_and_extra_arguments_are_recognised(self):
        self.c.cfg["agents"]["antigravity"] = "/opt/homebrew/bin/agy --sandbox"
        self.c.new_session("w", "", "hi", "", "")
        self.assertEqual(self.launched[0][-2:], ["--prompt-interactive", "hi"])

    def test_other_agents_keep_the_positional_message(self):
        self.c.new_session("w", "", "hi", "", "", "other")
        self.assertEqual(self.launched[0], ["hi"])


class SendWhenReadyTest(unittest.TestCase):
    def test_waits_for_the_wait_prompt_on_screen_then_sends(self):
        c = Workshop.__new__(Workshop)
        sent, screens = [], iter(["$ claude", "$ claude", f"> {WAIT_PROMPT}"])
        c.mux = type("M", (), {"capture": lambda self, p, n: next(screens),
                               "send_text": lambda self, p, t: sent.append((p, t))})()
        c._send_when_ready("p1", "the long one", poll=0, settle=0, timeout=5)
        self.assertEqual(sent, [("p1", "the long one")])

    def test_gives_up_quietly_if_it_never_appears(self):
        c = Workshop.__new__(Workshop)
        sent = []
        c.mux = type("M", (), {"capture": lambda self, p, n: "$ ",
                               "send_text": lambda self, p, t: sent.append(t)})()
        c._send_when_ready("p1", "x", poll=0, settle=0, timeout=0.05)
        self.assertEqual(sent, [])


class SearchTest(unittest.TestCase):
    def test_every_word_must_match(self):
        self.assertEqual(discovery.search_score("deploy lambda", "Deploy site", "", "fix it", "done")[0], 0)
        self.assertGreater(discovery.search_score("deploy lambda", "Deploy site", "", "the lambda", "")[0], 0)

    def test_words_match_from_their_start(self):
        self.assertEqual(discovery.search_score("pi", "Fix the api", "")[0], 0)
        self.assertGreater(discovery.search_score("pi", "Fix the pipeline", "")[0], 0)

    def test_title_outranks_prompt_outranks_reply(self):
        title = discovery.search_score("webhook", "Webhook fix", "")[0]
        prompt = discovery.search_score("webhook", "Other", "", "the webhook", "")[0]
        reply = discovery.search_score("webhook", "Other", "", "", "the webhook")[0]
        self.assertGreater(title, prompt)
        self.assertGreater(prompt, reply)

    def test_snippet_shows_the_match_unless_the_title_has_it(self):
        self.assertIn("webhook", discovery.search_score("webhook", "Other", "", "", "x " * 50 + "the webhook failed")[1])
        self.assertEqual(discovery.search_score("webhook", "Webhook fix", "", "webhook", "")[1], "")

    def test_transcript_keeps_chat_text(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            rows = [ev("user", "find the bug"), ev("assistant", [{"type": "text", "text": "found it"}])]
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            t = Transcript(p)
            t.refresh()
            self.assertIn("find the bug", t.prompt_text)
            self.assertIn("found it", t.reply_text)


class ConversationTest(unittest.TestCase):
    def test_tool_results_attach_to_calls(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            rows = [
                ev("user", "hi"),
                ev("assistant", [{"type": "text", "text": "running"}, {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "ls"}}]),
                ev("user", [{"type": "tool_result", "tool_use_id": "t", "content": [{"type": "text", "text": "a.txt"}]}]),
            ]
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            items = discovery.read_conversation(p)
            self.assertEqual([i["kind"] for i in items], ["text", "text", "tool"])
            self.assertEqual(items[2]["result"], "a.txt")
            self.assertEqual(items[2]["summary"], "ls")

    def test_compaction_summary_is_hidden(self):
        summary = "This session is being continued from a previous conversation that ran out of context."
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            rows = [ev("user", "hi"), ev("user", summary, isCompactSummary=True), ev("user", summary), ev("user", "go on")]
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            items = discovery.read_conversation(p)
            self.assertEqual([i["text"] for i in items], ["hi", "go on"])

    def test_slash_commands_show_as_user_messages(self):
        wrap = "<command-message>wrapup</command-message>\n<command-name>/wrapup</command-name>"
        withargs = "<command-name>/model</command-name>\n<command-message>model</command-message>\n<command-args>opus</command-args>"
        stdout = "<local-command-stdout>Set model</local-command-stdout>"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.jsonl"
            quoted = ev("user", "please explain <command-name>/x</command-name>")
            meta = dict(ev("user", wrap), isMeta=True)
            rows = [ev("user", wrap), dict(ev("user", "expanded skill text"), isMeta=True), ev("user", withargs), ev("user", stdout), meta]
            p.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            items = discovery.read_conversation(p)
            self.assertEqual([i["text"] for i in items], ["/wrapup", "/model opus"])
            self.assertIsNone(discovery.slash_command_text(quoted))
            self.assertTrue(all(i["role"] == "user" for i in items))


FAKE_SYSTEMCTL = """#!/bin/sh
case "$*" in
  *"--type=timer"*) echo "backup.timer loaded active waiting Nightly backup"; echo "prices.timer loaded active waiting Fetch prices";;
  *"--failed"*) echo "printer.service loaded failed failed Print server";;
  "show backup.timer"*) printf 'Unit=backup.service\\nLastTriggerUSec=Thu 2026-10-30 02:00:00 GMT\\nNextElapseUSecRealtime=Fri 2026-10-31 02:00:00 GMT\\nActiveState=active\\n';;
  "show backup.service"*) printf 'Result=exit-code\\nExecMainStatus=1\\nActiveState=failed\\nDescription=Nightly backup\\n';;
  "show prices.timer"*) printf 'Unit=prices.service\\nLastTriggerUSec=n/a\\nNextElapseUSecRealtime=\\nActiveState=active\\n';;
  "show prices.service"*) printf 'Result=success\\nExecMainStatus=0\\nActiveState=inactive\\nDescription=Fetch prices\\n';;
  "show printer.service"*) printf 'Result=exit-code\\nDescription=Print server\\nExecMainStatus=2\\n';;
esac
"""
FAKE_DOCKER = """#!/bin/sh
case "$1" in
  ps) echo '{"Names":"homeassistant","Image":"ha:stable","State":"running","Status":"Up 3 days"}'
      echo '{"Names":"scraper","Image":"scraper:1","State":"exited","Status":"Exited (1) 2 hours ago"}';;
  logs) echo "scraper log line";;
esac
"""


class RewoundBranchTest(unittest.TestCase):
    """Claude Code appends on rewind: the discarded branch stays in the file."""

    def convo(self, events):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "s.jsonl"
            f.write_text("\n".join(json.dumps(e) for e in events))
            return [i["text"] for i in discovery.read_conversation(f) if i["kind"] == "text"]

    def e(self, kind, text, uuid, parent):
        content = text if kind == "user" else [{"type": "text", "text": text}]
        return ev(kind, content, uuid=uuid, parentUuid=parent)

    def test_a_discarded_branch_is_left_out(self):
        events = [
            self.e("user", "hello", "u1", None), self.e("assistant", "hi", "a1", "u1"),
            self.e("user", "tell me about Ireland", "u2", "a1"), self.e("assistant", "Ireland is", "a2", "u2"),
            self.e("user", "[Request interrupted by user]", "u3", "a2"),
            self.e("user", "tell me about Denmark", "u4", "a1"), self.e("assistant", "Denmark is", "a3", "u4"),
        ]
        self.assertEqual(self.convo(events), ["hello", "hi", "tell me about Denmark", "Denmark is"])

    def test_before_the_edit_is_sent_the_discarded_message_is_still_shown(self):
        events = [
            self.e("user", "hello", "u1", None), self.e("assistant", "hi", "a1", "u1"),
            self.e("user", "tell me about Ireland", "u2", "a1"), self.e("assistant", "Ireland is", "a2", "u2"),
        ]
        self.assertEqual(self.convo(events), ["hello", "hi", "tell me about Ireland", "Ireland is"])

    def test_a_transcript_without_uuids_is_shown_in_full(self):
        events = [ev("user", "one"), ev("assistant", [{"type": "text", "text": "two"}]), ev("user", "three")]
        self.assertEqual(self.convo(events), ["one", "two", "three"])


class MachinesTest(unittest.TestCase):
    def setUp(self):
        from agent_workshop import machines

        self.m = machines
        machines._cache.clear()
        self.bin = tempfile.TemporaryDirectory()
        for name, body in (("systemctl", FAKE_SYSTEMCTL), ("docker", FAKE_DOCKER),
                           ("crontab", "#!/bin/sh\necho '# m h dom mon dow command'\necho 'SHELL=/bin/bash'\necho '*/5 * * * * /home/pi/ping.sh'\n"),
                           ("journalctl", "#!/bin/sh\necho \"journal for $2\"\n")):
            f = Path(self.bin.name) / name
            f.write_text(body)
            f.chmod(0o755)
        self.old_path = os.environ["PATH"]
        os.environ["PATH"] = self.bin.name + os.pathsep + self.old_path
        self.ms = [{"name": "pi", "ssh": "local"}]

    def tearDown(self):
        os.environ["PATH"] = self.old_path
        self.bin.cleanup()

    def test_probe_finds_every_kind_of_job(self):
        st = self.m.status(self.ms, "pi")
        self.assertTrue(st["ok"], st)
        jobs = {j["name"]: j for j in st["jobs"]}
        self.assertTrue(jobs["backup.service"]["failed"])
        self.assertEqual(jobs["backup.service"]["kind"], "timer")
        self.assertFalse(jobs["prices.service"]["failed"])
        self.assertTrue(jobs["printer.service"]["failed"])
        self.assertIn("*/5 * * * * /home/pi/ping.sh", jobs)
        self.assertNotIn("SHELL=/bin/bash", jobs)
        self.assertTrue(jobs["scraper"]["failed"])
        self.assertFalse(jobs["homeassistant"]["failed"])
        if os.path.exists("/proc/meminfo"):  # the probe reads Linux's /proc
            self.assertIn("mem", st)

    def test_logs_and_name_guard(self):
        self.assertIn("journal for backup.service", self.m.logs(self.ms, "pi", "timer", "backup.service"))
        self.assertIn("scraper log line", self.m.logs(self.ms, "pi", "docker", "scraper"))
        with self.assertRaises(self.m.MachineError):
            self.m.logs(self.ms, "pi", "timer", "x; rm -rf ~")
        with self.assertRaises(self.m.MachineError):
            self.m.status(self.ms, "nope")

    def test_unreachable_machine_is_reported_not_raised(self):
        st = self.m.status([{"name": "gone", "ssh": "nobody@203.0.113.1"}], "gone")
        self.assertFalse(st["ok"])
        self.assertTrue(st["error"])


class CloseTest(unittest.TestCase):
    def workshop(self, row, entry):
        c = Workshop.__new__(Workshop)
        c.sessions = lambda: {"sessions": [row]}
        c.disc = mock.Mock()
        c.disc.registry.return_value = {row["id"]: entry} if entry else {}
        c.mux = mock.Mock()
        return c

    def row(self, **kw):
        return {"id": "session-1", "pane_id": None, "live": False, **kw}

    @mock.patch.object(discovery, "pid_alive", return_value=False)
    def test_a_pane_session_closes_its_pane(self, _):
        c = self.workshop(self.row(pane_id="%1", live=True), {"pid": 42})
        with mock.patch("os.kill") as kill:
            c.close("session-1")
        c.mux.kill.assert_called_once_with("%1")
        kill.assert_not_called()

    @mock.patch.object(discovery, "pid_alive", return_value=False)
    @mock.patch.object(discovery, "process_command", return_value="claude --session-id x")
    def test_a_plain_terminal_session_is_signalled(self, *_):
        c = self.workshop(self.row(live=True), {"pid": 42})
        with mock.patch("os.kill") as kill:
            c.close("session-1")
        kill.assert_called_once_with(42, signal.SIGTERM)
        c.mux.kill.assert_not_called()

    @mock.patch.object(discovery, "process_command", return_value="/usr/bin/vim notes.txt")
    def test_a_reused_pid_is_left_alone(self, _):
        c = self.workshop(self.row(live=True), {"pid": 42})
        with mock.patch("os.kill") as kill, self.assertRaises(UserError):
            c.close("session-1")
        kill.assert_not_called()

    def test_a_closed_session_cannot_be_stopped(self):
        with self.assertRaises(UserError):
            self.workshop(self.row(), None).close("session-1")

    @mock.patch.object(discovery, "pid_alive", return_value=True)
    @mock.patch("time.sleep")
    def test_an_agent_that_will_not_exit_is_reported(self, *_):
        c = self.workshop(self.row(pane_id="%1", live=True), {"pid": 42})
        with self.assertRaises(UserError):
            c.close("session-1")


PROMPT = "\u2500" * 20 + "\n\u276f {}\n" + "\u2500" * 20 + "\n  auto mode on"
INTERRUPTED = "\u23bf  Interrupted \u00b7 What should Claude do instead?\n" + PROMPT.format("")
PICKER = "  Rewind\n\n  Restore the code and/or conversation to the point before\u2026\n\n    hello\n    No code changes\n\n    write a story\n    No code changes\n\n  \u276f (current)\n\n  Enter to continue \u00b7 Esc to cancel"


def confirm(options):
    lines = "\n".join(("  \u276f " if i == 0 else "    ") + f"{i + 1}. {o}" for i, o in enumerate(options))
    return "  Rewind\n\n  Confirm you want to restore to the point before you sent this message:\n\n" + lines


class FakeAgentPane:
    """Just enough of Claude Code's terminal to drive an interrupt and rewind."""

    def __init__(self, options=("Restore conversation", "Summarize from here", "Summarize up to here", "Never mind"), picker=True):
        self.options, self.picker, self.keys, self.state = options, picker, [], "working"

    def send_key(self, pane, key):
        self.keys.append(key)
        st = self.state
        if key == "Escape" and st == "working":
            self.state = "interrupted"
        elif key == "Escape" and st == "interrupted":
            self.state = "esc1"
        elif key == "Escape" and st == "esc1":
            self.state = "picker" if self.picker else "interrupted"
        elif key == "Escape":
            self.state = "interrupted"
        elif key == "Up" and st == "picker":
            self.state = "picked"
        elif key == "Enter" and st == "picked":
            self.state = "confirm"
        elif key.isdigit() and st == "confirm":
            self.state = "restored" if self.options[int(key) - 1] == "Restore conversation" else "confirm"
        elif key == "CtrlC" and st == "restored":
            self.state = "cleared"

    def capture(self, pane, lines=0):
        return {
            "working": PROMPT.format(""), "interrupted": INTERRUPTED, "esc1": INTERRUPTED, "picker": PICKER, "picked": PICKER,
            "confirm": confirm(self.options), "restored": PROMPT.format("write a story"), "cleared": PROMPT.format(""),
        }[self.state]


@mock.patch("time.sleep")
class InterruptTest(unittest.TestCase):
    def workshop(self, row, pane=None):
        c = Workshop.__new__(Workshop)
        c.sessions = lambda: {"sessions": [row]}
        c.mux = mock.Mock()
        if pane:
            c.mux.send_key.side_effect = pane.send_key
            c.mux.capture.side_effect = pane.capture
        return c

    def busy(self, **kw):
        return {"id": "session-1", "pane_id": "%1", "live": True, "bucket": "in_progress", **kw}

    def test_a_busy_session_is_interrupted_and_rewound(self, _):
        pane = FakeAgentPane()
        r = self.workshop(self.busy(), pane).interrupt("session-1")
        self.assertEqual(r, {"rewound": True})
        self.assertEqual(pane.keys, ["Escape", "Escape", "Escape", "Up", "Enter", "1", "CtrlC"])
        self.assertEqual(pane.state, "cleared")

    def test_the_conversation_option_is_picked_even_when_code_can_be_restored(self, _):
        pane = FakeAgentPane(options=("Restore code and conversation", "Restore conversation", "Restore code", "Never mind"))
        self.workshop(self.busy(), pane).interrupt("session-1")
        self.assertIn("2", pane.keys)
        self.assertNotIn("1", pane.keys)

    def test_ctrl_c_is_not_sent_when_the_input_box_is_already_empty(self, _):
        pane = FakeAgentPane()
        pane.capture_restored = PROMPT.format("")
        real = pane.capture
        pane.capture = lambda p, lines=0: PROMPT.format("") if pane.state == "restored" else real(p, lines)
        self.workshop(self.busy(), pane).interrupt("session-1")
        self.assertNotIn("CtrlC", pane.keys)

    def test_an_idle_session_is_left_alone(self, _):
        pane = FakeAgentPane()
        r = self.workshop(self.busy(bucket="done"), pane).interrupt("session-1")
        self.assertEqual(r, {"rewound": False})
        self.assertEqual(pane.keys, [])

    def test_a_session_without_a_pane_cannot_be_interrupted(self, _):
        for live in (True, False):
            c = self.workshop({"id": "session-1", "pane_id": None, "live": live, "bucket": "in_progress"})
            with self.assertRaises(UserError):
                c.interrupt("session-1")
            c.mux.send_key.assert_not_called()

    def test_a_missing_rewind_screen_backs_out(self, _):
        pane = FakeAgentPane(picker=False)
        with self.assertRaises(UserError):
            self.workshop(self.busy(), pane).interrupt("session-1")
        self.assertEqual(pane.keys[-1], "Escape")
        self.assertNotIn("CtrlC", pane.keys)


class ConfigTest(unittest.TestCase):
    def test_token_required(self):
        from agent_workshop.config import token_required

        self.assertFalse(token_required({"bind": "127.0.0.1", "token_required": "auto"}))
        self.assertTrue(token_required({"bind": "0.0.0.0", "token_required": "auto"}))
        self.assertFalse(token_required({"bind": "0.0.0.0", "token_required": "0"}))
        self.assertTrue(token_required({"bind": "127.0.0.1", "token_required": "true"}))


class SkillLinksTest(unittest.TestCase):
    def test_links_go_to_every_installed_agent(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as repo:
            os.environ["AGENT_WORKSHOP_CLAUDE_HOME"] = os.path.join(home, ".claude")
            old = skills.OTHER_AGENT_DIRS
            os.mkdir(os.path.join(home, ".codex"))  # codex installed, pi not
            skills.OTHER_AGENT_DIRS = [Path(home) / ".codex" / "skills", Path(home) / ".pi" / "agent" / "skills"]
            try:
                sk = Path(repo) / ".claude" / "skills" / "wi"
                sk.mkdir(parents=True)
                (sk / "SKILL.md").write_text("---\nname: wi\ndescription: d\n---\n")
                ws = [{"name": "mono", "path": repo}]
                done = skills.install(ws, "mono", "wi")
                self.assertEqual(len(done), 2)
                self.assertTrue((Path(home) / ".codex" / "skills" / "wi").is_symlink())
                self.assertFalse((Path(home) / ".pi").exists())
                skills.uninstall("wi")
                self.assertFalse((Path(home) / ".codex" / "skills" / "wi").exists())
            finally:
                skills.OTHER_AGENT_DIRS = old
                del os.environ["AGENT_WORKSHOP_CLAUDE_HOME"]


class PlanUsageTest(unittest.TestCase):
    def workshop(self, events, limits):
        c = Workshop.__new__(Workshop)
        c.cfg = {"usage_limits": limits}
        c.limit_store = type("S", (), {"read": lambda self: {}})()
        t = Transcript(Path("/dev/null"))
        t.usage_events = events
        c.disc = mock.Mock(scan=lambda: [t])
        return c

    def test_five_hour_window_opens_at_first_message_and_week_splits_by_model(self):
        now = 1_000_000.0
        h = 3600
        events = [
            (now - 20 * h, "claude-opus-5-5", 900),  # an earlier, closed window
            (now - 2 * h, "claude-opus-5-5", 300),  # opens the live window
            (now - 1 * h, "claude-sonnet-5-5", 100),
        ]
        p = self.workshop(events, {"five_hour": 1000, "week": 4000}).plan_usage(now)
        self.assertEqual(p["five_hour"]["used"], 400)
        self.assertEqual(p["five_hour"]["resets_at"], now + 3 * h)
        self.assertEqual(p["five_hour"]["left_pct"], 60.0)
        self.assertEqual(p["week"]["used"], 1300)
        self.assertEqual({m["model"]: m["share_pct"] for m in p["week"]["by_model"]}, {"opus": 92.3, "sonnet": 7.7})

    def test_expired_window_is_empty(self):
        now = 1_000_000.0
        p = self.workshop([(now - 6 * 3600, "claude-opus-5-5", 500)], {"five_hour": 1000}).plan_usage(now)
        self.assertEqual(p["five_hour"]["used"], 0)
        self.assertIsNone(p["five_hour"]["resets_at"])

    def test_calibrating_a_model_sets_its_budget_and_bad_input_is_rejected(self):
        now = time.time()
        c = self.workshop([(now - 60, "claude-opus-5-5", 300), (now - 30, "claude-sonnet-5-5", 100)], {})
        saved = {}
        c.limit_store = type("S", (), {"read": lambda self: dict(saved), "update": lambda self, fn: saved.update(fn(dict(saved)))})()
        c.set_limit("week:opus", 30)  # 300 counted = 30% -> 1000 budget
        self.assertEqual(saved, {"week:opus": 1000})
        self.assertEqual(c.plan_usage(now)["week"]["by_model"][0]["left_pct"], 70.0)
        for key, pct in (("nope", 10), ("week:opus", 0), ("week:haiku", 10)):
            with self.assertRaises(UserError):
                c.set_limit(key, pct)


class ComposerButtonsTest(unittest.TestCase):
    def test_say_buttons_have_a_click_handler(self):
        js = (Path(__file__).resolve().parent.parent / "agent_workshop" / "static" / "app.js").read_text()
        self.assertIn('data-say="/wrapup"', js)
        self.assertIn("b.dataset.say", js, "data-say buttons render but nothing handles their click")


if __name__ == "__main__":
    unittest.main()
