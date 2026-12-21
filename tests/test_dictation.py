"""The dictation button is browser code; these check it is wired into the page assets."""
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "agent_workshop" / "static"
JS = (STATIC / "app.js").read_text()
CSS = (STATIC / "style.css").read_text()


class DictationTest(unittest.TestCase):
    def test_mic_button_is_in_the_reply_box_and_hidden_by_default(self):
        self.assertIn('id="mic"', JS)
        self.assertIn("hidden>", JS.split('id="mic"')[1].split("</button>")[0])

    def test_feature_detects_speech_recognition(self):
        self.assertIn("webkitSpeechRecognition", JS)
        self.assertIn("btn.hidden = false", JS)

    def test_transcript_is_appended_and_saved_as_draft(self):
        body = JS.split("function setupMic")[1].split("\n}\n")[0]
        self.assertIn("ta.value = base + sep", body)
        self.assertIn("localSet(draftKey", body)

    def test_second_click_stops_and_listening_state_shows(self):
        body = JS.split("function setupMic")[1].split("\n}\n")[0]
        self.assertIn("if (rec) return stop()", body)
        self.assertIn('classList.add("rec")', body)
        self.assertIn("#mic.rec", CSS)

    def test_mic_is_on_the_opening_message_too(self):
        html = (STATIC / "index.html").read_text()
        actions = html.split('class="dialog-actions"')[1].split("</div>")[0]
        self.assertLess(actions.index("Cancel"), actions.index('id="new-mic"'))  # next to Cancel
        self.assertIn('id="quick-mic"', html)
        self.assertIn('setupMic($("#new-form textarea[name=prompt]"), null, $("#new-mic"))', JS)
        self.assertIn('setupMic($("#quick-launch"), null, $("#quick-mic"))', JS)

    def test_command_b_toggles_the_mic_for_where_you_are(self):
        body = JS.split("// ⌘B starts and stops dictation")[1].split("\n});\n")[0]
        self.assertIn("e.metaKey", body)
        self.assertIn('e.key.toLowerCase() !== "b"', body)
        self.assertIn("e.preventDefault()", body)
        for button in ("#new-mic", "#quick-mic", "#mic"):
            self.assertIn(button, body)
        self.assertIn(".click()", body)

    def test_blocked_mic_reports_an_error(self):
        self.assertIn("not-allowed", JS)


if __name__ == "__main__":
    unittest.main()
