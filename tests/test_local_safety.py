import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import sapper
import _settings_patch as settings


class LocalSafetyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        self.store = sapper.Store(Path(".sapper"))
        self.args = SimpleNamespace(store=".sapper", goal="new", origin="",
                                    force=True, agents=True, purge=True)
        self.config = Path(".claude/settings.json")

    def test_empty_goal_preserves_existing_graph(self):
        self.store.init("", "old")
        self.args.goal = " \t\n"
        with self.assertRaises(sapper.FGError):
            sapper.cmd_init(self.args)
        self.assertEqual(self.store.load_project()["goal"], "old")

    def test_force_preserves_backup(self):
        self.store.init("", "old")
        sapper.cmd_init(self.args)
        backup, = Path.cwd().glob(".sapper.backup-*")
        self.assertEqual(sapper.Store(backup).load_project()["goal"], "old")
        self.assertEqual(self.store.load_project()["goal"], "new")

    def test_failed_force_preserves_original(self):
        self.store.init("", "old")
        with patch.object(sapper, "atomic_write_json", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                sapper.cmd_init(self.args)
        self.assertEqual(self.store.load_project()["goal"], "old")

    def test_failed_publish_can_retry(self):
        write = sapper.atomic_write_json

        def fail_metadata(path, data):
            if path == self.store.project_file:
                raise OSError("full")
            write(path, data)

        with patch.object(sapper, "atomic_write_json", side_effect=fail_metadata):
            with self.assertRaises(OSError):
                self.store.init("", "first")
        self.assertFalse(self.store.exists())
        self.store.init("", "retry")
        self.assertEqual(sapper.validate_graph(self.store), [])

    def test_refuse_unrelated_directory_before_teardown(self):
        settings.add(self.config, str(sapper._hook_script_path()))
        before = self.config.read_bytes()
        self.store.root.mkdir()
        self.store.project_file.write_text("[]")
        with self.assertRaises(sapper.FGError):
            sapper.cmd_teardown(self.args)
        self.assertEqual(before, self.config.read_bytes())
        self.assertTrue(self.store.exists())

    def test_audit_raw_metadata_and_directories(self):
        self.store.init("", "test")
        data = self.store.load_project()
        del data["counters"]
        self.store.save_project(data)
        self.store.hints_dir.rmdir()
        errors = sapper.validate_graph(self.store)
        self.assertEqual(sum("counters missing" in e for e in errors), 4)
        self.assertTrue(any("hints" in e for e in errors))

    def test_unrelated_hooks_survive_roundtrip(self):
        original = {"hooks": {"SessionStart": [{"hooks": [
            {"type": "command", "command": "echo sapper-hook.py"}]}], "Stop": []}}
        self.config.parent.mkdir()
        self.config.write_text(json.dumps(original))
        settings.add(self.config, "/new/sapper-hook.py")
        self.assertEqual(len(settings.validate(self.config)["hooks"]["SessionStart"]), 2)
        settings.remove(self.config, "/new/sapper-hook.py")
        self.assertEqual(settings.validate(self.config), original)

    def test_concurrent_settings_updates(self):
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda n: settings.add(self.config, f"/{n}/sapper-hook.py"), range(2)))
        for groups in settings.validate(self.config)["hooks"].values():
            self.assertEqual(len(groups), 2)

    def test_invalid_encoding_kept(self):
        self.config.parent.mkdir()
        self.config.write_bytes(b"\xff")
        self.args.purge = False
        with self.assertRaisesRegex(sapper.FGError, "UTF-8"):
            sapper.cmd_teardown(self.args)
        self.assertEqual(self.config.read_bytes(), b"\xff")

    def test_keep_edited_agents(self):
        sapper.cmd_setup(self.args)
        ap = Path("AGENTS.md")
        with ap.open("a") as fh:
            fh.write("user edit")
        sapper.cmd_teardown(self.args)
        self.assertTrue(ap.read_text(encoding="utf-8").endswith("user edit"))
        self.assertFalse(self.store.exists())

    def test_config_failure_archives_new_graph(self):
        with patch.object(sapper, "_load_settings_patch", return_value=settings):
            with patch.object(settings, "add", side_effect=OSError("full")):
                with self.assertRaises(sapper.FGError):
                    sapper.cmd_setup(self.args)
        self.assertFalse(self.store.exists())
        backup, = Path.cwd().glob(".sapper.backup-*")
        self.assertEqual(sapper.Store(backup).load_project()["goal"], "new")

    def test_export_never_overwrites(self):
        self.store.init("", "test")
        out = Path("existing.html")
        out.write_text("mine")
        self.args.serve = self.args.print = False
        self.args.out = str(out)
        with self.assertRaises(sapper.FGError):
            sapper.cmd_view(self.args)
        self.assertEqual(out.read_text(), "mine")

    def test_duplicate_nested_keys_are_not_silently_lost(self):
        self.config.parent.mkdir()
        raw = b'{"env":{"name":"one","name":"two"}}'
        self.config.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "duplicate JSON key"):
            settings.add(self.config, "/local/sapper-hook.py")
        self.assertEqual(self.config.read_bytes(), raw)
        self.assertFalse(self.config.with_suffix(".json.bak").exists())

    def test_first_remove_preserves_original_bytes(self):
        script = "/local/sapper-hook.py"
        settings.add(self.config, script)
        original = b"\xef\xbb\xbf" + self.config.read_bytes()
        self.config.write_bytes(original)
        backup = self.config.with_suffix(".json.bak")
        self.assertFalse(settings.add(self.config, script)[0])
        self.assertFalse(backup.exists())
        self.assertTrue(settings.remove(self.config, script)[0])
        settings.add(self.config, script)
        self.assertEqual(backup.read_bytes(), original)

    def test_failed_backup_keeps_original_and_cleans_temporary_files(self):
        self.config.parent.mkdir()
        self.config.write_bytes(b"{}")
        with patch.object(settings.shutil, "copyfileobj", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                settings.add(self.config, "/local/sapper-hook.py")
        self.assertEqual(self.config.read_bytes(), b"{}")
        self.assertEqual({p.name for p in self.config.parent.iterdir()},
                         {"settings.json", ".settings.json.lock"})

    def test_live_view_on_ephemeral_port(self):
        import http.client
        import re
        import socketserver
        import threading
        from queue import Queue

        self.store.init("", "local test")
        urls = Queue()
        args = SimpleNamespace(host="127.0.0.1", port=0)
        serve = socketserver.BaseServer.serve_forever

        def exercise(server):
            thread = threading.Thread(target=serve, args=(server, 0.02))
            thread.start()
            conn = http.client.HTTPConnection(*server.server_address, timeout=3)

            def get(path, status):
                conn.request("GET", path)
                response = conn.getresponse()
                self.assertEqual(response.status, status)
                self.assertEqual(response.getheader("Cache-Control"), "no-store")
                return response.read().decode()

            try:
                self.assertEqual(urls.get(timeout=3), f"http://127.0.0.1:{server.server_address[1]}/")
                page = get("/", 200)
                poll, = re.findall(r'const POLL_URL = "([^"]+)";', page)
                self.assertEqual(page.count(poll), 1)
                self.assertEqual(json.loads(get(poll, 200))["project"]["goal"], "local test")
                conn.request("GET", poll)
                response = conn.getresponse()
                tag = response.getheader("ETag")
                self.assertTrue(tag)
                response.read()
                conn.request("GET", poll, headers={"If-None-Match": tag})
                response = conn.getresponse()
                self.assertEqual(response.status, 304)
                self.assertEqual(response.read(), b"")
                self.store.add_fact("new", "test")
                conn.request("GET", poll, headers={"If-None-Match": tag})
                response = conn.getresponse()
                self.assertEqual(response.status, 200)
                self.assertNotEqual(response.getheader("ETag"), tag)
                self.assertIn(b'"new"', response.read())
                get("/missing", 404)
                with patch.object(sapper, "build_graph_view", side_effect=OSError("private path")):
                    self.assertNotIn("private path", get(poll, 500))
            finally:
                conn.close()
                server.shutdown()
                thread.join()

        with patch.object(sapper, "_try_open_url", urls.put), patch.object(
                socketserver.BaseServer, "serve_forever", exercise):
            sapper._view_serve(self.store, args)
