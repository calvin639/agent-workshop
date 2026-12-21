"""Grill sessions: python3 -m unittest discover -s tests"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_workshop.grills import GrillError, Grills  # noqa: E402
from agent_workshop.service import Workshop, UserError  # noqa: E402

QS = [
    {"title": "Which DB?", "body": "Pick one.", "options": [{"label": "Postgres", "description": "solid"}, {"label": "SQLite"}], "recommended": 1},
    {"title": "Ship it?", "options": ["yes", "no"], "recommended": 0},
]


class GrillTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"AGENT_WORKSHOP_HOME": self.dir.name})
        self.env.start()
        self.g = Grills()

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def test_create_stores_and_lists(self):
        g = self.g.create("Plan", QS, "session-1", "/w")
        self.assertEqual(self.g.get(g["id"])["questions"][0]["options"][1], {"label": "SQLite", "description": ""})
        self.assertEqual(self.g.list()[0]["total"], 2)

    def test_rejects_bad_input(self):
        with self.assertRaises(GrillError):
            self.g.create("", QS)
        with self.assertRaises(GrillError):
            self.g.create("t", [])
        with self.assertRaises(GrillError):
            self.g.create("t", [{"title": " "}])

    def test_bad_recommended_is_dropped(self):
        g = self.g.create("t", [{"title": "q", "options": ["a"], "recommended": 5}])
        self.assertIsNone(g["questions"][0]["recommended"])

    def test_answers(self):
        g = self.g.create("t", QS)

        def a(q, ans):
            return self.g.answer(g["id"], q, ans)["questions"]

        self.assertEqual(a("q1", {"kind": "option", "index": 0})[0]["answer"], {"kind": "option", "index": 0})
        self.assertEqual(a("q1", {"kind": "custom", "text": " mine "})[0]["answer"], {"kind": "custom", "text": "mine"})
        self.assertEqual(a("q1", {"kind": "defer"})[0]["answer"], {"kind": "defer"})
        self.assertIsNone(a("q1", None)[0]["answer"])
        for bad in ({"kind": "option", "index": 2}, {"kind": "option", "index": True}, {"kind": "custom", "text": " "}, {"kind": "x"}):
            with self.assertRaises(GrillError):
                a("q1", bad)
        with self.assertRaises(GrillError):
            a("q9", {"kind": "defer"})

    def test_send_needs_every_answer(self):
        g = self.g.create("t", QS)
        self.g.answer(g["id"], "q1", {"kind": "defer"})
        with self.assertRaisesRegex(GrillError, "1 question still unanswered"):
            self.g.pending(g["id"])

    def test_message_is_one_line_and_marks_recommended_and_deferred(self):
        g = self.g.create("Plan", QS)
        self.g.answer(g["id"], "q1", {"kind": "option", "index": 1})
        self.g.answer(g["id"], "q2", {"kind": "defer"})
        gg, todo = self.g.pending(g["id"])
        msg = self.g.message(gg, todo)
        self.assertNotIn("\n", msg)
        self.assertIn("Q1 Which DB?: SQLite (your recommendation)", msg)
        self.assertIn("Q2 Ship it?: DEFERRED", msg)

    def test_round_keeps_sent_answers(self):
        g = self.g.create("t", QS)
        for q in ("q1", "q2"):
            self.g.answer(g["id"], q, {"kind": "defer"})
        self.g.mark_sent(g["id"], ["q1", "q2"])
        g = self.g.add_round(g["id"], [{"title": "More?"}])
        self.assertEqual([q["id"] for q in g["questions"]], ["q1", "q2", "q3"])
        self.assertTrue(g["questions"][0]["sent"])
        self.assertEqual(g["questions"][0]["answer"], {"kind": "defer"})
        with self.assertRaises(GrillError):
            self.g.answer(g["id"], "q1", None)  # sent answers are final

    def test_ids_are_validated(self):
        with self.assertRaises(GrillError):
            self.g.get("../../etc/passwd")


class WorkshopGrillTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"AGENT_WORKSHOP_HOME": self.dir.name})
        self.env.start()
        self.c = Workshop.__new__(Workshop)
        self.c.grills = Grills()
        self.c.mux = mock.Mock()
        rows = [
            {"id": "old-session", "live": True, "pane_id": "%1", "cwd": "/w", "updated": 1},
            {"id": "new-session", "live": True, "pane_id": "%2", "cwd": "/w", "updated": 9},
            {"id": "closed-sess", "live": False, "pane_id": None, "cwd": "/w", "updated": 99},
            {"id": "other-session", "live": True, "pane_id": "%3", "cwd": "/x", "updated": 99},
        ]
        self.c.sessions = lambda: {"sessions": rows}

    def tearDown(self):
        self.env.stop()
        self.dir.cleanup()

    def answer_all(self, g, ans):
        for q in g["questions"]:
            self.c.grills.answer(g["id"], q["id"], ans)

    def test_session_is_the_latest_live_one_in_cwd(self):
        self.assertEqual(self.c.create_grill("t", QS, cwd="/w")["session_id"], "new-session")
        self.assertEqual(self.c.create_grill("t", QS, session_id="given-session", cwd="/w")["session_id"], "given-session")

    def test_send_types_one_message_then_refuses_a_repeat(self):
        g = self.c.create_grill("t", QS, cwd="/w")
        self.answer_all(g, {"kind": "option", "index": 0})
        with mock.patch.object(Workshop, "send") as send:
            self.c.send_grill(g["id"])
            sid, text = send.call_args[0]
        self.assertEqual(sid, "new-session")
        self.assertIn("Postgres", text)
        self.assertTrue(all(q["sent"] for q in self.c.grills.get(g["id"])["questions"]))
        with self.assertRaises(GrillError):
            self.c.send_grill(g["id"])

    def test_a_failed_send_keeps_the_answers_unsent(self):
        g = self.c.create_grill("t", QS, cwd="/w")
        self.answer_all(g, {"kind": "defer"})
        with mock.patch.object(Workshop, "send", side_effect=UserError("closed")), self.assertRaises(UserError):
            self.c.send_grill(g["id"])
        self.assertFalse(any(q["sent"] for q in self.c.grills.get(g["id"])["questions"]))

    def test_no_agent_session_is_a_clear_error(self):
        g = self.c.create_grill("t", QS, cwd="/nowhere")
        self.answer_all(g, {"kind": "defer"})
        with self.assertRaisesRegex(UserError, "no agent session"):
            self.c.send_grill(g["id"])


if __name__ == "__main__":
    unittest.main()
