"""Tests for the LTSec X-Token Jeopardy client and sapper platform dispatch.

Standard library only — no pip. No real platform requests are made.
"""
import http.server
import json
import os
import sys
import tempfile
import threading
import time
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
MATCH_HASH = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
FUTURE = int(time.time()) + 600


class MockLTSecJeopardy(http.server.BaseHTTPRequestHandler):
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
        return item

    def do_GET(self):
        if self._record() is None:
            return
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)
        if query.get("hash") != [MATCH_HASH]:
            return self._send({"code": 0, "msg": "wrong hash"})
        if parsed.path == "/api/v1/match/jeopardy/task":
            return self._send({"code": 1, "msg": "success", "data": self.server.tasks})
        if parsed.path == "/api/v1/match/jeopardy/task/detail":
            task = self.server.details[int(query["id"][0])]
            return self._send({"code": 1, "msg": "success", "data": dict(task)})
        if parsed.path == "/api/v1/match/jeopardy/task/screen/create":
            task = self.server.details[int(query["id"][0])]
            task["monitor"] = {"delay": -1, "destroy": True, "ip": "127.0.0.10",
                               "port": 31337, "time": int(time.time()) + 600,
                               "type": 0, "url": ""}
            return self._send({"code": 1, "msg": "created", "data": dict(task["monitor"])})
        if parsed.path == "/api/v1/match/jeopardy/task/screen/destroy":
            self.server.details[int(query["id"][0])]["monitor"] = {}
            return self._send({"code": 1, "msg": "destroyed", "data": {"ok": True}})
        if parsed.path == "/api/v1/match/jeopardy/info":
            return self._send({"code": 1, "msg": "success", "data": {"score": 100}})
        return self._send({"code": 404, "msg": "not found"}, status=404)

    def do_POST(self):
        item = self._record()
        if item is None:
            return
        parsed = urlparse(self.path)
        if parsed.path == "/api/v1/match/jeopardy/task/submit":
            body = item[3]
            if body.get("hash") != MATCH_HASH:
                return self._send({"code": 0, "msg": "wrong hash"})
            task = self.server.details[int(body["task_id"])]
            if body.get("flag") == "flag{ok}":
                task["solved"] = True
                return self._send({"code": 1, "msg": "correct",
                                   "data": {"remaining": 9}})
            return self._send({"code": 0, "msg": "incorrect flag",
                               "data": {"remaining": 9}})
        return self._send({"code": 404, "msg": "not found"}, status=404)


class JeopardyMockCase(unittest.TestCase):
    def setUp(self):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), MockLTSecJeopardy)
        self.server.requests = []
        self.server.tasks = [
            {"classify": "Web", "task": [
                {"id": 25, "title": "Solved", "level": "入门", "score": 100,
                 "solved": True, "solved_count": 2},
                {"id": 26, "title": "Live scene", "level": "入门", "score": 200,
                 "solved": False, "solved_count": 1},
                {"id": 27, "title": "New scene", "level": "中等", "score": 300,
                 "solved": False, "solved_count": 0},
            ]},
            {"classify": "Reverse", "task": [
                {"id": 30, "title": "Static", "level": "入门", "score": 100,
                 "solved": False, "solved_count": 3},
            ]},
        ]
        self.server.details = {
            25: {"id": 25, "title": "Solved", "classify": "Web", "content": "done",
                 "score": 100, "solved": True, "dynamic": True, "attachment": False,
                 "hints": [], "monitor": {}},
            26: {"id": 26, "title": "Live scene", "classify": "Web", "content": "text",
                 "score": 200, "solved": False, "dynamic": True, "attachment": False,
                 "hints": ["look here"],
                 "monitor": {"delay": -1, "destroy": True, "ip": "127.0.0.20",
                             "port": 8080, "time": FUTURE, "type": 0,
                             "url": "http://scene.example"}},
            27: {"id": 27, "title": "New scene", "classify": "Web", "content": "text",
                 "score": 300, "solved": False, "dynamic": True, "attachment": False,
                 "hints": [], "monitor": {}},
            30: {"id": 30, "title": "Static", "classify": "Reverse",
                 "content": "链接: https://pan.baidu.com/s/1abc\n提取码: JDXA", "score": 100,
                 "solved": False, "dynamic": False, "attachment": False,
                 "hints": [], "monitor": None},
        }
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _client(self, cookie=""):
        module = sapper._load_ltsec_jeopardy_module()
        return module.LtsecJeopardyClient(self.base, TOKEN, MATCH_HASH,
                                          timeout=5, cookie=cookie, instance_wait=0)

    def _requests(self, method, path):
        return [r for r in self.server.requests
                if r[0] == method and urlparse(r[1]).path == path]


class LtsecJeopardyClientTests(JeopardyMockCase):
    def test_list_sends_x_token_and_flattens_categories(self):
        out = self._client().list_challenges()
        self.assertEqual([q["unique_code"] for q in out], ["25", "26", "27", "30"])
        self.assertEqual(out[0]["category"], "Web")
        self.assertTrue(out[0]["is_completed"])
        self.assertEqual(out[2]["score"], 300)
        request = self.server.requests[0]
        self.assertEqual(request[2]["X-Token"], TOKEN)
        self.assertNotIn("Cookie", request[2])
        self.assertEqual(parse_qs(urlparse(request[1]).query)["hash"], [MATCH_HASH])

    def test_optional_cookie_is_forwarded(self):
        self._client(cookie="acw_tc=test").list_challenges()
        self.assertEqual(self.server.requests[0][2]["Cookie"], "acw_tc=test")

    def test_start_reuses_live_scene_without_create(self):
        reply = self._client().start_challenge("26")
        self.assertEqual(reply["container_addr"], ["http://scene.example", "127.0.0.20:8080"])
        self.assertEqual(reply["type"], "jeopardy_dynamic")
        self.assertEqual(self._requests("GET", "/api/v1/match/jeopardy/task/screen/create"), [])

    def test_start_creates_scene_and_polls_for_address(self):
        reply = self._client().start_challenge("27")
        self.assertEqual(reply["container_addr"], ["127.0.0.10:31337"])
        self.assertEqual(len(self._requests("GET", "/api/v1/match/jeopardy/task/screen/create")), 1)

    def test_static_challenge_returns_local_analysis_marker(self):
        reply = self._client().start_challenge("30")
        self.assertEqual(reply["container_addr"], ["static-challenge"])
        self.assertTrue(reply["static"])
        self.assertIn("pan.baidu.com", reply["description"])
        self.assertEqual(reply["attachment_refs"], [{
            "type": "baidu_pan", "url": "https://pan.baidu.com/s/1abc",
            "password": "JDXA",
        }])
        self.assertEqual(self._requests("GET", "/api/v1/match/jeopardy/task/screen/create"), [])

    def test_submit_correct_flag_and_verdict(self):
        reply = self._client().submit_flag("27", "flag{ok}")
        self.assertTrue(reply["correct"])
        self.assertEqual(reply["status"], "correct")
        self.assertEqual(reply["awarded"], 300)
        self.assertEqual(sapper._submit_verdict(reply), "submitted")
        body = self._requests("POST", "/api/v1/match/jeopardy/task/submit")[0][3]
        self.assertEqual(body, {"task_id": 27, "hash": MATCH_HASH, "flag": "flag{ok}"})

    def test_submit_wrong_flag_is_explicitly_rejected(self):
        reply = self._client().submit_flag("27", "flag{wrong}")
        self.assertFalse(reply["correct"])
        self.assertEqual(reply["status"], "incorrect")
        self.assertEqual(reply["remaining"], 9)
        self.assertEqual(sapper._submit_verdict(reply), "rejected")

    def test_already_solved_never_posts_duplicate_flag(self):
        reply = self._client().submit_flag("25", "flag{duplicate}")
        self.assertTrue(reply["correct"])
        self.assertEqual(reply["status"], "already_correct")
        self.assertEqual(self._requests("POST", "/api/v1/match/jeopardy/task/submit"), [])

    def test_close_destroys_live_scene_only(self):
        client = self._client()
        reply = client.close_challenge("26")
        self.assertTrue(reply["ok"])
        self.assertEqual(len(self._requests("GET", "/api/v1/match/jeopardy/task/screen/destroy")), 1)
        self.assertEqual(client.close_challenge("30"), {})
        self.assertEqual(len(self._requests("GET", "/api/v1/match/jeopardy/task/screen/destroy")), 1)

    def test_hint_uses_detail_hints_without_consuming_anything(self):
        reply = self._client().get_hint("26")
        self.assertEqual(reply["hints"], ["look here"])
        self.assertEqual(self._requests("POST", "/api/v1/match/jeopardy/task/submit"), [])

    def test_dispatch_env_and_file_config(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "arena.json").write_text(json.dumps({
            "platform": "ltsec-jeopardy", "base_url": self.base,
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

    def test_match_hash_from_accepts_uuid_or_browser_link(self):
        match_hash_from = sapper._load_ltsec_jeopardy_module().match_hash_from
        link = "https://jdxab.ltsec.com/#/jeopardy/task-%s.event" % MATCH_HASH
        self.assertEqual(match_hash_from(link), MATCH_HASH)
        self.assertEqual(match_hash_from("  %s  " % MATCH_HASH.upper()), MATCH_HASH)
        self.assertEqual(match_hash_from(""), "")
        # no UUID: returned as-is so validation/server can reject it clearly
        self.assertEqual(match_hash_from("not-a-match"), "not-a-match")
    def test_match_url_resolves_hash_and_explicit_hash_wins(self):
        module = sapper._load_ltsec_jeopardy_module()
        keys = ("LTSEC_BASE_URL", "LTSEC_TOKEN", "LTSEC_MATCH_HASH", "LTSEC_MATCH_URL")
        saved = {k: os.environ.get(k) for k in keys}
        try:
            os.environ["LTSEC_BASE_URL"] = self.base
            os.environ["LTSEC_TOKEN"] = TOKEN
            os.environ.pop("LTSEC_MATCH_HASH", None)
            os.environ.pop("LTSEC_MATCH_URL", None)
            with self.assertRaises(module.ArenaError) as raised:
                module.LtsecJeopardyClient.load(None)
            self.assertIn("LTSEC_MATCH_URL", str(raised.exception))
            # the mock answers "wrong hash" unless hash == MATCH_HASH, so a
            # populated list proves the UUID was extracted from the page link
            os.environ["LTSEC_MATCH_URL"] = \
                "https://jdxab.ltsec.com/#/jeopardy/task-%s.event" % MATCH_HASH
            client = module.LtsecJeopardyClient.load(None)
            self.assertEqual(client.match_hash, MATCH_HASH)
            self.assertEqual(len(client.list_challenges()), 4)
            self.assertTrue(all(parse_qs(urlparse(r[1]).query).get("hash") == [MATCH_HASH]
                                for r in self.server.requests))
            os.environ["LTSEC_MATCH_HASH"] = "11111111-2222-3333-4444-555555555555"
            self.assertEqual(module.LtsecJeopardyClient.load(None).match_hash,
                             "11111111-2222-3333-4444-555555555555")
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_theory_client_accepts_match_url(self):
        module = sapper._load_ltsec_module()
        keys = ("LTSEC_BASE_URL", "LTSEC_TOKEN", "LTSEC_MATCH_HASH", "LTSEC_MATCH_URL")
        saved = {k: os.environ.get(k) for k in keys}
        try:
            os.environ["LTSEC_BASE_URL"] = self.base
            os.environ["LTSEC_TOKEN"] = TOKEN
            os.environ.pop("LTSEC_MATCH_HASH", None)
            os.environ["LTSEC_MATCH_URL"] = "https://jdxab.ltsec.com/#/theory/task-%s.event" % MATCH_HASH
            client = module.LtsecClient.load(None)
            self.assertEqual(client.match_hash, MATCH_HASH)
            self.assertEqual(module.match_hash_from("not-a-link"), "not-a-link")
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


if __name__ == "__main__":
    unittest.main()
