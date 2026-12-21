"""The chat's markdown renderer (static/markdown.js), run under node."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

MARKDOWN = Path(__file__).resolve().parent.parent / "agent_workshop" / "static" / "markdown.js"
# The same escaping app.js gives the renderer.
RUNNER = """
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const render = new Function("esc", require("fs").readFileSync(process.argv[1], "utf8") + "; return renderMarkdown;")(esc);
process.stdout.write(render(JSON.parse(process.argv[2])));
"""


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class LinkTest(unittest.TestCase):
    def render(self, text):
        r = subprocess.run(["node", "-e", RUNNER, str(MARKDOWN), json.dumps(text)], capture_output=True, text=True, check=True)
        return r.stdout

    def anchor(self, url, label=None):
        return f'<a href="{url}" target="_blank" rel="noopener">{label or url}</a>'

    def test_a_bare_url_becomes_a_link(self):
        url = "https://github.com/owner/myrepo/pull/2"
        self.assertEqual(self.render(url), f"<p>{self.anchor(url)}</p>")

    def test_a_url_in_a_sentence_leaves_the_punctuation_out(self):
        self.assertIn(self.anchor("https://x.com/a") + ".", self.render("See https://x.com/a."))
        self.assertIn(self.anchor("https://x.com/a") + ")", self.render("(see https://x.com/a)"))
        self.assertIn(self.anchor("https://x.com/a") + ",", self.render("https://x.com/a, then"))

    def test_query_strings_keep_their_ampersands(self):
        self.assertIn(self.anchor("https://x.com/?a=1&amp;b=2"), self.render("https://x.com/?a=1&b=2"))

    def test_a_url_in_quotes_stops_at_the_quote(self):
        self.assertIn(self.anchor("https://x.com/a") + "&quot;", self.render('open "https://x.com/a"'))

    def test_a_url_inside_bold_or_a_quote_block_is_linked(self):
        self.assertIn("<strong>" + self.anchor("https://x.com/a") + "</strong>", self.render("**https://x.com/a**"))
        self.assertIn("<blockquote><p>" + self.anchor("https://x.com/a"), self.render("> https://x.com/a"))

    def test_a_markdown_link_is_not_linked_twice(self):
        self.assertEqual(self.render("[the PR](https://x.com/a)"), f"<p>{self.anchor('https://x.com/a', 'the PR')}</p>")
        self.assertEqual(self.render("[https://x.com/a](https://x.com/a)"), f"<p>{self.anchor('https://x.com/a')}</p>")

    def test_code_is_left_alone(self):
        self.assertEqual(self.render("`https://x.com/a`"), "<p><code>https://x.com/a</code></p>")
        self.assertNotIn("<a ", self.render("```\nhttps://x.com/a\n```"))

    def test_only_http_links_are_made(self):
        self.assertNotIn("<a ", self.render("javascript:alert(1) and ftp://x.com/a"))

    def test_markup_in_a_url_is_escaped(self):
        out = self.render('https://x.com/"><script>alert(1)</script>')
        self.assertNotIn("<script>", out)

    def test_a_url_cannot_break_out_of_its_href(self):
        out = self.render('https://x.com/"onmouseover="alert(1)')
        self.assertIn('<a href="https://x.com/" target="_blank" rel="noopener">', out)
        self.assertNotIn(' onmouseover=', out)

    def test_underscores_in_a_url_are_not_italics(self):
        out = self.render("see https://a.com/_x_ and https://b.com/_y_")
        self.assertNotIn("<em>", out)
        self.assertIn(self.anchor("https://a.com/_x_"), out)
        self.assertIn(self.anchor("https://b.com/_y_"), out)

    def test_underscores_in_a_markdown_link_are_not_italics(self):
        self.assertEqual(self.render("[the run](https://a.com/_x_)"), f"<p>{self.anchor('https://a.com/_x_', 'the run')}</p>")

    def test_a_url_stops_at_a_code_span(self):
        self.assertEqual(self.render("https://x.com/a`b`"), f"<p>{self.anchor('https://x.com/a')}<code>b</code></p>")

    def test_a_link_label_keeps_its_formatting(self):
        self.assertEqual(self.render("[**the run**](https://x.com/a)"), f"<p>{self.anchor('https://x.com/a', '<strong>the run</strong>')}</p>")


if __name__ == "__main__":
    unittest.main()
