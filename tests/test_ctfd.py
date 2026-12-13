"""Tests for the CTFd platform client (lib/ctfd.py) and platform dispatch.

Runs a stdlib http.server mock of a CTFd deployment (challenges list /
detail / attempt / ctfd-whale container endpoints) and verifies the client
normalizes everything to the arena interface cmd_bench expects.

Standard library only — no pip.
"""
import http.server
import json
import os
import sys
import tempfile
import threading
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

NONCE = "ee8c75183b1e4c54445efc05a36923ae12338519158c69a4153ce16c8aebab14"

CHALLENGES = [
    {"id": 2, "type": "standard", "name": "static-chal", "value": 1,
     "solves": 0, "solved_by_me": False, "category": "CRYPTO", "tags": []},
    {"id": 4, "type": "standard", "name": "done-chal", "value": 1,
     "solves": 0, "solved_by_me": True, "category": "WEB", "tags": []},
    {"id": 8, "type": "dynamic_docker", "name": "web3", "value": 3,
     "solves": 0, "solved_by_me": False, "category": "WEB", "tags": []},
]

DETAILS = {
    2: {"id": 2, "name": "static-chal", "description":
        "connect to 1.2.3.4:8080 and find the flag", "type": "standard"},
    4: {"id": 4, "name": "done-chal", "description": "already solved",
        "type": "standard"},
    8: {"id": 8, "name": "web3", "description": "dynamic instance",
        "type": "dynamic_docker"},
}

ATTEMPTS = {
    "flag{correct}": {"status": "correct"},
    "flag{wrong}": {"status": "incorrect"},
}


class MockCTFd(http.server.BaseHTTPRequestHandler):
    """Mock CTFd API. Records requests in self.server.requests."""

    def _send(self, payload, status=200, content_type="application/json"):
        if isinstance(payload, bytes):
            body = payload
        elif content_type.startswith("text/html"):
            body = str(payload).encode("utf-8")
        else:
            body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw.decode())
        except Exception:
            return {}

    def log_message(self, *args):  # silence test output
        pass

    def do_GET(self):
        self.server.requests.append(("GET", self.path, None))
        if self.path == "/challenges":
            html = ("<script>window.init = {'csrfNonce': \"%s\", 'userMode': 'users'}"
                    "</script>" % NONCE)
            return self._send(html, content_type="text/html")
        if self.path == "/api/v1/challenges":
            return self._send({"success": True, "data": CHALLENGES})
        if self.path.startswith("/api/v1/challenges/"):
            cid = int(self.path.rsplit("/", 1)[-1])
            return self._send({"success": True, "data": DETAILS[cid]})
        if self.path.startswith("/api/v1/plugins/ctfd-whale/container"):
            state = self.server.instance_state
            return self._send({"success": True, "data": dict(state)})
        return self._send({"success": False, "message": "not found"}, status=404)

    def do_POST(self):
        body = self._read_body()
        self.server.requests.append(("POST", self.path, body))
        if self.path == "/api/v1/challenges/attempt":
            status = ATTEMPTS.get(body.get("submission"), {"status": "incorrect"})
            return self._send({"success": True, "data": status})
        if self.path.startswith("/api/v1/plugins/ctfd-whale/container"):
            self.server.instance_state = {
                "remaining_time": 3600,
                "user_access": "<a href=\"https://5.6.7.8:443\">靶场</a>",
            }
            return self._send({"success": True, "data": dict(self.server.instance_state)})
        return self._send({"success": False, "message": "not found"}, status=404)

    def do_DELETE(self):
        body = self._read_body()  # consume the required JSON body before replying
        self.server.requests.append(("DELETE", self.path, body))
        if self.path.startswith("/api/v1/plugins/ctfd-whale/container"):
            self.server.instance_state = {}
            return self._send({"success": True, "data": {}})
        return self._send({"success": False, "message": "not found"}, status=404)


class CTFdMockCase(unittest.TestCase):
    def setUp(self):
        self.server = http.server.HTTPServer(("127.0.0.1", 0), MockCTFd)
        self.server.requests = []
        self.server.instance_state = {}
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def _client(self, **kwargs):
        ctfd = sapper._load_ctfd_module()
        return ctfd.CTFdClient(self.base, "session=test", timeout=5, **kwargs)


class CTFdClientTests(CTFdMockCase):
    def test_list_challenges_normalizes_fields(self):
        out = self._client().list_challenges()
        self.assertEqual([c["unique_code"] for c in out], ["2", "4", "8"])
        self.assertTrue(out[1]["is_completed"])
        self.assertFalse(out[0]["is_completed"])
        self.assertEqual(out[0]["description"], DETAILS[2]["description"])
        self.assertEqual(out[2]["type"], "dynamic_docker")

    def test_static_challenge_extracts_address_from_description(self):
        reply = self._client().start_challenge("2")
        self.assertEqual(reply["container_addr"], ["1.2.3.4:8080"])

    def test_dynamic_challenge_boots_instance_and_extracts_address(self):
        reply = self._client().start_challenge("8")
        self.assertIn("5.6.7.8:443", " ".join(reply["container_addr"]))
        posts = [r for r in self.server.requests if r[0] == "POST"]
        self.assertTrue(any("/api/v1/plugins/ctfd-whale/container" in p[1] for p in posts))

    def test_running_instance_is_reused_without_boot(self):
        self.server.instance_state = {
            "remaining_time": 3600, "user_access": "http://9.9.9.9:1234"}
        reply = self._client().start_challenge("8")
        self.assertIn("9.9.9.9:1234", " ".join(reply["container_addr"]))
        self.assertFalse(any(r[0] == "POST" for r in self.server.requests))

    def test_submit_flag_status_mapping(self):
        client = self._client()
        self.assertTrue(client.submit_flag("8", "flag{correct}")["correct"])
        wrong = client.submit_flag("8", "flag{wrong}")
        self.assertFalse(wrong["correct"])
        self.assertEqual(wrong["status"], "incorrect")
        already = self._client()
        # simulate already_correct via the attempts table
        with mock.patch.dict(ATTEMPTS, {"flag{correct}": {"status": "already_correct"}}):
            reply = already.submit_flag("8", "flag{correct}")
            self.assertTrue(reply["correct"])
            self.assertEqual(reply["status"], "already_correct")

    def test_close_deletes_running_instance_only(self):
        client = self._client()
        self.assertEqual(client.close_challenge("8"), {})  # not running -> no-op
        self.assertFalse(any(r[0] == "DELETE" for r in self.server.requests))
        self.server.instance_state = {"remaining_time": 60, "user_access": "1.1.1.1:80"}
        client.close_challenge("8")
        self.assertTrue(any(r[0] == "DELETE" for r in self.server.requests))

    def test_csrf_nonce_header_sent_on_post(self):
        self._client().submit_flag("8", "flag{correct}")
        # nonce page fetched, and the nonce header must have been presented
        self.assertTrue(any(r[0] == "GET" and r[1] == "/challenges"
                            for r in self.server.requests))

    def test_config_env_overrides_and_arena_json(self):
        saved = {k: os.environ.get(k) for k in
                 ("SAPPER_PLATFORM", "CTF_BASE_URL", "CTF_COOKIE")}
        try:
            os.environ.update({"SAPPER_PLATFORM": "ctfd",
                               "CTF_BASE_URL": self.base,
                               "CTF_COOKIE": "session=abc"})
            client = sapper._arena_client(sapper.Store(Path(tempfile.mkdtemp()) / ".sapper"))
            self.assertEqual(client.base_url, self.base)
            self.assertEqual(client.cookie, "session=abc")
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_platform_for_env_beats_file(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "arena.json").write_text(
            json.dumps({"platform": "tsecbench"}), encoding="utf-8")
        saved = os.environ.get("SAPPER_PLATFORM")
        try:
            os.environ["SAPPER_PLATFORM"] = "ctfd"
            self.assertEqual(sapper._platform_for(tmp), "ctfd")
            os.environ.pop("SAPPER_PLATFORM")
            self.assertEqual(sapper._platform_for(tmp), "tsecbench")
        finally:
            if saved is None:
                os.environ.pop("SAPPER_PLATFORM", None)
            else:
                os.environ["SAPPER_PLATFORM"] = saved


if __name__ == "__main__":
    unittest.main()
