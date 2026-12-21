"""Standalone defaults, the legacy-home move and the agent-workshop command."""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_workshop import cli, config  # noqa: E402


class DefaultsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        env = {k: v for k, v in os.environ.items() if not k.startswith("AGENT_WORKSHOP_")}
        env["AGENT_WORKSHOP_HOME"] = self.dir.name
        p = mock.patch.dict(os.environ, env, clear=True)
        p.start()
        self.addCleanup(p.stop)

    def test_no_config_uses_the_current_folder_and_watches_no_repo(self):
        cfg = config.load_config()
        self.assertEqual(cfg["workspaces"], [{"name": Path.cwd().name, "path": str(Path.cwd().resolve())}])
        self.assertEqual(cfg["github_repos"], [])
        self.assertEqual(cfg["repo_paths"], {})

    def test_configured_workspaces_win(self):
        (Path(self.dir.name) / "config.json").write_text(json.dumps({"workspaces": [{"name": "a", "path": self.dir.name}]}))
        self.assertEqual([w["name"] for w in config.load_config()["workspaces"]], ["a"])

    def test_port_from_the_environment(self):
        with mock.patch.dict(os.environ, {"AGENT_WORKSHOP_PORT": "9123"}):
            self.assertEqual(config.load_config()["port"], 9123)

    def test_todo_file_lives_in_the_first_workspace(self):
        from agent_workshop.service import Workshop

        (Path(self.dir.name) / "config.json").write_text(json.dumps({"workspaces": [{"name": "a", "path": self.dir.name}]}))
        w = Workshop(config.load_config())
        self.assertEqual(w.todos.path, Path(self.dir.name).resolve() / "TODO.md")


class LegacyHomeTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.home = Path(self.dir.name)
        env = {k: v for k, v in os.environ.items() if k != "AGENT_WORKSHOP_HOME"}
        for p in (mock.patch.dict(os.environ, env, clear=True), mock.patch.object(Path, "home", return_value=self.home),
                  mock.patch.object(config, "LEGACY_HOME", self.home / ".agent-console")):
            p.start()
            self.addCleanup(p.stop)

    def test_old_folder_moves_once_and_stays_reachable(self):
        old = self.home / ".agent-console"
        old.mkdir()
        (old / "names.json").write_text("{}")
        self.assertTrue(config.migrate_legacy_home())
        self.assertTrue((self.home / ".agent-workshop" / "names.json").is_file())
        self.assertTrue(old.is_symlink())
        self.assertTrue((old / "names.json").is_file())
        self.assertFalse(config.migrate_legacy_home())

    def test_nothing_to_move(self):
        self.assertFalse(config.migrate_legacy_home())
        self.assertFalse((self.home / ".agent-workshop").exists())

    def test_existing_new_folder_is_left_alone(self):
        (self.home / ".agent-console").mkdir()
        (self.home / ".agent-workshop").mkdir()
        self.assertFalse(config.migrate_legacy_home())
        self.assertFalse((self.home / ".agent-console").is_symlink())


class CliTest(unittest.TestCase):
    def test_workspace_is_the_one_holding_the_current_folder(self):
        cfg = {"workspaces": [{"name": "a", "path": "/r/a"}, {"name": "b", "path": "/r/b"}]}
        self.assertEqual(cli._workspace_for(Path("/r/b/apps/x"), cfg), ("b", "apps/x"))
        self.assertEqual(cli._workspace_for(Path("/r/b"), cfg), ("b", "."))
        self.assertEqual(cli._workspace_for(Path("/elsewhere"), cfg), ("a", ""))

    def test_help_lists_every_command(self):
        out = io.StringIO()
        with redirect_stdout(out):
            cli.main(["help"])
        for name in cli.COMMANDS:
            self.assertIn(name, out.getvalue())

    def test_grill_new_posts_the_round_and_prints_the_link(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "q.json"
            f.write_text(json.dumps({"title": "t", "questions": [{"title": "q"}]}))
            out = io.StringIO()
            with mock.patch.object(cli, "api", return_value={"id": "g1"}) as api, mock.patch.object(cli, "port", return_value=8090), redirect_stdout(out):
                cli.cmd_grill(["new", str(f)])
        self.assertEqual(api.call_args[0][:2], ("POST", "/api/grills"))
        self.assertEqual(out.getvalue().strip(), "http://127.0.0.1:8090/#grill/g1")

    def test_grill_says_when_the_server_is_down(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "q.json"
            f.write_text("[]")
            with mock.patch.object(cli, "api", return_value=None), mock.patch("sys.stderr", io.StringIO()) as err, self.assertRaises(SystemExit):
                cli.cmd_grill(["add", "g1", str(f)])
        self.assertIn("isn't running", err.getvalue())

    def test_bundled_skills_ship_with_the_package(self):
        self.assertTrue((Path(cli.__file__).parent / "skills" / "workshop-grill" / "SKILL.md").is_file())


class WriteHeaderTest(unittest.TestCase):
    def test_new_and_old_header_names_are_accepted_and_nothing_else(self):
        from agent_workshop.server import write_header_ok

        self.assertTrue(write_header_ok({"X-Agent-Workshop": "1"}))
        self.assertTrue(write_header_ok({"X-Agent-Console": "1"}))
        self.assertFalse(write_header_ok({}))
        self.assertFalse(write_header_ok({"X-Agent-Workshop": "0"}))


if __name__ == "__main__":
    unittest.main()
