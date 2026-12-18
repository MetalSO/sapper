import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import sapper
import workflow_snapshot as snapshots


class WorkflowSnapshotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = sapper.Store(self.root / ".sapper")
        self.store.init("", "文稿校对")
        self.store.add_fact("原稿", "editor")
        self.file = self.root / "备份.sapper.sqlite"
        self.dest = sapper.Store(self.root / "recovered")

    def backup(self):
        snapshots.backup(self.store, self.file, sapper.validate_graph)

    def restore(self):
        snapshots.restore(self.file, self.dest, sapper.validate_graph)

    def test_queryable_archive(self):
        iid = self.store.add_intent(["f001"], "校对", "editor")["id"]
        self.store.conclude_with_new_fact(iid, "定稿", "editor")
        self.store.add_hint("检查日期", "editor")
        self.backup()
        with closing(sqlite3.connect(self.file)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (2,))
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            self.assertEqual(db.execute("SELECT goal FROM project").fetchone(), ("文稿校对",))
            self.assertEqual(db.execute("SELECT content FROM hints").fetchone(), ("检查日期",))
            self.assertEqual(db.execute("""
                SELECT d.fact_id, i.description, f.description FROM dependencies d
                JOIN intents i ON d.intent_id=i.id JOIN facts f ON i.target_fact=f.id
            """).fetchall(), [("f001", "校对", "定稿")])
        self.restore()
        self.assertEqual(snapshots._capture(self.store.root), snapshots._capture(self.dest.root))

    def test_legacy_upgrade_keeps_original(self):
        records = snapshots._capture(self.store.root)
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("CREATE TABLE files(name TEXT PRIMARY KEY, content BLOB NOT NULL)")
            db.execute("CREATE TABLE manifest(version INTEGER, digest TEXT)")
            db.executemany("INSERT INTO files VALUES (?, ?)", records.items())
            db.execute("INSERT INTO manifest VALUES (1, ?)", (snapshots._digest(records),))
        before = self.file.read_bytes()
        self.restore()
        output = self.root / "v2.sapper.sqlite"
        self.assertEqual(sapper.main(["snapshot", "upgrade", str(self.file), "--out", str(output)]), 0)
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(snapshots._read(output), records)
        with closing(sqlite3.connect(output)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM facts").fetchone(), (2,))

    def test_modified_projection_refused(self):
        self.backup()
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("UPDATE project SET goal='edited'")
        with self.assertRaisesRegex(ValueError, "table mismatch"):
            self.restore()
        self.assertFalse(self.dest.root.exists())

    def test_sql_failure_leaves_no_snapshot(self):
        with patch.object(snapshots, "_write_tables", side_effect=sqlite3.OperationalError("full")):
            with self.assertRaises(sqlite3.OperationalError):
                self.backup()
        self.assertFalse(self.file.exists())

    def test_cli_roundtrip(self):
        (self.store.root / "orgmem.db").write_bytes(b"excluded")
        for store, action in [(self.store, "backup"), (self.dest, "restore")]:
            self.assertEqual(sapper.main(["--store", str(store.root), "snapshot",
                                          action, str(self.file)]), 0)
        self.assertEqual(snapshots._capture(self.store.root), snapshots._capture(self.dest.root))
        self.assertFalse((self.dest.root / "orgmem.db").exists())

    def test_exclusive_destinations(self):
        self.backup()
        before = self.file.read_bytes()
        with self.assertRaises(FileExistsError):
            self.backup()
        self.assertEqual(before, self.file.read_bytes())
        self.dest.root.mkdir()
        with self.assertRaises(FileExistsError):
            self.restore()

    def test_corruption(self):
        self.backup()
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("DELETE FROM files WHERE name='facts/f001.json'")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.restore()
        self.assertFalse(self.dest.root.exists())

    def test_untrusted_path(self):
        self.backup()
        with closing(sqlite3.connect(self.file)) as db, db:
            db.execute("INSERT INTO files VALUES ('../outside', X'00')")
        with self.assertRaisesRegex(ValueError, "invalid snapshot path"):
            self.restore()
        self.assertFalse((self.root / "outside").exists())

    def test_interrupted_restore(self):
        self.backup()
        with patch.object(snapshots, "_publish", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.restore()
        self.assertFalse(self.dest.root.exists())
        self.restore()

    def test_inconsistent_graph_not_published(self):
        project = self.store.load_project()
        project["status"] = "completed"
        self.store.save_project(project)
        with self.assertRaisesRegex(ValueError, "invalid graph"):
            self.backup()
        self.assertFalse(self.file.exists())

    def test_interrupted_link_replayed_before_backup(self):
        iid = self.store.add_intent(["f001"], "review", "editor")["id"]
        with patch.object(self.store, "save_intent", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.store.conclude_with_new_fact(iid, "draft", "editor")
        self.assertTrue(self.store.journal.exists())
        self.backup()
        self.restore()
        self.assertEqual(self.dest.get_intent(iid)["to"], "f002")
        self.assertEqual(self.dest.get_fact("f002")["source_intent"], iid)
        self.assertFalse(self.store.journal.exists())

    def test_interrupted_completion_recovers_on_reopen(self):
        save = self.store.save_project

        def interrupt(project):
            if project["status"] == "completed":
                raise OSError("interrupted")
            save(project)

        with patch.object(self.store, "save_project", side_effect=interrupt):
            with self.assertRaises(OSError):
                self.store.complete_project(["f001"], "reviewed", "editor")
        reopened = sapper.Store(self.store.root)
        reopened.require()
        self.assertEqual(reopened.load_project()["status"], "completed")
        self.assertEqual(sapper.validate_graph(reopened), [])
        self.backup()

    def test_archive_keeps_extra_files(self):
        (self.store.root / "notes.txt").write_text("private")
        (self.store.root / "orgmem.db").write_bytes(b"keep")
        with patch.object(Path, "cwd", return_value=self.root):
            self.assertEqual(sapper.main(["--store", str(self.store.root), "teardown", "--purge"]), 0)
        backup, = self.root.glob(".sapper.backup-*")
        self.assertEqual((backup / "notes.txt").read_text(), "private")
        self.assertEqual((backup / "orgmem.db").read_bytes(), b"keep")
