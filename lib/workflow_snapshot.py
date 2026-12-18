"""Offline JSON graph interchange. No model, network or execution dependencies."""
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path


DIRECTORIES = ("facts", "intents", "hints")
NODE = re.compile(r"(facts|intents|hints)/[a-z][a-z0-9_-]{0,16}\.json")
VERSION = 2

# Read-only projections for offline review. Original bytes remain available for
# lossless restoration, including fields introduced by other client versions.
TABLES = {
    "project": "id TEXT PRIMARY KEY, origin TEXT, goal TEXT, status TEXT",
    "facts": """id TEXT PRIMARY KEY, description TEXT, creator TEXT,
                created_at TEXT, source_intent TEXT REFERENCES intents(id)""",
    "intents": """id TEXT PRIMARY KEY, description TEXT, status TEXT,
                  created_at TEXT, target_fact TEXT REFERENCES facts(id)""",
    "dependencies": """intent_id TEXT REFERENCES intents(id), position INTEGER,
                       fact_id TEXT REFERENCES facts(id), PRIMARY KEY(intent_id, position)""",
    "hints": "id TEXT PRIMARY KEY, content TEXT, creator TEXT, created_at TEXT",
}


def _rows(records):
    rows = {table: [] for table in TABLES}
    for name, raw in records.items():
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"expected an object in {name}")
        try:
            key = data["id"]
            if name == "project.json":
                rows["project"].append((key, data["origin"], data["goal"], data["status"]))
            elif name.startswith("facts/"):
                rows["facts"].append((key, data["description"], data["creator"],
                                      data["created_at"], data["source_intent"]))
            elif name.startswith("intents/"):
                rows["intents"].append((key, data["description"], data["status"],
                                        data["created_at"], data["to"]))
                rows["dependencies"].extend((key, i, dep) for i, dep in enumerate(data["from"]))
            else:
                rows["hints"].append((key, data["content"], data["creator"], data["created_at"]))
        except (KeyError, TypeError) as exc:
            raise ValueError(f"invalid snapshot record: {name}") from exc
    return rows


def _write_tables(db, records):
    for table, columns in TABLES.items():
        db.execute(f"CREATE TABLE {table} ({columns})")
    for table, rows in _rows(records).items():
        if rows:
            params = ", ".join("?" for _ in rows[0])
            db.executemany(f"INSERT INTO {table} VALUES ({params})", rows)


def _check_name(name):
    if not isinstance(name, str) or not (name == "project.json" or NODE.fullmatch(name)):
        raise ValueError(f"invalid snapshot path: {name!r}")
    if re.fullmatch(r"con|prn|aux|nul|com[0-9]|lpt[0-9]", Path(name).stem):
        raise ValueError(f"reserved filename: {name}")


def _regular(path):
    if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
        raise ValueError(f"linked path: {path}")


def _capture(root):
    paths = [root / "project.json"]
    for folder in DIRECTORIES:
        directory = root / folder
        _regular(directory)
        paths.extend(directory.iterdir())
    records = {}
    for path in paths:
        _regular(path)
        name = path.relative_to(root).as_posix()
        _check_name(name)
        if not path.is_file():
            raise ValueError(f"unexpected entry: {path}")
        records[name] = path.read_bytes()
    return records


def _digest(records):
    digest = hashlib.sha256()
    for name, data in sorted(records.items()):
        digest.update(name.encode("ascii") + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def _read(path):
    uri = path.resolve().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        records = {}
        for name, data in db.execute("SELECT name, content FROM files"):
            _check_name(name)
            if name in records or not isinstance(data, bytes):
                raise ValueError(f"invalid record: {name}")
            records[name] = data
        manifest = db.execute("SELECT version, digest FROM manifest").fetchall()
        if len(manifest) != 1 or manifest[0][0] not in (1, VERSION) or manifest[0][1] != _digest(records):
            raise ValueError("unsupported snapshot version or checksum mismatch")
        if "project.json" not in records:
            raise ValueError("missing project.json")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if (manifest[0][0], version) not in ((1, 0), (VERSION, VERSION)):
            raise ValueError("inconsistent snapshot version")
        if manifest[0][0] == VERSION:
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise ValueError("invalid snapshot references")
            for table, rows in _rows(records).items():
                actual = db.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()
                if actual != sorted(rows, key=lambda row: row[:2]):
                    raise ValueError(f"snapshot table mismatch: {table}")
        return records


def _validate(store, audit):
    errors = audit(store)
    if errors:
        raise ValueError("invalid graph: " + "; ".join(errors[:5]))


def backup(store, output, audit):
    if store.root.resolve() in output.resolve().parents:
        raise ValueError("choose a snapshot path outside the store")
    store.require()
    _regular(store.lock_file)
    with store.locked():
        records = _capture(store.root)
        _validate(store, audit)
        if _capture(store.root) != records:
            raise ValueError("graph changed during backup")
    return _write(records, output)


def _check_destination(path):
    for parent in path.resolve().parents:
        if (os.path.normcase(parent.name) in DIRECTORIES
                and (parent.parent / "project.json").is_file()):
            raise ValueError("destination inside graph node directory")


def _write(records, output):
    _check_destination(output)
    if not output.name.endswith(".sapper.sqlite"):
        raise ValueError("snapshot filename must end in .sapper.sqlite")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        path = Path(tmp) / "snapshot.db"
        path.touch(mode=0o600)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN")
            db.execute("PRAGMA defer_foreign_keys=ON")
            db.execute(f"PRAGMA user_version={VERSION}")
            db.execute("CREATE TABLE files(name TEXT PRIMARY KEY, content BLOB NOT NULL)")
            db.execute("CREATE TABLE manifest(version INTEGER, digest TEXT)")
            db.executemany("INSERT INTO files VALUES (?, ?)", records.items())
            _write_tables(db, records)
            db.execute("INSERT INTO manifest VALUES (?, ?)", (VERSION, _digest(records)))
        if _read(path) != records:
            raise ValueError("snapshot verification failed")
        os.link(path, output)  # Exclusive publication, including on POSIX.
    return len(records)


def upgrade(source, output, store_type, audit):
    _check_destination(output)
    records = _read(source)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        _stage(records, store_type(Path(tmp)), audit)
    return _write(records, output)


def _stage(records, store, audit):
    for folder in DIRECTORIES:
        (store.root / folder).mkdir()
    for name, data in records.items():
        (store.root / name).write_bytes(data)
    _validate(store, audit)


def restore(source, store, audit):
    records = _read(source)
    root = store.root
    _check_destination(root)
    with store.lifecycle(), tempfile.TemporaryDirectory(dir=root.parent) as tmp:
        staged = Path(tmp) / "graph"
        staged.mkdir(mode=0o700)
        _stage(records, type(store)(staged), audit)
        _publish(staged, root)
    return len(records)


def _publish(staged, root):
    """Expose the complete tree in one operation, never replace even an empty directory."""
    if os.name == "nt":
        staged.rename(root)  # Windows rename always refuses existing destinations.
        return
    import ctypes
    import sys
    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(staged), os.fsencode(root)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        # AT_FDCWD, RENAME_NOREPLACE
        result = libc.renameat2(-100, src, -100, dst, 1)
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        result = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    else:
        raise OSError("filesystem needs exclusive directory rename support")
    if result:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(root))
