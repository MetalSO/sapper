"""Local file primitives shared by Sapper storage code."""
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl


@contextmanager
def file_lock(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as fh:
        if os.name == "nt":
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        # Closing the descriptor releases the lock, including on error.
        yield


def read_json(path: Path) -> dict:
    # Small nodes are consumed in full. Avoid two stream wrappers per file.
    with open(path, "rb", buffering=0) as fh:
        raw = fh.read()
    return json.loads(raw.decode("utf-8"))


def atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A PID-only temporary name collides when two threads in one process write
    # the same node.  Create the temporary file in the destination directory so
    # `os.replace` stays atomic on the same filesystem, and clean it up if
    # serialization or replacement fails.
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
