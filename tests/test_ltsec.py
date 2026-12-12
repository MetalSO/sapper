"""Tests for the LTSec X-Token theory client and sapper platform dispatch.

Standard library only — no pip. No real platform requests are made.
"""
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

if os.name != "posix":  # sapper.py uses fcntl for graph locks (Linux container)
    import types
    _fcntl = types.ModuleType("fcntl")
    _fcntl.flock = staticmethod(lambda fd, op: None)
    _fcntl.LOCK_EX = 2
    _fcntl.LOCK_UN = 8
    sys.modules.setdefault("fcntl", _fcntl)

import sapper  # noqa: E402

TOKEN = "test-x-token"
MATCH_HASH = "11111111-2222-3333-4444-555555555555"
QUESTIONS = {
    "2": [
        {"id": 10, "type": 2, "question": "Choose one", "classify": "Web",
         "score": 10, "user_answer": None, "result": 0,
         "option": {"A": "first", "B": "second"}},
        {"id": 11, "type": 2, "question": "Already answered", "classify": "Web",
         "score": 5, "user_answer": "B", "result": 0, "option": {"A": "x", "B": "y"}},
    ],
    "3": [
        {"id": 20, "type": 3, "question": "Choose several", "classify": "Crypto",
         "score": 15, "user_answer": [], "result": 0,
         "option": {"A": "one", "B": "two", "C": "three"}},
    ],
    "4": [
        {"id": 30, "type": 4, "question": "Fill in", "classify": "Misc",
         "score": 5, "user_answer": "", "result": 0, "option": {}},
    ],
}


def task_payload():
    return {
        "match_status": 10002,
        "submit": False,
        "result": False,
        "paper": {key: [dict(item) for item in value] for key, value in QUESTIONS.items()},
    }


class MockLTSec(http.server.BaseHTTPRequestHandler):
    def _send(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            return json.loads(raw.decode())
        except Exception:
            return None

    def log_message(self, *args):
        pass

    def _record(self):
        body = self._body() if self.command == "POST" else None
        item = (self.command, self.path, dict(self.headers), body)
        self.server.requests.append(item)
        if self.headers.get("X-Token") != TOKEN:
            self._send({"code": 0, "msg": "unauthorized"}, status=401)
            return None
        if self.server.fail_code is not None:
            self._send({"code": self.server.fail_code, "msg": "business failure"})
            return None
        return item

    def do_GET(self):
        if self._record() is None:
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/v1/match/theory/task":
            if parse_qs(parsed.query).get("hash") != [MATCH_HASH]:
                return self._send({"code": 0, "msg": "wrong hash"})
            return self._send({"code": 1, "msg": "success", "data": self.server.task_data})
        if parsed.path == "/api/v1/match/theory/info":
            return self._send({"code": 1, "msg": "success", "data": {"score": 0}})
        self._send({"code": 404, "msg": "not found"}, status=404)

    def do_POST(self):
        item = self._record()
        if item is None:
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/v1/match/theory/task/commit":
            body = item[3]
            return self._send({"code": 1, "msg": "success",
                               "data": {"task_id": body["task_id"], "result": 0}})
        if parsed.path == "/api/v1/match/theory/task/submit":
            return self._send({"code": 1, "msg": "success", "data": {"result": True}})
        self._send({"code": 404, "msg": "not found"}, status=404)


class LTSecMockCase(unittest.TestCase):
    def setUp(self):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), MockLTSec)
        self.server.requests = []
        self.server.task_data = task_payload()
        self.server.fail_code = None
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _client(self, cookie=""):
        module = sapper._load_ltsec_module()
        return module.LtsecClient(self.base, TOKEN, MATCH_HASH, timeout=5, cookie=cookie)

    def _posts(self, path):
        return [r for r in self.server.requests if r[0] == "POST" and urlparse(r[1]).path == path]


class LtsecClientTests(LTSecMockCase):
    def test_list_sends_x_token_and_normalizes_questions(self):
        out = self._client().list_challenges()
        self.assertEqual([q["unique_code"] for q in out], ["10", "11", "20", "30"])
        self.assertEqual(out[0]["type"], "theory_single")
        self.assertIn("A. first", out[0]["description"])
        self.assertFalse(out[0]["is_completed"])
        self.assertTrue(out[1]["is_completed"])
        request = self.server.requests[0]
        self.assertEqual(request[2]["X-Token"], TOKEN)
        self.assertNotIn("Cookie", request[2])
        self.assertEqual(parse_qs(urlparse(request[1]).query)["hash"], [MATCH_HASH])

    def test_optional_cookie_is_forwarded(self):
        self._client(cookie="acw_tc=test").list_challenges()
        self.assertEqual(self.server.requests[0][2]["Cookie"], "acw_tc=test")

    def test_start_returns_question_without_container(self):
        reply = self._client().start_challenge("10")
        self.assertEqual(reply["container_addr"], [])
        self.assertIn("Choose one", reply["description"])
        self.assertEqual(reply["question"]["id"], 10)

    def test_submit_commits_answer_and_is_accepted_for_grading(self):
        reply = self._client().submit_flag("10", "a")
        self.assertEqual(reply["status"], "committed")
        self.assertEqual(reply["answer"], "A")
        self.assertEqual(sapper._submit_verdict(reply), "submitted")
        body = self._posts("/api/v1/match/theory/task/commit")[0][3]
        self.assertEqual(body, {"hash": MATCH_HASH, "task_id": 10, "answer": "A"})

    def test_multiple_choice_answer_is_sorted_list(self):
        reply = self._client().submit_flag("20", "C,A")
        self.assertEqual(reply["answer"], ["A", "C"])
        body = self._posts("/api/v1/match/theory/task/commit")[0][3]
        self.assertEqual(body["answer"], ["A", "C"])

    def test_free_text_answer_is_unchanged(self):
        reply = self._client().submit_flag("30", "  example answer  ")
        self.assertEqual(reply["answer"], "example answer")

    def test_close_does_not_submit_paper(self):
        client = self._client()
        self.assertEqual(client.close_challenge("10"), {})
        self.assertEqual(self.server.requests, [])

    def test_submit_paper_uses_dedicated_endpoint(self):
        reply = self._client().submit_paper([])
        self.assertTrue(reply["result"])
        post = self._posts("/api/v1/match/theory/task/submit")[0]
        self.assertEqual(post[3], {"answers": []})
        self.assertEqual(parse_qs(urlparse(post[1]).query)["hash"], [MATCH_HASH])

    def test_closed_paper_rejects_new_answer_without_marking_duplicate(self):
        self.server.task_data["submit"] = True
        with self.assertRaises(sapper.FGError) as caught:
            self._client().submit_flag("10", "A")
        self.assertEqual(caught.exception.code, "already_submitted")
        self.assertFalse(sapper._submit_error_is_duplicate(caught.exception))
        self.assertEqual(self._posts("/api/v1/match/theory/task/commit"), [])

    def test_business_failure_raises_arena_error(self):
        self.server.fail_code = 0
        with self.assertRaises(sapper.FGError) as caught:
            self._client().list_challenges()
        self.assertEqual(caught.exception.code, "0")

    def test_dispatch_env_and_file_config(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "arena.json").write_text(json.dumps({
            "platform": "ltsec", "base_url": self.base,
            "token": "ENV:TEST_LTSEC_TOKEN", "match_hash": MATCH_HASH,
        }), encoding="utf-8")
        saved = {k: os.environ.get(k) for k in
                 ("SAPPER_PLATFORM", "LTSEC_TOKEN", "LTSEC_MATCH_HASH")}
        try:
            os.environ.pop("SAPPER_PLATFORM", None)
            os.environ["TEST_LTSEC_TOKEN"] = TOKEN
            client = sapper._arena_client(sapper.Store(tmp))
            self.assertEqual(client.base_url, self.base)
            self.assertEqual(client.token, TOKEN)
            self.assertEqual(client.match_hash, MATCH_HASH)
        finally:
            os.environ.pop("TEST_LTSEC_TOKEN", None)
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
