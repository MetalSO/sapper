"""Run with python tests/bench_org_msgs.py [row_count]."""
import io
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path
from statistics import median
from time import perf_counter
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import orgmem
import sapper


def benchmark(count):
    current = orgmem.OrgMemory.list_messages

    def legacy(self, kind=None, *, limit=None):
        return current(self, kind=kind)[:limit]

    with tempfile.TemporaryDirectory() as root:
        mem = orgmem.OrgMemory(Path(root) / "orgmem.db")
        with mem._db.transaction() as db:
            db.executemany(
                "INSERT INTO message(from_role, kind, body, created_at) "
                "VALUES (1, 'intel', ?, '2026-01-01T00:00:00Z')",
                ((str(i),) for i in range(count)),
            )
        argv = ["--store", root, "org", "msgs", "--limit", "20"]
        timings = {legacy: [], current: []}
        expected = None
        for i in range(6):
            for method in ([legacy, current] if i % 2 else [current, legacy]):
                with patch.object(orgmem.OrgMemory, "list_messages", method), redirect_stdout(io.StringIO()) as out:
                    start = perf_counter()
                    rc = sapper.main(argv)
                    elapsed = perf_counter() - start
                if expected is None:
                    expected = out.getvalue()
                if rc or out.getvalue() != expected or len(expected.splitlines()) != min(count, 20):
                    raise AssertionError("unexpected CLI output")
                if i:  # discard warm-up
                    timings[method].append(elapsed)
        old, new = (median(timings[m]) * 1000 for m in (legacy, current))
        print(f"{count} rows, median sapper.main: {old:.2f} -> {new:.2f} ms ({old/new:.1f}x)")


if __name__ == "__main__":
    benchmark(int(sys.argv[1]) if len(sys.argv) > 1 else 300_000)
