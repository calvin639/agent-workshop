"""⌥↑ / ⌥↓ step between chats (a keypad's knob sends them). The picking logic runs in node."""
import json
import shutil
import subprocess
import unittest
from pathlib import Path

JS = (Path(__file__).resolve().parents[1] / "agent_workshop" / "static" / "app.js").read_text()


def chunk(start, end):
    return start + JS.split(start)[1].split(end)[0] + end


def pick(sessions, selected, dir):
    code = (chunk("const BUCKETS = [", "\n];") + chunk("function nextChat(", "\n}\n")
            + f"console.log(JSON.stringify(nextChat({json.dumps(sessions)}, {json.dumps(selected)}, {dir}) ?? null))")
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def chat(id, bucket, archived=False):
    return {"id": id, "bucket": bucket, "archived": archived}


@unittest.skipUnless(shutil.which("node"), "node not installed")
class ChatSwitchTest(unittest.TestCase):
    CHATS = [chat("busy", "in_progress"), chat("ask1", "needs_input"), chat("done", "done"),
             chat("ask2", "needs_input"), chat("shut", "closed"), chat("old", "needs_input", True)]

    def test_steps_through_only_the_waiting_chats_and_wraps(self):
        self.assertEqual(pick(self.CHATS, "ask1", 1), "ask2")
        self.assertEqual(pick(self.CHATS, "ask2", 1), "ask1")
        self.assertEqual(pick(self.CHATS, "ask1", -1), "ask2")

    def test_from_a_chat_that_is_not_waiting_goes_to_a_waiting_one(self):
        self.assertEqual(pick(self.CHATS, "busy", 1), "ask1")
        self.assertEqual(pick(self.CHATS, "done", -1), "ask2")

    def test_with_no_other_chat_waiting_steps_through_open_chats_in_list_order(self):
        chats = [chat("done", "done"), chat("busy", "in_progress"), chat("shut", "closed")]
        self.assertEqual(pick(chats, "busy", 1), "done")
        self.assertEqual(pick(chats, "done", 1), "busy")
        only_current = [chat("done", "done"), chat("ask", "needs_input"), chat("busy", "in_progress")]
        self.assertEqual(pick(only_current, "ask", 1), "busy")

    def test_nothing_to_switch_to(self):
        self.assertIsNone(pick([chat("shut", "closed")], None, 1))

    def test_option_arrows_are_wired_to_it(self):
        body = JS.split("// ⌥↑ / ⌥↓ switch chats")[1].split("\n}, true);")[0]
        for part in ("e.altKey", "ArrowUp", "ArrowDown", "e.preventDefault()", "openInActive(", "stopDictation("):
            self.assertIn(part, body)


if __name__ == "__main__":
    unittest.main()
