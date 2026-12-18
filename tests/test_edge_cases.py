"""Local regression cases for persistence and graph integrity."""
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
import kb
import orgmem
import sapper
import workflow_snapshot as snapshots


class LocalCases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = sapper.Store(self.root / "data")
        self.store.init("", "review")
        self.store.add_fact("draft", "editor")
        self.store.add_intent(["f001"], "check", "editor")

    def test_missing_input_blocks_all_results(self):
        s = self.store
        (s.facts_dir / "f001.json").unlink()
        for method, args in [
            (s.claim_intent, ("i001", "editor")),
            (s.conclude_intent, ("i001", "goal", "editor")),
            (s.add_fact, ("draft", "editor", "i001")),
            (s.conclude_with_new_fact, ("i001", "draft", "editor")),
        ]:
            with self.subTest(method=method.__name__), self.assertRaises(sapper.FGError):
                method(*args)
        self.assertEqual(s.load_project()["status"], "active")
        self.assertEqual(s.get_intent("i001")["status"], "open")

    def test_cycles_rejected_before_writing_and_during_audit(self):
        s = self.store
        with self.assertRaisesRegex(sapper.FGError, "cycle"):
            s.conclude_intent("i001", "f001", "editor")
        s.conclude_with_new_fact("i001", "revision", "editor")
        i = s.add_intent(["f002"], "check again", "editor")
        with self.assertRaisesRegex(sapper.FGError, "cycle"):
            s.conclude_intent(i["id"], "f001", "editor")
        i.update(to="f001", status="done")
        s.save_intent(i)
        self.assertIn("dependency cycle", sapper.validate_graph(s))

    def test_completion_counter_and_duplicate_edge(self):
        i = self.store.complete_project(["f001"], "checked", "editor")
        self.assertEqual(self.store.load_project()["counters"]["intent"], 2)
        self.store.save_intent(dict(i, id="i003"))
        self.assertIn("multiple completion edges", sapper.validate_graph(self.store))

    def test_worker_and_corrupt_state(self):
        s = self.store
        with self.assertRaises(sapper.FGError):
            s.claim_intent("i001", "  ")
        i = s.get_intent("i001")
        for status in ([], {}, "claimed"):
            s.save_intent(dict(i, status=status))
            self.assertTrue(sapper.validate_graph(s))
            self.assertEqual(s.list_intents(), [])
        s.save_intent(dict(i, **{"from": ["f001", "f001"]}))
        self.assertIn("duplicate dependency", str(sapper.validate_graph(s)))

    def test_claim_any_respects_owner(self):
        s = self.store
        s.claim_intent("i001", "owner")
        args = SimpleNamespace(store=s.root, worker="other", claim=True, any=True)
        self.assertEqual(sapper.cmd_pick(args), 0)
        self.assertEqual(s.get_intent("i001")["worker"], "owner")

    def test_ambiguous_id(self):
        s = self.store
        sapper.atomic_write_json(s.facts_dir / "i001.json", dict(s.get_fact("f001"), id="i001"))
        self.assertIn("ambiguous", str(sapper.validate_graph(s)))
        with self.assertRaisesRegex(sapper.FGError, "ambiguous"):
            s.update_doc("i001", "new")

    def test_project_identity_and_counter_range(self):
        s = self.store
        project = s.load_project()
        s.save_project(dict(project, id="other"))
        self.assertIn("project id", str(sapper.validate_graph(s)))
        project["counters"]["fact"] = 10**16 - 1
        s.save_project(project)
        with self.assertRaises(sapper.FGError):
            s.add_fact("revision", "editor")
        self.assertEqual(s.load_project(), project)

    def test_old_writer_after_force(self):
        s = self.store
        sapper.cmd_init(SimpleNamespace(store=s.root, goal="new", origin="", force=True))
        with self.assertRaisesRegex(sapper.FGError, "replaced"):
            s.add_fact("late", "editor")
        self.assertEqual([f["id"] for f in sapper.Store(s.root).list_facts()], ["goal"])

    def test_replay_can_itself_be_interrupted(self):
        s = self.store
        with patch.object(s, "save_intent", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                s.add_fact("revision", "editor", "i001")
            with self.assertRaises(OSError):
                s.require()
        s.require()
        self.assertFalse(s.journal.exists())
        self.assertEqual(s.get_intent("i001")["to"], "f002")
        self.assertEqual(sapper.validate_graph(s), [])

    def test_replay_preserves_intervening_manual_edits(self):
        s = self.store
        with patch.object(s, "save_intent", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                s.add_fact("revision", "editor", "i001")
        original = s.get_intent("i001")
        s.save_intent(dict(original, doc="manual edit"))
        with self.assertRaisesRegex(sapper.FGError, "conflicts"):
            s.require()
        self.assertEqual(s.get_intent("i001")["doc"], "manual edit")
        self.assertTrue(s.journal.exists())

    def test_nested_snapshot_outputs(self):
        s = self.store
        src = self.root / "a.sapper.sqlite"
        snapshots.backup(s, src, sapper.validate_graph)
        with self.assertRaisesRegex(ValueError, "node directory"):
            snapshots.restore(src, sapper.Store(s.facts_dir / "nested"), sapper.validate_graph)
        with self.assertRaisesRegex(ValueError, "node directory"):
            snapshots.upgrade(src, s.hints_dir / "b.sapper.sqlite", sapper.Store, sapper.validate_graph)
        snapshots.backup(s, self.root / "next.sapper.sqlite", sapper.validate_graph)

    def test_budget(self):
        for minutes, deadline in [(0, None), (-1, None), (0, "2026-10-17")]:
            with self.assertRaises(sapper.FGError):
                sapper.deadline_from_args(SimpleNamespace(minutes=minutes, deadline=deadline))

    def test_kb_concurrent_publication(self):
        k = kb.KnowledgeBase(self.root / "kb")
        def publish(n):
            try:
                return k.add(str(n), entry_id="kb001")
            except kb.KBError:
                return None
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(sum(bool(r) for r in pool.map(publish, range(8))), 1)
            ids = {e["id"] for e in pool.map(k.add, map(str, range(8)))}
        self.assertEqual(len(ids), 8)
        self.assertEqual(len(k.list_entries()), 9)
        sapper.atomic_write_json(k.entries_dir / "kb999.json", {"id": "kb999", "title": [], "tags": None})
        self.assertEqual(len(k.list_entries()), 9)

    def test_lineage_and_limits(self):
        m = orgmem.OrgMemory(self.root / "roles.db")
        m.init_schema()
        ids = [m.create_role(str(n), "editor") for n in range(66)]
        for a, b in zip(ids, ids[1:] + ids[:1]):
            m.add_lineage(a, b)
        self.assertEqual(m.lineage_descendants(ids[0]), ids[1:])
        self.assertEqual(m.lineage_ancestors(ids[0]), ids[:0:-1])
        self.assertEqual(m.replay(limit=0), [])
        with self.assertRaises(orgmem.OrgMemError):
            m.messages_for_role(ids[0], limit=-1)

    def test_html_publish_failure(self):
        out = self.root / "view.html"
        args = SimpleNamespace(store=self.store.root, out=out, serve=False, print=False)
        with patch.object(sapper.os, "link", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                sapper.cmd_view(args)
        self.assertFalse(out.exists())
