"""Tests for the unified flag-submission semantics across platforms.

Covers the contract shared by lib/sapper.py (cmd_flag / _bench_submit_recorded
via _submit_verdict) and docker/commander/worker.sh finish_flags:

    explicit correct            -> ledger 'submitted', exit 0
    duplicate / already (409)   -> ledger 'submitted', exit 0
    explicit incorrect          -> ledger 'rejected',  exit 1
    transport error / ambiguous -> ledger stays 'recorded' (retryable)

Standard library only; the platform client is mocked — no network.
"""
import argparse
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


class FakeClient:
    """Duck-typed stand-in for ArenaClient / CTFdClient."""

    def __init__(self, reply=None, exc=None, challenges=None):
        self.reply = reply
        self.exc = exc
        self.challenges = challenges if challenges is not None else []
        self.submissions = []

    def submit_flag(self, code, flag):
        self.submissions.append((code, flag))
        if self.exc is not None:
            raise self.exc
        return self.reply

    def list_challenges(self):
        return self.challenges


class FakeArenaError(Exception):
    """Mimics arena.ArenaError / ctfd.ArenaError (carries .status)."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class SubmitSemanticsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store_root = Path(self.tmp.name) / ".sapper"
        self.store = sapper.Store(self.store_root)
        self.store.init("test", "capture the flag")

    def tearDown(self):
        self.tmp.cleanup()

    def _run_cmd_flag(self, client, value="flag{x}", challenge="42"):
        args = argparse.Namespace(
            store=str(self.store_root), value=value, challenge=challenge,
            creator="test", title=None, submit=True)
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sapper, "_arena_client", return_value=client), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = sapper.cmd_flag(args)
        return rc, out.getvalue(), err.getvalue()

    def _flag_fact(self):
        store = sapper.Store(self.store_root)
        flags = [f for f in store.list_facts() if f.get("kind") == "flag"]
        self.assertEqual(len(flags), 1)
        return flags[0]

    def _ledger_status(self):
        return (self._flag_fact().get("data") or {}).get("status")


class CmdFlagSemanticsTests(SubmitSemanticsBase):
    def test_ctfd_correct_is_submitted_and_exit_0(self):
        client = FakeClient(reply={
            "correct": True, "awarded": 100, "status": "correct",
            "raw": {"status": "correct"}})
        rc, out, _ = self._run_cmd_flag(client)
        self.assertEqual(rc, 0)
        self.assertEqual(self._ledger_status(), "submitted")
        self.assertIn("submitted", out)

    def test_ctfd_already_correct_is_submitted(self):
        client = FakeClient(reply={
            "correct": True, "awarded": 0, "status": "already_correct",
            "raw": {"status": "already_correct"}})
        rc, _, _ = self._run_cmd_flag(client)
        self.assertEqual(rc, 0)
        self.assertEqual(self._ledger_status(), "submitted")

    def test_tsecbench_status_200_is_submitted(self):
        client = FakeClient(reply={"status": 200, "result": {"awarded": 50}})
        rc, _, _ = self._run_cmd_flag(client)
        self.assertEqual(rc, 0)
        self.assertEqual(self._ledger_status(), "submitted")

    def test_platform_incorrect_is_rejected_and_exit_1(self):
        client = FakeClient(reply={
            "correct": False, "awarded": 0, "status": "incorrect",
            "raw": {"status": "incorrect"}})
        rc, _, _ = self._run_cmd_flag(client)
        self.assertEqual(rc, 1)
        self.assertEqual(self._ledger_status(), "rejected")

    def test_transport_error_keeps_recorded_retryable(self):
        client = FakeClient(exc=FakeArenaError("connection reset by peer"))
        rc, _, err = self._run_cmd_flag(client)
        self.assertEqual(rc, 1)
        self.assertEqual(self._ledger_status(), "recorded")
        self.assertIn("kept 'recorded' for retry", err)

    def test_duplicate_409_error_is_absorbed_as_success(self):
        client = FakeClient(exc=FakeArenaError(
            "HTTP 409: already submitted", status=409))
        rc, _, _ = self._run_cmd_flag(client)
        self.assertEqual(rc, 0)
        self.assertEqual(self._ledger_status(), "submitted")

    def test_ambiguous_reply_stays_recorded(self):
        client = FakeClient(reply={"status": "ratelimited"})
        rc, _, _ = self._run_cmd_flag(client)
        self.assertEqual(rc, 1)
        self.assertEqual(self._ledger_status(), "recorded")


class BenchResubmitTests(SubmitSemanticsBase):
    def _record_flag(self, value="flag{pending}"):
        return self.store.add_fact(
            description=f"flag captured: {value}", creator="test",
            source_intent=None, title="flag", kind="flag",
            data={"value": value, "challenge": "42", "status": "recorded"})

    def test_bench_resubmit_ctfd_correct(self):
        self._record_flag()
        client = FakeClient(reply={"correct": True, "awarded": 10,
                                   "status": "correct", "raw": {}})
        out = io.StringIO()
        with mock.patch.object(sapper, "_arena_client", return_value=client), \
                contextlib.redirect_stdout(out):
            n = sapper._bench_submit_recorded(self.store, "42")
        self.assertEqual(n, 1)
        self.assertEqual(self._ledger_status(), "submitted")

    def test_bench_resubmit_transport_error_stays_retryable(self):
        self._record_flag()
        client = FakeClient(exc=FakeArenaError("network unreachable"))
        out = io.StringIO()
        with mock.patch.object(sapper, "_arena_client", return_value=client), \
                contextlib.redirect_stdout(out):
            n = sapper._bench_submit_recorded(self.store, "42")
        self.assertEqual(n, 0)
        # still 'recorded' -> a later sweep picks it up again
        self.assertEqual(self._ledger_status(), "recorded")

    def test_bench_resubmit_incorrect_marks_rejected(self):
        self._record_flag()
        client = FakeClient(reply={"correct": False, "awarded": 0,
                                   "status": "incorrect", "raw": {}})
        out = io.StringIO()
        with mock.patch.object(sapper, "_arena_client", return_value=client), \
                contextlib.redirect_stdout(out):
            n = sapper._bench_submit_recorded(self.store, "42")
        self.assertEqual(n, 1)
        self.assertEqual(self._ledger_status(), "rejected")


class CmdArenaChallengesTests(SubmitSemanticsBase):
    def _run_arena(self, client, action="challenges"):
        args = argparse.Namespace(store=str(self.store_root), action=action,
                                  challenge_id=None, flag=None)
        out = io.StringIO()
        with mock.patch.object(sapper, "_arena_client", return_value=client), \
                contextlib.redirect_stdout(out):
            rc = sapper.cmd_arena(args)
        return rc, out.getvalue()

    def test_challenges_list_reply_does_not_crash(self):
        client = FakeClient(challenges=[
            {"unique_code": "42", "is_completed": False, "flag_count": 1}])
        rc, out = self._run_arena(client)
        self.assertEqual(rc, 0)
        payload = json.loads(out)
        self.assertIsInstance(payload, list)
        self.assertEqual(payload[0]["unique_code"], "42")

    def test_challenges_dict_reply_with_result_wrapper(self):
        client = FakeClient(challenges=None)
        client.list_challenges = lambda: {"result": [{"unique_code": "7"}]}
        rc, out = self._run_arena(client)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)[0]["unique_code"], "7")


if __name__ == "__main__":
    unittest.main()
