import io
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import sapper
from sqlite_store import SQLiteStore, open_snapshot


class SQLiteStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "记录 #1.db"
        self.store = SQLiteStore(self.path)

    def test_schema_failure_is_atomic(self):
        with self.assertRaises(sqlite3.OperationalError):
            self.store.initialize("CREATE TABLE docs(id INTEGER); INVALID SQL;")
        self.assertEqual(self.store.query("SELECT name FROM sqlite_master"), [])

    def test_rollback_and_close(self):
        with self.assertRaises(KeyboardInterrupt):
            with self.store.transaction(immediate=True) as conn:
                conn.execute("CREATE TABLE docs(id INTEGER)")
                raise KeyboardInterrupt
        with self.assertRaises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
        self.assertEqual(self.store.query("SELECT name FROM sqlite_master"), [])

    def test_deferred_constraint_failure_rolls_back(self):
        self.store.initialize("""
            CREATE TABLE docs(id INTEGER PRIMARY KEY);
            CREATE TABLE notes(doc INTEGER REFERENCES docs(id) DEFERRABLE INITIALLY DEFERRED);
        """)
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.transaction() as conn:
                conn.execute("INSERT INTO docs VALUES (1)")
                conn.execute("INSERT INTO notes VALUES (2)")
        self.assertEqual(self.store.query("SELECT * FROM docs"), [])
        self.assertEqual(self.store.query("SELECT * FROM notes"), [])

    def test_wal_and_query_policy(self):
        db = SQLiteStore(self.path, wal=True, row_factory=sqlite3.Row, timeout_ms=2500)
        db.initialize("CREATE TABLE docs(id INTEGER);")
        self.assertEqual(db.query("PRAGMA journal_mode")[0][0], "wal")
        self.assertEqual(db.query("PRAGMA busy_timeout")[0][0], 2500)
        self.assertEqual(db.query("SELECT ? AS id", (3,))[0]["id"], 3)
        with self.assertRaises(sqlite3.OperationalError):
            db.query("INSERT INTO docs VALUES (1)")

    def test_snapshot_read_does_not_create_or_modify(self):
        with self.assertRaises(sqlite3.OperationalError):
            with open_snapshot(self.path):
                self.fail("missing snapshot opened")
        self.assertFalse(self.path.exists())
        self.store.initialize("CREATE TABLE docs(id INTEGER);")
        before = self.path.read_bytes()
        with open_snapshot(self.path) as conn:
            with self.assertRaises(sqlite3.OperationalError):
                conn.execute("DROP TABLE docs")
        self.assertEqual(self.path.read_bytes(), before)

    def test_cli_reports_corrupt_database_without_overwrite(self):
        path = self.root / "orgmem.db"
        path.write_bytes(b"invalid database contents")
        err = io.StringIO()
        with redirect_stderr(err):
            rc = sapper.main(["--store", str(self.root), "org", "roles"])
        self.assertEqual(rc, 1)
        self.assertTrue(err.getvalue().startswith("sapper: "))
        self.assertEqual(path.read_bytes(), b"invalid database contents")
