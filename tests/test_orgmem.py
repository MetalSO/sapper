import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

import orgmem  # noqa: E402


class OrgMemTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / ".sapper" / "orgmem.db"
        self.mem = orgmem.OrgMemory(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()


class SchemaTests(OrgMemTestBase):
    def test_init_schema_idempotent(self):
        self.mem.init_schema()
        self.mem.init_schema()  # must not raise
        OrgMemory2 = orgmem.OrgMemory(self.db_path)  # reopen same file
        OrgMemory2.init_schema()
        rid = OrgMemory2.create_role("alpha", "scout")
        self.assertEqual(OrgMemory2.get_role(rid)["name"], "alpha")

    def test_db_created_under_dot_sapper(self):
        self.assertTrue(self.db_path.exists())
        self.assertEqual(self.db_path.parent.name, ".sapper")


class RoleTests(OrgMemTestBase):
    def test_create_and_retire_role(self):
        rid = self.mem.create_role("scout-1", "scout", created_by="commander",
                                   meta={"focus": "recon"})
        role = self.mem.get_role(rid)
        self.assertEqual(role["status"], "active")
        self.assertEqual(role["meta"], {"focus": "recon"})
        self.mem.retire_role(rid)
        role = self.mem.get_role(rid)
        self.assertEqual(role["status"], "retired")
        self.assertIsNotNone(role["retired_at"])
        self.assertEqual([r["role_id"] for r in self.mem.list_roles("active")], [])

    def test_custom_kind_allowed(self):
        rid = self.mem.create_role("crypto-wiz", "custom-specialist")
        self.assertEqual(self.mem.get_role(rid)["kind"], "custom-specialist")


class LineageTests(OrgMemTestBase):
    def test_lineage_direct_and_transitive(self):
        gen = self.mem.create_role("general-1", "general")
        scout = self.mem.create_role("scout-1", "scout")
        soldier = self.mem.create_role("soldier-1", "soldier")
        self.mem.add_lineage(gen, scout, reason="need recon")
        self.mem.add_lineage(scout, soldier, reason="escalate")
        # direct
        self.assertEqual(self.mem.lineage_parents(scout)[0]["parent_role_id"], gen)
        self.assertEqual(
            [l["child_role_id"] for l in self.mem.lineage_children(scout)],
            [soldier],
        )
        # transitive
        self.assertEqual(self.mem.lineage_ancestors(soldier), [scout, gen])
        self.assertEqual(self.mem.lineage_descendants(gen), [scout, soldier])


class MessageTests(OrgMemTestBase):
    def test_limit_after_filters(self):
        self.mem.send_message(1, None, "task", "skip")
        self.mem.send_message(1, None, "intel", "first")
        self.mem.send_message(1, None, "intel", "second")
        query = self.mem.list_messages
        self.assertEqual(query(kind="intel", limit=1), query(kind="intel")[:1])
        self.assertEqual(query(since="9999", limit=1), [])
        self.assertEqual(query(limit=0), [])
        self.assertEqual(query(limit=2**80), query())
        for invalid in (-1, True, 1.5):
            with self.assertRaises(orgmem.OrgMemError):
                query(limit=invalid)

    def test_messages_for_role_includes_broadcast(self):
        a = self.mem.create_role("a", "scout")
        b = self.mem.create_role("b", "soldier")
        c = self.mem.create_role("c", "communicator")
        self.mem.send_message(a, b, "task", "scan target", refs={"challenge": "web-1"})
        self.mem.send_message(a, None, "broadcast", "new target up")
        self.mem.send_message(b, c, "intel", "found port 22")
        msgs_b = self.mem.messages_for_role(b)
        self.assertEqual(len(msgs_b), 3)
        self.assertEqual(msgs_b[0]["refs"], {"challenge": "web-1"})
        msgs_a_intel = self.mem.messages_for_role(a, kind="intel")
        self.assertEqual([m["body"] for m in msgs_a_intel], [])
        self.assertEqual(len(self.mem.list_messages(kind="broadcast")), 1)


class AttemptTests(OrgMemTestBase):
    def test_attempt_aggregation_by_challenge(self):
        r1 = self.mem.create_role("r1", "soldier")
        r2 = self.mem.create_role("r2", "scout")
        self.mem.record_attempt("web-1", r1, "sqli", "fail", evidence="403")
        self.mem.record_attempt("web-1", r1, "xss", "partial")
        self.mem.record_attempt("web-1", r2, "sqli w/ tamper", "success")
        self.mem.record_attempt("web-2", r2, "enum", "fail")
        attempts = self.mem.attempts_for_challenge("web-1")
        self.assertEqual(len(attempts), 3)
        summary = self.mem.attempt_summary("web-1")
        self.assertEqual(summary["total"], 3)
        self.assertEqual(summary["by_result"],
                         {"fail": 1, "partial": 1, "success": 1})
        self.assertEqual(summary["by_role"][r1], {"fail": 1, "partial": 1})
        self.assertEqual(len(self.mem.attempts_for_role(r2)), 2)


class TechniqueCardTests(OrgMemTestBase):
    def test_card_write_and_search(self):
        r1 = self.mem.create_role("r1", "soldier")
        aid = self.mem.record_attempt("web-1", r1, "sqli", "success")
        cid = self.mem.create_technique_card(
            "Union-based SQLi",
            applies_to=["web", "sqli"],
            steps=["find injectable param", "determine column count",
                   "extract schema"],
            source={"attempt_ids": [aid], "role_ids": [r1]},
        )
        card = self.mem.get_technique_card(cid)
        self.assertEqual(card["title"], "Union-based SQLi")
        self.assertIn("determine column count", card["steps"])
        self.assertEqual(card["source"]["attempt_ids"], [aid])
        hits = self.mem.technique_cards(tag="sqli")
        self.assertEqual([c["id"] for c in hits], [cid])
        self.assertEqual(len(self.mem.technique_cards()), 1)


class ReplayTests(OrgMemTestBase):
    def test_replay_resume_no_loss_no_dup(self):
        a = self.mem.create_role("a", "general")          # event 1
        b = self.mem.create_role("b", "scout")            # event 2
        self.mem.add_lineage(a, b)                        # event 3
        self.mem.send_message(a, b, "task", "recon")      # event 4
        self.mem.record_attempt("c1", b, "nmap", "fail")  # event 5

        all_events = self.mem.replay()
        self.assertEqual(len(all_events), 5)
        self.assertEqual(
            [e["type"] for e in all_events],
            ["role.create", "role.create", "lineage.add",
             "message.send", "attempt.record"],
        )
        ids = [e["event_id"] for e in all_events]
        self.assertEqual(ids, sorted(ids))
        for e in all_events:
            self.assertIsInstance(e["payload"], dict)
        # resume from the middle: exactly the tail, no dup/loss
        tail = self.mem.replay(since_event_id=all_events[1]["event_id"])
        self.assertEqual([e["event_id"] for e in tail], ids[2:])
        self.assertEqual(tail[0]["type"], "lineage.add")


class ConcurrencyTests(OrgMemTestBase):
    def test_two_writers_200_events(self):
        n_threads, n_each = 2, 100
        errors = []

        def writer(tag):
            mem = orgmem.OrgMemory(self.db_path)  # own instance per writer
            try:
                rid = mem.create_role(f"w-{tag}", "soldier")
                for i in range(n_each - 1):
                    mem.record_attempt(f"ch-{tag}", rid, f"approach-{i}",
                                       "success" if i % 3 == 0 else "fail")
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(t,))
                   for t in range(n_threads)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])
        self.assertEqual(self.mem.event_count(), n_threads * n_each)
        events = self.mem.replay()
        self.assertEqual(len(events), 200)
        # every payload is valid parsed JSON with an id field
        for e in events:
            self.assertIsInstance(e["payload"], dict)
            self.assertIn("type", e)


if __name__ == "__main__":
    unittest.main()
