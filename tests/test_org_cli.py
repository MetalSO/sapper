"""Tests for the `sapper org` CLI (organizational memory, lib/orgmem.py).

Drives sapper.main() with a temp --store and asserts the observable contract:
spawn/hire/retire lineage, org messages, per-challenge attempts, technique
cards and event replay. Stdlib only; fcntl is stubbed on non-POSIX hosts.
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

if os.name != "posix":  # sapper.py uses fcntl for graph locks (Linux container);
    import types        # stub it so the suite also runs on a Windows host.
    _fcntl = types.ModuleType("fcntl")
    _fcntl.flock = staticmethod(lambda fd, op: None)
    _fcntl.LOCK_EX = 2
    _fcntl.LOCK_UN = 8
    sys.modules.setdefault("fcntl", _fcntl)

import sapper  # noqa: E402


def run(*argv):
    """Run sapper CLI, return (exit_code, stdout)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = sapper.main(list(argv))
    return rc, buf.getvalue()


class OrgCliTests(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.store = str(Path(self._td.name) / ".sapper")

    def tearDown(self):
        self._td.cleanup()

    def org(self, *argv):
        return run("--store", self.store, "org", *argv)

    def test_spawn_roles_and_lineage_tree(self):
        rc, out = self.org("spawn", "commander", "--kind", "general")
        self.assertEqual(rc, 0)
        self.assertIn("r1", out)
        rc, out = self.org("spawn", "scout-web", "--kind", "scout",
                           "--parent", "1", "--reason", "web challenge needs recon")
        self.assertEqual(rc, 0)
        self.assertIn("r2", out)
        self.assertIn("r1 -> r2", out)

        rc, out = self.org("roles")
        self.assertEqual(rc, 0)
        self.assertIn("commander", out)
        self.assertIn("scout-web", out)

        rc, out = self.org("tree", "--role-id", "1")
        self.assertIn("descendant\tr2", out)
        rc, out = self.org("tree", "--role-id", "2")
        self.assertIn("ancestor\tr1", out)

    def test_retire_marks_status(self):
        self.org("spawn", "worker-1")
        rc, out = self.org("retire", "--role-id", "1")
        self.assertEqual(rc, 0)
        rc, out = self.org("roles", "--status", "retired")
        self.assertIn("worker-1", out)
        rc, out = self.org("roles", "--status", "active")
        self.assertNotIn("worker-1", out)

    def test_global_message_limit(self):
        for body in ("first", "second"):
            self.assertEqual(self.org("msg", "--from-role", "1", body)[0], 0)
        self.assertEqual(self.org("msgs", "--limit", "0"), (0, ""))
        rc, out = self.org("msgs", "--limit", "1")
        self.assertEqual(rc, 0)
        self.assertIn("first", out)
        self.assertNotIn("second", out)

    def test_message_broadcast_and_direct(self):
        self.org("spawn", "a")
        self.org("spawn", "b")
        rc, out = self.org("msg", "--from-role", "1", "--to-role", "2",
                           "--kind", "task", "try sqli on login")
        self.assertEqual(rc, 0)
        self.assertIn("r1 -> r2", out)
        rc, out = self.org("msgs", "--role-id", "2")
        self.assertIn("sqli", out)
        rc, out = self.org("msgs", "--kind", "intel")
        self.assertNotIn("sqli", out)

    def test_attempts_and_summary(self):
        self.org("spawn", "w")
        rc, _ = self.org("attempt", "--challenge", "42", "--role-id", "1",
                         "--approach", "nmap -sV", "--result", "fail")
        self.assertEqual(rc, 0)
        self.org("attempt", "--challenge", "42", "--role-id", "1",
                 "--approach", "feroxbuster", "--result", "success")
        rc, out = self.org("attempts", "--challenge", "42")
        self.assertIn('"fail": 1', out)
        self.assertIn('"success": 1', out)
        self.assertIn("feroxbuster", out)

    def test_cards_and_tag_filter(self):
        rc, out = self.org("card", "--title", "ctf.show 文件包含套路",
                           "--tag", "web", "--tag", "lfi",
                           "--steps", "1. 找参数\n2. php://filter")
        self.assertEqual(rc, 0)
        rc, out = self.org("cards", "--tag", "lfi")
        self.assertIn("文件包含", out)
        rc, out = self.org("cards", "--tag", "crypto")
        self.assertIn("(no technique cards)", out)

    def test_replay_full_history(self):
        self.org("spawn", "c")
        self.org("spawn", "s", "--kind", "scout", "--parent", "1")
        rc, out = self.org("replay")
        self.assertIn("role.create", out)
        self.assertIn("lineage.add", out)
        # incremental replay from a mid-stream event id loses nothing after it
        rc, out = self.org("replay", "--since", "1")
        self.assertNotIn("e1\t", out)
        self.assertIn("e2\t", out)

    def test_missing_required_arg_is_fgerror(self):
        rc = sapper.main(["--store", self.store, "org", "spawn"])
        self.assertEqual(rc, 1)  # FGError -> exit 1, no traceback


if __name__ == "__main__":
    unittest.main()
