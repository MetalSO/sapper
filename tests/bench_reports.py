"""Local reporting benchmarks. Run with python tests/bench_reports.py."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from statistics import median
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import sapper


def measure(name, fn):
    expected = fn()
    elapsed = []
    for _ in range(5):
        start = perf_counter()
        result = fn()
        elapsed.append(perf_counter() - start)
        if result != expected:
            raise AssertionError(name)
    print(f"{name}: {median(elapsed)*1000:.2f} ms")


def benchmark(root, count=500):
    store = sapper.Store(root)
    store.init("local", "report")
    fact = store.add_fact("sample", "test")
    intent = store.add_intent([fact["id"]], "example", "test")
    for i in range(2, count + 1):
        fid, iid = f"f{i:03}", f"i{i:03}"
        (store.facts_dir / f"{fid}.json").write_text(json.dumps(dict(fact, id=fid)))
        node = dict(intent, id=iid)
        node["from"] = [fid]
        (store.intents_dir / f"{iid}.json").write_text(json.dumps(node))
    project = store.load_project()
    project["counters"].update(fact=count, intent=count)
    sapper.atomic_write_json(store.project_file, project)
    if sapper.validate_graph(store):
        raise AssertionError("invalid fixture")
    for fn in (sapper.render_status, sapper.render_graph_text, sapper.render_history_block,
               sapper.validate_graph, sapper._render_static_html):
        measure(fn.__name__, lambda: fn(store))
    for args in (["--version"], ["--store", str(root), "status"]):
        measure("process " + args[-1], lambda: subprocess.check_output(
            [sys.executable, sapper.__file__, *args]))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        benchmark(Path(tmp) / "graph")
