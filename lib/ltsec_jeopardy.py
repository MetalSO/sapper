#!/usr/bin/env python3
"""
ltsec_jeopardy — LTSec/SECMATCH Jeopardy CTF client for sapper (X-Token auth).

Duck-typed with lib/arena.py's ArenaClient. Dynamic challenges use LTSec's
screen endpoints; static challenges return the explicit "static-challenge"
marker so the commander analyzes their attachments instead of treating download
URLs as remote targets.

Environment:
    LTSEC_BASE_URL       default https://jdxab.ltsec.com
    LTSEC_TOKEN          JWT sent verbatim in the X-Token header (required)
    LTSEC_MATCH_HASH     match UUID sent as the hash query parameter (required
                         unless LTSEC_MATCH_URL is set)
    LTSEC_MATCH_URL      optional: the browser match link; its UUID is used as
                         the hash when LTSEC_MATCH_HASH is absent, e.g.
                         https://jdxab.ltsec.com/#/jeopardy/task-<uuid>.event
    LTSEC_COOKIE         optional auxiliary Cookie header (not required auth)
    LTSEC_JEOPARDY_PATH_TASK       default /api/v1/match/jeopardy/task
    LTSEC_JEOPARDY_PATH_DETAIL     default /api/v1/match/jeopardy/task/detail
    LTSEC_JEOPARDY_PATH_CREATE     default /api/v1/match/jeopardy/task/screen/create
    LTSEC_JEOPARDY_PATH_DESTROY    default /api/v1/match/jeopardy/task/screen/destroy
    LTSEC_JEOPARDY_PATH_DELAY      default /api/v1/match/jeopardy/task/screen/delay
    LTSEC_JEOPARDY_PATH_INFO       default /api/v1/match/jeopardy/info
    LTSEC_JEOPARDY_PATH_ATTACHMENT default /api/v1/match/jeopardy/task/attachment
    LTSEC_JEOPARDY_PATH_SUBMIT     default /api/v1/match/jeopardy/task/submit
    LTSEC_JEOPARDY_INSTANCE_WAIT_S default 30

The optional .sapper/arena.json accepts platform=ltsec-jeopardy plus base_url,
token, match_hash, cookie, timeout and paths. String values prefixed with ENV:
are read from that environment variable. Standard library only.
"""
from __future__ import annotations

import importlib.util
import json
import os
import time
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_TIMEOUT = 30
DEFAULT_BASE_URL = "https://jdxab.ltsec.com"
DEFAULT_INSTANCE_WAIT = 30
DEFAULT_PATHS = {
    "task": "/api/v1/match/jeopardy/task",
    "detail": "/api/v1/match/jeopardy/task/detail",
    "create": "/api/v1/match/jeopardy/task/screen/create",
    "destroy": "/api/v1/match/jeopardy/task/screen/destroy",
    "delay": "/api/v1/match/jeopardy/task/screen/delay",
    "info": "/api/v1/match/jeopardy/info",
    "attachment": "/api/v1/match/jeopardy/task/attachment",
    "submit": "/api/v1/match/jeopardy/task/submit",
}
STATIC_MARKER = "static-challenge"
_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")


def match_hash_from(value: str) -> str:
    """Return the match hash from a bare UUID or from a browser match link.

    The competition page link looks like
    ``https://host/#/jeopardy/task-<uuid>.event``; any UUID found in the string
    is accepted. A string without a UUID is returned trimmed so the server (or
    the caller's validation) can reject it with a clear error.
    """
    text = (value or "").strip()
    if not text:
        return ""
    found = _UUID_RE.search(text)
    return found.group(0).lower() if found else text


def match_hash_from_env() -> str:
    """Resolve the match hash: LTSEC_MATCH_HASH wins, else LTSEC_MATCH_URL."""
    return (os.environ.get("LTSEC_MATCH_HASH") or ""
            ).strip() or match_hash_from(os.environ.get("LTSEC_MATCH_URL") or "")


class ArenaError(Exception):
    """User-facing platform failure (bad config, HTTP error, bad payload)."""

    def __init__(self, message: str, *, code: str | None = None,
                 status: int | None = None, detail: dict | None = None):
        self.code = code
        self.status = status
        self.detail = detail or {}
        super().__init__(message)


class LtsecJeopardyClient:
    """Synchronous LTSec Jeopardy API client (stdlib only, X-Token auth)."""

    def __init__(self, base_url: str, token: str, match_hash: str,
                 timeout: int = DEFAULT_TIMEOUT, paths: dict | None = None,
                 cookie: str = "", instance_wait: int = DEFAULT_INSTANCE_WAIT):
        if not base_url or not base_url.strip():
            raise ArenaError("LTSec base_url is empty (set LTSEC_BASE_URL)")
        if not token or not token.strip():
            raise ArenaError("LTSec token is empty (set LTSEC_TOKEN)")
        if not match_hash or not match_hash.strip():
            raise ArenaError(
                "LTSec match hash is empty (set LTSEC_MATCH_HASH or LTSEC_MATCH_URL)")
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.match_hash = match_hash.strip()
        self.cookie = (cookie or "").strip()
        self.timeout = timeout
        self.instance_wait = max(0, int(instance_wait))
        self.paths = dict(DEFAULT_PATHS)
        for key, value in (paths or {}).items():
            if key in self.paths and isinstance(value, str) and value.strip():
                self.paths[key] = value.strip()
        self._task_data: list | None = None
        self._challenges: dict[str, dict] = {}

    @classmethod
    def load(cls, store_root: Path | None = None) -> "LtsecJeopardyClient":
        base_url = os.environ.get("LTSEC_BASE_URL") or DEFAULT_BASE_URL
        token = os.environ.get("LTSEC_TOKEN") or ""
        match_hash = match_hash_from_env()
        cookie = os.environ.get("LTSEC_COOKIE") or ""
        timeout = DEFAULT_TIMEOUT
        instance_wait = DEFAULT_INSTANCE_WAIT
        wait_env = os.environ.get("LTSEC_JEOPARDY_INSTANCE_WAIT_S")
        if wait_env and wait_env.strip().isdigit():
            instance_wait = int(wait_env.strip())
        paths = {
            key: os.environ.get("LTSEC_JEOPARDY_PATH_" + key.upper()) or default
            for key, default in DEFAULT_PATHS.items()
        }
        if store_root is not None:
            cfg_path = Path(store_root) / "arena.json"
            if cfg_path.exists():
                try:
                    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError) as exc:
                    raise ArenaError(f"cannot read arena config {cfg_path}: {exc}") from exc
                if not isinstance(cfg, dict):
                    raise ArenaError(f"arena config {cfg_path} must be a JSON object")
                values = {"base_url": base_url, "token": token,
                          "match_hash": match_hash, "cookie": cookie}
                for key in values:
                    raw = cfg.get(key)
                    if isinstance(raw, str) and raw.strip():
                        raw = raw.strip()
                        if raw.startswith("ENV:"):
                            values[key] = os.environ.get(raw[4:].strip(), "") or values[key]
                        else:
                            values[key] = raw
                base_url, token, match_hash, cookie = (
                    values["base_url"], values["token"],
                    values["match_hash"], values["cookie"],
                )
                if isinstance(cfg.get("timeout"), int) and cfg["timeout"] > 0:
                    timeout = cfg["timeout"]
                if isinstance(cfg.get("instance_wait"), int) and cfg["instance_wait"] >= 0:
                    instance_wait = cfg["instance_wait"]
                if isinstance(cfg.get("paths"), dict):
                    for key, value in cfg["paths"].items():
                        if key in paths and isinstance(value, str) and value.strip():
                            paths[key] = value.strip()
        return cls(base_url, token, match_hash, timeout, paths, cookie, instance_wait)

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 body: dict | None = None, allow_business_error: bool = False) -> object:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None
        headers = {
            "X-Token": self.token,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh",
            "Referer": self.base_url + "/",
            "User-Agent": "sapper/2",
        }
        if self.cookie:
            headers["Cookie"] = self.cookie
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raw_err = exc.read().decode("utf-8", "replace")[:600]
            message = raw_err
            code = None
            detail = {}
            try:
                payload = json.loads(raw_err)
                if isinstance(payload, dict):
                    message = payload.get("msg") or payload.get("message") or raw_err
                    code = payload.get("code")
                    detail = payload
            except json.JSONDecodeError:
                if "login" in raw_err.lower() or "<!doctype html" in raw_err.lower():
                    message = "platform returned an HTML page (X-Token expired?)"
            raise ArenaError(
                f"LTSec Jeopardy {method} {path} -> HTTP {exc.code}: {message}",
                code=str(code) if code is not None else None,
                status=exc.code, detail=detail,
            ) from exc
        except urllib.error.URLError as exc:
            raise ArenaError(f"LTSec Jeopardy cannot reach {url}: {exc.reason}") from exc
        if not raw.strip():
            return {}
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ArenaError(
                f"LTSec Jeopardy {path} returned non-JSON "
                f"(X-Token expired or binary attachment?): {raw[:200]}") from exc
        if (not allow_business_error and isinstance(payload, dict)
                and "code" in payload and payload.get("code") != 1):
            raise ArenaError(
                f"LTSec Jeopardy {method} {path} failed: "
                f"{payload.get('msg') or payload.get('message') or payload}",
                code=str(payload.get("code")), detail=payload,
            )
        return payload

    @staticmethod
    def _data(payload: object) -> object:
        if isinstance(payload, dict) and "data" in payload:
            return payload["data"]
        return payload

    @staticmethod
    def _code(unique_code: str) -> str:
        try:
            value = int(str(unique_code))
        except (TypeError, ValueError):
            raise ArenaError(f"invalid LTSec Jeopardy challenge id {unique_code!r}")
        if value <= 0:
            raise ArenaError(f"invalid LTSec Jeopardy challenge id {unique_code!r}")
        return str(value)

    def _params(self, code: str | None = None) -> dict:
        params = {"hash": self.match_hash}
        if code is not None:
            params["id"] = int(code)
        return params

    def _load_task(self, *, refresh: bool = False) -> list:
        if self._task_data is not None and not refresh:
            return self._task_data
        payload = self._request("GET", self.paths["task"], params=self._params())
        data = self._data(payload)
        if not isinstance(data, list):
            raise ArenaError("LTSec Jeopardy task returned no category list")
        challenges: dict[str, dict] = {}
        for group in data:
            if not isinstance(group, dict) or not isinstance(group.get("task"), list):
                continue
            for item in group["task"]:
                if not isinstance(item, dict) or "id" not in item:
                    continue
                challenge = dict(item)
                challenge.setdefault("classify", group.get("classify") or "Misc")
                challenges[str(challenge["id"])] = challenge
        self._task_data = data
        self._challenges = challenges
        return data

    def _detail(self, unique_code: str) -> dict:
        code = self._code(unique_code)
        payload = self._request("GET", self.paths["detail"], params=self._params(code))
        data = self._data(payload)
        if not isinstance(data, dict):
            raise ArenaError(f"LTSec Jeopardy challenge {code} returned no detail object")
        return data

    @staticmethod
    def _monitor_addrs(monitor: object) -> list[str]:
        if not isinstance(monitor, dict):
            return []
        found: list[str] = []
        url = monitor.get("url")
        if isinstance(url, str) and url.strip():
            found.append(url.strip().rstrip(".,;)"))
        ip = monitor.get("ip")
        port = monitor.get("port")
        if ip and port and int(port) != 0:
            address = f"{ip}:{int(port)}"
            if address not in found:
                found.append(address)
        return found

    def _monitor_active(self, monitor: object) -> bool:
        if not self._monitor_addrs(monitor):
            return False
        expires = monitor.get("time") if isinstance(monitor, dict) else None
        if expires is None:
            return True
        try:
            return float(expires) > time.time()
        except (TypeError, ValueError):
            return True

    @staticmethod
    def _attachment_refs(detail: dict) -> list[dict]:
        try:
            helper_path = Path(__file__).resolve().with_name("pan_download.py")
            spec = importlib.util.spec_from_file_location("sapper_pan_download", helper_path)
            if not spec or not spec.loader:
                return []
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module.extract_baidu_attachment_refs(detail.get("content") or "")
        except Exception:
            return []

    def _description(self, detail: dict) -> str:
        content = str(detail.get("content") or "")
        refs = self._attachment_refs(detail)
        if refs:
            rendered = []
            for ref in refs:
                line = ref["url"]
                if ref.get("password"):
                    line += f"（提取码: {ref['password']}）"
                rendered.append(line)
            content += "\n\n[网盘附件]\n" + "\n".join(rendered)
        if detail.get("attachment"):
            content += "\n\n[平台附件] 此题另有附件；可用 LTSec Jeopardy attachment 接口获取下载地址。"
        return content

    def list_challenges(self) -> list[dict]:
        self._load_task(refresh=True)
        out = []
        for code, item in self._challenges.items():
            solved = bool(item.get("solved"))
            out.append({
                "unique_code": code,
                "name": item.get("title") or f"jeopardy-{code}",
                "description": item.get("title") or "",
                "connection_info": "",
                "category": item.get("classify") or "Misc",
                "difficulty": item.get("level") or "",
                "type": "jeopardy",
                "score": item.get("score", 0),
                "is_completed": solved,
                "flag_count": 1,
                "correct_flag_count": 1 if solved else 0,
                "solved_count": item.get("solved_count", 0),
            })
        return out

    def start_challenge(self, unique_code: str) -> dict:
        code = self._code(unique_code)
        detail = self._detail(code)
        attachment_refs = self._attachment_refs(detail)
        if not detail.get("dynamic"):
            return {
                "container_addr": [STATIC_MARKER],
                "type": "jeopardy_static",
                "static": True,
                "description": self._description(detail),
                "connection_info": "",
                "attachment_refs": attachment_refs,
                "question": detail,
            }
        if detail.get("solved") and not self._monitor_active(detail.get("monitor")):
            raise ArenaError(f"LTSec Jeopardy challenge {code} is already solved",
                             code="already_solved")
        monitor = detail.get("monitor")
        if not self._monitor_active(monitor):
            payload = self._request("GET", self.paths["create"], params=self._params(code))
            created = self._data(payload)
            monitor = created if isinstance(created, dict) else {}
            deadline = time.time() + self.instance_wait
            while not self._monitor_active(monitor) and time.time() < deadline:
                time.sleep(2)
                monitor = self._detail(code).get("monitor")
        addrs = self._monitor_addrs(monitor)
        if not addrs:
            raise ArenaError(
                f"LTSec Jeopardy instance for challenge {code} started but no address found: "
                f"{json.dumps(monitor, ensure_ascii=False)[:300]}")
        return {
            "container_addr": addrs,
            "type": "jeopardy_dynamic",
            "static": False,
            "description": self._description(detail),
            "connection_info": "\n".join(addrs),
            "instance": monitor,
            "attachment_refs": attachment_refs,
            "question": detail,
        }

    def submit_flag(self, unique_code: str, flag: str) -> dict:
        if not isinstance(flag, str) or not flag.strip():
            raise ArenaError("cannot submit an empty flag")
        code = self._code(unique_code)
        detail = self._detail(code)
        if detail.get("solved"):
            return {"correct": True, "status": "already_correct",
                    "awarded": detail.get("score", 0), "raw": {}}
        if detail.get("surplus_submit_count") == 0:
            raise ArenaError("LTSec Jeopardy challenge has no submissions left",
                             code="submission_limit")
        payload = self._request(
            "POST", self.paths["submit"], body={
                "task_id": int(code), "hash": self.match_hash, "flag": flag.strip(),
            }, allow_business_error=True)
        data = self._data(payload)
        correct = isinstance(payload, dict) and payload.get("code") == 1
        if not correct and (not isinstance(payload, dict) or payload.get("code") != 0):
            raise ArenaError(f"LTSec Jeopardy submit failed: {payload}")
        return {
            "correct": correct,
            "awarded": detail.get("score", 0) if correct else 0,
            "status": "correct" if correct else "incorrect",
            "remaining": data.get("remaining") if isinstance(data, dict) else None,
            "message": payload.get("msg") if isinstance(payload, dict) else "",
            "raw": data,
        }

    def close_challenge(self, unique_code: str) -> dict:
        code = self._code(unique_code)
        detail = self._detail(code)
        if not detail.get("dynamic") or not self._monitor_active(detail.get("monitor")):
            return {}
        payload = self._request("GET", self.paths["destroy"], params=self._params(code))
        data = self._data(payload)
        return data if isinstance(data, dict) else {"raw": data}

    def delay_challenge(self, unique_code: str) -> dict:
        """Explicitly renew a live scene; never called by the autonomy loop."""
        code = self._code(unique_code)
        payload = self._request("GET", self.paths["delay"], params=self._params(code))
        data = self._data(payload)
        return data if isinstance(data, dict) else {"raw": data}

    def get_attachment(self, unique_code: str) -> dict:
        """Return a JSON attachment download URL when the deployment uses one."""
        code = self._code(unique_code)
        payload = self._request("GET", self.paths["attachment"], params=self._params(code))
        data = self._data(payload)
        return data if isinstance(data, dict) else {"raw": data}

    def get_info(self) -> dict:
        payload = self._request("GET", self.paths["info"], params=self._params())
        data = self._data(payload)
        return data if isinstance(data, dict) else {"raw": data}

    def get_hint(self, unique_code: str) -> dict:
        detail = self._detail(unique_code)
        return {"hints": detail.get("hints") or []}
