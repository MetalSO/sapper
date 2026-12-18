"""Short-lived SQLite connections. Callers own schema and business rules."""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


class SQLiteStore:
    def __init__(self, path, *, wal=False, timeout_ms=5000, row_factory=None):
        self.path = Path(path)
        self.wal = wal
        self.timeout_ms = int(timeout_ms)
        self.row_factory = row_factory

    @contextmanager
    def connection(self):
        with closing(sqlite3.connect(str(self.path), timeout=self.timeout_ms / 1000)) as db:
            db.row_factory = self.row_factory
            db.execute("PRAGMA foreign_keys=ON")
            if self.wal:
                db.execute("PRAGMA journal_mode=WAL")
            yield db

    @contextmanager
    def transaction(self, *, immediate=False):
        """Explicit BEGIN covers DDL too. Roll back on body or commit failure."""
        with self.connection() as db, db:
            db.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            yield db

    def initialize(self, schema):
        """Run a trusted schema script without transaction control statements."""
        with self.connection() as db, db:
            # executescript commits a pending transaction before starting its script.
            db.executescript("BEGIN;\n" + schema)

    def query(self, sql, params=()):
        with self.connection() as db:
            db.execute("PRAGMA query_only=ON")
            return db.execute(sql, params).fetchall()


@contextmanager
def open_snapshot(path):
    """Only for immutable offline files, never a live database with a WAL."""
    uri = Path(path).resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        yield db
