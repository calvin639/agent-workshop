"""The Todos tab: python3 -m unittest discover -s console/tests"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_console import github, todos  # noqa: E402


class TodosTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        (self.root / "other.txt").write_text("one\n")
        self.git("add", ".")
        self.git("commit", "-qm", "start")
        self.t = todos.Todos(self.root / "TODO.md", ["o/r"])

    def tearDown(self):
        self.dir.cleanup()

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, capture_output=True, text=True, check=True).stdout

    def commits(self):
        return int(self.git("rev-list", "--count", "HEAD"))

    def test_each_change_is_committed(self):
        item = self.t.add("  ship   the\nthing ")
        self.assertEqual(item["text"], "ship the thing")
        self.assertEqual(self.commits(), 2)
        self.t.set_done(item["id"], True)
        self.assertEqual(self.commits(), 3)
        self.assertTrue(self.t.state()["todos"][0]["done"])
        self.assertIn("- [x] ship the thing", self.git("show", "HEAD:TODO.md"))
        self.t.remove(item["id"])
        self.assertEqual(self.commits(), 4)
        self.assertEqual(self.t.state()["todos"], [])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_other_work_stays_out_of_the_commit(self):
        (self.root / "other.txt").write_text("two\n")
        (self.root / "staged.txt").write_text("s\n")
        self.git("add", "staged.txt")
        self.t.add("x")
        self.assertEqual(self.git("show", "--name-only", "--format=", "HEAD").split(), ["TODO.md"])
        status = self.git("status", "--porcelain")
        self.assertIn(" M other.txt", status)
        self.assertIn("A  staged.txt", status)

    def test_bad_input(self):
        self.t.add("x")
        for fn in (lambda: self.t.add("x"), lambda: self.t.add("   "), lambda: self.t.remove("nope")):
            with self.assertRaises(ValueError):
                fn()

    def test_hand_edits_survive_and_a_failed_commit_is_retried(self):
        (self.root / "TODO.md").write_text("# Mine\n\nnotes\n- [ ] a\n")
        self.t.add("b")
        self.assertTrue((self.root / "TODO.md").read_text().startswith("# Mine\n\nnotes\n- [ ] a\n- [ ] b\n"))
        real = self.t._git
        with mock.patch.object(self.t, "_git", side_effect=lambda *a: subprocess.CompletedProcess(a, 1, "", "boom") if a[0] == "commit" else real(*a)):
            self.t.add("c")
        self.assertEqual(self.t.commit_error, "boom")
        self.assertEqual([i["text"] for i in self.t.state()["todos"]], ["a", "b", "c"])
        with mock.patch.object(github, "available", return_value=False):
            self.t.scan()
        self.assertEqual(self.t.commit_error, "")
        self.assertIn("- [ ] c", self.git("show", "HEAD:TODO.md"))

    def test_scan_finds_git_work_and_clears_it(self):
        (self.root / "other.txt").write_text("two\n")
        (self.root / "apps/web/lib").mkdir(parents=True)
        (self.root / "apps/web/lib/a.dart").write_text("a\n")
        self.git("stash", "push", "-q", "other.txt")
        (self.root / "other.txt").write_text("three\n")
        self.git("branch", "merged-one")
        self.t.add("not reported as a change")
        with mock.patch.object(github, "available", return_value=False):
            self.t.scan()
            titles = [d["title"] for d in self.t.detected]
            self.assertIn("Commit or discard 1 changed file in repo root", titles)
            self.assertTrue(any("apps" in t for t in titles))
            self.assertIn("Apply or drop 1 stash", titles)
            self.assertIn("Delete 1 merged local branch", titles)
            self.assertIn("Push main: it has no upstream", titles)
            self.assertTrue(self.t.errors)
            self.git("checkout", "-q", "other.txt")
            self.t.scan()
        self.assertFalse(any("repo root" in d["title"] for d in self.t.detected))

    def test_only_the_latest_run_of_a_workflow_counts(self):
        def run(when, conclusion, wf="CI", branch="main"):
            return {"repo": "o/r", "workflowName": wf, "headBranch": branch, "createdAt": when, "conclusion": conclusion, "url": "u", "displayTitle": "d"}

        found = self.t._scan_runs([run("2", "success"), run("1", "failure"), run("1", "success", "Deploy"), run("2", "failure", "Deploy"), {"repo": "o/r", "error": "no"}])
        self.assertEqual([f["title"] for f in found], ["Fix failed run: Deploy on main"])

    def test_prs_and_unmerged_branch(self):
        prs = [
            {"number": 1, "title": "a", "role": "author", "checks": {"overall": "failure"}},
            {"number": 2, "title": "b", "role": "reviewer"},
            {"number": 3, "title": "c", "role": "author", "checks": {"overall": "success"}, "review": "CHANGES_REQUESTED"},
            {"number": 4, "title": "d", "role": "author", "checks": {"overall": "success"}},
        ]
        self.assertEqual([f["title"] for f in self.t._scan_prs(prs)], ["Fix CI on #1 a", "Review #2 b", "Answer review on #3 c"])
        self.git("checkout", "-qb", "work")
        self.git("commit", "-q", "--allow-empty", "-m", "w")
        self.assertEqual(self.t._unmerged("work", [])[0]["title"], "Open a PR for work: 1 commit ahead of main")
        self.assertEqual(self.t._unmerged("work", [{"branch": "work"}]), [])


if __name__ == "__main__":
    unittest.main()
